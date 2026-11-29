from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock, patch

import pytest

from app.account.deletion_store import (DeletionBlocked, delete_account_data,
                                       purge_expired_purchase_claims)
from app.account.deletion_service import execute_account_deletion

UID = 'account-A'


def future():
    return datetime.now(timezone.utc) + timedelta(days=1)


def db(results=()):
    conn = MagicMock(autocommit=False)
    cur = conn.cursor.return_value.__enter__.return_value
    cur.fetchone.side_effect = [(n,) for n in (*results, *([0] * 12))]
    cur.rowcount = 1
    return conn, cur


def delete(conn, **overrides):
    args = dict(confirmation=UID, maintenance_confirmed=True,
                commercial_review_confirmed=True, retain_until=future())
    args.update(overrides)
    return delete_account_data(conn, UID, **args)


def test_retention_before_purchase_deletion_and_no_uid_in_retained_columns():
    conn, cur = db()
    deadline = future()
    result = delete(conn, retain_until=deadline)
    calls = [c.args for c in cur.execute.call_args_list]
    insert = next(i for i, c in enumerate(calls) if c[0].startswith('INSERT'))
    remove = next(i for i, c in enumerate(calls) if c[0].startswith('DELETE FROM cryptoradar_google_play_subscriptions'))
    assert insert < remove
    assert '(scope_key, purchase_token_hash, retain_until)' in calls[insert][0]
    assert calls[insert][1] == (deadline, UID)
    assert result['retained_purchase_hashes'] == 1
    for name in ('subscription_refresh_tokens', 'subscription_installation_grants', 'google_play_subscriptions'):
        assert result[name] == 1
    conn.commit.assert_called_once()


@pytest.mark.parametrize('results', [(1,), (0, 1), (0, 0, 1)])
def test_inconsistent_ownership_blocks_all_mutation(results):
    conn, cur = db(results)
    with pytest.raises(DeletionBlocked):
        delete(conn)
    assert not any(c.args[0].startswith(('DELETE', 'INSERT')) for c in cur.execute.call_args_list)
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


@pytest.mark.parametrize('deadline', [None, datetime(2000, 1, 1), datetime(2000, 1, 1, tzinfo=timezone.utc)])
def test_invalid_retention_deadline(deadline):
    conn, _ = db()
    with pytest.raises(DeletionBlocked):
        delete(conn, retain_until=deadline)
    conn.cursor.assert_not_called()


def test_retention_without_review_rejected():
    conn, _ = db()
    with pytest.raises(DeletionBlocked):
        delete(conn, commercial_review_confirmed=False)
    conn.cursor.assert_not_called()


def test_commercial_residual_rolls_back():
    conn, _ = db((0, 0, 0, 0, 0, 0, 1))
    with pytest.raises(DeletionBlocked):
        delete(conn)
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_retention_insert_failure_rolls_back():
    conn, cur = db()
    def execute(sql, *args):
        if sql.startswith('INSERT'):
            raise RuntimeError('conflict')
    cur.execute.side_effect = execute
    with pytest.raises(RuntimeError):
        delete(conn)
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_cleanup_expired_only():
    conn, cur = db()
    assert purge_expired_purchase_claims(conn, confirmation='PURGE_EXPIRED_PURCHASE_CLAIMS',
                                         maintenance_confirmed=True) == 1
    assert cur.execute.call_args.args[0].endswith('retain_until <= NOW()')
    conn.commit.assert_called_once()


def test_cleanup_guard():
    conn, _ = db()
    with pytest.raises(DeletionBlocked):
        purge_expired_purchase_claims(conn, confirmation='wrong', maintenance_confirmed=True)
    conn.cursor.assert_not_called()


def test_service_passes_commercial_review_and_verifies():
    conn, _ = db()
    identity = Mock()
    before = dict(google_play_subscriptions=1, subscription_refresh_tokens=1,
                  subscription_installation_grants=1, subscriptions_not_expired=1,
                  grant_owner_mismatches=0)
    after = {k: 0 for k in before}
    deadline = future()
    with patch('app.account.deletion_service.inventory', side_effect=[before, after]), \
         patch('app.account.deletion_service.delete_account_data', return_value={'ok': 1}) as store:
        assert execute_account_deletion(conn, identity, UID, confirmation=UID,
            identity_confirmed=True, maintenance_confirmed=True, backup_confirmed=True,
            commercial_review_confirmed=True, retain_until=deadline) == {'ok': 1}
    store.assert_called_once_with(conn, UID, confirmation=UID, maintenance_confirmed=True,
                                  commercial_review_confirmed=True, retain_until=deadline)
    identity.disable_and_revoke.assert_called_once_with(UID)
    identity.delete_and_verify.assert_called_once_with(UID)
