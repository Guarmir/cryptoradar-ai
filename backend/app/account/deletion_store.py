"""Offline administrative deletion of account data; never exposed by HTTP.

Only use after identity confirmation, Firebase account disable/revocation,
backup and full quiescence of all writers/workers. Caller owns connection.
Commercial deletion requires explicit, documented retention and billing review.
"""
from hashlib import sha256
from datetime import datetime, timezone


class DeletionBlocked(RuntimeError):
    pass


def delete_account_data(connection, uid: str, *, confirmation: str,
                        maintenance_confirmed: bool = False,
                        commercial_review_confirmed: bool = False,
                        retain_until: datetime | None = None) -> dict[str, int]:
    """Atomic database-only deletion across scopes for one verified UID.

    A fresh non-autocommit connection is mandatory. Confirmation is a guard,
    not authentication. No Firebase calls or subscription cancellation here.
    """
    if not isinstance(uid, str) or not uid or uid != uid.strip() or len(uid) > 128:
        raise ValueError('UID invalido')
    if confirmation != uid or maintenance_confirmed is not True:
        raise DeletionBlocked('Confirmacao administrativa e manutencao obrigatorias')
    if connection.autocommit:
        raise DeletionBlocked('Conexao transacional obrigatoria')
    if commercial_review_confirmed is True:
        if (not isinstance(retain_until, datetime) or retain_until.utcoffset() is None
                or retain_until <= datetime.now(timezone.utc)):
            raise DeletionBlocked('Prazo de retencao futuro e justificado obrigatorio')
    elif retain_until is not None:
        raise DeletionBlocked('Revisao comercial obrigatoria')
    digest = sha256(uid.encode('utf-8')).hexdigest()
    counts = {}
    try:
        with connection.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout = '5s'")
            cur.execute("SET LOCAL statement_timeout = '30s'")
            # Block competing writes throughout the transaction, including
            # inserts for this UID that do not yet have an existing row.
            cur.execute('''LOCK TABLE cryptoradar_access_plans,
                cryptoradar_fcm_enrollment_limits,
                cryptoradar_fcm_possession_challenges,
                cryptoradar_google_play_subscriptions,
                cryptoradar_individual_monitoring_assets,
                cryptoradar_push_devices,
                cryptoradar_push_installation_owners,
                cryptoradar_push_notification_preferences,
                cryptoradar_subscription_installation_grants,
                cryptoradar_subscription_refresh_tokens
                IN SHARE ROW EXCLUSIVE MODE''')
            has_alert_history = connection.execute("SELECT to_regclass('cryptoradar_individual_alert_events') IS NOT NULL").fetchone()[0] is True
            if has_alert_history:
                cur.execute('LOCK TABLE cryptoradar_individual_alert_events IN SHARE ROW EXCLUSIVE MODE')
            cur.execute('''SELECT count(*) FROM cryptoradar_subscription_installation_grants g
                LEFT JOIN cryptoradar_push_installation_owners o
                ON o.scope_key = g.push_scope AND o.installation_id = g.installation_id
                WHERE (g.firebase_auth_uid = %s OR o.firebase_auth_uid = %s)
                AND o.firebase_auth_uid IS DISTINCT FROM g.firebase_auth_uid''', (uid, uid))
            if cur.fetchone()[0]:
                raise DeletionBlocked('Divergencia de propriedade')
            def remove(name, sql, args):
                cur.execute(sql, args)
                counts[name] = cur.rowcount
            if commercial_review_confirmed is True:
                cur.execute("LOCK TABLE cryptoradar_deleted_purchase_claims IN SHARE ROW EXCLUSIVE MODE")
                # Reject inconsistent ownership or orphan commercial credentials.
                for table, scope in (('subscription_refresh_tokens', 'subscription_scope'),
                                     ('subscription_installation_grants', 'subscription_scope')):
                    package_mismatch = (' OR p.package_name IS DISTINCT FROM r.package_name'
                                     if table == 'subscription_refresh_tokens' else '')
                    cur.execute(f'''SELECT count(*) FROM cryptoradar_{table} r
                        LEFT JOIN cryptoradar_google_play_subscriptions p
                        ON p.scope_key = r.{scope} AND p.purchase_token_hash = r.purchase_token_hash
                        WHERE (r.firebase_auth_uid = %s OR p.firebase_auth_uid = %s)
                        AND (p.firebase_auth_uid IS DISTINCT FROM r.firebase_auth_uid {package_mismatch})''', (uid, uid))
                    if cur.fetchone()[0]:
                        raise DeletionBlocked('Divergencia comercial ou credencial orfa')
                # Keep only the purchase digest and its scope, without UID or credentials.
                # A conflict fails closed rather than silently changing a retention decision.
                remove('retained_purchase_hashes', '''INSERT INTO cryptoradar_deleted_purchase_claims
                    (scope_key, purchase_token_hash, retain_until)
                    SELECT scope_key, purchase_token_hash, %s
                    FROM cryptoradar_google_play_subscriptions WHERE firebase_auth_uid = %s''',
                    (retain_until, uid))
                for table in ('subscription_installation_grants', 'subscription_refresh_tokens',
                              'google_play_subscriptions'):
                    remove(table, f'DELETE FROM cryptoradar_{table} WHERE firebase_auth_uid = %s', (uid,))
            else:
                for table in ('google_play_subscriptions', 'subscription_refresh_tokens',
                              'subscription_installation_grants'):
                    cur.execute(f'SELECT count(*) FROM cryptoradar_{table} WHERE firebase_auth_uid = %s', (uid,))
                    if cur.fetchone()[0]:
                        raise DeletionBlocked('Registro comercial exige tratamento especifico')
            if has_alert_history:
                remove('individual_alert_events', 'DELETE FROM cryptoradar_individual_alert_events WHERE firebase_auth_uid = %s', (uid,))
            remove('individual_monitoring_assets', '''DELETE FROM cryptoradar_individual_monitoring_assets
                WHERE firebase_auth_uid = %s''', (uid,))
            remove('fcm_possession_challenges', '''DELETE FROM cryptoradar_fcm_possession_challenges
                WHERE firebase_auth_uid = %s''', (uid,))
            remove('fcm_enrollment_uid_limits', '''DELETE FROM cryptoradar_fcm_enrollment_limits
                WHERE bucket_key IN (%s, %s)''', ('issue:uid:' + digest, 'confirm:uid:' + digest))
            # Full compound key, not installation_id alone. Owners must remain
            # available until the device deletion (FK cascades).
            remove('access_plans', '''DELETE FROM cryptoradar_access_plans d
                USING cryptoradar_push_installation_owners o
                WHERE d.scope_key = o.scope_key AND d.installation_id = o.installation_id
                AND o.firebase_auth_uid = %s''', (uid,))
            remove('push_devices', '''DELETE FROM cryptoradar_push_devices d
                USING cryptoradar_push_installation_owners o
                WHERE d.scope_key = o.scope_key AND d.installation_id = o.installation_id
                AND o.firebase_auth_uid = %s''', (uid,))
            verify_tables = ('individual_monitoring_assets', 'fcm_possession_challenges',
                             'push_installation_owners')
            if commercial_review_confirmed is True:
                verify_tables += ('google_play_subscriptions', 'subscription_refresh_tokens',
                                  'subscription_installation_grants')
            if has_alert_history:
                verify_tables += ('individual_alert_events',)
            for table in verify_tables:
                cur.execute(f'SELECT count(*) FROM cryptoradar_{table} WHERE firebase_auth_uid = %s', (uid,))
                if cur.fetchone()[0]:
                    raise DeletionBlocked('Verificacao final falhou')
        connection.commit()
        return counts
    except BaseException:
        connection.rollback()
        raise


def purge_expired_purchase_claims(connection, *, confirmation: str,
                                  maintenance_confirmed: bool = False) -> int:
    """Administrative retention cleanup; no automatic scheduler or public route.

    Caller must review whether retention may end and stop all writers first.
    Expiry never silently authorizes another claim before this explicit cleanup.
    """
    if (confirmation != 'PURGE_EXPIRED_PURCHASE_CLAIMS'
            or maintenance_confirmed is not True or connection.autocommit):
        raise DeletionBlocked('Confirmacao de limpeza obrigatoria')
    try:
        with connection.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout = '5s'")
            cur.execute("SET LOCAL statement_timeout = '30s'")
            cur.execute('LOCK TABLE cryptoradar_google_play_subscriptions IN SHARE ROW EXCLUSIVE MODE')
            cur.execute('LOCK TABLE cryptoradar_deleted_purchase_claims IN SHARE ROW EXCLUSIVE MODE')
            cur.execute('DELETE FROM cryptoradar_deleted_purchase_claims WHERE retain_until <= NOW()')
            count = cur.rowcount
        connection.commit()
        return count
    except BaseException:
        connection.rollback()
        raise


ALERT_HISTORY_RETENTION_DAYS = 90


def purge_expired_alert_events(connection, *, confirmation: str,
                               maintenance_confirmed: bool = False) -> int:
    """Offline maintenance only; fixed proposed 90-day maximum active history.

    Caller verifies database, backup and retention policy; all writers stopped.
    No automatic scheduler and no impact on alert cooldown timestamps.
    """
    if (confirmation != 'PURGE_EXPIRED_ALERT_EVENTS'
            or maintenance_confirmed is not True or connection.autocommit):
        raise DeletionBlocked('Confirmacao de limpeza obrigatoria')
    try:
        with connection.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout = '5s'")
            cur.execute("SET LOCAL statement_timeout = '30s'")
            cur.execute('LOCK TABLE cryptoradar_individual_alert_events IN SHARE ROW EXCLUSIVE MODE')
            cur.execute("DELETE FROM cryptoradar_individual_alert_events WHERE created_at <= NOW() - (%s * INTERVAL '1 day')", (ALERT_HISTORY_RETENTION_DAYS,))
            count = cur.rowcount
        connection.commit()
        return count
    except BaseException:
        connection.rollback()
        raise
