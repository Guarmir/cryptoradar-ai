from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest

from app.monitoring.individual_alert_event import IndividualAlertEvent
from app.monitoring.individual_alert_event_store import append_alert_event
from app.monitoring.individual_alert_policy import IndividualAlertSettings, evaluate_alert
from app.monitoring.individual_monitoring_intent import MonitoringIntent, interpret_observation
from app.monitoring.monitoring_observation import MonitoringObservation
from app.monitoring.monitoring_state import MonitoringState
from app.monitoring.monitoring_target import MonitoringTarget

NOW = datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


def fixture(intent='position', side='long', price=97.5):
    asset = SimpleNamespace(coin_id='uniswap', symbol='UNI', intent=intent, side=side)
    state = MonitoringState(target=MonitoringTarget(symbol='UNISWAP', coin_id='uniswap'))
    state = state.observe(MonitoringObservation('UNISWAP', 100, observed_at=NOW-timedelta(seconds=60)))
    state = state.observe(MonitoringObservation('UNISWAP', price, observed_at=NOW))
    interpretation = interpret_observation(state, MonitoringIntent(intent, side))
    settings = IndividualAlertSettings(15, True)
    decision = evaluate_alert(state=state, interpretation=interpretation, settings=settings, now=NOW)
    return dict(asset=asset, state=state, interpretation=interpretation, settings=settings, decision=decision)


@pytest.mark.parametrize('intent,side,price,kind,meaning,threshold', [
    ('position','long',97.5,'emergency','adverse_movement',2),
    ('position','short',102.5,'emergency','adverse_movement',2),
    ('position','short',99,'regular','favorable_movement',.5),
    ('opportunity',None,101,'regular','upward_movement',.5),
    ('opportunity',None,99,'regular','downward_movement',.5),
])
def test_snapshot_real_policy(intent, side, price, kind, meaning, threshold):
    e = IndividualAlertEvent.from_decision(**fixture(intent, side, price))
    assert isinstance(e.event_id, UUID)
    assert (e.coin_id,e.symbol,e.intent,e.position_side)==('uniswap','UNI',intent,side)
    assert (e.kind,e.interpretation,e.threshold_percent)==(kind,meaning,threshold)
    assert e.previous_price_usd == 100 and e.observed_price_usd == price
    assert e.change_percent == pytest.approx(price-100)
    assert e.observed_at == NOW and e.previous_observed_at == NOW-timedelta(seconds=60)
    assert e.alert_interval_minutes == 15 and e.source == 'coingecko'


@pytest.mark.parametrize('bad', ['identity','interpretation','timestamp','change','kind','settings','emergency_disabled'])
def test_reject_invalid_evidence(bad):
    args = fixture()
    if bad == 'identity': args['asset'].coin_id = 'bitcoin'
    if bad == 'interpretation': args['interpretation'] = 'favorable_movement'
    if bad == 'timestamp': args['decision'] = replace(args['decision'], observed_at=NOW-timedelta(seconds=1))
    if bad == 'change': args['decision'] = replace(args['decision'], change_percent=float('nan'))
    if bad == 'kind': args['decision'] = replace(args['decision'], kind='other')
    if bad == 'settings': args['settings'] = SimpleNamespace(interval_minutes=0, emergency_enabled=True)
    if bad == 'emergency_disabled': args['settings'] = IndividualAlertSettings(15, False)
    with pytest.raises(ValueError): IndividualAlertEvent.from_decision(**args)


def test_insert_uses_supplied_transaction_and_no_credentials():
    event = IndividualAlertEvent.from_decision(**fixture())
    cursor = Mock()
    assert append_alert_event(cursor, scope_key='watch', uid='account-a', event=event) == event.event_id
    sql, params = cursor.execute.call_args.args
    assert sql.count('%s') == len(params) == 18
    assert params[:5] == ('watch','account-a',event.event_id,'uniswap','UNI')
    assert 'ON CONFLICT' not in sql and 'COMMIT' not in sql
    assert 'fcm_token' not in sql and 'purchase_token' not in sql
    cursor.execute.assert_called_once()


@pytest.mark.parametrize('scope,uid', [('', 'a'), ('watch',''), ('watch','a'*129), (' watch','a')])
def test_invalid_identity_does_not_write(scope,uid):
    cursor = Mock()
    with pytest.raises(ValueError):
        append_alert_event(cursor,scope_key=scope,uid=uid,event=IndividualAlertEvent.from_decision(**fixture()))
    cursor.execute.assert_not_called()


def test_insert_error_propagates_for_caller_rollback():
    cursor=Mock()
    cursor.execute.side_effect=RuntimeError('insert failed')
    with pytest.raises(RuntimeError):
        append_alert_event(cursor,scope_key='watch',uid='a',event=IndividualAlertEvent.from_decision(**fixture()))
