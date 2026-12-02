"""Opt-in online retention, independent of offline account deletion."""
import asyncio
import logging
import os
from contextlib import asynccontextmanager

logger = logging.getLogger("uvicorn.error")
INTERVAL = 86400
RETRY_INTERVAL = 300
LOCK_KEY = 73482025190


def enabled():
    return all(os.getenv(key, '').strip().lower() == 'true' for key in (
        'CRYPTORADAR_INDIVIDUAL_ALERT_HISTORY_ENABLED',
        'CRYPTORADAR_ALERT_RETENTION_ENABLED'))


def purge_expired(*, database_url, scope_key, connection_factory=None):
    """One atomic scoped cleanup; None means another worker owns the lock."""
    if not database_url or not scope_key or not scope_key.strip():
        raise ValueError('Missing retention configuration.')
    if connection_factory is None:
        import psycopg
        connection = psycopg.connect(database_url, connect_timeout=10)
    else:
        connection = connection_factory(database_url)
    with connection as conn:
        if conn.autocommit:
            raise ValueError('Retention requires a transaction.')
        with conn.cursor() as cur:
            cur.execute("SET LOCAL lock_timeout = '5s'")
            cur.execute("SET LOCAL statement_timeout = '30s'")
            cur.execute('SELECT pg_try_advisory_xact_lock(%s::bigint)', (LOCK_KEY,))
            if not cur.fetchone()[0]:
                return None
            cur.execute('''DELETE FROM public.cryptoradar_individual_alert_events
                WHERE scope_key = %s
                AND created_at <= NOW() - INTERVAL '90 days' ''', (scope_key,))
            return cur.rowcount


def run_once():
    from app.access.access_api_config import AccessApiConfig
    config = AccessApiConfig.from_environment()
    if not config.enabled:
        raise RuntimeError('Access configuration unavailable.')
    return purge_expired(database_url=config.database_url, scope_key=config.scope_key)


async def retention_loop(stop, *, operation=run_once, interval=INTERVAL, retry_interval=RETRY_INTERVAL):
    if interval <= 0 or retry_interval <= 0:
        raise ValueError('Invalid retention interval.')
    while not stop.is_set():
        delay = interval
        try:
            count = await asyncio.to_thread(operation)
            if count is None:
                delay = retry_interval
            else:
                logger.info('Individual alert retention completed: deleted=%d', count)
        except Exception:
            logger.warning('Individual alert retention unavailable.')
            delay = retry_interval
        try:
            await asyncio.wait_for(stop.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def alert_retention_lifespan(app, *, base_lifespan=None, active=None, operation=run_once):
    if base_lifespan is None:
        from app.monitoring.individual_monitoring_runtime import individual_monitoring_lifespan
        base_lifespan = individual_monitoring_lifespan
    async with base_lifespan(app) as state:
        if not (enabled() if active is None else active):
            yield state
            return
        stop = asyncio.Event()
        task = asyncio.create_task(retention_loop(stop, operation=operation))
        try:
            yield state
        finally:
            stop.set()
            await task
