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


def test_invalid_destination_is_quarantined_without_losing_history(flow, caplog):
    service, store, sender, state = flow
    sender.send.return_value = SimpleNamespace(delivered=False, invalid_token=True,
                                               error_code='invalid_destination')
    assert service.deliver(ASSET, state, 'adverse_movement') == 0
    store.mark_invalid_destination.assert_called_once_with(DEVICE)
    store.record_push_outcome.assert_called_once_with(
        ASSET, store.reserve_event.call_args.args[3], 0)
    assert 'token-a' not in caplog.text


@pytest.mark.parametrize('result', [
    SimpleNamespace(delivered=False, invalid_token=False, error_code='firebase_send_error'),
    SimpleNamespace(delivered=False, invalid_token=True, error_code='missing_destination'),
    SimpleNamespace(delivered=False, invalid_token=False, error_code='invalid_destination'),
])
def test_nonpermanent_or_unconfirmed_failure_does_not_quarantine(flow, result):
    service, store, sender, state = flow
    sender.send.return_value = result
    assert service.deliver(ASSET, state, 'adverse_movement') == 0
    store.mark_invalid_destination.assert_not_called()


def test_quarantined_destination_keeps_history_but_is_not_sent(flow):
    service, store, sender, state = flow
    rejected = PushDevice('device-a', 'token-a', token_rejected=True)
    store.reserve_event.return_value = (rejected,)
    assert rejected.enabled and rejected.can_receive_push
    assert service.deliver(ASSET, state, 'adverse_movement') == 0
    sender.send.assert_not_called()
    store.reserve_event.assert_called_once()
    store.record_push_outcome.assert_called_once_with(
        ASSET, store.reserve_event.call_args.args[3], 0)


def test_quarantine_does_not_block_other_destination_or_new_token(flow):
    service, store, sender, state = flow
    rejected = PushDevice('device-a', 'token-a', token_rejected=True)
    other = PushDevice('device-b', 'token-b')
    store.reserve_event.return_value = (rejected, other)
    assert service.deliver(ASSET, state, 'adverse_movement') == 1
    assert sender.send.call_args.kwargs['device'] == other
    new = PushDevice('device-a', 'token-new')
    store.reserve_event.return_value = (new,)
    assert service.deliver(ASSET, state, 'adverse_movement') == 1
    assert sender.send.call_args.kwargs['device'] == new


def test_quarantine_write_failure_does_not_block_other_destination(flow, caplog):
    service, store, sender, state = flow
    other = PushDevice('device-b', 'token-b')
    store.reserve_event.return_value = (DEVICE, other)
    sender.send.side_effect = (
        SimpleNamespace(delivered=False, invalid_token=True, error_code='invalid_destination'),
        SimpleNamespace(delivered=True),
    )
    store.mark_invalid_destination.side_effect = RuntimeError('private token-a')
    assert service.deliver(ASSET, state, 'adverse_movement') == 1
    assert 'invalidation unavailable' in caplog.text
    assert 'token-a' not in caplog.text
    store.record_push_outcome.assert_called_once_with(
        ASSET, store.reserve_event.call_args.args[3], 1)


def test_quarantine_sql_compares_attempted_token_and_push_scope(db):
    store, conn, cur = db
    store.reader.push_scope = 'push'
    store.mark_invalid_destination(DEVICE)
    sql, params = cur.execute.call_args.args
    assert 'SET rejected_fcm_token_hash' in sql
    assert 'WHERE scope_key = %s AND installation_id = %s' in sql
    assert 'AND fcm_token = %s' in sql
    assert 'IS DISTINCT FROM' in sql
    assert 'enabled' not in sql
    assert params == ('push', 'device-a', 'token-a')
    conn.__exit__.assert_called_once_with(None, None, None)


def test_recipients_returns_rejection_status_without_removing_authorization(db):
    store, _, cur = db
    store.reader.push_scope = 'push'
    store.reader.subscription_scope = 'sub'
    store.reader.package = 'pkg'
    store.config.pro = SimpleNamespace(automatic_market_alerts=True, monitored_asset_limit=10)
    store.config.free = SimpleNamespace(automatic_market_alerts=False, monitored_asset_limit=1)
    cur.fetchall.return_value = [('device-a', 'token-a', 'android', True, None, True)]
    # Use real method: fixture mocks _recipients for reservation tests.
    with patch('app.billing.subscription_installation_access.review_uid', return_value=None):
        devices = PostgreSQLIndividualAlertStore._recipients(store, cur, ASSET)
    assert devices == (PushDevice('device-a', 'token-a', token_rejected=True),)
    sql, params = cur.execute.call_args.args
    assert "COALESCE(d.rejected_fcm_token_hash =" in sql
    assert "sha256(convert_to(d.fcm_token, 'UTF8'))" in sql
    assert 'firebase_installation_id, token_rejected' in sql
    assert 'd.enabled' in sql and 'g.valid_until > NOW()' in sql
    assert params == ('watch', 'account-a', 'sub', 'pkg', 'push', 'account-a',
                      'bitcoin', 'position', 'long', True, 10, False, 1)
