from types import SimpleNamespace

import pytest

from app.services import coingecko_controlled_request as controlled
from app.services import market_data_service as market


URL = "https://api.coingecko.com/api/v3/coins/markets"
KEY_ENV = "COINGECKO_DEMO_API_KEY"


def test_controlled_get_adds_key_and_preserves_headers(monkeypatch):
    monkeypatch.setenv(KEY_ENV, " test-key ")
    monkeypatch.setattr(controlled, "coingecko_request_coordinator", SimpleNamespace(execute=lambda fn: fn()))
    original = {"accept": "custom", "User-Agent": "legacy", "X-Custom": "value", "X-CG-DEMO-API-KEY": "old"}
    seen = []
    def get(url, **kwargs):
        seen.append(kwargs)
        return "response"
    assert controlled.coingecko_controlled_get(URL, request_get=get, headers=original, timeout=10) == "response"
    assert seen == [{"headers": {"accept": "custom", "User-Agent": "legacy", "X-Custom": "value", "x-cg-demo-api-key": "test-key"}, "timeout": 10}]
    assert original["X-CG-DEMO-API-KEY"] == "old"


def test_no_key_preserves_existing_arguments(monkeypatch):
    monkeypatch.delenv(KEY_ENV, raising=False)
    assert controlled.coingecko_request_kwargs(URL, timeout=20) == {"timeout": 20}
    assert controlled.coingecko_request_kwargs(URL, headers={"Accept": "custom"}) == {"headers": {"Accept": "custom"}}


def test_blank_key_preserves_existing_arguments(monkeypatch):
    monkeypatch.setenv(KEY_ENV, "   ")
    assert controlled.coingecko_request_kwargs(URL, timeout=20) == {"timeout": 20}


def test_key_not_added_to_other_destinations(monkeypatch):
    monkeypatch.setenv(KEY_ENV, "test-key")
    for url in ("https://example.com", "http://api.coingecko.com/api/v3", "https://api.coingecko.com.example.com", "https://api.coingecko.com@other.example"):
        assert controlled.coingecko_request_kwargs(url, timeout=20) == {"timeout": 20}


@pytest.mark.parametrize("operation", ["list", "single", "batch", "chart"])
def test_market_requests_use_configured_key(monkeypatch, operation):
    monkeypatch.setenv(KEY_ENV, "test-key")
    monkeypatch.setattr(market, "coingecko_request_coordinator", SimpleNamespace(execute=lambda fn: fn()))
    monkeypatch.setattr(market, "coin_list_cache", {"data": None, "timestamp": 0})
    monkeypatch.setattr(market, "market_cache", {})
    sample = {"id": "bitcoin", "symbol": "btc", "name": "Bitcoin", "current_price": 10}
    calls = []
    def get(url, **kwargs):
        calls.append((url, kwargs))
        payload = {"prices": [[1, 10]]} if operation == "chart" else [sample]
        return SimpleNamespace(status_code=200, json=lambda: payload)
    monkeypatch.setattr(market.requests, "get", get)
    if operation == "list":
        assert market.get_coin_list() == [sample]
    elif operation == "single":
        assert market.get_market_data("bitcoin") == sample
    elif operation == "batch":
        assert market.get_market_data_batch(["bitcoin"]) == {"bitcoin": sample}
    else:
        assert market.chart_client.fetch("bitcoin", 7) == {"prices": [[1, 10]]}
    assert len(calls) == 1
    assert calls[0][1]["headers"]["x-cg-demo-api-key"] == "test-key"
