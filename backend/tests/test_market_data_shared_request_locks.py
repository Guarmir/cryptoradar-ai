import threading
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest

from app.services import market_data_service as market


@pytest.fixture(autouse=True)
def isolated_cache(monkeypatch):
    monkeypatch.setattr(market, "market_cache", {})
    monkeypatch.setattr(market, "_market_locks", {})
    monkeypatch.setattr(market, "chart_data_cache", market.ChartDataCache())
    monkeypatch.setattr(market, "chart_request_cooldown", market.ChartRequestCooldown())
    monkeypatch.setattr(market, "coingecko_request_coordinator", SimpleNamespace(execute=lambda fn: fn()))


def sample(coin_id):
    return {"id": coin_id, "current_price": 10.0, "last_updated": "2026-12-07T00:00:00Z"}


def overlapping(monkeypatch, helper, first, second, install_fetch):
    entered = threading.Event()
    release = threading.Event()
    waiting = threading.Event()
    original = getattr(market, helper)

    def lock_lookup(*args):
        lock = original(*args)
        if entered.is_set():
            waiting.set()
        return lock

    monkeypatch.setattr(market, helper, lock_lookup)
    calls = []

    def record(value):
        calls.append(value)
        entered.set()
        assert release.wait(5), "request was not released"

    install_fetch(record)
    with ThreadPoolExecutor(max_workers=2) as pool:
        a = pool.submit(first)
        try:
            assert entered.wait(5), "first request did not start"
            b = pool.submit(second)
            assert waiting.wait(5), "second request did not reach the shared lock"
        finally:
            release.set()
        return a.result(timeout=5), b.result(timeout=5), calls


def market_fetch(monkeypatch):
    def install(record):
        def get(url, *, params, timeout):
            ids = params["ids"].split(",")
            record(ids)
            return SimpleNamespace(status_code=200, json=lambda: [sample(i) for i in ids])
        monkeypatch.setattr(market.requests, "get", get)
    return install


def test_single_then_batch_reuses_sample(monkeypatch):
    a, b, calls = overlapping(monkeypatch, "_get_market_lock",
        lambda: market.get_market_data("bitcoin"),
        lambda: market.get_market_data_batch(["bitcoin"]), market_fetch(monkeypatch))
    assert a == sample("bitcoin") and b == {"bitcoin": a}
    assert calls == [["bitcoin"]]


def test_batch_then_single_reuses_sample(monkeypatch):
    a, b, calls = overlapping(monkeypatch, "_get_market_lock",
        lambda: market.get_market_data_batch(["bitcoin"]),
        lambda: market.get_market_data("bitcoin"), market_fetch(monkeypatch))
    assert b == sample("bitcoin") and a == {"bitcoin": b}
    assert calls == [["bitcoin"]]


def test_overlapping_batches_only_request_missing_ids(monkeypatch):
    a, b, calls = overlapping(monkeypatch, "_get_market_lock",
        lambda: market.get_market_data_batch(["ethereum", "bitcoin"]),
        lambda: market.get_market_data_batch(["bitcoin", "ethereum", "solana"]),
        market_fetch(monkeypatch))
    assert a == {key: sample(key) for key in ("ethereum", "bitcoin")}
    assert b == {key: sample(key) for key in ("bitcoin", "ethereum", "solana")}
    assert calls == [["ethereum", "bitcoin"], ["solana"]]


def test_identical_chart_requests_share_result(monkeypatch):
    chart = {"prices": [[1760000000000, 10.0], [1760000060000, 11.0]]}
    def install(record):
        def fetch(coin_id, days):
            record((coin_id, days))
            return chart
        monkeypatch.setattr(market.chart_acquisition_service, "fetch", fetch)
    a, b, calls = overlapping(monkeypatch, "_get_chart_lock",
        lambda: market.get_chart_data("bitcoin", 7),
        lambda: market.get_chart_data("bitcoin", 7), install)
    assert a == b == chart
    assert calls == [("bitcoin", 7)]


def test_different_chart_periods_remain_independent(monkeypatch):
    calls = []
    def fetch(coin_id, days):
        calls.append((coin_id, days))
        return {"prices": [[1760000000000, float(days)], [1760000060000, float(days + 1)]]}
    monkeypatch.setattr(market.chart_acquisition_service, "fetch", fetch)
    first = market.get_chart_data("bitcoin", 1)
    second = market.get_chart_data("bitcoin", 7)
    assert first != second
    assert market.get_chart_data("bitcoin", 1) == first
    assert market.get_chart_data("bitcoin", 7) == second
    assert calls == [("bitcoin", 1), ("bitcoin", 7)]
