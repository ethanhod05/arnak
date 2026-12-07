"""Async PostgreSQL connection pool (asyncpg).

Production: pool is created once at app startup from ARNAK_DB_URL.
Tests: inject a mock via create_app(db_pool=...) — no real Postgres needed.

The pool exposes a single helper, execute_transfer(), which is the only
function the transfer endpoint needs. Keeping the interface narrow means
tests only need to mock one method.
"""

from __future__ import annotations

import os
from typing import Protocol, runtime_checkable


@runtime_checkable
class DBPool(Protocol):
    """Minimal interface the proxy needs. asyncpg.Pool satisfies this."""

    async def fetch(self, query: str, *args) -> list[dict]: ...
    async def fetchrow(self, query: str, *args) -> dict | None: ...
    async def fetchval(self, query: str, *args): ...
    async def execute(self, query: str, *args) -> str: ...


async def create_pool() -> "asyncpg.Pool":  # type: ignore[name-defined]
    import asyncpg  # imported lazily so the module loads without asyncpg installed
    url = os.environ["ARNAK_DB_URL"]
    return await asyncpg.create_pool(url, min_size=2, max_size=10)


async def resolve_wallet_id(pool: DBPool, handle: str) -> str | None:
    """Return wallet_id for a @handle, or None if the user doesn't exist."""
    row = await pool.fetchrow(
        """
        SELECT w.wallet_id::text
          FROM wallets w
          JOIN users   u ON u.user_id = w.user_id
         WHERE u.handle = $1
        """,
        handle.lstrip("@"),
    )
    return row["wallet_id"] if row else None


async def select_lp(pool: DBPool, provider_name: str, exclude_wallet_id: str) -> dict | None:
    """Return the cheapest active LP for provider_name, excluding the requester.

    Uses the available_lps view (defined in migrations/001_schema.sql) which
    already filters is_active=TRUE and orders by routing_premium ASC.
    Returns a row dict with keys: lp_id, user_id, provider_name,
    routing_premium, handle.
    """
    row = await pool.fetchrow(
        """
        SELECT lp_id::text, user_id::text, provider_name,
               routing_premium, handle
          FROM available_lps
         WHERE provider_name = $1
           AND user_id != (
               SELECT user_id FROM wallets WHERE wallet_id = $2::uuid
           )
         LIMIT 1
        """,
        provider_name,
        exclude_wallet_id,
    )
    return dict(row) if row else None


async def call_inference_burn(
    pool: DBPool,
    wallet_id: str,
    provider: str,
    model: str,
    tokens_in: int,
    tokens_out: int,
    price_in_usd: str,
    price_out_usd: str,
    market_rate: str,
    spread_fee: str,
    upstream_status: int,
) -> str:
    """Call inference_burn() stored proc. Returns ARK debited (as str)."""
    ark_cost = await pool.fetchval(
        """SELECT inference_burn(
            $1::uuid, $2, $3, $4, $5,
            $6::numeric, $7::numeric, $8::numeric, $9::numeric,
            $10::smallint
        )::text""",
        wallet_id, provider, model,
        tokens_in, tokens_out,
        price_in_usd, price_out_usd, market_rate, spread_fee,
        upstream_status,
    )
    return ark_cost


async def call_p2p_transfer(
    pool: DBPool,
    sender_wallet_id: str,
    recipient_wallet_id: str,
    amount: str,           # str to avoid float drift; Postgres accepts NUMERIC cast
) -> str:
    """Call p2p_transfer() stored proc. Returns transaction_id (UUID as str).

    Raises asyncpg.PostgresError (or psycopg2.Error in tests) on:
      - insufficient balance
      - wallet not found
      - any constraint violation
    """
    tx_id = await pool.fetchval(
        "SELECT p2p_transfer($1::uuid, $2::uuid, $3::numeric)::text",
        sender_wallet_id,
        recipient_wallet_id,
        amount,
    )
    return tx_id
