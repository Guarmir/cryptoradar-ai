from datetime import datetime, timedelta, timezone
from hashlib import sha256
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from cryptography.fernet import Fernet

from app.billing.subscription_lifecycle import (
    ACK, PRODUCT, INITIAL_REFRESH_DELAY_SECONDS, SubscriptionLifecycle, eligible_snapshot, retain_token,
)

NOW = datetime(2026, 11, 26, tzinfo=timezone.utc)
TOKEN = 'private-test-token'
UID = 'test-uid'
DIGEST = sha256(TOKEN.encode()).hexdigest()


def snapshot(**changes):
    values = dict(obfuscated_account_id=sha256(UID.encode()).hexdigest(),
                  product_id=PRODUCT, linked_purchase_token=None, entitled_now=True,
                  state='SUBSCRIPTION_STATE_ACTIVE', acknowledgement_state=ACK,
                  expires_at=NOW + timedelta(days=1))
    values.update(changes)
    return SimpleNamespace(**values)


def test_valid_snapshot():
    assert eligible_snapshot(snapshot(), UID, NOW)


@pytest.mark.parametrize('changes', [
    {'obfuscated_account_id': 'wrong'}, {'product_id': 'wrong'},
    {'linked_purchase_token': 'previous'}, {'entitled_now': False},
    {'state': 'SUBSCRIPTION_STATE_EXPIRED'}, {'state': 'SUBSCRIPTION_STATE_ON_HOLD'},
    {'acknowledgement_state': 'ACKNOWLEDGEMENT_STATE_PENDING'}, {'expires_at': NOW},
    {'expires_at': NOW.replace(tzinfo=None)},
])
def test_ineligible_snapshot(changes):
    assert not eligible_snapshot(snapshot(**changes), UID, NOW)


def test_retain_encrypted_only():
    cipher = Fernet(Fernet.generate_key())
    cursor = Mock()
    cursor.fetchone.return_value = (DIGEST,)
    retain_token(cursor, scope='scope', package='pkg', uid=UID, token=TOKEN, cipher=cipher)
    sql, params = cursor.execute.call_args.args
    assert params[:4] == ('scope', 'pkg', DIGEST, UID)
    assert TOKEN not in repr(params)
    assert cipher.decrypt(params[4].encode()).decode() == TOKEN
    assert 'firebase_auth_uid = EXCLUDED.firebase_auth_uid' in sql


def test_new_grant_delays_first_refresh_until_acknowledgement_can_finish():
    cursor = Mock()
    cursor.fetchone.return_value = (DIGEST,)
    retain_token(cursor, scope='scope', package='pkg', uid=UID, token=TOKEN,
                 cipher=Fernet(Fernet.generate_key()))
    sql, params = cursor.execute.call_args.args
    assert 'encrypted_token, next_check_at)' in ' '.join(sql.split())
    assert "clock_timestamp()+(%s * INTERVAL '1 second')" in sql
    assert params[-1] == INITIAL_REFRESH_DELAY_SECONDS == 90
    assert 'installation_grants' not in sql
    assert 'valid_until' not in sql


def test_grant_retry_defers_due_refresh_but_preserves_later_schedule():
    cursor = Mock()
    cursor.fetchone.return_value = (DIGEST,)
    retain_token(cursor, scope='scope', package='pkg', uid=UID, token=TOKEN,
                 cipher=Fernet(Fernet.generate_key()))
    sql, params = cursor.execute.call_args.args
    assert 'next_check_at = GREATEST(r.next_check_at, EXCLUDED.next_check_at)' in sql
    assert 'WHERE r.firebase_auth_uid = EXCLUDED.firebase_auth_uid' in sql
    assert params[-1] == INITIAL_REFRESH_DELAY_SECONDS


def test_retain_wrong_owner_fails():
    cursor = Mock()
    cursor.fetchone.return_value = None
    with pytest.raises(ValueError):
        retain_token(cursor, scope='scope', package='pkg', uid=UID, token=TOKEN,
                     cipher=Fernet(Fernet.generate_key()))


def subject(*, verified=None, error=None, idle=False, wrong_hash=False, missing_subscription=False):
    cipher = Fernet(Fernet.generate_key())
    conn = Mock()
    cursor = conn.cursor.return_value = Mock()
    # Simple fake context manager (works with normal psycopg cursors).
    from unittest.mock import MagicMock
    cm = MagicMock()
    cm.__enter__.return_value = cursor
    conn.cursor.return_value = cm
    row = ('wrong' if wrong_hash else DIGEST, UID, cipher.encrypt(TOKEN.encode()).decode())
    cursor.fetchone.side_effect = [None if idle else row, None if missing_subscription else (DIGEST,)]
    verifier = Mock()
    verifier.verify.return_value = verified or snapshot()
    verifier.verify.side_effect = error
    service = SubscriptionLifecycle(database_url='fake', scope='scope', package='pkg',
        verifier=verifier, cipher=cipher, connection_factory=lambda _: conn, now_provider=lambda: NOW)
    return service, conn, cursor, verifier


def queries(cursor):
    return [call.args for call in cursor.execute.call_args_list]


def test_refresh_renews_bounded_grants():
    service, conn, cursor, verifier = subject()
    assert service.refresh_one() == 'renewed'
    verifier.verify.assert_called_once_with(TOKEN)
    calls = queries(cursor)
    assert 'SKIP LOCKED' in calls[0][0]
    assert 'verified_at=NOW()' in calls[1][0]
    assert "INTERVAL '15 minutes'" in calls[2][0]
    assert 'cryptoradar_push_installation_owners' in calls[2][0]
    assert calls[3][1][0] == 300
    assert TOKEN not in repr(calls)
    conn.commit.assert_called_once()
    conn.close.assert_called_once()


@pytest.mark.parametrize('changes', [{'entitled_now': False}, {'state': 'SUBSCRIPTION_STATE_EXPIRED'},
                                     {'obfuscated_account_id': 'other'}])
def test_negative_decision_revokes(changes):
    service, conn, cursor, _ = subject(verified=snapshot(**changes))
    assert service.refresh_one() == 'revoked'
    calls = queries(cursor)
    if changes.get('obfuscated_account_id') == 'other':
        assert 'LEAST(valid_until,NOW())' in calls[1][0]
        assert not any('UPDATE cryptoradar_google_play_subscriptions' in sql for sql, _ in calls)
    else:
        assert 'UPDATE cryptoradar_google_play_subscriptions' in calls[1][0]
        assert 'LEAST(valid_until,NOW())' in calls[2][0]
    conn.commit.assert_called_once()


def test_missing_subscription_revokes():
    service, _, cursor, _ = subject(missing_subscription=True)
    assert service.refresh_one() == 'revoked'
    assert 'LEAST(valid_until,NOW())' in queries(cursor)[2][0]


@pytest.mark.parametrize('options', [{'error': RuntimeError('network')}, {'wrong_hash': True}])
def test_failure_does_not_extend_access(options):
    service, conn, cursor, verifier = subject(**options)
    assert service.refresh_one() == 'retry'
    calls = queries(cursor)
    assert len(calls) == 2
    assert calls[1][1][0] == 60
    assert 'installation_grants' not in repr(calls)
    if options.get('wrong_hash'):
        verifier.verify.assert_not_called()
    conn.commit.assert_called_once()


def test_idle():
    service, conn, _, verifier = subject(idle=True)
    assert service.refresh_one() == 'idle'
    verifier.verify.assert_not_called()
    conn.commit.assert_called_once()


def test_db_error_rolls_back():
    service, conn, cursor, _ = subject()
    cursor.execute.side_effect = RuntimeError('database')
    with pytest.raises(RuntimeError):
        service.refresh_one()
    conn.rollback.assert_called_once()
    conn.close.assert_called_once()


def test_batch_stops_at_idle():
    service, *_ = subject()
    service.refresh_one = Mock(side_effect=['renewed', 'retry', 'revoked', 'idle'])
    assert service.run_batch() == {'renewed': 1, 'retry': 1, 'revoked': 1}


@pytest.mark.parametrize('changes', [
    {'state': 'SUBSCRIPTION_STATE_EXPIRED', 'expires_at': NOW},
    {'state': 'SUBSCRIPTION_STATE_ON_HOLD'},
    {'state': 'SUBSCRIPTION_STATE_PAUSED'},
    {'expires_at': NOW - timedelta(seconds=1)},
    {'acknowledgement_state': 'ACKNOWLEDGEMENT_STATE_PENDING'},
])
def test_negative_snapshot_updates_stored_status_and_revokes(changes):
    verified = snapshot(**changes)
    service, conn, cursor, _ = subject(verified=verified)
    assert service.refresh_one() == 'revoked'
    calls = queries(cursor)
    sql, params = calls[1]
    assert 'verified_at=NOW()' in sql
    assert params == (verified.state, verified.acknowledgement_state,
                      verified.expires_at, 'scope', 'pkg', DIGEST, UID, PRODUCT)
    assert 'LEAST(valid_until,NOW())' in calls[2][0]
    expected_delay = 15 if changes == {'expires_at': NOW - timedelta(seconds=1)} else 300
    assert calls[3][1][0] == expected_delay
    conn.commit.assert_called_once()


@pytest.mark.parametrize('changes', [
    {'linked_purchase_token': 'previous'},
    {'product_id': 'wrong'},
    {'obfuscated_account_id': 'wrong'},
    {'expires_at': NOW.replace(tzinfo=None)},
    {'acknowledgement_state': ''},
    {'state': ''},
])
def test_untrusted_snapshot_does_not_overwrite_stored_status(changes):
    service, conn, cursor, _ = subject(verified=snapshot(**changes))
    assert service.refresh_one() == 'revoked'
    calls = queries(cursor)
    assert len(calls) == 3
    assert not any('UPDATE cryptoradar_google_play_subscriptions' in sql for sql, _ in calls)
    assert 'LEAST(valid_until,NOW())' in calls[1][0]
    conn.commit.assert_called_once()


def test_negative_snapshot_missing_subscription_still_revokes():
    service, conn, cursor, _ = subject(
        verified=snapshot(state='SUBSCRIPTION_STATE_EXPIRED'), missing_subscription=True)
    assert service.refresh_one() == 'revoked'
    assert 'LEAST(valid_until,NOW())' in queries(cursor)[2][0]
    conn.commit.assert_called_once()


@pytest.mark.parametrize('relation_ok', [True, False])
def test_linked_refresh_requires_persisted_relation(monkeypatch, relation_ok):
    monkeypatch.setenv('GOOGLE_PLAY_LINKED_PURCHASES_ENABLED', 'true')
    service, conn, cursor, _ = subject(verified=snapshot(linked_purchase_token='previous-token'))
    row = cursor.fetchone.side_effect.__next__()
    cursor.fetchone.side_effect = [row, (relation_ok,), (DIGEST,)]
    assert service.refresh_one() == ('renewed' if relation_ok else 'revoked')
    calls = queries(cursor)
    assert 'old.superseded_by_token_hash' in calls[1][0]
    assert calls[1][1] == ('scope', sha256(b'previous-token').hexdigest(), DIGEST, UID, 'pkg', PRODUCT)
    assert 'previous-token' not in repr(calls)
    assert ('SET valid_until=LEAST(%s' if relation_ok else 'LEAST(valid_until,NOW())') in calls[3 if relation_ok else 2][0]
    conn.commit.assert_called_once()


@pytest.mark.parametrize('previous', ['', ' ', TOKEN])
def test_invalid_linked_refresh_never_renews(monkeypatch, previous):
    monkeypatch.setenv('GOOGLE_PLAY_LINKED_PURCHASES_ENABLED', 'true')
    service, _, cursor, _ = subject(verified=snapshot(linked_purchase_token=previous))
    assert service.refresh_one() == 'revoked'
    assert 'LEAST(valid_until,NOW())' in queries(cursor)[1][0]


def test_superseded_snapshot_cannot_extend_grant():
    service, _, cursor, _ = subject(missing_subscription=True)
    assert service.refresh_one() == 'revoked'
    assert 'superseded_by_token_hash IS NULL' in queries(cursor)[1][0]
    assert 'LEAST(valid_until,NOW())' in queries(cursor)[2][0]


def test_linked_refresh_disabled(monkeypatch):
    monkeypatch.setenv('GOOGLE_PLAY_LINKED_PURCHASES_ENABLED', 'false')
    service, _, cursor, _ = subject(verified=snapshot(linked_purchase_token='previous'))
    assert service.refresh_one() == 'revoked'
    assert 'LEAST(valid_until,NOW())' in queries(cursor)[1][0]


def test_linked_refresh_database_failure_rolls_back(monkeypatch):
    monkeypatch.setenv('GOOGLE_PLAY_LINKED_PURCHASES_ENABLED', 'true')
    service, conn, cursor, _ = subject(verified=snapshot(linked_purchase_token='previous'))
    cursor.execute.side_effect = [None, RuntimeError('database unavailable')]
    with pytest.raises(RuntimeError):
        service.refresh_one()
    assert 'installation_grants' not in repr(queries(cursor))
    conn.rollback.assert_called_once()
    conn.commit.assert_not_called()


@pytest.mark.parametrize('remaining,delay', [(193, 193), (1.5, 2), (0.1, 1), (600, 300)])
def test_refresh_schedules_at_validated_expiry_or_normal_interval(remaining, delay):
    expiry = NOW + timedelta(seconds=remaining)
    service, conn, cursor, _ = subject(verified=snapshot(expires_at=expiry))
    assert service.refresh_one() == 'renewed'
    calls = queries(cursor)
    assert calls[2][1][0] == expiry
    assert "LEAST(%s, NOW()+INTERVAL '15 minutes')" in calls[2][0]
    assert calls[3][1][0] == delay
    assert 'clock_timestamp()' in calls[3][0]
    conn.commit.assert_called_once()


@pytest.mark.parametrize('elapsed,ack,state,stored,delay', [
    (1, ACK, 'SUBSCRIPTION_STATE_ACTIVE', True, 15),
    (120, ACK, 'SUBSCRIPTION_STATE_ACTIVE', True, 15),
    (121, ACK, 'SUBSCRIPTION_STATE_ACTIVE', True, 300),
    (1, ACK, 'SUBSCRIPTION_STATE_EXPIRED', True, 300),
    (1, 'ACKNOWLEDGEMENT_STATE_PENDING', 'SUBSCRIPTION_STATE_ACTIVE', True, 300),
    (1, ACK, 'SUBSCRIPTION_STATE_ACTIVE', False, 300),
])
def test_renewal_transition_rechecks_without_extending_access(elapsed, ack, state, stored, delay):
    verified = snapshot(expires_at=NOW-timedelta(seconds=elapsed),
                        acknowledgement_state=ack, state=state)
    service, conn, cursor, _ = subject(verified=verified, missing_subscription=not stored)
    assert service.refresh_one() == 'revoked'
    calls = queries(cursor)
    assert 'LEAST(valid_until,NOW())' in calls[2][0]
    assert calls[3][1][0] == delay
    conn.commit.assert_called_once()
