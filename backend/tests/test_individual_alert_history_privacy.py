from unittest.mock import MagicMock
import pytest
from app.account.deletion_inventory import inventory
from app.account.deletion_store import (delete_account_data, DeletionBlocked,
                                        purge_expired_alert_events)


def db(exists=True):
    conn = MagicMock(autocommit=False)
    conn.execute.return_value.fetchone.return_value = (exists,)
    cur = conn.cursor.return_value.__enter__.return_value
    cur.fetchone.return_value = (0,)
    cur.rowcount = 1
    return conn, cur


def delete(conn):
    return delete_account_data(conn, 'user-A', confirmation='user-A', maintenance_confirmed=True)


@pytest.mark.parametrize('exists', [True, False])
def test_inventory_staged_migration(exists):
    conn, cur = db(exists)
    result = inventory(conn, 'user-A')
    assert ('individual_alert_events' in result) is exists
    conn.rollback.assert_called_once()
    if exists:
        assert ('SELECT count(*) FROM cryptoradar_individual_alert_events WHERE firebase_auth_uid = %s', ('user-A',)) in [c.args for c in cur.execute.call_args_list]


@pytest.mark.parametrize('exists', [True, False])
def test_delete_staged_migration(exists):
    conn, cur = db(exists)
    result = delete(conn)
    calls = [c.args for c in cur.execute.call_args_list]
    assert ('individual_alert_events' in result) is exists
    if exists:
        lock = calls.index(('LOCK TABLE cryptoradar_individual_alert_events IN SHARE ROW EXCLUSIVE MODE',))
        remove = calls.index(('DELETE FROM cryptoradar_individual_alert_events WHERE firebase_auth_uid = %s', ('user-A',)))
        verify = calls.index(('SELECT count(*) FROM cryptoradar_individual_alert_events WHERE firebase_auth_uid = %s', ('user-A',)))
        assert lock < remove < verify
    conn.commit.assert_called_once()


def test_residual_alerts_block_commit():
    conn, cur = db()
    cur.fetchone.side_effect = [(0,)] * 7 + [(1,)]
    with pytest.raises(DeletionBlocked):
        delete(conn)
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_purge_fixed_retention():
    conn, cur = db()
    assert purge_expired_alert_events(conn, confirmation='PURGE_EXPIRED_ALERT_EVENTS', maintenance_confirmed=True) == 1
    assert cur.execute.call_args.args == ("DELETE FROM cryptoradar_individual_alert_events WHERE created_at <= NOW() - (%s * INTERVAL '1 day')", (90,))
    conn.commit.assert_called_once()


@pytest.mark.parametrize('confirmation,maintenance,autocommit', [('wrong', True, False), ('PURGE_EXPIRED_ALERT_EVENTS', False, False), ('PURGE_EXPIRED_ALERT_EVENTS', True, True)])
def test_purge_guards(confirmation, maintenance, autocommit):
    conn, cur = db()
    conn.autocommit = autocommit
    with pytest.raises(DeletionBlocked):
        purge_expired_alert_events(conn, confirmation=confirmation, maintenance_confirmed=maintenance)
    conn.cursor.assert_not_called()


def test_purge_failure_rolls_back():
    conn, cur = db()
    cur.execute.side_effect = RuntimeError('db error')
    with pytest.raises(RuntimeError):
        purge_expired_alert_events(conn, confirmation='PURGE_EXPIRED_ALERT_EVENTS', maintenance_confirmed=True)
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()
