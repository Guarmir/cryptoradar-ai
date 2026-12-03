-- Additive migration: persistent replacement marker, no existing rows changed.
ALTER TABLE public.cryptoradar_google_play_subscriptions
    ADD COLUMN IF NOT EXISTS superseded_by_token_hash CHAR(64)
    CHECK (superseded_by_token_hash IS NULL OR
           (superseded_by_token_hash ~ '^[0-9a-f]{64}$'
            AND superseded_by_token_hash <> purchase_token_hash));
