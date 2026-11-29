from unittest.mock import Mock, MagicMock, patch
import pytest
from scripts.account_deletion_admin import parser, run, validate

HOST = 'ep-test.neon.tech'
URL = 'postgresql://user:secret@ep-test.neon.tech/neondb?sslmode=require'
BASE = ['--host', HOST, '--database', 'neondb']
FLAGS = ['--execute', '--maintenance-confirmed', '--backup-confirmed']


def args(*extra):
    return parser().parse_args(BASE + list(extra))


@pytest.mark.parametrize('url', [URL.replace(HOST, 'wrong.neon.tech'), URL.replace('/neondb', '/wrong'), URL.replace('require', 'disable'), URL + '&host=wrong', URL + '&options=x'])
def test_target_guard(url):
    with pytest.raises(ValueError):
        validate(args('--uid', 'u'), url)


@pytest.mark.parametrize('extra', [('delete', '--uid', 'u'), ('delete', '--uid', 'u', *FLAGS), ('purge', *FLAGS), ('--uid', 'u', '--execute'), ('delete', '--uid', 'u', *FLAGS, '--identity-confirmed', '--commercial-review-confirmed')])
def test_missing_guards(extra):
    with pytest.raises(ValueError):
        validate(args(*extra), URL)


def fixture():
    conn = MagicMock()
    conn.info.host = HOST
    conn.info.dbname = 'neondb'
    connect = MagicMock()
    connect.return_value.__enter__.return_value = conn
    return conn, connect


@patch('scripts.account_deletion_admin.inventory', return_value={'rows': 1})
@patch('scripts.account_deletion_admin.execute_account_deletion')
def test_default_read_only(delete, inv):
    conn, connect = fixture()
    identity = Mock()
    run(args('--uid', 'u'), URL, connect=connect, identity_factory=identity, emit=Mock())
    inv.assert_called_once_with(conn, 'u')
    delete.assert_not_called()
    identity.assert_not_called()


@patch('scripts.account_deletion_admin.inventory', return_value={})
@patch('scripts.account_deletion_admin.execute_account_deletion', return_value={})
def test_delete_confirmation(delete, inv):
    conn, connect = fixture()
    identity = Mock()
    a = args('delete', '--uid', 'u', *FLAGS, '--identity-confirmed')
    with pytest.raises(ValueError):
        run(a, URL, connect=connect, identity_factory=identity, prompt=lambda _: 'wrong', emit=Mock())
    identity.assert_not_called()
    delete.assert_not_called()
    run(a, URL, connect=connect, identity_factory=identity, prompt=lambda _: 'DELETE neondb u', emit=Mock())
    delete.assert_called_once_with(conn, identity.return_value, 'u', confirmation='u', identity_confirmed=True, maintenance_confirmed=True, backup_confirmed=True, commercial_review_confirmed=False, retain_until=None)


@patch('scripts.account_deletion_admin.purge_expired_purchase_claims', return_value=2)
def test_purge(purge):
    conn, connect = fixture()
    conn.execute.return_value.fetchone.return_value = (2,)
    identity = Mock()
    run(args('purge', *FLAGS, '--retention-review-confirmed'), URL, connect=connect, identity_factory=identity, prompt=lambda _: 'PURGE neondb', emit=Mock())
    purge.assert_called_once_with(conn, confirmation='PURGE_EXPIRED_PURCHASE_CLAIMS', maintenance_confirmed=True)
    identity.assert_not_called()
