"""Server-side revalidation of stored purchases; never acknowledges or creates grants."""
import os
from datetime import datetime, timezone
from hashlib import sha256
from hmac import compare_digest
from math import ceil

PRODUCT = 'cryptoradar_pro_monthly'
ACK = 'ACKNOWLEDGEMENT_STATE_ACKNOWLEDGED'
# Allow the synchronous grant/acknowledgement handshake to finish before
# the refresh worker evaluates the retained token. Pending purchases still
# cannot renew access in eligible_snapshot.
INITIAL_REFRESH_DELAY_SECONDS = 90
REFRESH_INTERVAL_SECONDS = 300
RENEWAL_RETRY_SECONDS = 15
RENEWAL_RETRY_WINDOW_SECONDS = 120
STATES = ('SUBSCRIPTION_STATE_ACTIVE', 'SUBSCRIPTION_STATE_IN_GRACE_PERIOD',
          'SUBSCRIPTION_STATE_CANCELED')


def token_cipher():
    from cryptography.fernet import Fernet
    return Fernet(os.environ['GOOGLE_PLAY_REFRESH_ENCRYPTION_KEY'].strip().encode('ascii'))


def retain_token(cursor, *, scope, package, uid, token, cipher):
    """Retain a token atomically with the grant, but defer its first refresh.

    An immediate worker check can revoke a still-pending grant before the
    synchronous acknowledgement can verify that access was fulfilled. The
    same protection applies to retries of the grant; never move an already
    scheduled later check earlier. The grant expiry itself is unchanged.
    """
    digest = sha256(token.encode('utf-8')).hexdigest()
    encrypted = cipher.encrypt(token.encode('utf-8')).decode('ascii')
    cursor.execute('''INSERT INTO cryptoradar_subscription_refresh_tokens AS r
        (subscription_scope, package_name, purchase_token_hash, firebase_auth_uid, encrypted_token,
         next_check_at)
        VALUES (%s,%s,%s,%s,%s,clock_timestamp()+(%s * INTERVAL '1 second'))
        ON CONFLICT (subscription_scope, package_name, purchase_token_hash)
        DO UPDATE SET encrypted_token = EXCLUDED.encrypted_token,
                      next_check_at = GREATEST(r.next_check_at, EXCLUDED.next_check_at)
        WHERE r.firebase_auth_uid = EXCLUDED.firebase_auth_uid
        RETURNING purchase_token_hash''', (scope, package, digest, uid, encrypted, INITIAL_REFRESH_DELAY_SECONDS))
    if cursor.fetchone() is None:
        raise ValueError('Refresh ownership mismatch.')


def eligible_snapshot(verified, uid, now, *, linked_verified=False):
    account = verified.obfuscated_account_id
    if not isinstance(account, str) or not account.isascii():
        return False
    return (compare_digest(account, sha256(uid.encode('utf-8')).hexdigest())
            and verified.product_id == PRODUCT and (verified.linked_purchase_token is None or linked_verified is True)
            and verified.entitled_now is True and verified.state in STATES
            and verified.acknowledgement_state == ACK
            and isinstance(verified.expires_at, datetime)
            and verified.expires_at.utcoffset() is not None and verified.expires_at > now)


class SubscriptionLifecycle:
    def __init__(self, *, database_url, scope, package, verifier, cipher,
                 connection_factory=None, now_provider=None):
        if not all((database_url, scope, package)):
            raise ValueError('Incomplete refresh configuration.')
        self.url, self.scope, self.package = database_url, scope, package
        self.verifier, self.cipher = verifier, cipher
        self.factory = connection_factory
        self.now = now_provider or (lambda: datetime.now(timezone.utc))

    def _connect(self):
        if self.factory is not None:
            return self.factory(self.url)
        import psycopg
        return psycopg.connect(self.url)

    def refresh_one(self):
        """Process one due token. Locks avoid overlapping workers; errors never extend access.

        A successfully verified negative decision revokes the matching grants.
        Transient errors leave existing bounded grants untouched until expiry.
        """
        connection = self._connect()
        try:
            with connection.cursor() as cursor:
                cursor.execute('''SELECT purchase_token_hash, firebase_auth_uid, encrypted_token
                    FROM cryptoradar_subscription_refresh_tokens
                    WHERE subscription_scope=%s AND package_name=%s AND next_check_at <= NOW()
                    ORDER BY next_check_at, purchase_token_hash LIMIT 1 FOR UPDATE SKIP LOCKED''',
                    (self.scope, self.package))
                row = cursor.fetchone()
                if row is None:
                    connection.commit()
                    return 'idle'
                digest, uid, encrypted = row
                try:
                    token = self.cipher.decrypt(encrypted.encode('ascii')).decode('utf-8')
                    if not compare_digest(sha256(token.encode('utf-8')).hexdigest(), digest):
                        raise ValueError('Token mismatch.')
                    verified = self.verifier.verify(token)
                except Exception:
                    self._schedule(cursor, digest, 60)
                    connection.commit()
                    return 'retry'
                previous = verified.linked_purchase_token
                linked_verified = False
                if (previous is not None
                        and os.getenv('GOOGLE_PLAY_LINKED_PURCHASES_ENABLED', '').strip().lower() == 'true'
                        and isinstance(previous, str) and previous.strip()
                        and previous.strip() != token):
                    previous_hash = sha256(previous.strip().encode('utf-8')).hexdigest()
                    cursor.execute('''SELECT EXISTS (
                        SELECT 1 FROM cryptoradar_google_play_subscriptions old
                        JOIN cryptoradar_google_play_subscriptions new
                          ON new.scope_key=old.scope_key
                          AND new.purchase_token_hash=old.superseded_by_token_hash
                          AND new.firebase_auth_uid=old.firebase_auth_uid
                          AND new.package_name=old.package_name
                          AND new.product_id=old.product_id
                        WHERE old.scope_key=%s AND old.purchase_token_hash=%s
                          AND new.purchase_token_hash=%s AND new.firebase_auth_uid=%s
                          AND new.package_name=%s AND new.product_id=%s
                          AND new.superseded_by_token_hash IS NULL)''',
                        (self.scope, previous_hash, digest, uid, self.package, PRODUCT))
                    relation = cursor.fetchone()
                    linked_verified = bool(relation and relation[0] is True)
                observed_at = self.now()
                eligible = eligible_snapshot(verified, uid, observed_at, linked_verified=linked_verified)
                # Persist trustworthy negative snapshots too. A mismatched account,
                # product or linked token is not evidence about this stored purchase.
                # Never refresh the snapshot from incomplete or malformed metadata.
                account = verified.obfuscated_account_id
                trusted_snapshot = (
                    isinstance(account, str) and account.isascii()
                    and compare_digest(account, sha256(uid.encode('utf-8')).hexdigest())
                    and verified.product_id == PRODUCT
                    and (previous is None or linked_verified)
                    and isinstance(verified.state, str) and bool(verified.state.strip())
                    and verified.acknowledgement_state in (ACK, 'ACKNOWLEDGEMENT_STATE_PENDING')
                    and isinstance(verified.expires_at, datetime)
                    and verified.expires_at.utcoffset() is not None
                )
                stored = False
                if trusted_snapshot:
                    cursor.execute('''UPDATE cryptoradar_google_play_subscriptions
                        SET subscription_state=%s, acknowledgement_state=%s, expires_at=%s, verified_at=NOW()
                        WHERE scope_key=%s AND package_name=%s AND purchase_token_hash=%s
                          AND firebase_auth_uid=%s AND product_id=%s
                          AND superseded_by_token_hash IS NULL RETURNING purchase_token_hash''',
                        (verified.state, verified.acknowledgement_state, verified.expires_at,
                         self.scope, self.package, digest, uid, PRODUCT))
                    stored = cursor.fetchone() is not None
                    eligible = eligible and stored
                else:
                    eligible = False
                if eligible:
                    cursor.execute('''UPDATE cryptoradar_subscription_installation_grants g
                        SET valid_until=LEAST(%s, NOW()+INTERVAL '15 minutes')
                        WHERE g.subscription_scope=%s AND g.purchase_token_hash=%s AND g.firebase_auth_uid=%s
                          AND EXISTS (SELECT 1 FROM cryptoradar_push_installation_owners o
                              WHERE o.scope_key=g.push_scope AND o.installation_id=g.installation_id
                              AND o.firebase_auth_uid=g.firebase_auth_uid)''',
                        (verified.expires_at, self.scope, digest, uid))
                else:
                    cursor.execute('''UPDATE cryptoradar_subscription_installation_grants
                        SET valid_until=LEAST(valid_until,NOW())
                        WHERE subscription_scope=%s AND purchase_token_hash=%s AND firebase_auth_uid=%s''',
                        (self.scope, digest, uid))
                delay = REFRESH_INTERVAL_SECONDS
                if eligible:
                    # Revalidate at the verified expiry rather than a full interval
                    # later. No grant is extended beyond the verified expiry.
                    remaining = (verified.expires_at - self.now()).total_seconds()
                    delay = max(1, min(REFRESH_INTERVAL_SECONDS, ceil(remaining)))
                elif (trusted_snapshot and stored
                      and verified.state == 'SUBSCRIPTION_STATE_ACTIVE'
                      and verified.acknowledgement_state == ACK):
                    # A renewal may still be propagating. Access stays revoked;
                    # only the next verification is accelerated for a bounded window.
                    age = (self.now() - verified.expires_at).total_seconds()
                    if 0 <= age <= RENEWAL_RETRY_WINDOW_SECONDS:
                        delay = RENEWAL_RETRY_SECONDS
                self._schedule(cursor, digest, delay)
                connection.commit()
                return 'renewed' if eligible else 'revoked'
        except Exception:
            connection.rollback()
            raise
        finally:
            connection.close()

    def _schedule(self, cursor, digest, seconds):
        cursor.execute('''UPDATE cryptoradar_subscription_refresh_tokens
            SET next_check_at=clock_timestamp()+(%s * INTERVAL '1 second')
            WHERE subscription_scope=%s AND package_name=%s AND purchase_token_hash=%s''',
            (seconds, self.scope, self.package, digest))

    def run_batch(self, limit=20):
        if not isinstance(limit, int) or not 1 <= limit <= 100:
            raise ValueError('Invalid batch size.')
        counts = {'renewed': 0, 'revoked': 0, 'retry': 0}
        for _ in range(limit):
            outcome = self.refresh_one()
            if outcome == 'idle':
                break
            counts[outcome] += 1
        return counts


def create_subscription_lifecycle():
    """Explicit opt-in for the future worker; never run at import/startup."""
    from app.access.access_api_config import AccessApiConfig
    from app.billing.google_play_subscription_verifier import GooglePlaySubscriptionVerifier
    from app.push.push_registration_config import PushRegistrationConfig
    flags = ('GOOGLE_PLAY_REFRESH_ENABLED', 'GOOGLE_PLAY_CLAIM_ENABLED',
             'GOOGLE_PLAY_INSTALLATION_GRANT_ENABLED', 'GOOGLE_PLAY_INSTALLATION_ACCESS_ENABLED')
    if any(os.getenv(flag, '').strip().lower() != 'true' for flag in flags):
        raise RuntimeError('Subscription refresh disabled.')
    access = AccessApiConfig.from_environment()
    push = PushRegistrationConfig.from_environment()
    scope = os.getenv('GOOGLE_PLAY_SUBSCRIPTION_SCOPE_KEY', '').strip()
    package = os.getenv('GOOGLE_PLAY_PACKAGE_NAME', '').strip()
    if (not access.enabled or not push.enabled or not access.database_url
            or access.database_url != push.database_url or not push.scope_key or not scope or not package):
        raise RuntimeError('Subscription refresh configuration incomplete.')
    return SubscriptionLifecycle(database_url=access.database_url, scope=scope, package=package,
        verifier=GooglePlaySubscriptionVerifier(package_name=package, product_id=PRODUCT),
        cipher=token_cipher())
