from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from app.monitoring.individual_alert_history import PostgreSQLIndividualAlertHistory, FIELDS
from app.services.routes.individual_alert_history_router import create_individual_alert_history_router

BASE = '/monitoring/individual/device/alert-history'


@pytest.fixture
def setup():
    authorizer, store = MagicMock(), MagicMock()
    authorizer.authorize.return_value = 'owner'
    store.list_events.return_value = {'alerts': [], 'unread_count': 0, 'next_cursor': None}
    app = FastAPI()
    app.include_router(create_individual_alert_history_router(lambda: (authorizer, store)))
    return TestClient(app), authorizer, store


def test_list(setup):
    client, auth, store = setup
    r = client.get(BASE, headers={'Authorization': 'Bearer test'}, params={'kind': 'emergency', 'limit': 5, 'unread_only': 'true', 'uid': 'other'})
    assert r.status_code == 200 and r.headers['cache-control'] == 'no-store'
    auth.authorize.assert_called_once_with(authorization='Bearer test', installation_id='device')
    store.list_events.assert_called_once_with(uid='owner', limit=5, kind='emergency', unread_only=True, cursor_id=None)


@pytest.mark.parametrize('status', [401, 403])
def test_denied(setup, status):
    client, auth, store = setup
    auth.authorize.side_effect = HTTPException(status)
    assert client.get(BASE).status_code == status
    store.list_events.assert_not_called()


@pytest.mark.parametrize('params', [{'limit': 0}, {'limit': 101}, {'kind': 'bad'}, {'cursor': 'bad'}])
def test_filters(setup, params):
    client, _, store = setup
    assert client.get(BASE, params=params).status_code == 422
    store.list_events.assert_not_called()


@pytest.mark.parametrize('method,suffix,op', [('GET', '', 'get_event'), ('PUT', '/read', 'mark_read')])
def test_event(setup, method, suffix, op):
    client, _, store = setup
    event_id = uuid4()
    operation = getattr(store, op)
    operation.return_value = {'event_id': event_id}
    r = client.request(method, f'{BASE}/{event_id}{suffix}')
    assert r.status_code == 200 and r.json()['event_id'] == str(event_id)
    operation.assert_called_once_with(uid='owner', event_id=event_id)
    operation.return_value = None
    assert client.request(method, f'{BASE}/{event_id}{suffix}').status_code == 404


def test_failure_is_sanitized(setup):
    client, _, store = setup
    store.list_events.side_effect = RuntimeError('private database URL')
    r = client.get(BASE)
    assert r.status_code == 503 and 'private database' not in r.text


def test_disabled(monkeypatch):
    monkeypatch.delenv('CRYPTORADAR_INDIVIDUAL_ALERT_HISTORY_ENABLED', raising=False)
    app = FastAPI()
    app.include_router(create_individual_alert_history_router())
    assert TestClient(app).get(BASE).status_code == 503


def db():
    factory = MagicMock()
    cur = factory.return_value.__enter__.return_value.cursor.return_value.__enter__.return_value
    return PostgreSQLIndividualAlertHistory(database_url='db', scope_key='scope', connection_factory=factory), cur


@pytest.mark.parametrize('operation', ['get_event', 'mark_read'])
def test_sql_owner(operation):
    store, cur = db()
    cur.fetchone.return_value = None
    event_id = uuid4()
    assert getattr(store, operation)(uid='owner', event_id=event_id) is None
    sql, params = cur.execute.call_args.args
    assert 'scope_key = %s AND firebase_auth_uid = %s' in sql
    assert params == ('scope', 'owner', event_id)
    if operation == 'mark_read':
        assert 'COALESCE(read_at, NOW())' in sql


def test_page():
    store, cur = db()
    eid = uuid4()
    row = (eid,) + (None,) * (len(FIELDS)-1)
    cur.fetchall.return_value = [row, row]
    cur.fetchone.return_value = (2,)
    page = store.list_events(uid='owner', limit=1, kind='regular', unread_only=True)
    assert page['next_cursor'] == eid and page['unread_count'] == 2
    sql, params = cur.execute.call_args_list[1].args
    assert 'read_at IS NULL' in sql and params == ('scope', 'owner', 'regular', 2)


def test_foreign_cursor():
    store, cur = db()
    cur.fetchone.return_value = None
    with pytest.raises(HTTPException) as exc:
        store.list_events(uid='owner', limit=1, cursor_id=uuid4())
    assert exc.value.status_code == 404
    assert 'firebase_auth_uid = %s' in cur.execute.call_args.args[0]
