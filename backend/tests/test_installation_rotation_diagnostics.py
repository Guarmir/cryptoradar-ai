import logging
from unittest.mock import MagicMock

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.push.authenticated_installation_api import create_installation_router
from app.push.postgresql_authenticated_installation_store import (
    InstallationOwnerUnavailable,
    PostgreSQLAuthenticatedInstallationStore,
)


@pytest.mark.parametrize("row,reason", [
    (None, "owner_record_missing"),
    (("other-uid-secret", "fid-secret", True), "owner_mismatch"),
    (("uid-secret", "fid-secret", False), "device_disabled"),
    (("uid-secret", "different-fid-secret", True), "fid_mismatch"),
])
def test_store_rejection_keeps_rollback_and_private_log(row, reason, caplog):
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.fetchone.return_value = row
    store = PostgreSQLAuthenticatedInstallationStore(
        database_url="fake", scope_key="fake",
        connection_factory=lambda _: connection,
    )
    with caplog.at_level(logging.WARNING):
        with pytest.raises(
            InstallationOwnerUnavailable if reason in
            ("owner_record_missing", "owner_mismatch") else ValueError,
            match="Vinculacao indisponivel",
        ) as rejected:
            store.rotate_owned_device(
                installation_id="installation-secret",
                firebase_auth_uid="uid-secret",
                fcm_token="token-secret",
                firebase_installation_id="fid-secret",
            )
    if reason not in ("owner_record_missing", "owner_mismatch"):
        assert not isinstance(rejected.value, InstallationOwnerUnavailable)
    assert f"reason={reason}" in caplog.text
    assert "-secret" not in caplog.text
    connection.rollback.assert_called_once()
    connection.commit.assert_not_called()


def test_store_success_remains_unchanged():
    connection = MagicMock()
    cursor = connection.cursor.return_value
    cursor.fetchone.side_effect = [
        ("uid-secret", "fid-secret", True), None, ("installation-secret",)
    ]
    store = PostgreSQLAuthenticatedInstallationStore(
        database_url="fake", scope_key="fake",
        connection_factory=lambda _: connection,
    )
    assert store.rotate_owned_device(
        installation_id="installation-secret", firebase_auth_uid="uid-secret",
        fcm_token="token-secret", firebase_installation_id="fid-secret",
    ) == "installation-secret"
    connection.commit.assert_called_once()
    connection.rollback.assert_not_called()


def test_route_schema_does_not_expose_input(caplog):
    app = FastAPI()
    factory = MagicMock()
    app.include_router(create_installation_router(flow_factory=factory))
    with TestClient(app) as client, caplog.at_level(logging.WARNING):
        response = client.post("/push/installations/rotate", json={
            "fcm_token": "token-secret", "proof": "proof-secret"
        })
    assert response.status_code == 422
    assert response.json() == {"detail": "Dados invalidos."}
    assert "reason=request_schema" in caplog.text
    assert "-secret" not in caplog.text
    factory.assert_not_called()


@pytest.mark.parametrize("error,reason", [
    ("firebase_installation_id invalido", "fid_invalid_or_missing"),
    ("token-secret", "other_validation"),
])
def test_route_service_error_is_sanitized(error, reason, caplog):
    app = FastAPI()
    flow = MagicMock()
    flow.rotate.side_effect = ValueError(error)
    app.include_router(create_installation_router(flow_factory=lambda: flow))
    with TestClient(app) as client, caplog.at_level(logging.WARNING):
        response = client.post("/push/installations/rotate", json={
            "fcm_token": "token-secret", "challenge_id": "challenge-secret",
            "proof": "proof-secret", "installation_id": "installation-secret",
        })
    assert response.status_code == 422
    assert response.json() == {"detail": "Dados invalidos."}
    assert f"reason={reason}" in caplog.text
    assert "-secret" not in caplog.text


@pytest.mark.parametrize("error,expected_header", [
    (InstallationOwnerUnavailable("Vinculacao indisponivel."), "fresh-enrollment"),
    (ValueError("Vinculacao indisponivel."), None),
    (ValueError("Destino ja vinculado."), None),
])
def test_rotation_recovery_header_only_for_missing_owned_record(error, expected_header):
    app = FastAPI()
    flow = MagicMock()
    flow.rotate.side_effect = error
    app.include_router(create_installation_router(flow_factory=lambda: flow))
    with TestClient(app) as client:
        response = client.post("/push/installations/rotate", json={
            "fcm_token": "token-secret", "firebase_installation_id": "fid-secret",
            "challenge_id": "challenge-secret", "proof": "proof-secret",
            "installation_id": "installation-secret",
        })
    assert response.status_code == 422
    assert response.json() == {"detail": "Dados invalidos."}
    assert response.headers.get("X-CryptoRadar-Recovery") == expected_header


def test_recovery_header_never_sent_by_confirm():
    app = FastAPI()
    flow = MagicMock()
    flow.confirm.side_effect = InstallationOwnerUnavailable("Vinculacao indisponivel.")
    app.include_router(create_installation_router(flow_factory=lambda: flow))
    with TestClient(app) as client:
        response = client.post("/push/installations/confirm", json={
            "fcm_token": "token-secret", "challenge_id": "challenge-secret",
            "proof": "proof-secret",
        })
    assert response.status_code == 422
    assert "X-CryptoRadar-Recovery" not in response.headers
