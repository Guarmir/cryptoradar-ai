from typing import Any, Callable, Optional
from urllib.parse import urlsplit

import requests

from app.services.coingecko_request_config import CoinGeckoRequestConfig
from app.services.coingecko_request_runtime import (
    coingecko_request_coordinator,
)


def coingecko_request_kwargs(url: str, **kwargs: Any) -> dict[str, Any]:
    """Apply the configured demo key only to the official demo API host."""
    destination = urlsplit(url)
    if destination.scheme != "https" or destination.netloc.lower() != "api.coingecko.com":
        return kwargs

    config = CoinGeckoRequestConfig.from_environment()
    if not config.api_key:
        return kwargs

    # Preserve caller headers, but make the configured key authoritative.
    # Normalize header names for comparison without mutating caller mappings.
    headers = {name.lower(): (name, value) for name, value in config.headers.items()}
    for name, value in (kwargs.get("headers") or {}).items():
        if name.lower() != "x-cg-demo-api-key":
            headers[name.lower()] = (name, value)
    return {**kwargs, "headers": dict(headers.values())}


def coingecko_controlled_get(
    url: str,
    *,
    request_get: Optional[Callable[..., Any]] = None,
    **kwargs: Any,
) -> Any:
    getter = request_get or requests.get

    return coingecko_request_coordinator.execute(
        lambda: getter(url, **coingecko_request_kwargs(url, **kwargs))
    )
