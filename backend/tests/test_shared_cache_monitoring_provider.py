import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from app.monitoring.coingecko_monitoring_market_data_provider import MonitoringMarketDataError
from app.monitoring.shared_cache_monitoring_provider import SharedCacheMonitoringProvider
from app.services import market_data_service as market


def sample(coin_id):
    return {'id': coin_id, 'current_price': 12.0, 'last_updated': '2026-12-07T00:00:00Z'}


def target(coin_id):
    return SimpleNamespace(coin_id=coin_id, symbol=coin_id.upper())


class Provider:
    def __init__(self):
        self.calls = []
        self.fail = False

    def fetch_market_data_batch(self, targets):
        self.calls.append([t.coin_id for t in targets])
        if self.fail:
            raise MonitoringMarketDataError('429')
        return {t.symbol: sample(t.coin_id) for t in targets}


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch):
    monkeypatch.setattr(market, 'market_cache', {})
    monkeypatch.setattr(market, '_market_locks', {})


def test_only_missing_assets_are_requested_and_shared():
    p = Provider()
    adapter = SharedCacheMonitoringProvider(p)
    market.set_cached(market.market_cache, 'bitcoin', sample('bitcoin'))
    stamp = market.market_cache['bitcoin']['timestamp']
    result = adapter.fetch_market_data_batch([target('bitcoin'), target('ethereum')])
    assert set(result) == {'BITCOIN', 'ETHEREUM'}
    assert p.calls == [['ethereum']]
    assert market.market_cache['bitcoin']['timestamp'] == stamp
    assert market.get_market_data('ethereum') == sample('ethereum')
    adapter.fetch_market_data_batch([target('bitcoin'), target('ethereum')])
    assert p.calls == [['ethereum']]


def test_expired_cache_is_not_used_during_block():
    p = Provider()
    p.fail = True
    market.set_cached(market.market_cache, 'bitcoin', sample('bitcoin'))
    market.market_cache['bitcoin']['timestamp'] -= market.MARKET_TTL + 1
    with pytest.raises(MonitoringMarketDataError):
        SharedCacheMonitoringProvider(p).fetch_market_data_batch([target('bitcoin')])
    assert p.calls == [['bitcoin']]


def test_partial_fresh_cache_survives_block():
    p = Provider()
    p.fail = True
    market.set_cached(market.market_cache, 'bitcoin', sample('bitcoin'))
    result = SharedCacheMonitoringProvider(p).fetch_market_data_batch([target('bitcoin'), target('ethereum')])
    assert result == {'BITCOIN': sample('bitcoin')}
    assert 'ethereum' not in market.market_cache


def test_invalid_identity_is_not_cached():
    p = Provider()
    p.fetch_market_data_batch = lambda targets: {'BITCOIN': sample('ethereum')}
    assert SharedCacheMonitoringProvider(p).fetch_market_data_batch([target('bitcoin')]) == {}
    assert not market.market_cache


def test_concurrent_monitoring_batches_share_one_request():
    p = Provider()
    adapter = SharedCacheMonitoringProvider(p)
    barrier = threading.Barrier(2)
    def run():
        barrier.wait(timeout=5)
        return adapter.fetch_market_data_batch([target('bitcoin')])
    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(run)
        second = executor.submit(run)
        assert first.result(timeout=5) == second.result(timeout=5)
    assert p.calls == [['bitcoin']]
