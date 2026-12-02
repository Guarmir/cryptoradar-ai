"""Private alert history; activated only after migration and privacy integration."""
import os
from typing import Literal
from uuid import UUID

from fastapi import APIRouter, Header, HTTPException, Query, Response

from app.monitoring.individual_alert_history import PostgreSQLIndividualAlertHistory


def create_history_service():
    if os.getenv('CRYPTORADAR_INDIVIDUAL_ALERT_HISTORY_ENABLED', '').strip().lower() != 'true':
        raise HTTPException(503, 'Central de alertas indisponivel.')
    from app.access.access_api_config import AccessApiConfig
    from app.billing.subscription_installation_access import create_installation_access_service
    config = AccessApiConfig.from_environment()
    access = create_installation_access_service()
    if not config.enabled or not config.scope_key or config.scope_key != access.reader.push_scope:
        raise HTTPException(503, 'Central de alertas indisponivel.')
    return access.authorizer, PostgreSQLIndividualAlertHistory(
        database_url=config.database_url, scope_key=config.scope_key)


def create_individual_alert_history_router(service_factory=None):
    router = APIRouter(prefix='/monitoring/individual/{installation_id}/alert-history', tags=['individual-alert-history'])

    def invoke(operation, installation_id, authorization, response, **kwargs):
        response.headers['Cache-Control'] = 'no-store'
        try:
            installation_id = installation_id.strip()
            if not installation_id or len(installation_id) > 200 or '\x00' in installation_id:
                raise HTTPException(422, 'Instalacao invalida.')
            authorizer, store = (service_factory or create_history_service)()
            uid = authorizer.authorize(authorization=authorization, installation_id=installation_id)
            if not isinstance(uid, str) or not 1 <= len(uid) <= 128 or uid != uid.strip() or '\x00' in uid:
                raise HTTPException(401, 'Identidade invalida.')
            result = getattr(store, operation)(uid=uid, **kwargs)
            if result is None:
                raise HTTPException(404, 'Alerta nao encontrado.')
            return result
        except HTTPException as error:
            raise HTTPException(error.status_code, error.detail,
                                headers={**(error.headers or {}), 'Cache-Control': 'no-store'}) from None
        except Exception:
            raise HTTPException(503, 'Central de alertas temporariamente indisponivel.',
                                headers={'Cache-Control': 'no-store'}) from None

    @router.get('')
    def list_events(installation_id: str, response: Response,
                    authorization: str | None = Header(default=None),
                    limit: int = Query(default=30, ge=1, le=100),
                    kind: Literal['regular', 'emergency'] | None = None,
                    unread_only: bool = False, cursor: UUID | None = None):
        return invoke('list_events', installation_id, authorization, response,
                      limit=limit, kind=kind, unread_only=unread_only, cursor_id=cursor)

    @router.get('/{event_id}')
    def get_event(installation_id: str, event_id: UUID, response: Response,
                  authorization: str | None = Header(default=None)):
        return invoke('get_event', installation_id, authorization, response, event_id=event_id)

    @router.put('/{event_id}/read')
    def mark_read(installation_id: str, event_id: UUID, response: Response,
                  authorization: str | None = Header(default=None)):
        return invoke('mark_read', installation_id, authorization, response, event_id=event_id)

    return router
