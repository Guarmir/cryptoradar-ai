from functools import partial

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.ai.radar_ai_router import (
    create_radar_ai_router,
)
from app.monitoring.individual_alert_retention import alert_retention_lifespan
from app.early_movement.extreme_movement.radar_quote_refresh import radar_quote_lifespan
from app.services.routes.access_router import (
    create_access_router,
)
from app.services.routes.alert_router import (
    create_alert_router,
)
from app.services.routes.asset_router import (
    create_asset_router,
)
from app.services.routes.early_movement_scanner_router import (
    create_early_movement_scanner_router,
)
from app.services.routes.extreme_movement_router import (
    create_extreme_movement_router,
)
from app.services.routes.push_router import (
    create_push_router,
)

from app.services.routes.individual_monitoring_router import create_individual_monitoring_router

from app.push.authenticated_installation_api import create_installation_router

from app.services.routes.subscription_router import (
    create_subscription_router,
)
from app.services.routes.legal_router import create_legal_router
from app.services.routes.individual_alert_history_router import create_individual_alert_history_router


app = FastAPI(
    title="CryptoRadar AI",
    version="2.1.0",
    lifespan=partial(radar_quote_lifespan, base_lifespan=alert_retention_lifespan),
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(
    create_radar_ai_router()
)

app.include_router(
    create_asset_router()
)

app.include_router(
    create_alert_router()
)

app.include_router(
    create_access_router()
)

app.include_router(
    create_push_router()
)

app.include_router(create_installation_router())

app.include_router(
    create_early_movement_scanner_router()
)

app.include_router(
    create_extreme_movement_router()
)


app.include_router(
    create_subscription_router()
)


app.include_router(create_individual_monitoring_router())
app.include_router(create_legal_router())
app.include_router(create_individual_alert_history_router())


@app.get("/")
def home():
    return {
        "status": "CryptoRadar AI online",
        "version": "2.1.0",
    }
