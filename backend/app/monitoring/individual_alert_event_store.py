"""Transaction-local append for an individual alert event.

The caller must establish ownership, verify recipients and reserve the alert
in the SAME PostgreSQL transaction before inserting. No implicit commit,
connection, authorization or notification here. A failed insert must roll
back the reservation. The unique key prevents duplicate historical events.
"""
from app.monitoring.individual_alert_event import IndividualAlertEvent


def append_alert_event(cursor, *, scope_key: str, uid: str, event: IndividualAlertEvent):
    if (not isinstance(scope_key, str) or not scope_key or scope_key != scope_key.strip()
            or '\x00' in scope_key or not isinstance(uid, str) or not 1 <= len(uid) <= 128
            or uid != uid.strip() or '\x00' in uid or not isinstance(event, IndividualAlertEvent)):
        raise ValueError('Identidade ou evento invalido.')
    cursor.execute('''INSERT INTO cryptoradar_individual_alert_events (
        scope_key, firebase_auth_uid, event_id, coin_id, symbol, intent,
        position_side, kind, interpretation, previous_price_usd, observed_price_usd,
        change_percent, previous_observed_at, observed_at, threshold_percent,
        alert_interval_minutes, emergency_alert_enabled, source)
        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)''',
        (scope_key, uid, event.event_id, event.coin_id, event.symbol, event.intent,
         event.position_side, event.kind, event.interpretation, event.previous_price_usd,
         event.observed_price_usd, event.change_percent, event.previous_observed_at,
         event.observed_at, event.threshold_percent, event.alert_interval_minutes,
         event.emergency_alert_enabled, event.source))
    return event.event_id
