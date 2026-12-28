"""Opt-in account-directed alerts; no broadcast or private lock-screen payload."""
from collections import Counter
from datetime import datetime, timezone
import logging

from app.monitoring.individual_alert_policy import IndividualAlertSettings, evaluate_alert
from app.monitoring.individual_alert_event import IndividualAlertEvent
from app.monitoring.individual_alert_event_store import append_alert_event
from app.push.push_device import PushDevice
from app.push.push_delivery_models import PushNotificationMessage

logger = logging.getLogger(__name__)


def _eligible_devices(devices):
    """Keep one enabled, usable destination per token, in original order."""
    eligible = []
    seen = set()
    for device in devices:
        if not device.can_receive_push or not device.fcm_token or device.fcm_token in seen:
            continue
        seen.add(device.fcm_token)
        eligible.append(device)
    return tuple(eligible)


def _failure_reason(result):
    """Classify only known result codes; never log SDK text or destination data."""
    if getattr(result, 'invalid_token', False) is True:
        return 'invalid_destination'
    code = getattr(result, 'error_code', None)
    if isinstance(code, str) and code in (
        'firebase_initialize_error', 'firebase_send_error', 'missing_destination',
        'invalid_destination',
    ):
        return code
    return 'push_not_accepted'


class PostgreSQLIndividualAlertStore:
    def __init__(self, *, access, scope_key, connection_factory=None):
        self.reader = access.reader
        self.config = access.config
        self.scope = scope_key
        self.factory = connection_factory

    def _connect(self):
        if self.factory is not None:
            return self.factory(self.reader.url)
        import psycopg
        return psycopg.connect(self.reader.url, connect_timeout=10)

    def load_settings(self, asset):
        with self._connect() as conn, conn.cursor() as cur:
            # Limit the current transaction, not the pooled startup packet.
            if self.factory is None:
                cur.execute("SET LOCAL statement_timeout = '10s'")
            cur.execute('''SELECT alert_interval_minutes, emergency_alert_enabled,
                last_regular_alert_at, last_emergency_alert_at
                FROM cryptoradar_individual_monitoring_assets
                WHERE scope_key = %s AND firebase_auth_uid = %s AND coin_id = %s
                  AND intent = %s AND position_side IS NOT DISTINCT FROM %s''',
                (self.scope, asset.uid, asset.coin_id, asset.intent, asset.side))
            row = cur.fetchone()
            return None if row is None else (IndividualAlertSettings(*row[:2]), *row[2:])

    def recipients(self, asset):
        # Individual alerts follow the monitored asset quota, independently of
        # the general automatic market alert entitlement.
        # Fresh per-installation grant and rank, not a cached account entitlement.
        # Deny any ambiguous owned token, even when the other registration is disabled.
        with self._connect() as conn, conn.cursor() as cur:
            # Limit the current transaction, not the pooled startup packet.
            if self.factory is None:
                cur.execute("SET LOCAL statement_timeout = '10s'")
            return self._recipients(cur, asset)

    def _recipients(self, cur, asset):
        from app.billing.subscription_installation_access import review_uid
        review = review_uid()
        query = '''WITH ranked AS (
            SELECT coin_id, intent, position_side, row_number() OVER
                (ORDER BY created_at, coin_id) AS rn
            FROM cryptoradar_individual_monitoring_assets
            WHERE scope_key = %s AND firebase_auth_uid = %s
        ), eligible AS (
            SELECT d.installation_id, d.fcm_token, d.platform, d.enabled,
                   d.firebase_installation_id, r.rn,
                   COALESCE(d.rejected_fcm_token_hash =
                       encode(sha256(convert_to(d.fcm_token, 'UTF8')), 'hex'),
                       FALSE) AS token_rejected,
                   EXISTS (SELECT 1 FROM cryptoradar_subscription_installation_grants g
                     JOIN cryptoradar_google_play_subscriptions s
                       ON s.scope_key = g.subscription_scope
                      AND s.purchase_token_hash = g.purchase_token_hash
                      AND s.firebase_auth_uid = g.firebase_auth_uid
                     WHERE g.push_scope = d.scope_key AND g.installation_id = d.installation_id
                       AND g.firebase_auth_uid = o.firebase_auth_uid
                       AND g.subscription_scope = %s AND s.package_name = %s
                       AND s.product_id = 'cryptoradar_pro_monthly'
                       AND s.superseded_by_token_hash IS NULL
                       AND g.valid_until > NOW() AND s.expires_at > NOW()
                       AND s.verified_at > NOW() - INTERVAL '15 minutes'
                       AND s.subscription_state IN ('SUBSCRIPTION_STATE_ACTIVE',
                           'SUBSCRIPTION_STATE_IN_GRACE_PERIOD', 'SUBSCRIPTION_STATE_CANCELED')
                       AND s.acknowledgement_state = 'ACKNOWLEDGEMENT_STATE_ACKNOWLEDGED') AS pro
            FROM cryptoradar_push_devices d
            JOIN cryptoradar_push_installation_owners o
              ON o.scope_key = d.scope_key AND o.installation_id = d.installation_id
            CROSS JOIN ranked r
            WHERE d.scope_key = %s AND o.firebase_auth_uid = %s AND d.enabled
              AND r.coin_id = %s AND r.intent = %s AND r.position_side IS NOT DISTINCT FROM %s
              AND NOT EXISTS (SELECT 1 FROM cryptoradar_push_devices other
                JOIN cryptoradar_push_installation_owners oo
                  ON oo.scope_key = other.scope_key AND oo.installation_id = other.installation_id
                WHERE other.scope_key = d.scope_key AND other.fcm_token = d.fcm_token
                  AND other.installation_id <> d.installation_id)
        ) SELECT installation_id, fcm_token, platform, enabled, firebase_installation_id, token_rejected
          FROM eligible WHERE CASE WHEN pro THEN rn <= %s
                                     ELSE rn <= %s END
          ORDER BY installation_id'''
        params = (self.scope, asset.uid, self.reader.subscription_scope, self.reader.package,
             self.reader.push_scope, asset.uid, asset.coin_id, asset.intent, asset.side,
             self.config.pro.monitored_asset_limit, self.config.free.monitored_asset_limit)
        if review is not None:
            query = query.replace(') AS pro', ') OR o.firebase_auth_uid = %s AS pro', 1)
            params = params[:4] + (review,) + params[4:]
        cur.execute(query, params)
        return tuple(PushDevice(*row) for row in cur.fetchall())

    def reserve(self, asset, settings, decision):
        with self._connect() as conn, conn.cursor() as cur:
            # Limit the current transaction, not the pooled startup packet.
            if self.factory is None:
                cur.execute("SET LOCAL statement_timeout = '10s'")
            return self._reserve(cur, asset, settings, decision)

    def _reserve(self, cur, asset, settings, decision):
        # Atomic compare-and-set, before sending: at-most-once attempt across workers.
        if decision.kind == 'emergency':
            column, seconds = 'last_emergency_alert_at', 300
        elif decision.kind == 'regular':
            column, seconds = 'last_regular_alert_at', settings.interval_minutes * 60
        else:
            raise ValueError('Unknown alert kind.')
        cur.execute(f'''UPDATE cryptoradar_individual_monitoring_assets
            SET {column} = %s
            WHERE scope_key = %s AND firebase_auth_uid = %s AND coin_id = %s
              AND intent = %s AND position_side IS NOT DISTINCT FROM %s
              AND alert_interval_minutes = %s AND emergency_alert_enabled = %s
              AND %s BETWEEN NOW() - INTERVAL '3 minutes' AND NOW()
              AND ({column} IS NULL OR {column} <= %s - (%s * INTERVAL '1 second'))
            RETURNING coin_id''',
            (decision.observed_at, self.scope, asset.uid, asset.coin_id, asset.intent,
             asset.side, settings.interval_minutes, settings.emergency_enabled,
             decision.observed_at, decision.observed_at, seconds))
        return cur.fetchone() is not None

    def reserve_event(self, asset, settings, decision, event):
        # Authorize, reserve and append together. No push before commit.
        with self._connect() as conn, conn.cursor() as cur:
            if self.factory is None:
                cur.execute("SET LOCAL statement_timeout = '10s'")
            devices = _eligible_devices(self._recipients(cur, asset))
            if not devices or not self._reserve(cur, asset, settings, decision):
                return ()
            append_alert_event(cur, scope_key=self.scope, uid=asset.uid, event=event)
            return devices

    def mark_invalid_destination(self, device):
        # Compare the exact attempted token, not just the installation ID:
        # a concurrent authenticated rotation must remain usable.
        with self._connect() as conn, conn.cursor() as cur:
            if self.factory is None:
                cur.execute("SET LOCAL statement_timeout = '10s'")
            cur.execute("""UPDATE cryptoradar_push_devices
                SET rejected_fcm_token_hash =
                    encode(sha256(convert_to(fcm_token, 'UTF8')), 'hex')
                WHERE scope_key = %s AND installation_id = %s
                  AND fcm_token = %s
                  AND rejected_fcm_token_hash IS DISTINCT FROM
                      encode(sha256(convert_to(fcm_token, 'UTF8')), 'hex')""",
                (self.reader.push_scope, device.installation_id, device.fcm_token))

    def record_push_outcome(self, asset, event, accepted):
        with self._connect() as conn, conn.cursor() as cur:
            if self.factory is None:
                cur.execute("SET LOCAL statement_timeout = '10s'")
            cur.execute("""UPDATE cryptoradar_individual_alert_events
                SET push_accepted_count = %s WHERE scope_key = %s
                AND firebase_auth_uid = %s AND event_id = %s
                AND push_accepted_count IS NULL""",
                (accepted, self.scope, asset.uid, event.event_id))



class IndividualAlertDelivery:
    def __init__(self, *, store, sender, clock=None, history_enabled=False):
        self.store = store
        self.sender = sender
        self.history_enabled = history_enabled
        self.clock = clock or (lambda: datetime.now(timezone.utc))

    def deliver(self, asset, state, interpretation):
        loaded = self.store.load_settings(asset)
        if loaded is None:
            return 0
        settings, regular, emergency = loaded
        decision = evaluate_alert(state=state, interpretation=interpretation,
            settings=settings, last_regular=regular, last_emergency=emergency, now=self.clock())
        if decision is None:
            return 0
        event = None
        if self.history_enabled:
            event = IndividualAlertEvent.from_decision(asset=asset, state=state,
                interpretation=interpretation, settings=settings, decision=decision)
            devices = self.store.reserve_event(asset, settings, decision, event)
            if not devices:
                return 0
        else:
            devices = _eligible_devices(self.store.recipients(asset))
            if not devices or not self.store.reserve(asset, settings, decision):
                return 0
        # Until account-switch/token recovery is validated, do not expose coin,
        # position, price or account identity on a potentially stale device.
        message = PushNotificationMessage(
            title='CryptoRadar — Alerta prioritário' if decision.kind == 'emergency' else 'CryptoRadar — Monitoramento',
            body='Abra o aplicativo para conferir o monitoramento.',
            data={'type': 'individual_monitoring', 'priority': decision.kind,
                  **({'event_id': str(event.event_id)} if event is not None else {})})
        delivered = 0
        failures = Counter()
        skipped_rejected = 0
        # Never retry a reserved destination in this cycle. An ambiguous
        # transport failure could already have been accepted by Firebase.
        for device in _eligible_devices(devices):
            # Keep authorized destinations eligible for history/reservation,
            # but do not send again to a known rejected token.
            if device.token_rejected:
                skipped_rejected += 1
                continue
            try:
                result = self.sender.send(device=device, message=message)
                if result.delivered:
                    delivered += 1
                else:
                    failures[_failure_reason(result)] += 1
                    if (getattr(result, 'invalid_token', False) is True
                            and getattr(result, 'error_code', None) == 'invalid_destination'):
                        try:
                            self.store.mark_invalid_destination(device)
                        except Exception:
                            logger.warning('Individual alert destination invalidation unavailable.')
            except Exception:
                failures['sender_exception'] += 1
        if skipped_rejected:
            logger.info('Individual alert push skipped. reason=quarantined_destination skipped=%d',
                        skipped_rejected)
        for reason, count in sorted(failures.items()):
            logger.warning(
                'Individual alert send unavailable. reason=%s failed=%d accepted=%d',
                reason, count, delivered,
            )
        if event is not None:
            try:
                self.store.record_push_outcome(asset, event, delivered)
            except Exception:
                logger.warning('Individual alert outcome unavailable.')
        return delivered
