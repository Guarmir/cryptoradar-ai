"""Opt-in integration tests; never use the production database URL."""
import os
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import pytest

from app.account.deletion_inventory import inventory
from app.account.deletion_service import execute_account_deletion
from app.account.deletion_store import DeletionBlocked, purge_expired_alert_events


@pytest.fixture
def db():
    url = os.getenv('CRYPTORADAR_DELETION_TEST_DATABASE_URL')
    if not url:
        pytest.skip('Dedicated deletion test database not configured')
    import psycopg
    from psycopg import sql
    with psycopg.connect(url, autocommit=True) as conn:
        if conn.execute('SELECT current_database()').fetchone()[0] != 'cryptoradar_deletion_test':
            pytest.fail('Only cryptoradar_deletion_test is allowed')
        schema = sql.Identifier('deletion_test_' + uuid4().hex)
        conn.execute(sql.SQL('CREATE SCHEMA {}').format(schema))
        try:
            conn.execute(sql.SQL('SET search_path TO {}, pg_catalog').format(schema))
            root = Path(__file__).resolve().parents[1] / 'migrations'
            for prefix in ('002', '003', '004', '013', '014', '015', '016', '017', '018', '019', '020', '021', '022', '023', '024', '025'):
                paths = list(root.glob(prefix + '_*.sql'))
                assert len(paths) == 1, prefix
                conn.execute(paths[0].read_text(encoding='utf-8-sig'))
            conn.autocommit = False
            yield conn
        finally:
            conn.rollback()
            conn.autocommit = True
            conn.execute('RESET search_path')
            conn.execute(sql.SQL('DROP SCHEMA {} CASCADE').format(schema))


def seed(db, uid, device, commercial=False):
    db.execute("INSERT INTO cryptoradar_push_devices (scope_key, installation_id, fcm_token) VALUES ('test', %s, %s)", (device, 'token-' + device))
    db.execute("INSERT INTO cryptoradar_push_installation_owners (scope_key, installation_id, firebase_auth_uid) VALUES ('test', %s, %s)", (device, uid))
    db.execute("INSERT INTO cryptoradar_push_notification_preferences (scope_key, installation_id) VALUES ('test', %s)", (device,))
    db.execute("INSERT INTO cryptoradar_access_plans (scope_key, installation_id, plan) VALUES ('test', %s, 'free')", (device,))
    db.execute("INSERT INTO cryptoradar_individual_monitoring_assets (scope_key, firebase_auth_uid, coin_id, symbol) VALUES ('test', %s, 'bitcoin', 'BTC')", (uid,))
    db.execute("INSERT INTO cryptoradar_fcm_possession_challenges VALUES ('test', %s, %s, 'destination', 'proof', NOW() + INTERVAL '5 minutes')", (device, uid))
    db.execute("INSERT INTO cryptoradar_fcm_enrollment_limits VALUES ('test', %s, NOW() + INTERVAL '1 minute', 1)", ('issue:uid:' + sha256(uid.encode()).hexdigest(),))
    if commercial:
        digest = sha256(uid.encode()).hexdigest()
        db.execute("INSERT INTO cryptoradar_google_play_subscriptions (scope_key, purchase_token_hash, firebase_auth_uid, package_name, product_id, subscription_state, acknowledgement_state, expires_at) VALUES ('test', %s, %s, 'test.package', 'test.product', 'ACTIVE', 'ACKNOWLEDGED', NOW() + INTERVAL '1 day')", (digest, uid))
        db.execute("INSERT INTO cryptoradar_subscription_installation_grants VALUES ('test', %s, %s, 'test', %s, NOW() + INTERVAL '1 day')", (device, uid, digest))
        db.execute("INSERT INTO cryptoradar_subscription_refresh_tokens (subscription_scope, package_name, purchase_token_hash, firebase_auth_uid, encrypted_token) VALUES ('test', 'test.package', %s, %s, 'synthetic')", (digest, uid))
    for scope in ('test', 'other-scope'):
        db.execute("""INSERT INTO cryptoradar_individual_alert_events
            (scope_key, firebase_auth_uid, event_id, coin_id, symbol, intent, kind,
             interpretation, previous_price_usd, observed_price_usd, change_percent,
             previous_observed_at, observed_at, threshold_percent, alert_interval_minutes,
             emergency_alert_enabled, source)
            VALUES (%s, %s, %s, 'bitcoin', 'BTC', 'opportunity', 'regular',
                    'upward_movement', 100, 101, 1, NOW() - INTERVAL '1 minute', NOW(),
                    0.5, 30, TRUE, 'coingecko')""", (scope, uid, uuid4()))
    db.commit()


def execute(db, identity, commercial=False):
    opts = dict(commercial_review_confirmed=True, retain_until=datetime.now(timezone.utc) + timedelta(days=2)) if commercial else {}
    return execute_account_deletion(db, identity, 'test-A', confirmation='test-A', identity_confirmed=True, maintenance_confirmed=True, backup_confirmed=True, **opts)


@pytest.mark.parametrize('commercial', [False, True])
def test_real_postgresql_deletion(db, commercial):
    seed(db, 'test-A', 'device-A', commercial)
    seed(db, 'test-B', 'device-B', commercial)
    other = inventory(db, 'test-B')
    assert other['individual_alert_events'] == 2
    assert inventory(db, 'test-A')['individual_alert_events'] == 2
    identity = Mock()  # Real PostgreSQL; Firebase deliberately simulated.
    execute(db, identity, commercial)
    assert not any(inventory(db, 'test-A').values())
    assert inventory(db, 'test-B') == other
    # Expiry removes only old events; the other scope's recent history survives.
    db.execute("UPDATE cryptoradar_individual_alert_events SET created_at = NOW() - INTERVAL '91 days' WHERE firebase_auth_uid = 'test-B' AND scope_key = 'other-scope'")
    db.commit()
    assert purge_expired_alert_events(db, confirmation='PURGE_EXPIRED_ALERT_EVENTS', maintenance_confirmed=True) == 1
    assert inventory(db, 'test-B')['individual_alert_events'] == 1
    identity.disable_and_revoke.assert_called_once_with('test-A')
    identity.delete_and_verify.assert_called_once_with('test-A')
    assert db.execute("SELECT count(*) FROM cryptoradar_push_devices WHERE installation_id='device-A'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM cryptoradar_access_plans WHERE installation_id='device-A'").fetchone()[0] == 0
    assert db.execute("SELECT count(*) FROM cryptoradar_push_notification_preferences WHERE installation_id='device-A'").fetchone()[0] == 0
    assert db.execute('SELECT count(*) FROM cryptoradar_deleted_purchase_claims').fetchone()[0] == int(commercial)
    if commercial:
        import psycopg
        digest = sha256(b'test-A').hexdigest()
        with pytest.raises(psycopg.errors.CheckViolation):
            db.execute("INSERT INTO cryptoradar_google_play_subscriptions (scope_key, purchase_token_hash, firebase_auth_uid, package_name, product_id, subscription_state, acknowledgement_state, expires_at) VALUES ('test', %s, 'test-C', 'test.package', 'test.product', 'ACTIVE', 'ACKNOWLEDGED', NOW() + INTERVAL '1 day')", (digest,))
    db.rollback()


def test_real_postgresql_commercial_guard(db):
    seed(db, 'test-A', 'device-A', True)
    before = inventory(db, 'test-A')
    identity = Mock()
    with pytest.raises(DeletionBlocked):
        execute(db, identity)
    assert inventory(db, 'test-A') == before
    identity.disable_and_revoke.assert_not_called()
