from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from app.ai.coingecko_market_overview_provider import CoinGeckoMarketOverviewProvider
from app.early_movement.extreme_movement import extreme_movement_market_provider as extreme
from app.early_movement.scanner import coingecko_scanner_market_provider as scanner
from app.monitoring import coingecko_monitoring_market_data_provider as monitoring
from app.services import coingecko_controlled_request as controlled
from app.services.coingecko_request_config import CoinGeckoRequestConfig


def _assert_paid_call(getter):
    getter.assert_called()
    for call in getter.call_args_list:
        assert call.args[0].startswith("https://pro-api.coingecko.com/api/v3/")
        assert call.kwargs["headers"]["x-cg-pro-api-key"] == "paid"
        assert "x-cg-demo-api-key" not in call.kwargs["headers"]
        assert call.kwargs["allow_redirects"] is False


def test_monitoring_search_and_markets_use_paid_host(monkeypatch):
    execute = Mock(side_effect=lambda fn: fn())
    monkeypatch.setattr(monitoring, "coingecko_request_coordinator", SimpleNamespace(execute=execute))
    get = Mock()
    provider = monitoring.CoinGeckoMonitoringMarketDataProvider(
        request_get=get, request_config=CoinGeckoRequestConfig(api_key="paid", mode="pro"),
    )
    provider._controlled_get(provider.SEARCH_URL, params={"query": "btc"})
    provider._controlled_get(provider.MARKETS_URL, params={"ids": "bitcoin"})
    assert execute.call_count == 2
    _assert_paid_call(get)


def test_scanner_uses_paid_host_and_single_reservation(monkeypatch):
    execute = Mock(side_effect=lambda fn: fn())
    monkeypatch.setattr(scanner, "coingecko_request_coordinator", SimpleNamespace(execute=execute))
    # Empty result is intentionally rejected by this provider after HTTP.
    get = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: []))
    provider = scanner.CoinGeckoEarlyMovementScannerMarketProvider(
        request_get=get, request_config=CoinGeckoRequestConfig(api_key="paid", mode="pro"),
    )
    with pytest.raises(scanner.EarlyMovementScannerDataError):
        provider.fetch()
    execute.assert_called_once()
    _assert_paid_call(get)


def test_extreme_uses_paid_host_for_each_page(monkeypatch):
    execute = Mock(side_effect=lambda fn: fn())
    monkeypatch.setattr(extreme, "coingecko_request_coordinator", SimpleNamespace(execute=execute))
    get = Mock(return_value=SimpleNamespace(status_code=200, json=lambda: []))
    provider = extreme.ExtremeMovementMarketProvider(
        request_get=get, request_config=CoinGeckoRequestConfig(api_key="paid", mode="pro"),
        page_count=2,
    )
    assert provider.fetch() == ()
    assert execute.call_count == 2
    _assert_paid_call(get)


def test_market_overview_uses_shared_paid_configuration(monkeypatch):
    monkeypatch.setenv("COINGECKO_API_MODE", "pro")
    monkeypatch.setenv("COINGECKO_PRO_API_KEY", "paid")
    monkeypatch.setenv("COINGECKO_DEMO_API_KEY", "demo")
    execute = Mock(side_effect=lambda fn: fn())
    monkeypatch.setattr(controlled, "coingecko_request_coordinator", SimpleNamespace(execute=execute))
    get = Mock()
    provider = CoinGeckoMarketOverviewProvider(request_get=get)
    provider._controlled_get(provider.GLOBAL_URL, headers=provider._request_config.headers)
    provider._controlled_get(provider.MARKETS_URL, headers=provider._request_config.headers)
    assert execute.call_count == 2
    _assert_paid_call(get)
