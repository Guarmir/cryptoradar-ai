-- Minimal pseudonymous purchase-claim retention, not an accounting ledger.
-- Apply and test on a disposable database before production.
BEGIN;
CREATE TABLE IF NOT EXISTS cryptoradar_deleted_purchase_claims (
    scope_key TEXT NOT NULL CHECK (length(btrim(scope_key)) > 0),
    purchase_token_hash CHAR(64) NOT NULL CHECK (purchase_token_hash ~ '^[0-9a-f]{64}$'),
    retain_until TIMESTAMPTZ NOT NULL,
    PRIMARY KEY (scope_key, purchase_token_hash)
);
CREATE INDEX IF NOT EXISTS idx_cr_deleted_purchase_claim_expiry
    ON cryptoradar_deleted_purchase_claims (retain_until);
CREATE OR REPLACE FUNCTION cryptoradar_reject_deleted_purchase_claim()
RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    IF EXISTS (SELECT 1 FROM cryptoradar_deleted_purchase_claims d
               WHERE d.scope_key = NEW.scope_key
                 AND d.purchase_token_hash = NEW.purchase_token_hash) THEN
        RAISE EXCEPTION 'Purchase claim unavailable' USING ERRCODE = '23514';
    END IF;
    RETURN NEW;
END;
$$;
DROP TRIGGER IF EXISTS cr_reject_deleted_purchase_claim ON cryptoradar_google_play_subscriptions;
CREATE TRIGGER cr_reject_deleted_purchase_claim
    BEFORE INSERT OR UPDATE ON cryptoradar_google_play_subscriptions
    FOR EACH ROW EXECUTE FUNCTION cryptoradar_reject_deleted_purchase_claim();
COMMIT;
