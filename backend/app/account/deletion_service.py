"""Administrative orchestration only; no HTTP route or automatic execution."""
from app.account.deletion_inventory import inventory
from app.account.deletion_store import DeletionBlocked, delete_account_data


class FirebaseDeletionIdentity:
    """Explicit Firebase app; never fall back to a default project."""

    def __init__(self, *, app, expected_project_id, auth_module=None):
        if not expected_project_id or app.project_id != expected_project_id:
            raise DeletionBlocked('Projeto Firebase divergente')
        if auth_module is None:
            from firebase_admin import auth as auth_module
        self._auth = auth_module
        self._app = app

    def disable_and_revoke(self, uid):
        # Missing account is permitted for an independently verified retry.
        try:
            self._auth.update_user(uid, disabled=True, app=self._app)
            self._auth.revoke_refresh_tokens(uid, app=self._app)
        except self._auth.UserNotFoundError:
            pass

    def delete_and_verify(self, uid):
        try:
            self._auth.delete_user(uid, app=self._app)
        except self._auth.UserNotFoundError:
            pass
        try:
            self._auth.get_user(uid, app=self._app)
        except self._auth.UserNotFoundError:
            return
        raise DeletionBlocked('Conta Firebase ainda existente')


_COMMERCIAL = ('google_play_subscriptions', 'subscription_refresh_tokens',
               'subscription_installation_grants', 'subscriptions_not_expired')


def execute_account_deletion(connection, identity, uid, *, confirmation,
                             identity_confirmed=False, maintenance_confirmed=False,
                             backup_confirmed=False):
    """Caller must independently verify identity, DB target and Firebase project.

    All writers and delivery workers must remain stopped until completion or
    recovery. A backup must be access-restricted and have a retention policy.
    No distributed transaction: failure leaves the account disabled where
    possible; retry under maintenance, never automatically re-enable it.
    The commercial path is deliberately blocked pending approved retention.
    """
    if (not isinstance(uid, str) or not uid or uid != uid.strip()
            or len(uid) > 128):
        raise ValueError('UID invalido')
    if (confirmation != uid or identity_confirmed is not True
            or maintenance_confirmed is not True or backup_confirmed is not True
            or connection.autocommit):
        raise DeletionBlocked('Confirmacoes administrativas obrigatorias')
    before = inventory(connection, uid)
    if before['grant_owner_mismatches'] or any(before[k] for k in _COMMERCIAL):
        raise DeletionBlocked('Divergencia ou dados comerciais exigem tratamento especifico')
    identity.disable_and_revoke(uid)
    counts = delete_account_data(connection, uid, confirmation=confirmation,
                                 maintenance_confirmed=True)
    after = inventory(connection, uid)
    if any(after.values()):
        raise DeletionBlocked('Inventario residual exige verificacao')
    identity.delete_and_verify(uid)
    return counts
