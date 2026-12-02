"""Regression for Neon pooled connections: no unsupported startup options."""
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock, Mock
import sys

import pytest

from app.monitoring.individual_monitoring_runtime import ActiveWatchlistReader, ActiveAsset
from app.monitoring.individual_alert_delivery import PostgreSQLIndividualAlertStore
from app.monitoring.individual_alert_policy import IndividualAlertSettings


@pytest.fixture
def pooled_db(monkeypatch):
    cursor = MagicMock()
    cursor.__enter__.return_value = cursor
    cursor.fetchall.return_value = []
    cursor.fetchone.return_value = None
    connection = MagicMock()
    connection.__enter__.return_value = connection
    connection.cursor.return_value = cursor
    connect = Mock(return_value=connection)
    monkeypatch.setitem(sys.modules, 'psycopg', SimpleNamespace(connect=connect))
    monkeypatch.setenv('CRYPTORADAR_REVIEW_ACCESS_ENABLED', 'true')
    monkeypatch.setenv('CRYPTORADAR_REVIEW_UID', 'review')
    access = SimpleNamespace(
        reader=SimpleNamespace(url='postgresql://fake-pooler/db', push_scope='push',
                               subscription_scope='billing', package='pkg'),
        config=SimpleNamespace(
            free=SimpleNamespace(monitored_asset_limit=1, automatic_market_alerts=False),
            pro=SimpleNamespace(monitored_asset_limit=10, automatic_market_alerts=True)))
    return access, connect, cursor, connection


def assert_pooled_transaction(db):
    access, connect, cursor, _ = db
    connect.assert_called_once_with(access.reader.url, connect_timeout=10)
    calls = cursor.execute.call_args_list
    assert len(calls) == 2
    assert calls[0].args == ("SET LOCAL statement_timeout = '10s'",)
    sql, params = calls[1].args
    assert sql.count('%s') == len(params)


def test_watchlist_pooler_timeout(pooled_db):
    access, _, _, connection = pooled_db
    assert ActiveWatchlistReader(access=access, scope_key='access').load_active() == ()
    assert_pooled_transaction(pooled_db)
    connection.close.assert_called_once()


@pytest.mark.parametrize('operation', ['settings', 'recipients', 'reserve'])
def test_alert_store_pooler_timeout(pooled_db, operation):
    access, _, _, _ = pooled_db
    store = PostgreSQLIndividualAlertStore(access=access, scope_key='access')
    asset = ActiveAsset('review', 'bitcoin', 'BTC')
    if operation == 'settings':
        assert store.load_settings(asset) is None
    elif operation == 'recipients':
        assert store.recipients(asset) == ()
    else:
        settings = IndividualAlertSettings(30, True)
        decision = SimpleNamespace(kind='regular', observed_at=datetime.now(timezone.utc))
        assert store.reserve(asset, settings, decision) is False
    assert_pooled_transaction(pooled_db)
