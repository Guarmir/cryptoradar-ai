from typing import Any, Callable, Optional

import requests

from app.services.coingecko_request_config import CoinGeckoRequestConfig
from app.services.coingecko_request_runtime import coingecko_request_coordinator


def coingecko_request_kwargs(url: str, **kwargs: Any) -> dict[str, Any]:
    """Compatibility helper; never adds a key to a different host."""
    return CoinGeckoRequestConfig.from_environment().request_kwargs(url, **kwargs)


def coingecko_configured_get(
    url: str,
    *,
    request_get: Optional[Callable[..., Any]] = None,
    **kwargs: Any,
) -> Any:
    """Request preparation only; caller must already hold coordinator access."""
    return CoinGeckoRequestConfig.from_environment().get(
        request_get or requests.get, url, **kwargs,
    )


def coingecko_controlled_get(
    url: str,
    *,
    request_get: Optional[Callable[..., Any]] = None,
    **kwargs: Any,
) -> Any:
    return coingecko_request_coordinator.execute(
        lambda: coingecko_configured_get(url, request_get=request_get, **kwargs)
    )
