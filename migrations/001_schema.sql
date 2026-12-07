-- Migration 001: initial schema
-- Runs automatically on first `docker compose up` via /docker-entrypoint-initdb.d/

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- ── Users ──────────────────────────────────────────────────────────────────

CREATE TABLE users (
    user_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    handle      VARCHAR(50)  UNIQUE NOT NULL,
    email       VARCHAR(255) UNIQUE NOT NULL,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- ── Wallets ────────────────────────────────────────────────────────────────

CREATE TABLE wallets (
    wallet_id   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL UNIQUE REFERENCES users(user_id) ON DELETE CASCADE,
    ark_balance NUMERIC(18, 6) NOT NULL DEFAULT 0.000000
                    CHECK (ark_balance >= 0),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ── Exchange rates ─────────────────────────────────────────────────────────

CREATE TABLE exchange_rates (
    rate_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ark_per_usd    NUMERIC(12, 4) NOT NULL,
    spread_fee     NUMERIC(6, 4)  NOT NULL,
    effective_from TIMESTAMPTZ    NOT NULL DEFAULT now(),
    set_by         TEXT           NOT NULL
);

-- ── Provider vault (non-custodial: user owns their own key row) ────────────

CREATE TABLE provider_vault (
    key_id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id           UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    provider_name     VARCHAR(50) NOT NULL,
    encrypted_api_key TEXT        NOT NULL,
    is_active         BOOLEAN     NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, provider_name)
);

-- ── Transactions ───────────────────────────────────────────────────────────

CREATE TABLE transactions (
    transaction_id         UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sender_wallet_id       UUID REFERENCES wallets(wallet_id),
    recipient_wallet_id    UUID REFERENCES wallets(wallet_id),
    amount                 NUMERIC(18, 6) NOT NULL CHECK (amount > 0),
    tx_type                VARCHAR(20)    NOT NULL
                               CHECK (tx_type IN ('TOP_UP', 'P2P_TRANSFER', 'INFERENCE_BURN')),
    payment_reference      TEXT,
    external_tx_reference  VARCHAR(255),
    created_at             TIMESTAMPTZ NOT NULL DEFAULT now()
);

CREATE INDEX idx_tx_sender    ON transactions (sender_wallet_id,    created_at DESC);
CREATE INDEX idx_tx_recipient ON transactions (recipient_wallet_id, created_at DESC);

-- ── Inference logs ─────────────────────────────────────────────────────────

CREATE TABLE inference_logs (
    log_id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    transaction_id  UUID NOT NULL REFERENCES transactions(transaction_id),
    wallet_id       UUID NOT NULL REFERENCES wallets(wallet_id),
    provider_name   VARCHAR(50)    NOT NULL,
    model_used      VARCHAR(100)   NOT NULL,
    tokens_in       INT            NOT NULL CHECK (tokens_in  >= 0),
    tokens_out      INT            NOT NULL CHECK (tokens_out >= 0),
    price_in_usd    NUMERIC(12, 8) NOT NULL,
    price_out_usd   NUMERIC(12, 8) NOT NULL,
    market_rate     NUMERIC(12, 4) NOT NULL,
    spread_fee      NUMERIC(6, 4)  NOT NULL,
    ark_debited     NUMERIC(18, 6) NOT NULL,
    upstream_status SMALLINT       NOT NULL,
    created_at      TIMESTAMPTZ    NOT NULL DEFAULT now()
);

CREATE INDEX idx_inf_wallet ON inference_logs (wallet_id, created_at DESC);

-- ── Liquidity providers ────────────────────────────────────────────────────

CREATE TABLE liquidity_providers (
    lp_id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    provider_name    VARCHAR(50)   NOT NULL,
    routing_premium  NUMERIC(6, 4) NOT NULL DEFAULT 0.005,
    is_active        BOOLEAN       NOT NULL DEFAULT TRUE,
    max_ark_per_day  NUMERIC(18, 6),
    ark_routed_today NUMERIC(18, 6) NOT NULL DEFAULT 0,
    last_reset_date  DATE          NOT NULL DEFAULT CURRENT_DATE,
    created_at       TIMESTAMPTZ   NOT NULL DEFAULT now(),
    UNIQUE (user_id, provider_name),
    FOREIGN KEY (user_id, provider_name)
        REFERENCES provider_vault (user_id, provider_name)
);

-- ── Stored procedure: atomic P2P transfer ─────────────────────────────────

CREATE OR REPLACE FUNCTION p2p_transfer(
    p_sender_wallet_id    UUID,
    p_recipient_wallet_id UUID,
    p_amount              NUMERIC
) RETURNS UUID AS $$
DECLARE
    v_sender_balance NUMERIC;
    v_tx_id          UUID;
BEGIN
    -- Row-lock sender first. Concurrent calls for the same sender queue here.
    SELECT ark_balance INTO v_sender_balance
      FROM wallets
     WHERE wallet_id = p_sender_wallet_id
       FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'sender wallet % not found', p_sender_wallet_id;
    END IF;

    IF v_sender_balance < p_amount THEN
        RAISE EXCEPTION 'insufficient balance: have % ARK, need % ARK',
            v_sender_balance, p_amount;
    END IF;

    UPDATE wallets
       SET ark_balance = ark_balance - p_amount,
           updated_at  = now()
     WHERE wallet_id = p_sender_wallet_id;

    UPDATE wallets
       SET ark_balance = ark_balance + p_amount,
           updated_at  = now()
     WHERE wallet_id = p_recipient_wallet_id;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'recipient wallet % not found', p_recipient_wallet_id;
    END IF;

    INSERT INTO transactions (sender_wallet_id, recipient_wallet_id, amount, tx_type)
    VALUES (p_sender_wallet_id, p_recipient_wallet_id, p_amount, 'P2P_TRANSFER')
    RETURNING transaction_id INTO v_tx_id;

    RETURN v_tx_id;
END;
$$ LANGUAGE plpgsql;

-- ── Stored procedure: atomic inference burn ────────────────────────────────

CREATE OR REPLACE FUNCTION inference_burn(
    p_wallet_id       UUID,
    p_provider        TEXT,
    p_model           TEXT,
    p_tokens_in       INT,
    p_tokens_out      INT,
    p_price_in_usd    NUMERIC,
    p_price_out_usd   NUMERIC,
    p_market_rate     NUMERIC,
    p_spread_fee      NUMERIC,
    p_upstream_status SMALLINT
) RETURNS NUMERIC AS $$
DECLARE
    v_ark_cost        NUMERIC;
    v_current_balance NUMERIC;
    v_tx_id           UUID;
BEGIN
    -- Row-lock before computing cost — prevents parallel requests both
    -- reading stale balance and both clearing a near-empty wallet.
    SELECT ark_balance INTO v_current_balance
      FROM wallets
     WHERE wallet_id = p_wallet_id
       FOR UPDATE;

    IF NOT FOUND THEN
        RAISE EXCEPTION 'wallet % not found', p_wallet_id;
    END IF;

    -- C_ark = ((T_in * P_in) + (T_out * P_out)) * R_market * (1 + mu)
    v_ark_cost := ((p_tokens_in  * p_price_in_usd) +
                   (p_tokens_out * p_price_out_usd))
                  * p_market_rate
                  * (1 + p_spread_fee);

    IF v_current_balance < v_ark_cost THEN
        RAISE EXCEPTION 'insufficient balance: have % ARK, need % ARK',
            v_current_balance, v_ark_cost;
    END IF;

    UPDATE wallets
       SET ark_balance = ark_balance - v_ark_cost,
           updated_at  = now()
     WHERE wallet_id = p_wallet_id;

    INSERT INTO transactions (sender_wallet_id, amount, tx_type)
    VALUES (p_wallet_id, v_ark_cost, 'INFERENCE_BURN')
    RETURNING transaction_id INTO v_tx_id;

    INSERT INTO inference_logs (
        transaction_id, wallet_id, provider_name, model_used,
        tokens_in, tokens_out,
        price_in_usd, price_out_usd, market_rate, spread_fee,
        ark_debited, upstream_status
    ) VALUES (
        v_tx_id, p_wallet_id, p_provider, p_model,
        p_tokens_in, p_tokens_out,
        p_price_in_usd, p_price_out_usd, p_market_rate, p_spread_fee,
        v_ark_cost, p_upstream_status
    );

    RETURN v_ark_cost;
END;
$$ LANGUAGE plpgsql;

-- ── View: LP lookup (production query for LiquidityRouter) ────────────────
-- Hierarchy: exclude self → filter active + provider → sort by lowest premium.
-- The proxy calls: SELECT * FROM available_lps WHERE provider_name = $1
--                  AND user_id != $2 LIMIT 1;

CREATE VIEW available_lps AS
SELECT
    lp.lp_id,
    lp.user_id,
    lp.provider_name,
    lp.routing_premium,
    lp.max_ark_per_day,
    lp.ark_routed_today,
    u.handle
FROM liquidity_providers lp
JOIN users u ON u.user_id = lp.user_id
WHERE lp.is_active = TRUE
ORDER BY lp.routing_premium ASC;
