from datetime import datetime, timedelta, timezone

import pytest

from app.services.routes import extreme_movement_router as radar


NOW = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)


@pytest.mark.parametrize("changes,available", [
    ({}, True),
    ({"id": "other"}, False),
    ({"current_price": 0}, False),
    ({"current_price": float("nan")}, False),
    ({"current_price": True}, False),
    ({"last_updated": None}, False),
    ({"last_updated": "2026-12-04T12:00:00"}, False),
    ({"last_updated": (NOW - timedelta(minutes=5)).isoformat()}, False),
    ({"last_updated": (NOW + timedelta(seconds=1)).isoformat()}, False),
])
def test_cached_quote(monkeypatch, changes, available):
    market = {"id": "uniswap", "current_price": 6.5,
              "last_updated": (NOW - timedelta(seconds=30)).isoformat(), **changes}
    monkeypatch.setattr(radar.market_data_service, "market_cache", {})
    radar.market_data_service.set_cached(radar.market_data_service.market_cache, "uniswap", market)
    result = radar._cached_quote("uniswap", NOW)
    assert (result["market_price"] == 6.5) is available
    assert (result["market_price_at"] is not None) is available


def test_missing_or_expired_cache_never_fetches(monkeypatch):
    service = radar.market_data_service
    monkeypatch.setattr(service, "market_cache", {})
    def forbidden(*args, **kwargs):
        pytest.fail("unexpected provider request")
    monkeypatch.setattr(service.requests, "get", forbidden)
    expected = {"market_price": None, "market_price_at": None}
    assert radar._cached_quote("uniswap", NOW) == expected
    service.market_cache["uniswap"] = {"timestamp": 0, "data": {
        "id": "uniswap", "current_price": 6.5, "last_updated": NOW.isoformat()}}
    assert radar._cached_quote("uniswap", NOW) == expected



def _market_item(coin_id="uniswap", **overrides):
    return {"id": coin_id, "symbol": "uni", "name": "Uniswap",
            "current_price": 6.5,
            "last_updated": (datetime.now(timezone.utc) - timedelta(seconds=5)).isoformat(),
            **overrides}


def test_radar_can_read_recent_source_quote_after_normal_market_cache_ttl(monkeypatch):
    import time
    service = radar.market_data_service
    item = {"id": "uniswap", "current_price": 6.5,
            "last_updated": (NOW - timedelta(minutes=2)).isoformat()}
    monkeypatch.setattr(service, "market_cache", {"uniswap": {
        "timestamp": time.time() - 120, "data": item}})
    assert service.get_cached(service.market_cache, "uniswap", service.MARKET_TTL) is None
    assert radar._cached_quote("uniswap", NOW)["market_price"] == 6.5
    assert service.market_cache["uniswap"]["data"] == item


def test_scanner_batch_populates_read_only_radar_quote(monkeypatch):
    from unittest.mock import Mock
    from types import SimpleNamespace
    from app.early_movement.scanner import coingecko_scanner_market_provider as scanner
    service = radar.market_data_service
    monkeypatch.setattr(service, "market_cache", {})
    monkeypatch.setattr(scanner.coingecko_request_coordinator, "execute", lambda call: call())
    item = _market_item()
    config = Mock()
    config.get.return_value = SimpleNamespace(status_code=200, json=lambda: [item])
    provider = scanner.CoinGeckoEarlyMovementScannerMarketProvider(request_config=config)
    assert len(provider.fetch()) == 1
    config.get.assert_called_once()
    assert radar._cached_quote("uniswap", datetime.now(timezone.utc))["market_price"] == 6.5
    assert service.market_cache["uniswap"]["data"]["last_updated"] == item["last_updated"]
    config.get.assert_called_once()


def test_complementary_scanner_pages_also_share_quotes(monkeypatch):
    from unittest.mock import Mock
    from types import SimpleNamespace
    from app.early_movement.extreme_movement import extreme_movement_market_provider as extreme
    service = radar.market_data_service
    monkeypatch.setattr(service, "market_cache", {})
    monkeypatch.setattr(extreme.coingecko_request_coordinator, "execute", lambda call: call())
    config = Mock()
    config.get.side_effect = [SimpleNamespace(status_code=200, json=lambda: [_market_item("one")]),
                              SimpleNamespace(status_code=200, json=lambda: [_market_item("two")])]
    provider = extreme.ExtremeMovementMarketProvider(request_config=config, page_count=2)
    assert len(provider.fetch()) == 2
    assert config.get.call_count == 2
    assert set(service.market_cache) == {"one", "two"}


@pytest.mark.parametrize("changes", [{"id": "different"}, {"current_price": True},
    {"current_price": float("nan")}, {"current_price": 0}, {"current_price": "6.5"},
    {"last_updated": None}, {"last_updated": "bad"}, {"last_updated": "2026-12-04T12:00:00"},
    {"last_updated": "2000-01-01T00:00:00Z"}, {"last_updated": "2099-01-01T00:00:00Z"}])
def test_scanner_never_publishes_invalid_quote(monkeypatch, changes):
    from app.early_movement.scanner.coingecko_scanner_market_provider import CoinGeckoEarlyMovementScannerMarketProvider as Provider
    service = radar.market_data_service
    monkeypatch.setattr(service, "market_cache", {})
    Provider._publish_market_quote(_market_item(**changes), "uniswap")
    assert not service.market_cache


def test_older_or_identical_quote_never_overwrites_or_renews_cache(monkeypatch):
    from app.early_movement.scanner.coingecko_scanner_market_provider import CoinGeckoEarlyMovementScannerMarketProvider as Provider
    service = radar.market_data_service
    current = _market_item()
    existing = {"data": current, "timestamp": 123}
    monkeypatch.setattr(service, "market_cache", {"uniswap": existing})
    old = _market_item(last_updated=(datetime.now(timezone.utc)-timedelta(seconds=60)).isoformat())
    Provider._publish_market_quote(old, "uniswap")
    Provider._publish_market_quote(dict(current, current_price=7), "uniswap")
    assert service.market_cache["uniswap"] is existing
    newer = _market_item(last_updated=datetime.now(timezone.utc).isoformat(), current_price=8)
    Provider._publish_market_quote(newer, "uniswap")
    assert service.market_cache["uniswap"]["data"] == newer
