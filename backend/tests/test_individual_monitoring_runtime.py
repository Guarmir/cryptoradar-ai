import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.monitoring.individual_monitoring_runtime import (
    ActiveAsset, ActiveWatchlistReader, IndividualMonitoringRuntime,
    individual_monitoring_lifespan, run_loop, _enabled,
)


class Reader:
    def __init__(self, assets):
        self.assets = assets
    def load_active(self):
        return self.assets


class Provider:
    def __init__(self):
        self.calls = []
        self.stamp = '2026-11-27T08:00:00Z'
        self.price = 10
    def fetch_market_data_batch(self, targets):
        self.calls.append([t.coin_id for t in targets])
        return {t.symbol: {'id': t.coin_id, 'current_price': self.price,
                           'last_updated': self.stamp} for t in targets}


def make():
    reader = Reader([ActiveAsset('a','coin-one','ABC'), ActiveAsset('b','coin-one','ABC'),
                     ActiveAsset('a','coin-two','ABC')])
    provider = Provider()
    return reader, provider, IndividualMonitoringRuntime(reader=reader, provider=provider)


def test_shared_market_read_and_canonical_identity():
    _, provider, runtime = make()
    assert runtime.run_once() == 3
    assert provider.calls == [['coin-one','coin-two']]
    assert runtime.snapshot['a','coin-one'] is runtime.snapshot['b','coin-one']
    assert runtime.snapshot['a','coin-one'] is not runtime.snapshot['a','coin-two']


def test_removed_or_excess_assets_disappear_without_deleting_watchlist():
    reader, provider, runtime = make()
    runtime.run_once()
    reader.assets = [ActiveAsset('a','coin-two','ABC')]
    provider.stamp = '2026-11-27T08:01:00Z'
    assert runtime.run_once() == 1
    assert set(runtime.snapshot) == {('a','coin-two')}
    assert set(runtime._states) == {'coin-two'}


def test_restart_reads_persisted_selection_again():
    reader, provider, runtime = make()
    runtime.run_once()
    restarted = IndividualMonitoringRuntime(reader=reader, provider=provider)
    assert restarted.run_once() == 3
    assert restarted.snapshot['a','coin-one'].observation_count == 1


def test_previous_observation_and_duplicate_timestamp():
    _, provider, runtime = make()
    runtime.run_once()
    assert runtime.run_once() == 0
    provider.stamp = '2026-11-27T08:01:00Z'
    provider.price = 11
    runtime.run_once()
    state = runtime.snapshot['a','coin-one']
    assert state.observation_count == 2
    assert state.price_change_since_previous_percent == 10


@pytest.mark.parametrize('bad', [None, '', 'invalid', '2026-11-27T08:00:00'])
def test_missing_or_invalid_timestamp_not_fabricated(bad):
    _, provider, runtime = make()
    provider.stamp = bad
    assert runtime.run_once() == 0


def test_failed_authorization_read_clears_snapshot():
    reader, _, runtime = make()
    runtime.run_once()
    reader.load_active = MagicMock(side_effect=RuntimeError('db'))
    with pytest.raises(RuntimeError):
        runtime.run_once()
    assert not runtime.snapshot


def test_batch_failure_isolated():
    reader, provider, _ = make()
    original = provider.fetch_market_data_batch
    def fetch(targets):
        if targets[0].coin_id == 'coin-one':
            raise RuntimeError('network')
        return original(targets)
    provider.fetch_market_data_batch = fetch
    runtime = IndividualMonitoringRuntime(reader=reader, provider=provider, batch_size=1)
    assert runtime.run_once() == 1
    assert set(runtime.snapshot) == {('a','coin-two')}


def test_sql_scopes_freshness_and_rank():
    conn = MagicMock()
    cursor = conn.cursor.return_value.__enter__.return_value
    cursor.fetchall.return_value = [('a','bitcoin','BTC')]
    access = SimpleNamespace(reader=SimpleNamespace(url='db',push_scope='push',
        subscription_scope='sub',package='pkg'), config=SimpleNamespace(
        free=SimpleNamespace(monitored_asset_limit=1),pro=SimpleNamespace(monitored_asset_limit=10)))
    reader = ActiveWatchlistReader(access=access, scope_key='watch', connection_factory=lambda _:conn)
    assert reader.load_active() == (ActiveAsset('a','bitcoin','BTC'),)
    sql, params = cursor.execute.call_args.args
    assert params == ('watch','push','sub','pkg',1,10)
    for clause in ['row_number()', 'a.created_at, a.coin_id', 'g.valid_until > NOW()',
                   's.expires_at > NOW()', 's.verified_at > NOW()', 'o.firebase_auth_uid = g.firebase_auth_uid',
                   's.firebase_auth_uid = g.firebase_auth_uid', 'r.rn <= CASE']:
        assert clause in sql
    conn.close.assert_called_once()


def test_double_opt_in(monkeypatch):
    monkeypatch.setenv('CRYPTORADAR_INDIVIDUAL_MONITORING_ENABLED','true')
    monkeypatch.delenv('CRYPTORADAR_INDIVIDUAL_MONITORING_RUNTIME_ENABLED',raising=False)
    assert not _enabled()
    monkeypatch.setenv('CRYPTORADAR_INDIVIDUAL_MONITORING_RUNTIME_ENABLED','true')
    assert _enabled()


def test_disabled_lifespan_preserves_base():
    calls = []
    @asynccontextmanager
    async def base(app):
        calls.append('start')
        yield 'state'
        calls.append('stop')
    async def scenario():
        async with individual_monitoring_lifespan(None, base_lifespan=base, enabled=False,
                factory=lambda: pytest.fail('worker started')) as state:
            assert state == 'state'
    asyncio.run(scenario())
    assert calls == ['start','stop']


def test_worker_retries_and_stops():
    async def scenario():
        stop = asyncio.Event()
        loop = asyncio.get_running_loop()
        calls = []
        class Runtime:
            def run_once(self):
                calls.append('cycle')
                if len(calls) == 1:
                    raise RuntimeError('network')
                loop.call_soon_threadsafe(stop.set)
        await asyncio.wait_for(run_loop(stop, factory=Runtime, interval=.01),2)
        assert calls == ['cycle','cycle']
    asyncio.run(scenario())


@pytest.mark.parametrize("failure, reason", [
    ("paused", "paused"),
    ("rate_limit", "rate_limit"),
    ("budget", "budget_exhausted"),
    ("storage", "budget_storage_unavailable"),
])
def test_coingecko_block_reason_survives_cooldown(failure, reason):
    from app.services.coingecko_request_budget import CoinGeckoBudgetExceeded
    from app.services.coingecko_request_coordinator import (
        CoinGeckoRequestBlocked, CoinGeckoRequestCoordinator,
        coingecko_failure_reason,
    )

    def reserve():
        if failure == "budget":
            raise CoinGeckoBudgetExceeded("private budget details")
        if failure == "storage":
            raise RuntimeError("private database details")

    request = MagicMock(return_value=SimpleNamespace(status_code=429, headers={}))
    coordinator = CoinGeckoRequestCoordinator(
        min_interval_seconds=0, clock=lambda: 1.0,
        paused=failure == "paused", budget_reserver=reserve,
    )
    for _ in range(2):
        with pytest.raises(CoinGeckoRequestBlocked) as exc:
            coordinator.execute(request)
        assert coingecko_failure_reason(exc.value) == reason
    assert request.call_count == (1 if failure == "rate_limit" else 0)


def test_monitoring_failure_reason_uses_safe_codes_only():
    from requests.exceptions import ConnectionError, Timeout
    from app.monitoring.coingecko_monitoring_market_data_provider import MonitoringMarketDataError
    from app.services.coingecko_request_coordinator import (
        CoinGeckoRequestBlocked, coingecko_failure_reason,
    )

    wrapper = MonitoringMarketDataError("private purchase token")
    wrapper.__cause__ = CoinGeckoRequestBlocked("private URL", reason="paused")
    assert coingecko_failure_reason(wrapper) == "paused"
    assert coingecko_failure_reason(Timeout("private URL")) == "network_timeout"
    assert coingecko_failure_reason(ConnectionError("private URL")) == "network_connection"
    assert coingecko_failure_reason(RuntimeError("private URL")) == "market_data_unavailable"
    untrusted = CoinGeckoRequestBlocked("private URL", reason="secret-api-key")
    assert coingecko_failure_reason(untrusted) == "coingecko_blocked"


def test_outage_preserves_observations_and_only_fresh_recovery_delivers(caplog):
    import logging
    from app.monitoring.coingecko_monitoring_market_data_provider import MonitoringMarketDataError
    from app.services.coingecko_request_coordinator import CoinGeckoRequestBlocked

    caplog.set_level(logging.INFO)
    reader, provider, _ = make()
    delivery = MagicMock()
    runtime = IndividualMonitoringRuntime(reader=reader, provider=provider, alert_delivery=delivery)
    assert runtime.run_once() == 3
    assert delivery.deliver.call_count == 3
    delivery.reset_mock()
    original_fetch = provider.fetch_market_data_batch

    def blocked(targets):
        try:
            raise CoinGeckoRequestBlocked("secret-api-key", reason="paused")
        except CoinGeckoRequestBlocked as error:
            raise MonitoringMarketDataError("private user identifier") from error

    provider.fetch_market_data_batch = blocked
    assert runtime.run_once() == 0
    assert not runtime.snapshot
    assert not runtime.interpretations
    assert len(runtime._states) == 2
    delivery.deliver.assert_not_called()
    assert "reason=paused targets=2" in caplog.text
    assert "secret-api-key" not in caplog.text
    assert "private user identifier" not in caplog.text

    provider.fetch_market_data_batch = original_fetch
    # Repeated provider timestamps cannot restore current observations or alert.
    assert runtime.run_once() == 0
    assert "market samples recovered" not in caplog.text
    delivery.deliver.assert_not_called()

    provider.stamp = '2026-11-27T08:01:00Z'
    assert runtime.run_once() == 3
    assert runtime.snapshot['a', 'coin-one'].observation_count == 2
    assert delivery.deliver.call_count == 3
    assert caplog.text.count("Individual monitoring market samples recovered. assets=2") == 1
    assert runtime.run_once() == 0
    assert delivery.deliver.call_count == 3
    assert caplog.text.count("Individual monitoring market samples recovered. assets=2") == 1


def test_partial_cache_logs_safe_cause_and_keeps_valid_results(monkeypatch, caplog):
    from contextlib import nullcontext
    from app.monitoring.monitoring_target import MonitoringTarget
    from app.monitoring.coingecko_monitoring_market_data_provider import MonitoringMarketDataError
    from app.monitoring.shared_cache_monitoring_provider import SharedCacheMonitoringProvider
    from app.services import market_data_service as market
    from app.services.coingecko_request_coordinator import CoinGeckoRequestBlocked

    cached = {'id': 'coin-one', 'current_price': 10, 'last_updated': '2026-11-27T08:00:00Z'}
    monkeypatch.setattr(market, '_get_market_lock', lambda _: nullcontext())
    monkeypatch.setattr(market, 'get_cached', lambda cache, key, ttl:
                        cached if key == 'coin-one' else None)
    cache_write = MagicMock()
    monkeypatch.setattr(market, 'set_cached', cache_write)

    def blocked(targets):
        assert [t.coin_id for t in targets] == ['coin-two']
        try:
            raise CoinGeckoRequestBlocked("private API key", reason="budget_exhausted")
        except CoinGeckoRequestBlocked as error:
            raise MonitoringMarketDataError("private data") from error

    adapter = SharedCacheMonitoringProvider(SimpleNamespace(fetch_market_data_batch=blocked))
    targets = [MonitoringTarget(symbol='ONE', coin_id='coin-one'),
               MonitoringTarget(symbol='TWO', coin_id='coin-two')]
    assert adapter.fetch_market_data_batch(targets) == {'ONE': cached}
    cache_write.assert_not_called()
    assert "reason=budget_exhausted cached=1 missing=1" in caplog.text
    assert "private API key" not in caplog.text
    assert "private data" not in caplog.text


def test_partial_sample_does_not_report_full_recovery(caplog):
    import logging

    caplog.set_level(logging.INFO)
    reader, provider, runtime = make()
    original = provider.fetch_market_data_batch
    provider.fetch_market_data_batch = lambda targets: original(targets[:1])
    assert runtime.run_once() == 2
    provider.fetch_market_data_batch = original
    # One asset may be newly observed, but the other is still a duplicate.
    assert runtime.run_once() == 1
    assert "market samples recovered" not in caplog.text
    provider.stamp = '2026-11-27T08:01:00Z'
    assert runtime.run_once() == 3
    assert "Individual monitoring market samples recovered. assets=2" in caplog.text
