"""Offline administrative deletion of account data; never exposed by HTTP.

Only use after identity confirmation, Firebase account disable/revocation,
backup and full quiescence of all writers/workers. Caller owns connection.
Accounts with purchase history require a separate retention procedure.
"""
from hashlib import sha256


class DeletionBlocked(RuntimeError):
    pass


def delete_account_data(connection, uid: str, *, confirmation: str,
                        maintenance_confirmed: bool = False) -> dict[str, int]:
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
            cur.execute('''SELECT count(*) FROM cryptoradar_subscription_installation_grants g
                LEFT JOIN cryptoradar_push_installation_owners o
                ON o.scope_key = g.push_scope AND o.installation_id = g.installation_id
                WHERE (g.firebase_auth_uid = %s OR o.firebase_auth_uid = %s)
                AND o.firebase_auth_uid IS DISTINCT FROM g.firebase_auth_uid''', (uid, uid))
            if cur.fetchone()[0]:
                raise DeletionBlocked('Divergencia de propriedade')
            cur.execute('''SELECT count(*) FROM cryptoradar_google_play_subscriptions
                WHERE firebase_auth_uid = %s''', (uid,))
            if cur.fetchone()[0]:
                raise DeletionBlocked('Historico de compra exige tratamento especifico')
            # A refresh token without its purchase record is also an anomaly.
            cur.execute('''SELECT count(*) FROM cryptoradar_subscription_refresh_tokens
                WHERE firebase_auth_uid = %s''', (uid,))
            if cur.fetchone()[0]:
                raise DeletionBlocked('Credencial comercial exige tratamento especifico')
            cur.execute('''SELECT count(*) FROM cryptoradar_subscription_installation_grants
                WHERE firebase_auth_uid = %s''', (uid,))
            if cur.fetchone()[0]:
                raise DeletionBlocked('Autorizacao comercial exige tratamento especifico')
            def remove(name, sql, args):
                cur.execute(sql, args)
                counts[name] = cur.rowcount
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
            for table in ('individual_monitoring_assets', 'fcm_possession_challenges',
                          'push_installation_owners'):
                cur.execute(f'SELECT count(*) FROM cryptoradar_{table} WHERE firebase_auth_uid = %s', (uid,))
                if cur.fetchone()[0]:
                    raise DeletionBlocked('Verificacao final falhou')
        connection.commit()
        return counts
    except BaseException:
        connection.rollback()
        raise
