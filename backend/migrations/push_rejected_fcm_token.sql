-- Apply before deploying the backend. Additive and idempotent.
ALTER TABLE cryptoradar_push_devices
    ADD COLUMN IF NOT EXISTS rejected_fcm_token_hash TEXT;
