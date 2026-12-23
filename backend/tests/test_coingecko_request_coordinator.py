
from types import SimpleNamespace

import pytest

from app.services.coingecko_request_coordinator import (
    CoinGeckoRequestBlocked,
    CoinGeckoRequestCoordinator,
)


def test_successful_request():
    coordinator = CoinGeckoRequestCoordinator(
        min_interval_seconds=0,
    )

    response = SimpleNamespace(
        status_code=200,
        headers={},
    )

    assert coordinator.execute(lambda: response) is response


def test_429_blocks_following_requests():
    now = [100.0]
    calls = [0]

    coordinator = CoinGeckoRequestCoordinator(
        min_interval_seconds=0,
        cooldown_seconds=60,
        clock=lambda: now[0],
    )

    def request():
        calls[0] += 1
        return SimpleNamespace(
            status_code=429,
            headers={},
        )

    with pytest.raises(CoinGeckoRequestBlocked):
        coordinator.execute(request)

    with pytest.raises(CoinGeckoRequestBlocked):
        coordinator.execute(request)

    assert calls[0] == 1

    now[0] += 61

    response = coordinator.execute(
        lambda: SimpleNamespace(
            status_code=200,
            headers={},
        )
    )

    assert response.status_code == 200


def test_respects_retry_after():
    now = [100.0]

    coordinator = CoinGeckoRequestCoordinator(
        min_interval_seconds=0,
        cooldown_seconds=60,
        clock=lambda: now[0],
    )

    with pytest.raises(CoinGeckoRequestBlocked):
        coordinator.execute(
            lambda: SimpleNamespace(
                status_code=429,
                headers={"Retry-After": "120"},
            )
        )

    now[0] += 90

    with pytest.raises(CoinGeckoRequestBlocked):
        coordinator.execute(
            lambda: SimpleNamespace(
                status_code=200,
                headers={},
            )
        )

    now[0] += 31

    assert coordinator.execute(
        lambda: SimpleNamespace(
            status_code=200,
            headers={},
        )
    ).status_code == 200

    
def test_concurrent_requests_respect_minimum_interval():
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    request_times = []
    times_lock = threading.Lock()

    coordinator = CoinGeckoRequestCoordinator(
        min_interval_seconds=0.05,
    )

    def request():
        with times_lock:
            request_times.append(time.monotonic())

        return SimpleNamespace(
            status_code=200,
            headers={},
        )

    with ThreadPoolExecutor(max_workers=5) as executor:
        results = list(
            executor.map(
                lambda _: coordinator.execute(request),
                range(5),
            )
        )

    assert len(results) == 5
    assert len(request_times) == 5

    intervals = [
        current - previous
        for previous, current in zip(
            request_times,
            request_times[1:],
        )
    ]

    assert all(
        interval >= 0.045
        for interval in intervals
    )



def test_paused_never_reserves_or_requests():
    from unittest.mock import Mock

    reserve, request = Mock(), Mock()
    coordinator = CoinGeckoRequestCoordinator(
        min_interval_seconds=0, paused=True, budget_reserver=reserve,
    )
    with pytest.raises(CoinGeckoRequestBlocked):
        coordinator.execute(request)
    reserve.assert_not_called()
    request.assert_not_called()


def test_budget_reserved_before_every_attempt_even_transport_error():
    calls = []

    def reserve():
        calls.append("reserve")

    def request():
        calls.append("request")
        raise TimeoutError()

    coordinator = CoinGeckoRequestCoordinator(
        min_interval_seconds=0, budget_reserver=reserve,
    )
    for _ in range(2):
        with pytest.raises(TimeoutError):
            coordinator.execute(request)
    assert calls == ["reserve", "request", "reserve", "request"]


def test_budget_exhaustion_does_not_send_requests_or_repeat_storage_immediately():
    from unittest.mock import Mock
    from app.services.coingecko_request_budget import CoinGeckoBudgetExceeded

    now = [100.0]
    reserve = Mock(side_effect=CoinGeckoBudgetExceeded())
    request = Mock()
    coordinator = CoinGeckoRequestCoordinator(
        min_interval_seconds=0, clock=lambda: now[0], budget_reserver=reserve,
    )
    for _ in range(2):
        with pytest.raises(CoinGeckoRequestBlocked):
            coordinator.execute(request)
    reserve.assert_called_once()
    request.assert_not_called()
    now[0] += 301
    reserve.side_effect = None
    assert coordinator.execute(request) is request.return_value


def test_budget_storage_failure_fails_closed_and_hides_details():
    from unittest.mock import Mock

    reserve = Mock(side_effect=RuntimeError("database-password-secret"))
    request = Mock()
    coordinator = CoinGeckoRequestCoordinator(
        min_interval_seconds=0, budget_reserver=reserve,
    )
    with pytest.raises(CoinGeckoRequestBlocked) as blocked:
        coordinator.execute(request)
    assert "secret" not in str(blocked.value)
    request.assert_not_called()


def test_retry_after_longer_than_hour_is_respected():
    now = [100.0]
    coordinator = CoinGeckoRequestCoordinator(
        min_interval_seconds=0, clock=lambda: now[0],
    )
    with pytest.raises(CoinGeckoRequestBlocked):
        coordinator.execute(lambda: SimpleNamespace(
            status_code=429, headers={"Retry-After": "7200"},
        ))
    now[0] += 3601
    with pytest.raises(CoinGeckoRequestBlocked):
        coordinator.execute(lambda: SimpleNamespace(status_code=200))
    now[0] += 3600
    assert coordinator.execute(lambda: SimpleNamespace(status_code=200)).status_code == 200


def test_429_cooldown_does_not_consume_extra_budget():
    from unittest.mock import Mock

    reserve = Mock()
    coordinator = CoinGeckoRequestCoordinator(
        min_interval_seconds=0, budget_reserver=reserve,
    )
    with pytest.raises(CoinGeckoRequestBlocked):
        coordinator.execute(lambda: SimpleNamespace(status_code=429, headers={}))
    with pytest.raises(CoinGeckoRequestBlocked):
        coordinator.execute(lambda: SimpleNamespace(status_code=200))
    reserve.assert_called_once()


def _mock_budget_connection(rows):
    from unittest.mock import MagicMock, Mock
    from app.services.coingecko_request_budget import PostgreSQLCoinGeckoBudget

    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.__exit__.return_value = False
    cursor = connection.cursor.return_value.__enter__.return_value
    cursor.fetchone.side_effect = rows
    factory = Mock(return_value=connection)
    budget = PostgreSQLCoinGeckoBudget(
        database_url="fake", monthly_limit=9000, daily_limit=280,
        connection_factory=factory,
    )
    return budget, connection, cursor, factory


def test_budget_reserves_month_and_day_using_database_date():
    from datetime import date

    today = date(2027, 1, 23)
    budget, connection, cursor, factory = _mock_budget_connection(
        [(today,), (10,), (3,)]
    )
    budget.reserve()
    factory.assert_called_once_with("fake", connect_timeout=5)
    calls = cursor.execute.call_args_list
    assert calls[2].args[1] == ("month", date(2027, 1, 1), 9000)
    assert "ON CONFLICT" in calls[2].args[0]
    assert "RETURNING attempts" in calls[2].args[0]
    assert calls[3].args[1] == ("day", today, 280)
    connection.__exit__.assert_called_once_with(None, None, None)


def test_budget_month_limit_prevents_daily_increment():
    from datetime import date
    from app.services.coingecko_request_budget import CoinGeckoBudgetExceeded

    budget, connection, cursor, _ = _mock_budget_connection(
        [(date(2027, 1, 23),), None],
    )
    with pytest.raises(CoinGeckoBudgetExceeded):
        budget.reserve()
    assert cursor.execute.call_count == 3
    assert connection.__exit__.call_args.args[0] is CoinGeckoBudgetExceeded


def test_budget_daily_limit_exits_transaction_with_error_for_rollback():
    from datetime import date
    from app.services.coingecko_request_budget import CoinGeckoBudgetExceeded

    budget, connection, cursor, _ = _mock_budget_connection(
        [(date(2027, 1, 23),), (1,), None],
    )
    with pytest.raises(CoinGeckoBudgetExceeded):
        budget.reserve()
    assert cursor.execute.call_count == 4
    assert connection.__exit__.call_args.args[0] is CoinGeckoBudgetExceeded


def test_budget_config_disabled_by_default_and_pause_is_independent():
    from app.services.coingecko_request_budget import CoinGeckoBudgetConfig

    assert not CoinGeckoBudgetConfig.from_environment({}).enabled
    config = CoinGeckoBudgetConfig.from_environment({
        "CRYPTORADAR_COINGECKO_REQUESTS_PAUSED": "true",
    })
    assert not config.enabled and config.paused


def test_budget_config_validation_and_redacted_repr():
    from app.services.coingecko_request_budget import CoinGeckoBudgetConfig

    env = {
        "CRYPTORADAR_COINGECKO_BUDGET_ENABLED": "true",
        "CRYPTORADAR_COINGECKO_BUDGET_DATABASE_URL": "password-secret",
    }
    config = CoinGeckoBudgetConfig.from_environment(env)
    assert config.enabled and config.monthly_limit == 9000 and config.daily_limit == 280
    assert "secret" not in repr(config)
    for invalid in (
        {"CRYPTORADAR_COINGECKO_BUDGET_DATABASE_URL": ""},
        {"CRYPTORADAR_COINGECKO_DAILY_ATTEMPT_LIMIT": "9001"},
        {"CRYPTORADAR_COINGECKO_MONTHLY_ATTEMPT_LIMIT": "0"},
        {"CRYPTORADAR_COINGECKO_BUDGET_ENABLED": "yes"},
        {"CRYPTORADAR_COINGECKO_MONTHLY_ATTEMPT_LIMIT": "bad"},
    ):
        with pytest.raises(ValueError):
            CoinGeckoBudgetConfig.from_environment({**env, **invalid})


def test_runtime_invalid_configuration_pauses_only_market_requests():
    from unittest.mock import Mock
    from app.services.coingecko_request_runtime import create_coingecko_request_coordinator

    coordinator = create_coingecko_request_coordinator({
        "CRYPTORADAR_COINGECKO_BUDGET_ENABLED": "true",
    })
    request = Mock()
    with pytest.raises(CoinGeckoRequestBlocked):
        coordinator.execute(request)
    request.assert_not_called()


def test_runtime_keeps_original_behavior_without_budget_configuration():
    from app.services.coingecko_request_runtime import create_coingecko_request_coordinator

    coordinator = create_coingecko_request_coordinator({})
    response = SimpleNamespace(status_code=200)
    assert coordinator.execute(lambda: response) is response


def test_runtime_budget_pause_does_not_open_database():
    from unittest.mock import Mock
    from app.services.coingecko_request_runtime import create_coingecko_request_coordinator

    coordinator = create_coingecko_request_coordinator({
        "CRYPTORADAR_COINGECKO_BUDGET_ENABLED": "true",
        "CRYPTORADAR_COINGECKO_BUDGET_DATABASE_URL": "fake",
        "CRYPTORADAR_COINGECKO_REQUESTS_PAUSED": "true",
    })
    request = Mock()
    with pytest.raises(CoinGeckoRequestBlocked):
        coordinator.execute(request)
    request.assert_not_called()
