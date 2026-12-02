"""Read-only account deletion inventory. No public route or mutation."""
from hashlib import sha256

# Installation records are resolved by the complete (scope, installation) key.
_OWNER_JOIN = """JOIN cryptoradar_push_installation_owners o
 ON o.scope_key = d.scope_key AND o.installation_id = d.installation_id
 WHERE o.firebase_auth_uid = %s"""
_UID_TABLES = (
    'individual_monitoring_assets', 'subscription_installation_grants',
    'subscription_refresh_tokens', 'fcm_possession_challenges',
    'push_installation_owners', 'google_play_subscriptions',
)
_INSTALLATION_TABLES = ('push_devices', 'push_notification_preferences', 'access_plans')


def inventory(connection, uid: str) -> dict[str, int]:
    """Use a fresh connection; caller owns it. Counts only, across DB scopes.

    The caller must independently verify the account identity. This function
    is an administrative diagnostic, not authorization or a deletion plan.
    """
    if not isinstance(uid, str) or not uid or uid != uid.strip() or len(uid) > 128:
        raise ValueError('UID invalido')
    digest = sha256(uid.encode('utf-8')).hexdigest()
    result = {}
    try:
        with connection.cursor() as cursor:
            cursor.execute('SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY')
            def count(name, sql, args):
                cursor.execute(sql, args)
                result[name] = int(cursor.fetchone()[0])
            for table in _UID_TABLES:
                count(table, f'SELECT count(*) FROM cryptoradar_{table} WHERE firebase_auth_uid = %s', (uid,))
            # Migration 025 may not yet exist during a staged deployment.
            if connection.execute("SELECT to_regclass('cryptoradar_individual_alert_events') IS NOT NULL").fetchone()[0] is True:
                count('individual_alert_events', 'SELECT count(*) FROM cryptoradar_individual_alert_events WHERE firebase_auth_uid = %s', (uid,))
            for table in _INSTALLATION_TABLES:
                count(table, f'SELECT count(*) FROM cryptoradar_{table} d ' + _OWNER_JOIN, (uid,))
            count('fcm_enrollment_uid_limits', '''SELECT count(*) FROM cryptoradar_fcm_enrollment_limits
                WHERE bucket_key IN (%s, %s)''', ('issue:uid:' + digest, 'confirm:uid:' + digest))
            count('grant_owner_mismatches', '''SELECT count(*) FROM cryptoradar_subscription_installation_grants g
                LEFT JOIN cryptoradar_push_installation_owners o
                ON o.scope_key = g.push_scope AND o.installation_id = g.installation_id
                WHERE (g.firebase_auth_uid = %s OR o.firebase_auth_uid = %s)
                AND o.firebase_auth_uid IS DISTINCT FROM g.firebase_auth_uid''', (uid, uid))
            count('subscriptions_not_expired', '''SELECT count(*) FROM cryptoradar_google_play_subscriptions
                WHERE firebase_auth_uid = %s AND expires_at > NOW()''', (uid,))
        return result
    finally:
        connection.rollback()
