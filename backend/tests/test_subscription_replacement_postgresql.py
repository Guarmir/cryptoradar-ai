"""Opt-in integration tests against the dedicated Neon test database only."""
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from threading import Barrier
from uuid import uuid4

import pytest
from app.billing.postgresql_google_play_subscription_store import (
    PostgreSQLGooglePlaySubscriptionStore, PurchaseTokenAlreadyClaimedError,
)
from app.billing.subscription_installation_access import InstallationGrantReader


def digest(token):
    return sha256(token.encode()).hexdigest()


@pytest.fixture
def db(monkeypatch):
    url = os.getenv('CRYPTORADAR_DELETION_TEST_DATABASE_URL')
    if not url:
        pytest.skip('Dedicated test database not configured')
    import psycopg
    def connect(_=None):
        conn = psycopg.connect(url, connect_timeout=15)
        try:
            if conn.info.host not in (
                'ep-plain-fog-acdv3mqc.sa-east-1.aws.neon.tech',
                'ep-plain-fog-acdv3mqc-pooler.sa-east-1.aws.neon.tech',
            ) or conn.info.dbname != 'cryptoradar_deletion_test':
                raise RuntimeError('Unsafe database; test blocked')
            conn.execute('SET search_path TO public')
            conn.execute("SET statement_timeout TO '30s'")
            conn.commit()
            return conn
        except Exception:
            conn.close()
            raise
    scope = 'billing-test-' + uuid4().hex
    uid = scope + '-uid'
    package = 'com.cryptoradar.app'
    monkeypatch.setenv('CRYPTORADAR_REVIEW_ACCESS_ENABLED', 'false')
    store = PostgreSQLGooglePlaySubscriptionStore(database_url=url, scope_key=scope, connection_factory=connect)
    def save(token, owner=uid, previous=None):
        store.save_verified(purchase_token=token, firebase_auth_uid=owner,
            package_name=package, product_id='cryptoradar_pro_monthly',
            subscription_state='SUBSCRIPTION_STATE_ACTIVE',
            acknowledgement_state='ACKNOWLEDGEMENT_STATE_ACKNOWLEDGED',
            expires_at=datetime.now(timezone.utc)+timedelta(days=1), previous_purchase_token=previous)
    try:
        yield connect, scope, uid, package, store, save
    finally:
        with connect() as conn:
            conn.execute('DELETE FROM cryptoradar_subscription_refresh_tokens WHERE subscription_scope=%s', (scope,))
            conn.execute('DELETE FROM cryptoradar_subscription_installation_grants WHERE subscription_scope=%s AND push_scope=%s', (scope,scope))
            conn.execute('DELETE FROM cryptoradar_push_devices WHERE scope_key=%s', (scope,))
            conn.execute('DELETE FROM cryptoradar_google_play_subscriptions WHERE scope_key=%s', (scope,))


def test_real_replacement_revokes_previous_grant_and_refresh(db):
    connect, scope, uid, package, store, save = db
    old, new = scope+'-old', scope+'-new'
    save(old)
    with connect() as conn:
        conn.execute('INSERT INTO cryptoradar_push_devices (scope_key, installation_id, fcm_token) VALUES (%s,%s,%s)', (scope,'device',scope+'-fcm'))
        conn.execute('INSERT INTO cryptoradar_push_installation_owners (scope_key, installation_id, firebase_auth_uid) VALUES (%s,%s,%s)', (scope,'device',uid))
        conn.execute("INSERT INTO cryptoradar_subscription_installation_grants VALUES (%s,%s,%s,%s,%s,NOW()+INTERVAL '15 minutes')", (scope,'device',uid,scope,digest(old)))
        from cryptography.fernet import Fernet
        encrypted = Fernet(Fernet.generate_key()).encrypt(old.encode()).decode()
        conn.execute('INSERT INTO cryptoradar_subscription_refresh_tokens (subscription_scope,package_name,purchase_token_hash,firebase_auth_uid,encrypted_token) VALUES (%s,%s,%s,%s,%s)', (scope,package,digest(old),uid,encrypted))
    reader = InstallationGrantReader(database_url='test',push_scope=scope,subscription_scope=scope,package_name=package,connection_factory=connect)
    assert reader.has_access(installation_id='device',uid=uid)
    save(new, previous=old)
    assert store.load_by_token(old) is None
    assert store.load_by_token(new).firebase_auth_uid == uid
    assert store.has_verified_replacement(purchase_token=new,previous_purchase_token=old,firebase_auth_uid=uid,product_id='cryptoradar_pro_monthly')
    assert not reader.has_access(installation_id='device',uid=uid)
    with connect() as conn:
        assert conn.execute('SELECT valid_until <= NOW() FROM cryptoradar_subscription_installation_grants WHERE push_scope=%s AND installation_id=%s',(scope,'device')).fetchone() == (True,)
        assert conn.execute('SELECT count(*) FROM cryptoradar_subscription_refresh_tokens WHERE subscription_scope=%s',(scope,)).fetchone() == (0,)
    save(new,previous=old)  # idempotent retry
    with pytest.raises(PurchaseTokenAlreadyClaimedError):
        save(old)


def test_real_other_owner_rejected(db):
    _, scope, uid, _, store, save = db
    old,new = scope+'-old',scope+'-new'
    save(old)
    with pytest.raises(PurchaseTokenAlreadyClaimedError):
        save(new, owner=uid+'-other', previous=old)
    assert store.load_by_token(old).firebase_auth_uid == uid
    assert store.load_by_token(new) is None


def test_real_concurrent_replacements_have_one_winner(db):
    _, scope, uid, _, store, save = db
    old = scope+'-old'
    save(old)
    barrier = Barrier(2, timeout=15)
    def attempt(token):
        barrier.wait()
        try:
            save(token, previous=old)
            return token, True
        except PurchaseTokenAlreadyClaimedError:
            return token, False
    with ThreadPoolExecutor(max_workers=2) as executor:
        results = list(executor.map(attempt, [scope+'-new-a',scope+'-new-b']))
    assert sum(success for _,success in results) == 1
    for token, success in results:
        assert (store.load_by_token(token) is not None) == success
        assert store.has_verified_replacement(purchase_token=token,previous_purchase_token=old,firebase_auth_uid=uid,product_id='cryptoradar_pro_monthly') == success
    assert store.load_by_token(old) is None
