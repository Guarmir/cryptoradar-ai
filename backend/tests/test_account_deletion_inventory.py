from hashlib import sha256
from unittest.mock import MagicMock
import pytest
from app.account.deletion_inventory import inventory


def test_inventory_read_only_and_scoped_joins():
    connection = MagicMock()
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchone.return_value = (2,)
    result = inventory(connection, 'test-user')
    assert len(result) == 12
    assert all(v == 2 for v in result.values())
    calls = [c.args for c in cursor.execute.call_args_list]
    assert calls[0][0] == 'SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY'
    assert all(sql.startswith('SELECT count(*)') for sql, *_ in calls[1:])
    assert all('o.scope_key = d.scope_key' in sql for sql, *_ in calls if 'JOIN cryptoradar_push_installation_owners o' in sql and 'LEFT JOIN' not in sql)
    digest = sha256(b'test-user').hexdigest()
    assert any(args == ('issue:uid:' + digest, 'confirm:uid:' + digest) for _, args in calls[1:])
    connection.rollback.assert_called_once()
    connection.commit.assert_not_called()


@pytest.mark.parametrize('uid', ['', ' ', ' user', None, 'x'*129])
def test_invalid_uid(uid):
    connection = MagicMock()
    with pytest.raises(ValueError):
        inventory(connection, uid)
    connection.cursor.assert_not_called()


def test_failure_rolls_back():
    connection = MagicMock()
    connection.cursor.return_value.__enter__.return_value.execute.side_effect = RuntimeError('database error')
    with pytest.raises(RuntimeError):
        inventory(connection, 'test-user')
    connection.rollback.assert_called_once()
    connection.commit.assert_not_called()
