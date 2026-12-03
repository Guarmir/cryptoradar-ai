from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from app.billing.subscription_installation_access import InstallationGrantReader
from app.monitoring.individual_monitoring_runtime import ActiveAsset, ActiveWatchlistReader
from app.monitoring.individual_alert_delivery import PostgreSQLIndividualAlertStore


@pytest.mark.parametrize('review', [False, True])
def test_replacement_filter_on_all_access_paths(monkeypatch, review):
    monkeypatch.setenv('CRYPTORADAR_REVIEW_ACCESS_ENABLED', str(review).lower())
    monkeypatch.setenv('CRYPTORADAR_REVIEW_UID', 'uid')
    conn = MagicMock()
    reader = InstallationGrantReader(database_url='db', push_scope='push',
        subscription_scope='billing', package_name='package', connection_factory=lambda _: conn)
    config = SimpleNamespace(
        free=SimpleNamespace(monitored_asset_limit=1, automatic_market_alerts=False),
        pro=SimpleNamespace(monitored_asset_limit=10, automatic_market_alerts=True))
    access = SimpleNamespace(reader=reader, config=config)
    cursor = conn.cursor.return_value
    cursor.fetchone.return_value = (False,)
    assert reader.has_access(installation_id='installation', uid='uid') is False
    sql, params = cursor.execute.call_args.args
    assert 'AND s.superseded_by_token_hash IS NULL' in sql
    assert sql.count('%s') == len(params)
    cursor.fetchone.return_value = (False,)
    assert reader.has_access(installation_id='installation', uid='uid', purchase_token='token') is False
    sql, params = cursor.execute.call_args.args
    assert 'AND s.superseded_by_token_hash IS NULL' in sql
    assert 'OR EXISTS' not in sql
    assert sql.count('%s') == len(params)
    cur = conn.cursor.return_value.__enter__.return_value
    cur.fetchall.return_value = []
    assert ActiveWatchlistReader(access=access, scope_key='scope',
        connection_factory=lambda _: conn).load_active() == ()
    sql, params = cur.execute.call_args.args
    assert 'AND s.superseded_by_token_hash IS NULL' in sql
    assert sql.count('%s') == len(params)
    store = PostgreSQLIndividualAlertStore(access=access, scope_key='scope',
        connection_factory=lambda _: conn)
    assert store._recipients(cur, ActiveAsset('uid', 'bitcoin', 'BTC')) == ()
    sql, params = cur.execute.call_args.args
    assert 'AND s.superseded_by_token_hash IS NULL' in sql
    assert sql.count('%s') == len(params)
