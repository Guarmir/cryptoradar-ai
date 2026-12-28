"""Join the production interpretation and alert policy; no network or real pushes."""
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock

from app.monitoring.individual_alert_policy import IndividualAlertSettings, evaluate_alert
from app.monitoring.individual_monitoring_intent import MonitoringIntent, interpret_observation


NOW = datetime(2026, 12, 27, 20, tzinfo=timezone.utc)


def observation(change, *, age=0, gap=60):
    stamp = NOW - timedelta(seconds=age)
    return SimpleNamespace(
        current_observation=SimpleNamespace(observed_at=stamp),
        previous_observation=SimpleNamespace(observed_at=stamp - timedelta(seconds=gap)),
        price_change_since_previous_percent=change,
    )


def decide(change, intent, *, side=None, enabled=True, interval=5,
           age=0, gap=60, regular=None, emergency=None):
    state = observation(change, age=age, gap=gap)
    interpretation = interpret_observation(state, MonitoringIntent(intent, side))
    decision = evaluate_alert(
        state=state, interpretation=interpretation,
        settings=IndividualAlertSettings(interval, enabled),
        now=NOW, last_regular=regular, last_emergency=emergency,
    )
    return interpretation, decision


class TestIndividualAlertIntentIntegration(TestCase):
    def test_same_market_move_has_opposite_position_meaning(self):
        for side, change, meaning, kind in (
            ('long', 3, 'favorable_movement', 'regular'),
            ('long', -3, 'adverse_movement', 'emergency'),
            ('short', 3, 'adverse_movement', 'emergency'),
            ('short', -3, 'favorable_movement', 'regular'),
        ):
            with self.subTest(side=side, change=change):
                interpretation, decision = decide(change, 'position', side=side)
                self.assertEqual(interpretation, meaning)
                self.assertEqual(decision.kind, kind)
                self.assertEqual(decision.change_percent, change)
                self.assertEqual(decision.observed_at, NOW)

    def test_opportunity_never_becomes_emergency(self):
        for change, meaning in ((5, 'upward_movement'), (-5, 'downward_movement')):
            with self.subTest(change=change):
                interpretation, decision = decide(change, 'opportunity')
                self.assertEqual(interpretation, meaning)
                self.assertEqual(decision.kind, 'regular')
                self.assertIsNone(decide(change, 'opportunity', regular=NOW)[1])

    def test_emergency_threshold_and_regular_threshold(self):
        for side, direction in (('long', -1), ('short', 1)):
            for magnitude, expected in ((.49, None), (.5, 'regular'), (1.99, 'regular'), (2, 'emergency')):
                with self.subTest(side=side, magnitude=magnitude):
                    meaning, decision = decide(magnitude * direction, 'position', side=side)
                    self.assertEqual(meaning, 'adverse_movement')
                    self.assertEqual(decision.kind if decision else None, expected)

    def test_disabled_emergency_falls_back_to_regular_when_due(self):
        for side, change in (('long', -3), ('short', 3)):
            with self.subTest(side=side):
                _, decision = decide(change, 'position', side=side, enabled=False)
                self.assertEqual(decision.kind, 'regular')
                self.assertIsNone(decide(change, 'position', side=side,
                                         enabled=False, regular=NOW)[1])

    def test_emergency_can_override_regular_cooldown(self):
        for interval in (5, 15, 30, 60):
            with self.subTest(interval=interval):
                _, decision = decide(3, 'position', side='short',
                                     interval=interval, regular=NOW)
                self.assertEqual(decision.kind, 'emergency')

    def test_emergency_cooldown_blocks_regular_fallback(self):
        for side, change in (('long', -3), ('short', 3)):
            with self.subTest(side=side):
                self.assertIsNone(decide(change, 'position', side=side,
                                         emergency=NOW - timedelta(seconds=299))[1])
                _, decision = decide(change, 'position', side=side,
                                     emergency=NOW - timedelta(seconds=300))
                self.assertEqual(decision.kind, 'emergency')

    def test_regular_interval_uses_market_timestamp(self):
        for interval in (5, 15, 30, 60):
            with self.subTest(interval=interval):
                stamp = NOW - timedelta(seconds=60)
                self.assertIsNone(decide(1, 'position', side='long', interval=interval,
                                         age=60, regular=stamp - timedelta(seconds=interval*60-1))[1])
                _, decision = decide(1, 'position', side='long', interval=interval,
                                     age=60, regular=stamp - timedelta(minutes=interval))
                self.assertEqual(decision.kind, 'regular')
                self.assertEqual(decision.observed_at, stamp)

    def test_invalid_or_stale_observations_never_alert(self):
        for age, gap in ((181, 60), (-1, 60), (0, 301), (0, 0), (0, -1)):
            for intent, side in (('opportunity', None), ('position', 'long'), ('position', 'short')):
                with self.subTest(age=age, gap=gap, intent=intent, side=side):
                    self.assertIsNone(decide(5, intent, side=side, age=age, gap=gap)[1])

    def test_missing_or_nonfinite_change_never_alerts(self):
        for change in (None, float('nan'), float('inf'), -float('inf'), 0):
            for intent, side in (('opportunity', None), ('position', 'long'), ('position', 'short')):
                with self.subTest(change=change, intent=intent, side=side):
                    self.assertIsNone(decide(change, intent, side=side)[1])

    def test_first_observation_does_not_alert(self):
        state = SimpleNamespace(
            current_observation=SimpleNamespace(observed_at=NOW),
            previous_observation=None,
            price_change_since_previous_percent=None,
        )
        interpretation = interpret_observation(state, MonitoringIntent('position', 'short'))
        self.assertEqual(interpretation, 'insufficient_data')
        self.assertIsNone(evaluate_alert(state=state, interpretation=interpretation,
                                        settings=IndividualAlertSettings(), now=NOW))


class TestRuntimeAlertIntentIntegration(TestCase):
    def test_shared_market_samples_dispatch_account_specific_candidates(self):
        # Real runtime + real interpretation + real policy. No push/database calls.
        from app.monitoring.individual_monitoring_runtime import ActiveAsset, IndividualMonitoringRuntime

        reader = Mock()
        reader.load_active.return_value = [
            ActiveAsset('long-account', 'bitcoin', 'BTC', 'position', 'long'),
            ActiveAsset('short-account', 'bitcoin', 'BTC', 'position', 'short'),
            ActiveAsset('watch-account', 'bitcoin', 'BTC', 'opportunity', None),
        ]
        provider = Mock()
        first = {'BITCOIN': {'id': 'bitcoin', 'current_price': 100,
                            'last_updated': (NOW - timedelta(seconds=60)).isoformat()}}
        second = {'BITCOIN': {'id': 'bitcoin', 'current_price': 103,
                             'last_updated': NOW.isoformat()}}
        provider.fetch_market_data_batch.side_effect = [first, second, second]
        delivery = Mock()
        candidates = {}

        def capture(asset, state, interpretation):
            decision = evaluate_alert(
                state=state, interpretation=interpretation,
                settings=IndividualAlertSettings(5, True), now=NOW,
            )
            if decision is not None:
                candidates[asset.uid] = decision.kind

        delivery.deliver.side_effect = capture
        runtime = IndividualMonitoringRuntime(reader=reader, provider=provider, alert_delivery=delivery)

        runtime.run_once()
        self.assertEqual(candidates, {})
        runtime.run_once()
        self.assertEqual(candidates, {
            'long-account': 'regular', 'short-account': 'emergency', 'watch-account': 'regular',
        })
        self.assertEqual(len(provider.fetch_market_data_batch.call_args.args[0]), 1)

        delivery.deliver.reset_mock()
        runtime.run_once()
        delivery.deliver.assert_not_called()
