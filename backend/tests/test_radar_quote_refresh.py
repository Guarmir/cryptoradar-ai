import asyncio
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from app.early_movement.extreme_movement import radar_quote_refresh as radar


def make_refresher(ids, fresh=(), fetch=None):
    cached = set(fresh)
    fetch = fetch or Mock(side_effect=lambda batch: [{"id": coin_id} for coin_id in batch])
    publish = Mock(side_effect=lambda item, coin_id: cached.add(coin_id))
    refresher = radar.RadarQuoteRefresher(
        load_ids=lambda: ids,
        has_quote=lambda coin_id, age: coin_id in cached,
        fetch_batch=fetch,
        publish=publish,
    )
    return refresher, fetch, publish


def test_batches_cover_324_assets_without_duplicate_or_fresh_requests():
    ids = [f"coin-{i:03}" for i in range(324)]
    refresher, fetch, _ = make_refresher(ids + ids[:5], fresh=ids[:10])
    assert refresher.refresh() == (324, 324, 314, 2)
    assert [len(c.args[0]) for c in fetch.call_args_list] == [200, 114]
    assert not set(ids[:10]).intersection(
        coin_id for call in fetch.call_args_list for coin_id in call.args[0]
    )
    assert refresher.refresh() == (324, 324, 0, 0)
    assert fetch.call_count == 2


def test_round_robin_does_not_starve_ids_when_no_prices_returned():
    ids = [f"coin-{i:03}" for i in range(450)]
    fetch = Mock(return_value=[])
    refresher, _, _ = make_refresher(ids, fetch=fetch)
    assert refresher.refresh() == (450, 0, 400, 2)
    assert refresher.refresh() == (450, 0, 400, 2)
    assert set(ids[400:]).issubset(fetch.call_args_list[2].args[0])


def test_request_failure_stops_remaining_batches():
    fetch = Mock(side_effect=RuntimeError("private"))
    refresher, _, publish = make_refresher([f"coin-{i}" for i in range(324)], fetch=fetch)
    assert refresher.refresh() == (324, 0, 200, 1)
    fetch.assert_called_once()
    publish.assert_not_called()


def test_ignores_invalid_or_unrequested_response_items():
    fetch = Mock(return_value=[None, {"id": []}, {"id": "other"}, {"id": "a"}])
    refresher, _, publish = make_refresher(["a", "b", "", None, " a"], fetch=fetch)
    assert refresher.refresh() == (2, 1, 2, 1)
    publish.assert_called_once_with({"id": "a"}, "a")


def test_empty_or_fresh_universe_does_not_fetch():
    for ids in ([], ["a", "b"]):
        refresher, fetch, _ = make_refresher(ids, fresh=ids)
        assert refresher.refresh() == (len(ids), len(ids), 0, 0)
        fetch.assert_not_called()


def test_shared_cache_uses_source_timestamp(monkeypatch):
    from app.services import market_data_service as market
    monkeypatch.setattr(market, "market_cache", {})
    now = datetime.now(timezone.utc)
    for age, expected_reuse, expected_fresh in ((10, True, True), (100, False, True), (301, False, False), (-10, False, False)):
        market.set_cached(market.market_cache, "a", {
            "id": "a", "current_price": 1.0,
            "last_updated": (now - timedelta(seconds=age)).isoformat(),
        })
        assert radar._has_cached_quote("a", radar.REUSE_SECONDS) is expected_reuse
        assert radar._has_cached_quote("a", radar.FRESH_SECONDS) is expected_fresh


def test_fetch_uses_shared_coordinator_and_explicit_page_size(monkeypatch):
    from app.services import market_data_service as market
    get = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: []))
    execute = Mock(side_effect=lambda operation: operation())
    monkeypatch.setattr(market, "_configured_market_get", get)
    monkeypatch.setattr(market.coingecko_request_coordinator, "execute", execute)
    ids = [f"coin-{i}" for i in range(200)]
    assert radar._fetch_market_batch(ids) == []
    execute.assert_called_once()
    assert get.call_args.kwargs["params"]["per_page"] == 200
    assert get.call_args.kwargs["params"]["ids"] == ",".join(ids)


def test_lifespan_disabled_preserves_base_and_does_not_start_worker():
    calls = []
    @asynccontextmanager
    async def base(app):
        calls.append("start")
        yield {"state": 1}
        calls.append("stop")

    async def check():
        async with radar.radar_quote_lifespan(None, base_lifespan=base, active=False,
                                              operation=lambda: calls.append("refresh")) as state:
            assert state == {"state": 1}
    asyncio.run(check())
    assert calls == ["start", "stop"]


def test_lifespan_starts_one_worker_and_stops_it():
    calls = []
    @asynccontextmanager
    async def base(app):
        calls.append("start")
        yield
        calls.append("stop")

    def operation():
        calls.append("refresh")
        return 1, 1, 0, 0

    async def check():
        async with radar.radar_quote_lifespan(None, base_lifespan=base, active=True, operation=operation):
            for _ in range(100):
                if "refresh" in calls:
                    break
                await asyncio.sleep(.01)
            assert "refresh" in calls
    asyncio.run(check())
    assert calls == ["start", "refresh", "stop"]
