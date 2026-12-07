-- Migration 002: baseline seed data
-- Sets the initial exchange rate and creates a system admin user + Arnak LP node.

-- Baseline rate: 1 USD = 1,000 ARK, 2% platform spread
INSERT INTO exchange_rates (ark_per_usd, spread_fee, set_by)
VALUES (1000.0000, 0.0200, 'system:init');

-- Arnak corporate node — acts as a fallback liquidity provider for both
-- providers when no user LP is available. Credentials loaded from env at runtime.
-- The encrypted_api_key placeholder is replaced by arnakctl on first deploy.
INSERT INTO users (handle, email)
VALUES ('arnak-node', 'node@arnak.internal')
ON CONFLICT DO NOTHING;

INSERT INTO wallets (user_id)
SELECT user_id FROM users WHERE handle = 'arnak-node'
ON CONFLICT DO NOTHING;
