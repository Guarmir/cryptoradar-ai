"""Exercise the actual recipient query against isolated synthetic records.

SQLite is used as a portable relational test engine. Only parameter syntax,
PostgreSQL time arithmetic and the null-safe operator are adapted. Production
PostgreSQL behavior still requires the existing regression and runtime checks.
"""
import hashlib
import sqlite3
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app.monitoring.individual_alert_delivery import PostgreSQLIndividualAlertStore


NOW = 2_000_000


class CompatibleCursor:
    def __init__(self, connection):
        self.cursor = connection.cursor()

    def execute(self, sql, params):
        sql = sql.replace("NOW() - INTERVAL '15 minutes'", "(NOW() - 900)")
        sql = sql.replace("IS NOT DISTINCT FROM", "IS")
        self.cursor.execute(sql.replace("%s", "?"), params)

    def fetchall(self):
        # PostgreSQL returns booleans; SQLite returns integer 0/1.
        return [(r[0], r[1], r[2], bool(r[3]), r[4], bool(r[5]))
                for r in self.cursor.fetchall()]


class TestIndividualAlertPlanQuota(TestCase):
    def setUp(self):
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.create_function("NOW", 0, lambda: NOW)
        self.db.create_function("convert_to", 2, lambda value, codec: value.encode("utf-8"))
        self.db.create_function("sha256", 1, lambda value: hashlib.sha256(value).digest())
        self.db.create_function("encode", 2, lambda value, fmt: value.hex())
        self.db.executescript("""
            CREATE TABLE cryptoradar_individual_monitoring_assets (
                scope_key TEXT, firebase_auth_uid TEXT, coin_id TEXT,
                intent TEXT, position_side TEXT, created_at INTEGER
            );
            CREATE TABLE cryptoradar_push_devices (
                scope_key TEXT, installation_id TEXT, fcm_token TEXT,
                platform TEXT, enabled INTEGER, firebase_installation_id TEXT,
                rejected_fcm_token_hash TEXT
            );
            CREATE TABLE cryptoradar_push_installation_owners (
                scope_key TEXT, installation_id TEXT, firebase_auth_uid TEXT
            );
            CREATE TABLE cryptoradar_subscription_installation_grants (
                scope_key TEXT, push_scope TEXT, installation_id TEXT,
                firebase_auth_uid TEXT, subscription_scope TEXT,
                purchase_token_hash TEXT, valid_until INTEGER
            );
            CREATE TABLE cryptoradar_google_play_subscriptions (
                scope_key TEXT, purchase_token_hash TEXT, firebase_auth_uid TEXT,
                package_name TEXT, product_id TEXT, superseded_by_token_hash TEXT,
                expires_at INTEGER, verified_at INTEGER, subscription_state TEXT,
                acknowledgement_state TEXT
            );
        """)
        self.db.executemany(
            "INSERT INTO cryptoradar_individual_monitoring_assets VALUES (?, ?, ?, ?, ?, ?)",
            [('watch', 'account', f'coin-{i:02}', 'opportunity', None, i)
             for i in range(1, 12)],
        )
        self.db.execute("INSERT INTO cryptoradar_push_devices VALUES (?,?,?,?,?,?,?)",
                        ('push', 'device', 'token', 'android', 1, 'fid', None))
        self.db.execute("INSERT INTO cryptoradar_push_installation_owners VALUES (?,?,?)",
                        ('push', 'device', 'account'))
        self.access = SimpleNamespace(
            reader=SimpleNamespace(url='unused', push_scope='push',
                                   subscription_scope='sub', package='pkg'),
            config=SimpleNamespace(
                free=SimpleNamespace(automatic_market_alerts=False, monitored_asset_limit=1),
                pro=SimpleNamespace(automatic_market_alerts=True, monitored_asset_limit=10),
            ),
        )
        self.store = PostgreSQLIndividualAlertStore(access=self.access, scope_key='watch')

    def recipients(self, rank, uid='account'):
        asset = SimpleNamespace(uid=uid, coin_id=f'coin-{rank:02}',
                                intent='opportunity', side=None)
        with patch('app.billing.subscription_installation_access.review_uid', return_value=None):
            return self.store._recipients(CompatibleCursor(self.db), asset)

    def grant(self):
        self.db.execute("INSERT INTO cryptoradar_subscription_installation_grants VALUES (?,?,?,?,?,?,?)",
                        ('irrelevant', 'push', 'device', 'account', 'sub', 'hash', NOW + 60))
        self.db.execute("INSERT INTO cryptoradar_google_play_subscriptions VALUES (?,?,?,?,?,?,?,?,?,?)",
                        ('sub', 'hash', 'account', 'pkg', 'cryptoradar_pro_monthly',
                         None, NOW + 60, NOW, 'SUBSCRIPTION_STATE_ACTIVE',
                         'ACKNOWLEDGEMENT_STATE_ACKNOWLEDGED'))

    def test_free_gets_first_asset_without_general_market_alert_entitlement(self):
        self.assertEqual(len(self.recipients(1)), 1)
        self.assertEqual(self.recipients(2), ())
        self.assertEqual(self.recipients(10), ())
        self.assertFalse(self.access.config.free.automatic_market_alerts)

    def test_pro_gets_ten_assets_but_not_eleventh(self):
        self.grant()
        for rank in range(1, 11):
            with self.subTest(rank=rank):
                self.assertEqual(len(self.recipients(rank)), 1)
        self.assertEqual(self.recipients(11), ())

    def test_expired_grant_falls_back_to_first_asset(self):
        self.grant()
        self.assertEqual(len(self.recipients(10)), 1)
        self.db.execute("UPDATE cryptoradar_subscription_installation_grants SET valid_until=?", (NOW,))
        self.assertEqual(len(self.recipients(1)), 1)
        self.assertEqual(self.recipients(2), ())
        self.assertEqual(self.recipients(10), ())

    def test_scope_and_disabled_device_still_block(self):
        self.assertEqual(self.recipients(1, uid='other-account'), ())
        self.db.execute("UPDATE cryptoradar_push_devices SET enabled=0")
        self.assertEqual(self.recipients(1), ())

    def test_quarantine_marker_is_still_returned_for_history(self):
        self.db.execute("UPDATE cryptoradar_push_devices SET rejected_fcm_token_hash=?",
                        (hashlib.sha256(b'token').hexdigest(),))
        (device,) = self.recipients(1)
        self.assertTrue(device.token_rejected)
        self.db.execute("UPDATE cryptoradar_push_devices SET fcm_token='new-token'")
        (device,) = self.recipients(1)
        self.assertFalse(device.token_rejected)

    def test_general_market_flag_does_not_change_individual_quota(self):
        self.access.config.free.automatic_market_alerts = True
        self.assertEqual(len(self.recipients(1)), 1)
        self.assertEqual(self.recipients(2), ())
        self.grant()
        self.access.config.pro.automatic_market_alerts = False
        self.assertEqual(len(self.recipients(10)), 1)
        self.assertEqual(self.recipients(11), ())
