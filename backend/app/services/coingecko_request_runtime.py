import logging
import os

from app.services.coingecko_request_budget import (
    CoinGeckoBudgetConfig,
    PostgreSQLCoinGeckoBudget,
)
from app.services.coingecko_request_coordinator import CoinGeckoRequestCoordinator


def create_coingecko_request_coordinator(env=None):
    try:
        config = CoinGeckoBudgetConfig.from_environment(os.environ if env is None else env)
    except ValueError:
        # A bad market configuration must not take authentication/billing offline.
        logging.getLogger(__name__).error("coingecko_budget_config_invalid; requests paused")
        return CoinGeckoRequestCoordinator(paused=True)

    budget = None
    if config.enabled:
        budget = PostgreSQLCoinGeckoBudget(
            database_url=config.database_url,
            monthly_limit=config.monthly_limit,
            daily_limit=config.daily_limit,
        )
    return CoinGeckoRequestCoordinator(
        min_interval_seconds=2.0,
        cooldown_seconds=60.0,
        budget_reserver=budget.reserve if budget else None,
        paused=config.paused,
    )


coingecko_request_coordinator = create_coingecko_request_coordinator()
