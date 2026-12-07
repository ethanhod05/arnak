-- Arnak Identity Registry — PostgreSQL production schema (Sprint 2).
-- Sprint 1 runs SQLite with a simpler model (see arnak/ledger.py).
--
-- Design notes:
--   * ark_balance is the universal provider-agnostic unit (1 ARK = configurable USD).
--   * provider_vault is CUSTODIAL: Arnak holds encrypted master keys on behalf of users.
--     Each vault entry is owned by a user; the proxy selects the right key per request.
--   * Every ARK deduction (INFERENCE_BURN) links back to the transaction that recorded it,
--     and snapshots the exchange rate + fee at time-of-call for full audit reproducibility.

CREATE EXTENSION IF NOT EXISTS "pgcrypto";

-- ── Users ─────────────────────────────────────────────────────────────────────

CREATE TABLE users (
    user_id     UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    handle      VARCHAR(50)  UNIQUE NOT NULL,  -- e.g. @ethan
    email       VARCHAR(255) UNIQUE NOT NULL,
    created_at  TIMESTAMPTZ  NOT NULL DEFAULT now()
);

-- ── Wallets ───────────────────────────────────────────────────────────────────

CREATE TABLE wallets (
    wallet_id   UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id     UUID NOT NULL UNIQUE REFERENCES users(user_id) ON DELETE CASCADE,
    ark_balance NUMERIC(18, 6) NOT NULL DEFAULT 0.000000
                    CHECK (ark_balance >= 0),   -- balance can never go negative
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- ── Exchange rate config ───────────────────────────────────────────────────────
-- Stores the admin-set ARK/USD peg and the platform liquidity spread (mu).
-- A new row is inserted on each rate change; the proxy always reads the latest.

CREATE TABLE exchange_rates (
    rate_id        UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    ark_per_usd    NUMERIC(12, 4) NOT NULL,   -- e.g. 1000.0000  (1 USD = 1000 ARK)
    spread_fee     NUMERIC(6, 4)  NOT NULL,   -- e.g. 0.0200     (2% platform fee)
    effective_from TIMESTAMPTZ    NOT NULL DEFAULT now(),
    set_by         TEXT           NOT NULL    -- admin handle or system
);

-- ── Provider vault (custodial) ─────────────────────────────────────────────────
-- Each row is one encrypted master provider key owned by a user.
-- The proxy decrypts on demand; plaintext never persists.

CREATE TABLE provider_vault (
    key_id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id           UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    provider_name     VARCHAR(50) NOT NULL,    -- 'openai' | 'anthropic'
    encrypted_api_key TEXT        NOT NULL,    -- Fernet-encrypted
    is_active         BOOLEAN     NOT NULL DEFAULT TRUE,
    created_at        TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (user_id, provider_name)
);

-- ── Transactions ──────────────────────────────────────────────────────────────
-- Append-only ledger of every ARK balance movement.
-- tx_type:
--   'TOP_UP'          fiat → ARK credit (sender_wallet_id NULL)
--   'P2P_TRANSFER'    user → user transfer
--   'INFERENCE_BURN'  ARK deducted for an AI inference call (recipient_wallet_id NULL)

CREATE TABLE transactions (
    transaction_id      UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    sender_wallet_id    UUID REFERENCES wallets(wallet_id),
    recipient_wallet_id UUID REFERENCES wallets(wallet_id),
    amount              NUMERIC(18, 6) NOT NULL CHECK (amount > 0),
    tx_type             VARCHAR(20)    NOT NULL
                            CHECK (tx_type IN ('TOP_UP', 'P2P_TRANSFER', 'INFERENCE_BURN')),
    payment_reference      TEXT,          -- external payment ID for TOP_UP; NULL for others
    external_tx_reference  VARCHAR(255),  -- fiat/USDC on-ramp reference (Stripe, Circle, etc.)
    created_at             TIMESTAMPTZ    NOT NULL DEFAULT now()
);

CREATE INDEX idx_tx_sender    ON transactions (sender_wallet_id,    created_at DESC);
CREATE INDEX idx_tx_recipient ON transactions (recipient_wallet_id, created_at DESC);

-- ── Inference logs ────────────────────────────────────────────────────────────
-- One row per proxy request. Snapshots all pricing inputs so the ARK deduction
-- is fully reproducible at any future point in time.

CREATE TABLE inference_logs (
    log_id          UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    transaction_id  UUID NOT NULL REFERENCES transactions(transaction_id),
    wallet_id       UUID NOT NULL REFERENCES wallets(wallet_id),
    provider_name   VARCHAR(50)    NOT NULL,
    model_used      VARCHAR(100)   NOT NULL,
    tokens_in       INT            NOT NULL CHECK (tokens_in  >= 0),
    tokens_out      INT            NOT NULL CHECK (tokens_out >= 0),
    price_in_usd    NUMERIC(12, 8) NOT NULL,   -- P_in  at call time
    price_out_usd   NUMERIC(12, 8) NOT NULL,   -- P_out at call time
    market_rate     NUMERIC(12, 4) NOT NULL,   -- R_market snapshot (ARK per USD)
    spread_fee      NUMERIC(6, 4)  NOT NULL,   -- mu snapshot
    ark_debited     NUMERIC(18, 6) NOT NULL,   -- result of the conversion equation
    upstream_status SMALLINT       NOT NULL,
    created_at      TIMESTAMPTZ    NOT NULL DEFAULT now()
);

CREATE INDEX idx_inf_wallet ON inference_logs (wallet_id, created_at DESC);

-- ── Liquidity providers ───────────────────────────────────────────────────────
-- Users (or Arnak-operated nodes) who opt in to routing traffic for others
-- in exchange for a premium. When User B has ARK but no key for the requested
-- provider, the LiquidityRouter selects a provider from this table whose
-- vault entry covers that provider, and routes the request through their key.
-- The `routing_premium` is added on top of the platform spread fee (mu).

CREATE TABLE liquidity_providers (
    lp_id            UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    user_id          UUID NOT NULL REFERENCES users(user_id) ON DELETE CASCADE,
    provider_name    VARCHAR(50)   NOT NULL,   -- which provider key they're offering
    routing_premium  NUMERIC(6, 4) NOT NULL DEFAULT 0.005,  -- e.g. 0.005 = 0.5%
    is_active        BOOLEAN       NOT NULL DEFAULT TRUE,
    max_ark_per_day  NUMERIC(18, 6),           -- optional daily cap on routed volume
    ark_routed_today NUMERIC(18, 6) NOT NULL DEFAULT 0,
    last_reset_date  DATE          NOT NULL DEFAULT CURRENT_DATE,
    created_at       TIMESTAMPTZ   NOT NULL DEFAULT now(),
    UNIQUE (user_id, provider_name),
    FOREIGN KEY (user_id, provider_name)
        REFERENCES provider_vault (user_id, provider_name)  -- must have the key registered
);

-- ── Atomic P2P transfer ───────────────────────────────────────────────────────
-- Call this instead of writing raw UPDATE statements. Returns the transaction_id.

CREATE OR REPLACE FUNCTION p2p_transfer(
    p_sender_wallet_id    UUID,
    p_recipient_wallet_id UUID,
    p_amount              NUMERIC
) RETURNS UUID AS $$
DECLARE
    v_sender_balance NUMERIC;
    v_tx_id          UUID;
BEGIN
    -- Row-lock sender FIRST to prevent concurrent double-spends.
    -- Any parallel call for the same sender blocks here until we COMMIT.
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

    -- Lock and credit recipient (prevents concurrent top-ups from racing)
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

-- ── Atomic inference burn ─────────────────────────────────────────────────────
-- Implements: C_ark = ((T_in * P_in) + (T_out * P_out)) * R_market * (1 + mu)
-- Returns the ARK amount debited.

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
    v_ark_cost       NUMERIC;
    v_current_balance NUMERIC;
    v_tx_id          UUID;
BEGIN
    -- Row-lock wallet before computing cost — prevents parallel inference
    -- requests from both reading the same balance and both succeeding.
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
