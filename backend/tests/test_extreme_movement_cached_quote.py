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
