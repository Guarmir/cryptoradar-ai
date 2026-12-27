from datetime import datetime, timedelta, timezone
from math import isfinite

from app.services import market_data_service

from fastapi import APIRouter, HTTPException

from app.early_movement.scanner.scanner_runtime_config import (
    EarlyMovementScannerRuntimeConfig,
)
from app.early_movement.extreme_movement.extreme_movement_persistence_factory import (
    EXTREME_MOVEMENT_SCOPE_KEY,
)
from app.early_movement.extreme_movement.postgresql_extreme_movement_active_store import (
    PostgreSQLExtremeMovementActiveStore,
)


# Only the read-only radar quote may use this longer cache residence time.
# Freshness remains bounded by the original provider timestamp below.
RADAR_QUOTE_CACHE_TTL = 5 * 60


def _cached_quote(coin_id, now):
    """Read only; never trigger a provider request or renew a cache timestamp."""
    unavailable = {"market_price": None, "market_price_at": None}
    try:
        market = market_data_service.get_cached(
            market_data_service.market_cache, coin_id,
            RADAR_QUOTE_CACHE_TTL,
        )
        if not isinstance(market, dict) or market.get("id") != coin_id:
            return unavailable
        price = market.get("current_price")
        timestamp = market.get("last_updated")
        if (type(price) not in (int, float) or not isfinite(price)
                or price <= 0 or not isinstance(timestamp, str)):
            return unavailable
        at = datetime.fromisoformat(timestamp.replace("Z", "+00:00"))
        if at.utcoffset() is None or not timedelta(0) <= now - at < timedelta(minutes=5):
            return unavailable
        return {"market_price": price, "market_price_at": at.isoformat()}
    except Exception:
        return unavailable


def create_extreme_movement_router() -> APIRouter:
    router = APIRouter(
        tags=["extreme-movement"],
    )

    @router.get("/extreme-movement/active")
    def get_extreme_movement_active():
        config = EarlyMovementScannerRuntimeConfig.from_environment()

        if not config.database_url:
            raise HTTPException(
                status_code=503,
                detail="Radar Dinamico temporariamente indisponivel.",
            )

        try:
            store = PostgreSQLExtremeMovementActiveStore(
                database_url=config.database_url,
                scope_key=EXTREME_MOVEMENT_SCOPE_KEY,
            )

            records = store.load_active()
            observations = []
            now = datetime.now(timezone.utc)

            for record in records:
                entry = record.entry
                assessment = entry.assessment
                maturity = entry.maturity

                observations.append(
                    {
                        "coin_id": entry.coin_id,
                        **_cached_quote(entry.coin_id, now),
                        "symbol": entry.symbol,
                        "name": entry.name,
                        "state": assessment.state,
                        "direction": assessment.direction,
                        "relevance_score": assessment.relevance_score,
                        "supporting_evidence_count": (
                            assessment.supporting_evidence_count
                        ),
                        "maturity_level": maturity.level,
                        "observation_status": record.observation_status,
                        "missed_cycles": record.missed_cycles,
                        "first_observed_at": (
                            record.first_observed_at.isoformat()
                        ),
                        "last_observed_at": (
                            record.last_observed_at.isoformat()
                        ),
                        "discovery_price": (
                            record.discovery_price
                        ),
                        "discovery_price_at": (
                            record.discovery_price_at.isoformat()
                            if record.discovery_price_at is not None
                            else None
                        ),
                        "latest_price": (
                            record.latest_price
                        ),
                        "latest_price_at": (
                            record.latest_price_at.isoformat()
                            if record.latest_price_at is not None
                            else None
                        ),
                    }
                )

            return {
                "status": "ok",
                "count": len(observations),
                "observations": observations,
            }

        except Exception as exc:
            raise HTTPException(
                status_code=503,
                detail="Radar Dinamico temporariamente indisponivel.",
            ) from exc

    return router
