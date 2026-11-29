from unittest.mock import MagicMock
from hashlib import sha256
import pytest
from app.account.deletion_store import delete_account_data, DeletionBlocked


def connection(results=None):
    conn = MagicMock()
    conn.autocommit = False
    cur = conn.cursor.return_value.__enter__.return_value
    cur.fetchone.side_effect = [(n,) for n in (results or [0]*7)]
    cur.rowcount = 1
    return conn, cur


def run(conn, **kwargs):
    return delete_account_data(conn, 'account-A', confirmation='account-A',
                               maintenance_confirmed=True, **kwargs)


def test_success_scoped_and_transactional():
    conn, cur = connection()
    result = run(conn)
    assert len(result) == 5
    conn.commit.assert_called_once()
    conn.rollback.assert_not_called()
    deletes = [c.args for c in cur.execute.call_args_list if c.args[0].startswith('DELETE')]
    assert len(deletes) == 5
    assert all('market' not in sql and 'google_play_subscriptions' not in sql for sql, _ in deletes)
    for sql, args in deletes:
        if 'USING' in sql:
            assert 'd.scope_key = o.scope_key' in sql
            assert 'd.installation_id = o.installation_id' in sql
            assert args == ('account-A',)
    digest = sha256(b'account-A').hexdigest()
    assert any(args == ('issue:uid:' + digest, 'confirm:uid:' + digest) for _, args in deletes)


@pytest.mark.parametrize('results', [[1], [0,1], [0,0,1], [0,0,0,1]])
def test_commercial_or_ownership_block(results):
    conn, cur = connection(results)
    with pytest.raises(DeletionBlocked):
        run(conn)
    assert not any(c.args[0].startswith('DELETE') for c in cur.execute.call_args_list)
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


@pytest.mark.parametrize('confirmation,maintenance', [('other',True), ('account-A',False)])
def test_explicit_guards(confirmation, maintenance):
    conn, _ = connection()
    with pytest.raises(DeletionBlocked):
        delete_account_data(conn, 'account-A', confirmation=confirmation, maintenance_confirmed=maintenance)
    conn.cursor.assert_not_called()


def test_autocommit_rejected():
    conn, _ = connection()
    conn.autocommit = True
    with pytest.raises(DeletionBlocked):
        run(conn)
    conn.cursor.assert_not_called()


def test_final_verification_rolls_back():
    conn, _ = connection([0,0,0,0,1])
    with pytest.raises(DeletionBlocked):
        run(conn)
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


def test_database_failure_rolls_back():
    conn, cur = connection()
    cur.execute.side_effect = RuntimeError('database error')
    with pytest.raises(RuntimeError):
        run(conn)
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()
