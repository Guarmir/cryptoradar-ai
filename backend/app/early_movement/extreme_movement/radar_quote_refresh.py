"""Refresh independent radar quotes in the API process, not on client requests."""

import asyncio
import logging
import os
from bisect import bisect_right
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from math import isfinite


logger = logging.getLogger(__name__)

ENABLED_ENV = "CRYPTORADAR_RADAR_QUOTE_REFRESH_ENABLED"
INTERVAL_SECONDS = 240
BATCH_SIZE = 200
MAX_BATCHES = 2
FRESH_SECONDS = 300
# Keep sufficient remaining validity until the next scheduled cycle.
REUSE_SECONDS = 45


def enabled():
    return os.getenv(ENABLED_ENV, "").strip().lower() in {
        "1", "true", "yes", "on",
    }


class RadarQuoteRefresher:
    """Bounded, deduplicated and rotating acquisition of missing quotes."""

    def __init__(self, *, load_ids, has_quote, fetch_batch, publish):
        self._load_ids = load_ids
        self._has_quote = has_quote
        self._fetch_batch = fetch_batch
        self._publish = publish
        self._cursor = None

    def refresh(self):
        ids = sorted({
            coin_id for coin_id in self._load_ids()
            if isinstance(coin_id, str) and coin_id and coin_id == coin_id.strip()
        })
        total = len(ids)
        if not ids:
            return 0, 0, 0, 0

        offset = bisect_right(ids, self._cursor) if self._cursor else 0
        ordered = ids[offset:] + ids[:offset]
        pending = [
            coin_id for coin_id in ordered
            if not self._has_quote(coin_id, REUSE_SECONDS)
        ]
        attempted = batches = 0
        for start in range(0, min(len(pending), BATCH_SIZE * MAX_BATCHES), BATCH_SIZE):
            # A scanner or an asset request may already have filled the cache.
            batch = [
                coin_id for coin_id in pending[start:start + BATCH_SIZE]
                if not self._has_quote(coin_id, REUSE_SECONDS)
            ]
            if not batch:
                continue
            batches += 1
            attempted += len(batch)
            try:
                payload = self._fetch_batch(batch)
                if not isinstance(payload, list):
                    raise ValueError("Invalid market response")
                expected = set(batch)
                for item in payload:
                    if not isinstance(item, dict):
                        continue
                    coin_id = item.get("id")
                    if isinstance(coin_id, str) and coin_id in expected:
                        self._publish(item, coin_id)
            except Exception:
                # Stop subsequent requests on budget exhaustion, cooldown,
                # transport failure or malformed response. Never log secrets.
                logger.warning("Radar quote refresh batch unavailable.")
                break
            # Rotate after successful requests, even if assets are delisted.
            self._cursor = batch[-1]

        fresh = sum(self._has_quote(coin_id, FRESH_SECONDS) for coin_id in ids)
        return total, fresh, attempted, batches


def _has_cached_quote(coin_id, max_age):
    from app.services import market_data_service as market
    from app.early_movement.scanner.coingecko_scanner_market_provider import (
        _quote_timestamp,
    )

    try:
        item = market.get_cached(market.market_cache, coin_id, FRESH_SECONDS)
        if not isinstance(item, dict) or item.get("id") != coin_id:
            return False
        price = item.get("current_price")
        at = _quote_timestamp(item)
        return (
            type(price) in (int, float)
            and isfinite(price) and price > 0 and at is not None
            and timedelta(0) <= datetime.now(timezone.utc) - at
            < timedelta(seconds=max_age)
        )
    except Exception:
        return False


def _fetch_market_batch(coin_ids):
    from app.services import market_data_service as market

    # Same configured credentials, request budget and cooldown as existing
    # market queries. Explicit page size avoids the default 100-item limit.
    response = market.coingecko_request_coordinator.execute(
        lambda: market._configured_market_get(
            f"{market.COINGECKO_API}/coins/markets",
            params={
                "vs_currency": "usd",
                "ids": ",".join(coin_ids),
                "per_page": len(coin_ids),
                "page": 1,
                "sparkline": "false",
                "price_change_percentage": "24h",
            },
            timeout=10,
        )
    )
    if response.status_code != 200:
        raise RuntimeError("Market request unavailable")
    return response.json()


def _build_refresher(database_url):
    from app.early_movement.extreme_movement.extreme_movement_persistence_factory import (
        EXTREME_MOVEMENT_SCOPE_KEY,
    )
    from app.early_movement.extreme_movement.postgresql_extreme_movement_active_store import (
        PostgreSQLExtremeMovementActiveStore,
    )
    from app.early_movement.scanner.coingecko_scanner_market_provider import (
        CoinGeckoEarlyMovementScannerMarketProvider,
    )

    store = PostgreSQLExtremeMovementActiveStore(
        database_url=database_url,
        scope_key=EXTREME_MOVEMENT_SCOPE_KEY,
    )
    return RadarQuoteRefresher(
        load_ids=lambda: (record.entry.coin_id for record in store.load_active()),
        has_quote=_has_cached_quote,
        fetch_batch=_fetch_market_batch,
        publish=CoinGeckoEarlyMovementScannerMarketProvider._publish_market_quote,
    )


async def refresh_loop(stop, *, operation, interval=INTERVAL_SECONDS):
    while not stop.is_set():
        try:
            total, fresh, requested, batches = await asyncio.to_thread(operation)
            logger.info(
                "Radar quote refresh: active=%d fresh=%d requested=%d batches=%d",
                total, fresh, requested, batches,
            )
        except Exception:
            logger.warning("Radar quote refresh cycle unavailable.")
        try:
            await asyncio.wait_for(stop.wait(), timeout=interval)
        except asyncio.TimeoutError:
            pass


@asynccontextmanager
async def radar_quote_lifespan(app, *, base_lifespan, active=None, operation=None):
    """Preserve the existing application lifespan and stop without new cycles."""
    async with base_lifespan(app) as state:
        if active is None:
            active = enabled()
        if not active:
            yield state
            return

        if operation is None:
            database_url = os.getenv("CRYPTORADAR_DATABASE_URL", "").strip()
            if not database_url:
                logger.warning("Radar quote refresh unavailable: database not configured.")
                yield state
                return
            try:
                operation = _build_refresher(database_url).refresh
            except Exception:
                logger.warning("Radar quote refresh initialization unavailable.")
                yield state
                return

        stop = asyncio.Event()
        task = asyncio.create_task(refresh_loop(stop, operation=operation))
        try:
            yield state
        finally:
            stop.set()
            await task
