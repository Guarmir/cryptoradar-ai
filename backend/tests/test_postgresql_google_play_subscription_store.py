"""Testes offline do armazenamento: sem banco ou compra reais."""

from datetime import datetime, timezone
from hashlib import sha256

import pytest

from app.billing.postgresql_google_play_subscription_store import (
    PostgreSQLGooglePlaySubscriptionStore,
    PurchaseTokenAlreadyClaimedError,
    StoredGooglePlaySubscription,
)


class FakeCursor:
    def __init__(self, rows):
        self.rows = iter(rows)
        self.statements = []
        self.closed = False

    def execute(self, sql, params):
        self.statements.append((sql, params))

    def fetchone(self):
        return next(self.rows, None)

    def close(self):
        self.closed = True


class FakeConnection:
    def __init__(self, rows):
        self.cursor_instance = FakeCursor(rows)
        self.commits = 0
        self.rollbacks = 0
        self.closed = False

    def cursor(self):
        return self.cursor_instance

    def commit(self):
        self.commits += 1

    def rollback(self):
        self.rollbacks += 1

    def close(self):
        self.closed = True


def store(connection):
    return PostgreSQLGooglePlaySubscriptionStore(
        database_url="postgresql://example", scope_key="crypto",
        connection_factory=lambda _: connection,
    )


def save(s, **overrides):
    args = dict(
        purchase_token="secret-purchase-token", firebase_auth_uid="uid-1",
        package_name="app.cryptoradar", product_id="cryptoradar_pro_monthly",
        subscription_state="SUBSCRIPTION_STATE_ACTIVE",
        acknowledgement_state="ACKNOWLEDGEMENT_STATE_ACKNOWLEDGED",
        expires_at=datetime(2027, 1, 1, tzinfo=timezone.utc),
    )
    args.update(overrides)
    s.save_verified(**args)


def test_save_hashes_token_and_commits():
    conn = FakeConnection([(1,)])
    save(store(conn))
    query, params = conn.cursor_instance.statements[0]
    assert params[1] == sha256(b"secret-purchase-token").hexdigest()
    assert "secret-purchase-token" not in repr(params)
    assert "RETURNING id" in query
    assert conn.commits == 1 and conn.rollbacks == 0 and conn.closed


def test_atomic_upsert_preserves_owner_and_package():
    conn = FakeConnection([(1,)])
    save(store(conn))
    sql = conn.cursor_instance.statements[0][0]
    assert "firebase_auth_uid = EXCLUDED.firebase_auth_uid" in sql
    assert "package_name = EXCLUDED.package_name" in sql
    assert "firebase_auth_uid =" not in sql.split("DO UPDATE SET", 1)[1].split("WHERE", 1)[0]


def test_existing_claim_by_other_user_rejected():
    conn = FakeConnection([None])
    with pytest.raises(PurchaseTokenAlreadyClaimedError):
        save(store(conn))
    assert conn.commits == 0 and conn.rollbacks == 1 and conn.closed


def test_read_found():
    expiry = datetime(2027, 1, 1, tzinfo=timezone.utc)
    conn = FakeConnection([("uid-1", "product", "active", "acknowledged", expiry)])
    result = store(conn).load_by_token("token")
    assert result == StoredGooglePlaySubscription("uid-1", "product", "active", "acknowledged", expiry)
    assert conn.cursor_instance.statements[0][1][1] == sha256(b"token").hexdigest()
    assert conn.closed


def test_read_missing():
    assert store(FakeConnection([None])).load_by_token("token") is None


@pytest.mark.parametrize("value", ["", "  ", None])
def test_invalid_token_fails_before_database(value):
    conn = FakeConnection([])
    with pytest.raises(ValueError):
        save(store(conn), purchase_token=value)
    assert not conn.closed


def test_naive_expiry_rejected():
    conn = FakeConnection([])
    with pytest.raises(ValueError, match="fuso"):
        save(store(conn), expires_at=datetime(2027, 1, 1))
    assert not conn.closed


def test_expiry_normalized_to_utc():
    from datetime import timedelta
    conn = FakeConnection([(1,)])
    tz = timezone(timedelta(hours=-3))
    save(store(conn), expires_at=datetime(2027, 1, 1, tzinfo=tz))
    assert conn.cursor_instance.statements[0][1][-1] == datetime(2027, 1, 1, 3, tzinfo=timezone.utc)


def test_scope_is_required():
    with pytest.raises(ValueError):
        PostgreSQLGooglePlaySubscriptionStore(database_url="db", scope_key=" ")


def test_credentials_not_in_error_on_claim():
    conn = FakeConnection([None])
    with pytest.raises(PurchaseTokenAlreadyClaimedError) as error:
        save(store(conn))
    assert "secret-purchase-token" not in str(error.value)


OLD = "previous-private-token"
NEW_HASH = sha256(b"secret-purchase-token").hexdigest()
OLD_HASH = sha256(OLD.encode()).hexdigest()


def previous_row(marker=None):
    return ("uid-1", "app.cryptoradar", "cryptoradar_pro_monthly", marker)


@pytest.mark.parametrize("marker", [None, NEW_HASH])
def test_replacement_same_owner_and_idempotent(marker):
    conn = FakeConnection([previous_row(marker), (1,)])
    save(store(conn), previous_purchase_token=OLD)
    calls = conn.cursor_instance.statements
    assert "FOR UPDATE" in calls[0][0]
    assert calls[0][1] == ("crypto", OLD_HASH)
    assert "superseded_by_token_hash IS NULL" in calls[1][0]
    assert calls[2][1] == (NEW_HASH, "crypto", OLD_HASH)
    assert "LEAST(valid_until,NOW())" in calls[3][0]
    assert calls[3][1] == ("crypto", OLD_HASH, "uid-1")
    assert "DELETE FROM cryptoradar_subscription_refresh_tokens" in calls[4][0]
    assert calls[4][1] == ("crypto", "app.cryptoradar", OLD_HASH, "uid-1")
    assert OLD not in repr(calls) and "secret-purchase-token" not in repr(calls)
    assert conn.commits == 1 and conn.rollbacks == 0


@pytest.mark.parametrize("row", [None, ("other", "app.cryptoradar", "cryptoradar_pro_monthly", None),
    ("uid-1", "other.app", "cryptoradar_pro_monthly", None),
    ("uid-1", "app.cryptoradar", "other", None), previous_row("f"*64)])
def test_replacement_invalid_predecessor(row):
    conn = FakeConnection([row])
    with pytest.raises(PurchaseTokenAlreadyClaimedError):
        save(store(conn), previous_purchase_token=OLD)
    assert len(conn.cursor_instance.statements) == 1
    assert conn.commits == 0 and conn.rollbacks == 1


def test_replacement_conflicting_new_token_rolls_back():
    conn = FakeConnection([previous_row(), None])
    with pytest.raises(PurchaseTokenAlreadyClaimedError):
        save(store(conn), previous_purchase_token=OLD)
    assert len(conn.cursor_instance.statements) == 2
    assert conn.commits == 0 and conn.rollbacks == 1


def test_self_replacement_rejected_before_database():
    conn = FakeConnection([])
    with pytest.raises(ValueError):
        save(store(conn), previous_purchase_token="secret-purchase-token")
    assert not conn.closed and not conn.cursor_instance.statements


def test_superseded_token_guard_on_regular_save_and_read():
    conn = FakeConnection([None])
    with pytest.raises(PurchaseTokenAlreadyClaimedError):
        save(store(conn))
    assert "superseded_by_token_hash IS NULL" in conn.cursor_instance.statements[0][0]
    conn = FakeConnection([None])
    assert store(conn).load_by_token(OLD) is None
    assert "superseded_by_token_hash IS NULL" in conn.cursor_instance.statements[0][0]


@pytest.mark.parametrize('row,expected', [((True,), True), ((False,), False), (None, False)])
def test_exact_replacement_lookup(row, expected):
    conn = FakeConnection([row])
    assert store(conn).has_verified_replacement(
        purchase_token='new-secret', previous_purchase_token='old-secret',
        firebase_auth_uid='uid-1', product_id='cryptoradar_pro_monthly') is expected
    sql, params = conn.cursor_instance.statements[0]
    assert params == ('crypto', sha256(b'old-secret').hexdigest(),
                      sha256(b'new-secret').hexdigest(), 'uid-1', 'cryptoradar_pro_monthly')
    assert 'new.purchase_token_hash = old.superseded_by_token_hash' in sql
    assert 'new.superseded_by_token_hash IS NULL' in sql
    assert 'new.firebase_auth_uid = old.firebase_auth_uid' in sql
    assert 'new.package_name = old.package_name' in sql
    assert 'new.product_id = old.product_id' in sql
    assert 'secret' not in repr(params)
    assert conn.closed


def test_self_replacement_lookup_rejected_before_connect():
    conn = FakeConnection([])
    assert not store(conn).has_verified_replacement(
        purchase_token='same', previous_purchase_token='same',
        firebase_auth_uid='uid-1', product_id='cryptoradar_pro_monthly')
    assert not conn.cursor_instance.statements
