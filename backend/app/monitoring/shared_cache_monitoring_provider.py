"""Reuse fresh canonical market samples in the individual monitoring runtime."""
from contextlib import ExitStack
from datetime import datetime
import logging
import math

from app.monitoring.coingecko_monitoring_market_data_provider import MonitoringMarketDataError
from app.services.coingecko_request_coordinator import coingecko_failure_reason


logger = logging.getLogger(__name__)


def _usable(data, coin_id):
    if not isinstance(data, dict) or data.get('id') != coin_id:
        return False
    try:
        stamp = datetime.fromisoformat(data['last_updated'].replace('Z', '+00:00'))
        price = data['current_price']
        return (stamp.tzinfo is not None and not isinstance(price, bool)
                and math.isfinite(float(price)) and float(price) > 0)
    except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
        return False


class SharedCacheMonitoringProvider:
    """Keep the existing provider's transport, headers and error handling.

    Cache only verified canonical IDs; never renew a cache timestamp on a hit.
    Locks are acquired in sorted order and shared with individual asset queries.
    This adapter is used only by the individual monitoring runtime.
    """
    def __init__(self, provider):
        self._provider = provider

    def fetch_market_data_batch(self, targets):
        if not targets:
            return {}
        if any(not target.coin_id for target in targets):
            return self._provider.fetch_market_data_batch(targets)
        from app.services import market_data_service as market

        by_id = {}
        for target in targets:
            by_id.setdefault(target.coin_id, target)
        result = {}
        with ExitStack() as locks:
            for coin_id in sorted(by_id):
                locks.enter_context(market._get_market_lock(coin_id))
            missing = []
            for coin_id, target in by_id.items():
                cached = market.get_cached(market.market_cache, coin_id, market.MARKET_TTL)
                if _usable(cached, coin_id):
                    result[target.symbol] = cached
                else:
                    missing.append(target)
            if missing:
                try:
                    payload = self._provider.fetch_market_data_batch(missing)
                except MonitoringMarketDataError as error:
                    if not result:
                        raise
                    logger.warning(
                        "Individual monitoring partial market batch unavailable. reason=%s cached=%d missing=%d",
                        coingecko_failure_reason(error), len(result), len(missing),
                    )
                    payload = {}
                for target in missing:
                    data = payload.get(target.symbol)
                    if _usable(data, target.coin_id):
                        market.set_cached(market.market_cache, target.coin_id, data)
                        result[target.symbol] = data
        return result

    def fetch_market_data(self, target):
        if not target.coin_id:
            return self._provider.fetch_market_data(target)
        result = self.fetch_market_data_batch([target])
        if target.symbol not in result:
            raise MonitoringMarketDataError('Dados de mercado indisponíveis.')
        return result[target.symbol]
