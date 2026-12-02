-- Individual alert history. Deploy only with account deletion integration.
BEGIN;
SET LOCAL lock_timeout = '5s';
SET LOCAL statement_timeout = '60s';
CREATE TABLE IF NOT EXISTS cryptoradar_individual_alert_events (
    scope_key TEXT NOT NULL CHECK (length(btrim(scope_key)) > 0),
    firebase_auth_uid TEXT NOT NULL CHECK (length(firebase_auth_uid) BETWEEN 1 AND 128 AND firebase_auth_uid = btrim(firebase_auth_uid)),
    event_id UUID NOT NULL,
    coin_id TEXT NOT NULL CHECK (length(coin_id) BETWEEN 1 AND 200 AND coin_id = lower(btrim(coin_id))),
    symbol TEXT NOT NULL CHECK (length(symbol) BETWEEN 1 AND 50 AND symbol = upper(btrim(symbol))),
    intent TEXT NOT NULL,
    position_side TEXT,
    kind TEXT NOT NULL CHECK (kind IN ('regular', 'emergency')),
    interpretation TEXT NOT NULL,
    previous_price_usd DOUBLE PRECISION NOT NULL CHECK (previous_price_usd > 0 AND previous_price_usd < 'Infinity'::double precision),
    observed_price_usd DOUBLE PRECISION NOT NULL CHECK (observed_price_usd > 0 AND observed_price_usd < 'Infinity'::double precision),
    change_percent DOUBLE PRECISION NOT NULL CHECK (change_percent > -100 AND change_percent < 'Infinity'::double precision),
    previous_observed_at TIMESTAMPTZ NOT NULL,
    observed_at TIMESTAMPTZ NOT NULL,
    threshold_percent DOUBLE PRECISION NOT NULL,
    alert_interval_minutes INTEGER NOT NULL CHECK (alert_interval_minutes IN (5,15,30,60)),
    emergency_alert_enabled BOOLEAN NOT NULL,
    source TEXT NOT NULL CHECK (source = 'coingecko'),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    read_at TIMESTAMPTZ,
    -- NULL = push outcome unknown; positive = accepted by FCM, not receipt.
    push_accepted_count INTEGER CHECK (push_accepted_count >= 0),
    PRIMARY KEY (scope_key, firebase_auth_uid, event_id),
    UNIQUE (scope_key, firebase_auth_uid, coin_id, kind, observed_at),
    CHECK (observed_at > previous_observed_at AND observed_at - previous_observed_at <= INTERVAL '5 minutes'),
    CHECK ((intent = 'opportunity' AND position_side IS NULL AND interpretation IN ('upward_movement','downward_movement'))
        OR (intent = 'position' AND position_side IS NOT NULL AND position_side IN ('long','short') AND interpretation IN ('favorable_movement','adverse_movement'))),
    CHECK ((kind = 'regular' AND threshold_percent = 0.5 AND abs(change_percent) >= 0.5)
        OR (kind = 'emergency' AND threshold_percent = 2 AND abs(change_percent) >= 2 AND interpretation = 'adverse_movement' AND emergency_alert_enabled)),
    CHECK (read_at IS NULL OR read_at >= created_at)
);
CREATE INDEX IF NOT EXISTS idx_cr_individual_alert_history
    ON cryptoradar_individual_alert_events (scope_key, firebase_auth_uid, observed_at DESC, event_id DESC);
CREATE INDEX IF NOT EXISTS idx_cr_individual_alert_unread
    ON cryptoradar_individual_alert_events (scope_key, firebase_auth_uid) WHERE read_at IS NULL;
CREATE INDEX IF NOT EXISTS idx_cr_individual_alert_owner
    ON cryptoradar_individual_alert_events (firebase_auth_uid);
CREATE INDEX IF NOT EXISTS idx_cr_individual_alert_retention
    ON cryptoradar_individual_alert_events (created_at);
COMMIT;
