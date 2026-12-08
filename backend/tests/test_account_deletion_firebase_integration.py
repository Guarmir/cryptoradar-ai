"""Explicit opt-in: real Firebase test project and disposable PostgreSQL schema."""
import os
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

import pytest

from app.account.deletion_inventory import inventory
from app.account.deletion_service import FirebaseDeletionIdentity, execute_account_deletion
from test_account_deletion_postgresql import db, seed

PROJECT = 'cryptoradar-deletion-test'


@pytest.fixture
def isolated_identity():
    if os.getenv('CRYPTORADAR_RUN_DELETION_E2E') != '1':
        pytest.skip('Explicit integration opt-in required')
    import firebase_admin
    from firebase_admin import auth, credentials
    path = os.getenv('GOOGLE_APPLICATION_CREDENTIALS', '')
    if not path or not Path(path).is_file():
        pytest.fail('Test credential unavailable')
    credential = credentials.Certificate(path)
    if credential.project_id != PROJECT:
        pytest.fail('Only isolated Firebase project is allowed')
    url = os.getenv('CRYPTORADAR_DELETION_TEST_DATABASE_URL', '')
    if not url or url == os.getenv('CRYPTORADAR_DATABASE_URL'):
        pytest.fail('Dedicated test database required')
    app = firebase_admin.initialize_app(credential, {'projectId': PROJECT}, name='deletion-e2e-' + uuid4().hex)
    uid = 'deletion-e2e-' + uuid4().hex
    created = False
    try:
        identity = FirebaseDeletionIdentity(app=app, expected_project_id=PROJECT)
        auth.create_user(uid=uid, app=app)
        created = True
        yield identity, uid, auth, app
    finally:
        try:
            if created:
                try:
                    auth.delete_user(uid, app=app)
                except auth.UserNotFoundError:
                    pass
        finally:
            firebase_admin.delete_app(app)


def test_real_postgresql_and_firebase_deletion(isolated_identity, db):
    identity, uid, auth, app = isolated_identity
    other_uid = 'preserved-' + uuid4().hex
    device = 'device-' + uuid4().hex
    seed(db, uid, device, commercial=True)
    seed(db, other_uid, 'device-' + uuid4().hex, commercial=False)
    before = inventory(db, uid)
    other = inventory(db, other_uid)
    assert before['individual_alert_events'] == 2
    assert before['google_play_subscriptions'] == 1
    assert not auth.get_user(uid, app=app).disabled
    # Synthetic fixtures only: these flags exercise the service contract;
    # they are not evidence of production backup, identity or maintenance.
    execute_account_deletion(
        db, identity, uid, confirmation=uid,
        identity_confirmed=True, maintenance_confirmed=True,
        backup_confirmed=True, commercial_review_confirmed=True,
        retain_until=datetime.now(timezone.utc) + timedelta(days=2),
    )
    assert not any(inventory(db, uid).values())
    assert inventory(db, other_uid) == other
    assert db.execute('SELECT count(*) FROM cryptoradar_push_devices WHERE installation_id=%s', (device,)).fetchone()[0] == 0
    assert db.execute('SELECT count(*) FROM cryptoradar_deleted_purchase_claims WHERE purchase_token_hash=%s', (sha256(uid.encode()).hexdigest(),)).fetchone()[0] == 1
    with pytest.raises(auth.UserNotFoundError):
        auth.get_user(uid, app=app)
