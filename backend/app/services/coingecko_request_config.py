import os
from typing import Mapping, Optional
from urllib.parse import parse_qsl, urlsplit, urlunsplit

from app.services.coingecko_request_coordinator import CoinGeckoRequestBlocked


COINGECKO_DEMO_API_KEY_ENV = "COINGECKO_DEMO_API_KEY"
COINGECKO_PRO_API_KEY_ENV = "COINGECKO_PRO_API_KEY"
COINGECKO_API_MODE_ENV = "COINGECKO_API_MODE"

_DEMO_HOST = "api.coingecko.com"
_PRO_HOST = "pro-api.coingecko.com"
_AUTH_HEADERS = frozenset({"x-cg-demo-api-key", "x-cg-pro-api-key"})
_AUTH_QUERY = _AUTH_HEADERS | {"x_cg_demo_api_key", "x_cg_pro_api_key"}


class CoinGeckoRequestConfig:
    DEFAULT_HEADERS = {
        "Accept": "application/json",
        "User-Agent": "CryptoRadar/2.0",
    }

    def __init__(
        self,
        *,
        api_key: Optional[str] = None,
        mode: str = "demo",
    ) -> None:
        self._api_key = (api_key.strip() if api_key else "") or None
        self._mode = mode.strip().lower()

    @property
    def api_key(self) -> Optional[str]:
        return self._api_key

    @property
    def mode(self) -> str:
        return self._mode

    @property
    def headers(self) -> Mapping[str, str]:
        headers = dict(self.DEFAULT_HEADERS)
        if self._api_key and self._mode in ("demo", "pro"):
            headers[f"x-cg-{self._mode}-api-key"] = self._api_key
        return headers

    def _check_mode(self) -> None:
        # Validate at request time, not startup: a configuration error must not
        # prevent unrelated billing/authentication routes from starting.
        if self._mode not in ("demo", "pro"):
            raise CoinGeckoRequestBlocked("Modo CoinGecko inválido.")
        if self._mode == "pro" and not self._api_key:
            raise CoinGeckoRequestBlocked("Chave da API paga CoinGecko indisponível.")

    def request_url(self, url: str) -> str:
        self._check_mode()
        destination = urlsplit(url)
        if (
            destination.scheme != "https"
            or destination.netloc.lower() not in (_DEMO_HOST, _PRO_HOST)
            or not (
                destination.path == "/api/v3"
                or destination.path.startswith("/api/v3/")
            )
            or destination.fragment
        ):
            raise CoinGeckoRequestBlocked("Destino CoinGecko inválido.")
        if self._mode == "demo":
            if destination.netloc.lower() != _DEMO_HOST:
                raise CoinGeckoRequestBlocked("Destino incompatível com modo Demo.")
            return url
        return urlunsplit((
            "https", _PRO_HOST, destination.path, destination.query, "",
        ))

    def request_kwargs(self, url: str, *, include_default_headers=False, **kwargs):
        """Attach only the selected credential to its exact official host."""
        destination = urlsplit(url)
        expected = _PRO_HOST if self._mode == "pro" else _DEMO_HOST
        if destination.scheme != "https" or destination.netloc.lower() != expected:
            return kwargs
        self._check_mode()
        original_headers = kwargs.get("headers") or {}
        # Preserve the historical Demo keyless call shape, including an
        # explicitly injected Demo key; never forward a Pro key to Demo.
        if (
            self._mode == "demo"
            and not self._api_key
            and not include_default_headers
            and not any(name.lower() == "x-cg-pro-api-key" for name in original_headers)
        ):
            return kwargs

        headers = {
            name.lower(): (name, value)
            for name, value in self.DEFAULT_HEADERS.items()
        } if self._api_key or include_default_headers else {}
        for name, value in original_headers.items():
            lower = name.lower()
            if lower == "x-cg-pro-api-key":
                continue
            if lower == "x-cg-demo-api-key" and (self._api_key or self._mode == "pro"):
                continue
            headers[lower] = (name, value)
        if self._api_key:
            name = f"x-cg-{self._mode}-api-key"
            headers[name] = (name, self._api_key)

        result = {**kwargs, "headers": dict(headers.values())}
        if self._mode == "pro":
            # Requests otherwise follows redirects with custom API headers.
            # Paid credentials are never sent via a redirect or query string.
            if self._has_query_credentials(destination.query, kwargs.get("params")):
                raise CoinGeckoRequestBlocked("Credenciais CoinGecko na consulta não permitidas.")
            result["allow_redirects"] = False
        return result

    @staticmethod
    def _has_query_credentials(query: str, params) -> bool:
        keys = [name for name, _ in parse_qsl(query, keep_blank_values=True)]
        if isinstance(params, Mapping):
            keys.extend(params.keys())
        elif isinstance(params, (str, bytes)):
            raw = params.decode("ascii", errors="replace") if isinstance(params, bytes) else params
            keys.extend(name for name, _ in parse_qsl(raw, keep_blank_values=True))
        elif params is not None:
            keys.extend(name for name, _ in params)
        return any(str(name).lower() in _AUTH_QUERY for name in keys)

    def get(self, getter, url: str, *, include_default_headers=False, **kwargs):
        destination = self.request_url(url)
        return getter(
            destination,
            **self.request_kwargs(
                destination, include_default_headers=include_default_headers, **kwargs,
            ),
        )

    @classmethod
    def from_environment(
        cls,
        environment: Optional[Mapping[str, str]] = None,
    ) -> "CoinGeckoRequestConfig":
        source = environment if environment is not None else os.environ
        mode = source.get(COINGECKO_API_MODE_ENV, "demo").strip().lower()
        api_key = source.get(
            COINGECKO_PRO_API_KEY_ENV if mode == "pro" else COINGECKO_DEMO_API_KEY_ENV
        )
        return cls(api_key=api_key, mode=mode)
