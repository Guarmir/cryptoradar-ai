from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock, MagicMock, patch

import pytest
from app.monitoring.individual_alert_delivery import IndividualAlertDelivery, PostgreSQLIndividualAlertStore
from app.monitoring.individual_alert_policy import IndividualAlertSettings, IndividualAlertDecision
from app.monitoring.individual_monitoring_runtime import ActiveAsset
from app.push.push_device import PushDevice

NOW = datetime(2026, 12, 2, tzinfo=timezone.utc)
ASSET = ActiveAsset('account-a', 'bitcoin', 'BTC', 'position', 'long')
DEVICE = PushDevice('device-a', 'token-a')

@pytest.fixture
def flow():
    store, sender = Mock(), Mock()
    store.load_settings.return_value = (IndividualAlertSettings(), NOW, None)
    store.reserve_event.return_value = (DEVICE,)
    sender.send.return_value = SimpleNamespace(delivered=True)
    service = IndividualAlertDelivery(store=store, sender=sender, clock=lambda: NOW, history_enabled=True)
    state = SimpleNamespace(target=SimpleNamespace(coin_id='bitcoin'),
        previous_observation=SimpleNamespace(observed_at=NOW-timedelta(seconds=60),price=100),
        current_observation=SimpleNamespace(observed_at=NOW,price=97),
        price_change_since_previous_percent=-3)
    return service, store, sender, state

def test_event_before_push_and_opaque_identifier(flow):
    service, store, sender, state = flow
    def send(**kw):
        event = store.reserve_event.call_args.args[3]
        assert kw['message'].data == {'type':'individual_monitoring','priority':'emergency','event_id':str(event.event_id)}
        assert 'bitcoin' not in repr(kw['message'])
        return SimpleNamespace(delivered=True)
    sender.send.side_effect = send
    assert service.deliver(ASSET,state,'adverse_movement') == 1
    event = store.reserve_event.call_args.args[3]
    store.record_push_outcome.assert_called_once_with(ASSET,event,1)
    store.reserve.assert_not_called()

def test_failed_reservation_no_push(flow):
    service, store, sender, state = flow
    store.reserve_event.return_value = ()
    assert service.deliver(ASSET,state,'adverse_movement') == 0
    sender.send.assert_not_called()

def test_failed_insert_no_push(flow):
    service, store, sender, state = flow
    store.reserve_event.side_effect = RuntimeError('database')
    with pytest.raises(RuntimeError):
        service.deliver(ASSET,state,'adverse_movement')
    sender.send.assert_not_called()

def test_failed_push_keeps_event(flow):
    service, store, sender, state = flow
    sender.send.side_effect = RuntimeError('push')
    assert service.deliver(ASSET,state,'adverse_movement') == 0
    store.record_push_outcome.assert_called_once_with(ASSET,store.reserve_event.call_args.args[3],0)

def test_failed_outcome_does_not_repeat_push(flow):
    service, store, sender, state = flow
    store.record_push_outcome.side_effect = RuntimeError('database')
    assert service.deliver(ASSET,state,'adverse_movement') == 1
    sender.send.assert_called_once()

@pytest.fixture
def db():
    conn = MagicMock()
    cur = conn.__enter__.return_value.cursor.return_value.__enter__.return_value
    access = SimpleNamespace(reader=SimpleNamespace(url='db'),config=SimpleNamespace())
    store = PostgreSQLIndividualAlertStore(access=access,scope_key='watch',connection_factory=lambda _:conn)
    store._recipients = Mock(return_value=(DEVICE,))
    store._reserve = Mock(return_value=True)
    return store, conn, cur

def test_same_transaction(db):
    store, conn, cur = db
    event = Mock()
    settings = IndividualAlertSettings()
    decision = IndividualAlertDecision('emergency',-3,NOW)
    with patch('app.monitoring.individual_alert_delivery.append_alert_event') as append:
        assert store.reserve_event(ASSET,settings,decision,event) == (DEVICE,)
        store._recipients.assert_called_once_with(cur,ASSET)
        store._reserve.assert_called_once_with(cur,ASSET,settings,decision)
        append.assert_called_once_with(cur,scope_key='watch',uid='account-a',event=event)
    conn.__exit__.assert_called_once_with(None,None,None)

def test_insert_failure_exits_transaction_with_error(db):
    store, conn, cur = db
    with patch('app.monitoring.individual_alert_delivery.append_alert_event',side_effect=RuntimeError('insert')):
        with pytest.raises(RuntimeError):
            store.reserve_event(ASSET,IndividualAlertSettings(),IndividualAlertDecision('emergency',-3,NOW),Mock())
    assert conn.__exit__.call_args.args[0] is RuntimeError

def test_no_recipients_no_write(db):
    store, conn, cur = db
    store._recipients.return_value = ()
    with patch('app.monitoring.individual_alert_delivery.append_alert_event') as append:
        assert store.reserve_event(ASSET,IndividualAlertSettings(),IndividualAlertDecision('emergency',-3,NOW),Mock()) == ()
        store._reserve.assert_not_called()
        append.assert_not_called()


def test_invalid_recipients_do_not_reserve_or_write_history(db):
    store, conn, cur = db
    store._recipients.return_value = (PushDevice('off', 'token-off', enabled=False),)
    with patch('app.monitoring.individual_alert_delivery.append_alert_event') as append:
        assert store.reserve_event(ASSET, IndividualAlertSettings(),
            IndividualAlertDecision('emergency', -3, NOW), Mock()) == ()
    store._reserve.assert_not_called()
    append.assert_not_called()


def test_reservation_deduplicates_enabled_destinations(db):
    store, conn, cur = db
    store._recipients.return_value = (PushDevice('off', 'token-a', enabled=False),
                                     DEVICE, PushDevice('alias', 'token-a'))
    with patch('app.monitoring.individual_alert_delivery.append_alert_event') as append:
        assert store.reserve_event(ASSET, IndividualAlertSettings(),
            IndividualAlertDecision('emergency', -3, NOW), Mock()) == (DEVICE,)
    store._reserve.assert_called_once()
    append.assert_called_once()


def test_history_records_only_accepted_pushes_and_logs_rejection(flow, caplog):
    service, store, sender, state = flow
    store.reserve_event.return_value = (DEVICE, PushDevice('alias', 'token-a'),
                                         PushDevice('other', 'token-b'))
    sender.send.side_effect = [SimpleNamespace(delivered=False, invalid_token=True),
                               SimpleNamespace(delivered=True)]
    assert service.deliver(ASSET, state, 'adverse_movement') == 1
    assert sender.send.call_count == 2
    event = store.reserve_event.call_args.args[3]
    store.record_push_outcome.assert_called_once_with(ASSET, event, 1)
    assert 'reason=invalid_destination failed=1 accepted=1' in caplog.text
    assert 'token-a' not in caplog.text
