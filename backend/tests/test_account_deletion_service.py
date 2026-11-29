from unittest.mock import Mock, patch
import pytest
from app.account.deletion_service import FirebaseDeletionIdentity, execute_account_deletion
from app.account.deletion_store import DeletionBlocked

MODULE = 'app.account.deletion_service'
EMPTY = dict(google_play_subscriptions=0, subscription_refresh_tokens=0,
             subscription_installation_grants=0, subscriptions_not_expired=0,
             grant_owner_mismatches=0, push_devices=0)


def run(conn, identity, **overrides):
    args = dict(confirmation='uid-A', identity_confirmed=True,
                maintenance_confirmed=True, backup_confirmed=True)
    args.update(overrides)
    return execute_account_deletion(conn, identity, 'uid-A', **args)


@pytest.fixture
def context():
    conn = Mock(autocommit=False)
    identity = Mock()
    with patch(MODULE + '.inventory', return_value=EMPTY.copy()) as inv, \
         patch(MODULE + '.delete_account_data', return_value={'push_devices': 1}) as delete:
        yield conn, identity, inv, delete


def test_order(context):
    conn, identity, inv, delete = context
    trace = Mock()
    trace.attach_mock(inv, 'inventory')
    trace.attach_mock(identity, 'identity')
    trace.attach_mock(delete, 'delete')
    assert run(conn, identity) == {'push_devices': 1}
    assert [c[0] for c in trace.mock_calls] == [
        'inventory', 'identity.disable_and_revoke', 'delete', 'inventory',
        'identity.delete_and_verify']


@pytest.mark.parametrize('flag', ['identity_confirmed', 'maintenance_confirmed', 'backup_confirmed'])
def test_guards(context, flag):
    conn, identity, inv, delete = context
    with pytest.raises(DeletionBlocked):
        run(conn, identity, **{flag: False})
    inv.assert_not_called()
    identity.disable_and_revoke.assert_not_called()
    delete.assert_not_called()


@pytest.mark.parametrize('key', ['google_play_subscriptions', 'subscription_refresh_tokens',
                                  'subscription_installation_grants', 'subscriptions_not_expired',
                                  'grant_owner_mismatches'])
def test_preflight_block(context, key):
    conn, identity, inv, delete = context
    inv.return_value = {**EMPTY, key: 1}
    with pytest.raises(DeletionBlocked):
        run(conn, identity)
    identity.disable_and_revoke.assert_not_called()
    delete.assert_not_called()


def test_failed_revocation(context):
    conn, identity, inv, delete = context
    identity.disable_and_revoke.side_effect = RuntimeError()
    with pytest.raises(RuntimeError):
        run(conn, identity)
    delete.assert_not_called()


def test_failed_database(context):
    conn, identity, inv, delete = context
    delete.side_effect = RuntimeError()
    with pytest.raises(RuntimeError):
        run(conn, identity)
    identity.delete_and_verify.assert_not_called()


def test_residual_data(context):
    conn, identity, inv, delete = context
    inv.side_effect = [EMPTY, {**EMPTY, 'push_devices': 1}]
    with pytest.raises(DeletionBlocked):
        run(conn, identity)
    identity.delete_and_verify.assert_not_called()


class MissingUser(Exception):
    pass


def test_firebase_project_guard():
    with pytest.raises(DeletionBlocked):
        FirebaseDeletionIdentity(app=Mock(project_id='other'), expected_project_id='expected')


def test_firebase_disable_revoke_and_delete():
    app = Mock(project_id='expected')
    auth = Mock(UserNotFoundError=MissingUser)
    auth.get_user.side_effect = MissingUser
    service = FirebaseDeletionIdentity(app=app, expected_project_id='expected', auth_module=auth)
    service.disable_and_revoke('uid-A')
    service.delete_and_verify('uid-A')
    auth.update_user.assert_called_once_with('uid-A', disabled=True, app=app)
    auth.revoke_refresh_tokens.assert_called_once_with('uid-A', app=app)
    auth.delete_user.assert_called_once_with('uid-A', app=app)
    auth.get_user.assert_called_once_with('uid-A', app=app)


def test_firebase_retry_missing_user():
    app = Mock(project_id='expected')
    auth = Mock(UserNotFoundError=MissingUser)
    for method in ('update_user', 'delete_user', 'get_user'):
        getattr(auth, method).side_effect = MissingUser
    service = FirebaseDeletionIdentity(app=app, expected_project_id='expected', auth_module=auth)
    service.disable_and_revoke('uid-A')
    service.delete_and_verify('uid-A')


def test_firebase_residual_account():
    app = Mock(project_id='expected')
    auth = Mock(UserNotFoundError=MissingUser)
    service = FirebaseDeletionIdentity(app=app, expected_project_id='expected', auth_module=auth)
    with pytest.raises(DeletionBlocked):
        service.delete_and_verify('uid-A')
