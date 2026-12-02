import asyncio
from contextlib import asynccontextmanager
from unittest.mock import MagicMock

import pytest

from app.monitoring import individual_alert_retention as retention


def connection(lock=True):
    conn = MagicMock()
    conn.autocommit = False
    conn.__enter__.return_value = conn
    cur = conn.cursor.return_value.__enter__.return_value
    cur.fetchone.return_value = (lock,)
    cur.rowcount = 4
    return conn, cur


def test_scoped_cleanup():
    conn, cur = connection()
    assert retention.purge_expired(database_url='test', scope_key='scope', connection_factory=lambda _: conn) == 4
    sql, params = cur.execute.call_args.args
    assert 'DELETE FROM public.cryptoradar_individual_alert_events' in sql
    assert "INTERVAL '90 days'" in sql
    assert 'scope_key = %s' in sql
    assert params == ('scope',)
    assert any('pg_try_advisory_xact_lock' in c.args[0] for c in cur.execute.call_args_list)


def test_concurrent_worker_skips():
    conn, cur = connection(False)
    assert retention.purge_expired(database_url='test', scope_key='scope', connection_factory=lambda _: conn) is None
    assert not any('DELETE' in c.args[0] for c in cur.execute.call_args_list)


def test_missing_scope():
    with pytest.raises(ValueError):
        retention.purge_expired(database_url='test', scope_key='')


def test_autocommit_rejected():
    conn, cur = connection()
    conn.autocommit = True
    with pytest.raises(ValueError):
        retention.purge_expired(database_url='test', scope_key='scope', connection_factory=lambda _: conn)
    cur.execute.assert_not_called()


def test_flags(monkeypatch):
    monkeypatch.setenv('CRYPTORADAR_INDIVIDUAL_ALERT_HISTORY_ENABLED', 'true')
    monkeypatch.delenv('CRYPTORADAR_ALERT_RETENTION_ENABLED', raising=False)
    assert not retention.enabled()
    monkeypatch.setenv('CRYPTORADAR_ALERT_RETENTION_ENABLED', 'true')
    assert retention.enabled()


def test_lifespan_disabled_preserves_base():
    calls = []
    @asynccontextmanager
    async def base(app):
        calls.append('start')
        yield {'state': 1}
        calls.append('stop')
    async def check():
        async with retention.alert_retention_lifespan(None, base_lifespan=base, active=False, operation=lambda: calls.append('purge')) as state:
            assert state == {'state': 1}
    asyncio.run(check())
    assert calls == ['start', 'stop']


def test_loop_executes_and_stops():
    async def check():
        stop = asyncio.Event()
        calls = []
        def operation():
            calls.append(1)
            return 0
        task = asyncio.create_task(retention.retention_loop(stop, operation=operation, interval=.01))
        for _ in range(100):
            if calls:
                break
            await asyncio.sleep(.01)
        stop.set()
        await task
        assert calls
    asyncio.run(check())


def test_sql_failure_propagates_to_transaction_context():
    conn, cur = connection()
    def execute(sql, *args):
        if 'DELETE' in sql:
            raise RuntimeError('database failure')
    cur.execute.side_effect = execute
    with pytest.raises(RuntimeError):
        retention.purge_expired(database_url='test', scope_key='scope', connection_factory=lambda _: conn)
    assert conn.__exit__.call_args.args[0] is RuntimeError
