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


def test_paid_config_uses_only_paid_key_and_rewrites_destination(monkeypatch):
    from app.services.coingecko_request_config import CoinGeckoRequestConfig

    config = CoinGeckoRequestConfig.from_environment({
        "COINGECKO_API_MODE": "pro",
        "COINGECKO_DEMO_API_KEY": "demo",
        "COINGECKO_PRO_API_KEY": " paid ",
    })
    assert config.api_key == "paid"
    assert config.request_url(URL) == URL.replace("api.coingecko.com", "pro-api.coingecko.com")
    assert config.headers["x-cg-pro-api-key"] == "paid"
    assert "x-cg-demo-api-key" not in config.headers


def test_paid_controlled_get_uses_one_reservation_and_no_redirect(monkeypatch):
    from unittest.mock import Mock

    monkeypatch.setenv("COINGECKO_API_MODE", "pro")
    monkeypatch.setenv("COINGECKO_PRO_API_KEY", " paid ")
    monkeypatch.setenv(KEY_ENV, "demo")
    execute = Mock(side_effect=lambda fn: fn())
    monkeypatch.setattr(controlled, "coingecko_request_coordinator", SimpleNamespace(execute=execute))
    get = Mock(return_value="response")
    headers = {"X-CG-DEMO-API-KEY": "old", "X-CG-PRO-API-KEY": "old", "Accept": "custom"}
    assert controlled.coingecko_controlled_get(URL, request_get=get, headers=headers,
                                              params={"vs_currency": "usd"},
                                              allow_redirects=True, timeout=7) == "response"
    execute.assert_called_once()
    get.assert_called_once_with(
        URL.replace("api.coingecko.com", "pro-api.coingecko.com"),
        headers={"Accept": "custom", "User-Agent": "CryptoRadar/2.0", "x-cg-pro-api-key": "paid"},
        params={"vs_currency": "usd"}, allow_redirects=False, timeout=7,
    )
    assert headers["X-CG-DEMO-API-KEY"] == "old"


@pytest.mark.parametrize("mode,key", [("pro", ""), ("typo", "paid")])
def test_invalid_mode_or_missing_paid_key_never_falls_back(monkeypatch, mode, key):
    from unittest.mock import Mock
    from app.services.coingecko_request_coordinator import CoinGeckoRequestBlocked

    monkeypatch.setenv("COINGECKO_API_MODE", mode)
    monkeypatch.setenv("COINGECKO_PRO_API_KEY", key)
    monkeypatch.setenv(KEY_ENV, "demo")
    get = Mock()
    with pytest.raises(CoinGeckoRequestBlocked):
        controlled.coingecko_controlled_get(URL, request_get=get)
    get.assert_not_called()


@pytest.mark.parametrize("url", [
    "https://api.coingecko.com.evil.example/api/v3/ping",
    "https://api.coingecko.com@evil.example/api/v3/ping",
    "http://api.coingecko.com/api/v3/ping",
    "https://api.coingecko.com:443/api/v3/ping",
    "https://api.coingecko.com/other",
    URL + "?x_cg_pro_api_key=secret",
])
def test_paid_rejects_invalid_destination_or_query_key(monkeypatch, url):
    from unittest.mock import Mock
    from app.services.coingecko_request_coordinator import CoinGeckoRequestBlocked

    monkeypatch.setenv("COINGECKO_API_MODE", "pro")
    monkeypatch.setenv("COINGECKO_PRO_API_KEY", "paid")
    get = Mock()
    with pytest.raises(CoinGeckoRequestBlocked):
        controlled.coingecko_configured_get(url, request_get=get)
    get.assert_not_called()


def test_paid_rejects_credentials_in_params(monkeypatch):
    from unittest.mock import Mock
    from app.services.coingecko_request_coordinator import CoinGeckoRequestBlocked

    monkeypatch.setenv("COINGECKO_API_MODE", "pro")
    monkeypatch.setenv("COINGECKO_PRO_API_KEY", "paid")
    get = Mock()
    with pytest.raises(CoinGeckoRequestBlocked):
        controlled.coingecko_configured_get(URL, request_get=get,
                                           params={"x_cg_demo_api_key": "old"})
    get.assert_not_called()


def test_demo_keeps_legacy_host_and_never_forwards_paid_header(monkeypatch):
    from unittest.mock import Mock

    monkeypatch.delenv("COINGECKO_API_MODE", raising=False)
    monkeypatch.delenv(KEY_ENV, raising=False)
    monkeypatch.setenv("COINGECKO_PRO_API_KEY", "paid")
    get = Mock()
    controlled.coingecko_configured_get(URL, request_get=get,
                                       headers={"X-CG-PRO-API-KEY": "paid"})
    assert get.call_args.args[0] == URL
    assert not get.call_args.kwargs["headers"]


@pytest.mark.parametrize("operation", ["list", "single", "batch", "chart"])
def test_market_requests_use_paid_host(monkeypatch, operation):
    monkeypatch.setenv("COINGECKO_API_MODE", "pro")
    monkeypatch.setenv("COINGECKO_PRO_API_KEY", "paid")
    monkeypatch.setenv(KEY_ENV, "demo")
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
    assert calls[0][0].startswith("https://pro-api.coingecko.com/api/v3/")
    assert calls[0][1]["headers"]["x-cg-pro-api-key"] == "paid"
    assert "x-cg-demo-api-key" not in calls[0][1]["headers"]
    assert calls[0][1]["allow_redirects"] is False
