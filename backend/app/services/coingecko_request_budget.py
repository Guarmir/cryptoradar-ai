"""Conservative request-attempt budget, shared by all configured workers.

The application counter is not the provider's billing counter. Every reserved
attempt is retained, even if the HTTP call later fails.
"""
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import Any


class CoinGeckoBudgetExceeded(RuntimeError):
    """A daily or monthly attempt limit has been reached."""


def _boolean(value: str, name: str) -> bool:
    if value.strip().lower() in ("true", "false"):
        return value.strip().lower() == "true"
    raise ValueError(f"Configuracao invalida: {name}")


@dataclass(frozen=True)
class CoinGeckoBudgetConfig:
    enabled: bool
    paused: bool
    database_url: str = field(default="", repr=False)
    monthly_limit: int = 9000
    daily_limit: int = 280

    @classmethod
    def from_environment(cls, env: Mapping[str, str]):
        enabled = _boolean(
            env.get("CRYPTORADAR_COINGECKO_BUDGET_ENABLED", "false"),
            "CRYPTORADAR_COINGECKO_BUDGET_ENABLED",
        )
        paused = _boolean(
            env.get("CRYPTORADAR_COINGECKO_REQUESTS_PAUSED", "false"),
            "CRYPTORADAR_COINGECKO_REQUESTS_PAUSED",
        )
        if not enabled:
            return cls(enabled=False, paused=paused)
        database_url = env.get("CRYPTORADAR_COINGECKO_BUDGET_DATABASE_URL", "").strip()
        if not database_url:
            raise ValueError("Banco do orcamento CoinGecko nao configurado.")
        try:
            monthly = int(env.get("CRYPTORADAR_COINGECKO_MONTHLY_ATTEMPT_LIMIT", "9000"))
            daily = int(env.get("CRYPTORADAR_COINGECKO_DAILY_ATTEMPT_LIMIT", "280"))
        except ValueError:
            raise ValueError("Limites CoinGecko invalidos.") from None
        if not 1 <= daily <= monthly <= 1_000_000_000:
            raise ValueError("Limites CoinGecko invalidos.")
        return cls(enabled, paused, database_url, monthly, daily)


# A transaction reserves both buckets or neither. Monthly always locks first.
# UTC dates come from the database, so worker clocks cannot create new buckets.
_RESERVE = """
INSERT INTO cryptoradar_coingecko_request_budget (bucket_kind, bucket_start, attempts)
VALUES (%s, %s, 1)
ON CONFLICT (bucket_kind, bucket_start) DO UPDATE
SET attempts = cryptoradar_coingecko_request_budget.attempts + 1
WHERE cryptoradar_coingecko_request_budget.attempts < %s
RETURNING attempts
"""


class PostgreSQLCoinGeckoBudget:
    def __init__(
        self,
        *,
        database_url: str,
        monthly_limit: int,
        daily_limit: int,
        connection_factory: Callable[..., Any] | None = None,
    ) -> None:
        if not database_url or not 1 <= daily_limit <= monthly_limit <= 1_000_000_000:
            raise ValueError("Orcamento CoinGecko invalido.")
        self._database_url = database_url
        self._monthly_limit = monthly_limit
        self._daily_limit = daily_limit
        self._connection_factory = connection_factory

    def reserve(self) -> None:
        if self._connection_factory is None:
            import psycopg

            connect = psycopg.connect
        else:
            connect = self._connection_factory

        with connect(self._database_url, connect_timeout=5) as connection:
            with connection.cursor() as cursor:
                cursor.execute("SET LOCAL statement_timeout = '5s'")
                cursor.execute("SELECT (CURRENT_TIMESTAMP AT TIME ZONE 'UTC')::date")
                today = cursor.fetchone()[0]
                if not isinstance(today, date):
                    raise RuntimeError("Data do orcamento invalida.")
                for kind, start, limit in (
                    ("month", today.replace(day=1), self._monthly_limit),
                    ("day", today, self._daily_limit),
                ):
                    cursor.execute(_RESERVE, (kind, start, limit))
                    if cursor.fetchone() is None:
                        # The connection context rolls back both increments.
                        raise CoinGeckoBudgetExceeded(f"Limite {kind} atingido.")
        # Commit is complete before the external request is allowed.
