"""Tests for POST /transfer — P2P ARK transfer endpoint.

The DB pool is mocked so no Postgres instance is required. Each test
constructs a MockPool whose fetchrow/fetchval return values are
configurable per scenario.
"""

from __future__ import annotations

import uuid
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from cryptography.fernet import Fernet

from arnak.crypto import generate_keypair
from arnak.idempotency import IdempotencyCache
from arnak.ledger import Ledger
from arnak.proxy import create_app
from arnak.vault import Vault

# ── Fixtures ──────────────────────────────────────────────────────────────────

SENDER_WALLET   = str(uuid.uuid4())
RECIPIENT_WALLET = str(uuid.uuid4())
TX_ID           = str(uuid.uuid4())


def _make_pool(
    *,
    recipient_wallet: str | None = RECIPIENT_WALLET,
    tx_id: str | None = TX_ID,
    transfer_exc: Exception | None = None,
):
    """Build a mock asyncpg-like pool."""
    pool = MagicMock()

    # resolve_wallet_id — fetchrow
    pool.fetchrow = AsyncMock(
        return_value={"wallet_id": recipient_wallet} if recipient_wallet else None
    )

    # call_p2p_transfer — fetchval
    if transfer_exc:
        pool.fetchval = AsyncMock(side_effect=transfer_exc)
    else:
        pool.fetchval = AsyncMock(return_value=tx_id)

    return pool


def _make_app(pool=None, idem=None):
    """Minimal app with a fake vault/ledger (not used by /transfer)."""
    import tempfile
    from pathlib import Path
    _, pub_pem = generate_keypair()
    vault = Vault(Path(tempfile.mkdtemp()) / "v.json", Fernet.generate_key().decode())
    ledger = Ledger(Path(tempfile.mkdtemp()) / "l.db")
    return create_app(
        public_key_pem=pub_pem,
        vault=vault,
        ledger=ledger,
        db_pool=pool,
        idempotency_cache=idem or IdempotencyCache(ttl_seconds=120),
    )


def _client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://arnak.test"
    )


def _transfer_payload(**overrides):
    base = {
        "sender_wallet_id": SENDER_WALLET,
        "recipient_handle": "@bob",
        "amount": "5000.000000",
    }
    return {**base, **overrides}


# ── Happy path ────────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_transfer_happy_path():
    pool = _make_pool()
    async with _client(_make_app(pool)) as c:
        r = await c.post(
            "/transfer",
            json=_transfer_payload(),
            headers={"X-Idempotency-Key": str(uuid.uuid4())},
        )
    assert r.status_code == 200
    body = r.json()
    assert body["transaction_id"]   == TX_ID
    assert body["sender_wallet_id"] == SENDER_WALLET
    assert body["recipient_handle"] == "bob"   # @ stripped
    assert body["amount"]           == "5000.000000"
    assert body["status"]           == "settled"

    # Verify the stored proc was called with the right args
    pool.fetchval.assert_awaited_once()
    call_args = pool.fetchval.call_args[0]
    assert SENDER_WALLET    in call_args
    assert RECIPIENT_WALLET in call_args
    assert "5000.000000"    in call_args


# ── Idempotency ───────────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_duplicate_key_returns_cached_without_db_call():
    pool  = _make_pool()
    idem  = IdempotencyCache(ttl_seconds=120)
    idem_key = str(uuid.uuid4())
    app  = _make_app(pool, idem)

    async with _client(app) as c:
        r1 = await c.post("/transfer", json=_transfer_payload(),
                          headers={"X-Idempotency-Key": idem_key})
        r2 = await c.post("/transfer", json=_transfer_payload(),
                          headers={"X-Idempotency-Key": idem_key})

    assert r1.status_code == 200
    assert r2.status_code == 200
    assert r2.headers.get("X-Idempotency-Hit") == "true"
    assert r1.json() == r2.json()
    # DB should have been called exactly once despite two HTTP requests
    assert pool.fetchval.await_count == 1


@pytest.mark.asyncio
async def test_different_keys_both_execute():
    pool = _make_pool()
    async with _client(_make_app(pool)) as c:
        await c.post("/transfer", json=_transfer_payload(),
                     headers={"X-Idempotency-Key": str(uuid.uuid4())})
        await c.post("/transfer", json=_transfer_payload(),
                     headers={"X-Idempotency-Key": str(uuid.uuid4())})
    assert pool.fetchval.await_count == 2


@pytest.mark.asyncio
async def test_expired_key_re_executes():
    pool = _make_pool()
    # Controllable clock: starts at t=0, jumps to t=200 after first set()
    ticks = [0.0]
    def fake_clock():
        return ticks[0]

    idem = IdempotencyCache(ttl_seconds=120, clock=fake_clock)
    idem_key = str(uuid.uuid4())
    app = _make_app(pool, idem)

    async with _client(app) as c:
        # First request — cached at t=0
        await c.post("/transfer", json=_transfer_payload(),
                     headers={"X-Idempotency-Key": idem_key})
        # Advance clock past TTL
        ticks[0] = 200.0
        r2 = await c.post("/transfer", json=_transfer_payload(),
                           headers={"X-Idempotency-Key": idem_key})

    assert "X-Idempotency-Hit" not in r2.headers
    assert pool.fetchval.await_count == 2   # both hit the DB


# ── Validation errors ─────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_missing_idempotency_header_returns_400():
    async with _client(_make_app(_make_pool())) as c:
        r = await c.post("/transfer", json=_transfer_payload())
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "missing_idempotency_key"


@pytest.mark.asyncio
async def test_negative_amount_rejected():
    async with _client(_make_app(_make_pool())) as c:
        r = await c.post("/transfer",
                         json=_transfer_payload(amount="-100"),
                         headers={"X-Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 400


@pytest.mark.asyncio
async def test_zero_amount_rejected():
    async with _client(_make_app(_make_pool())) as c:
        r = await c.post("/transfer",
                         json=_transfer_payload(amount="0"),
                         headers={"X-Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 400


# ── Business logic errors ─────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_recipient_not_found_returns_404():
    pool = _make_pool(recipient_wallet=None)
    async with _client(_make_app(pool)) as c:
        r = await c.post("/transfer",
                         json=_transfer_payload(recipient_handle="@nobody"),
                         headers={"X-Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 404
    assert r.json()["error"]["type"] == "recipient_not_found"
    pool.fetchval.assert_not_awaited()   # stored proc never called


@pytest.mark.asyncio
async def test_insufficient_balance_returns_402():
    exc = Exception("insufficient balance: have 10.000000 ARK, need 5000.000000 ARK")
    pool = _make_pool(transfer_exc=exc)
    async with _client(_make_app(pool)) as c:
        r = await c.post("/transfer",
                         json=_transfer_payload(),
                         headers={"X-Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 402
    assert r.json()["error"]["type"] == "insufficient_balance"
    assert "10.000000" in r.json()["error"]["message"]


@pytest.mark.asyncio
async def test_generic_db_error_returns_400():
    pool = _make_pool(transfer_exc=Exception("sender wallet not found"))
    async with _client(_make_app(pool)) as c:
        r = await c.post("/transfer",
                         json=_transfer_payload(),
                         headers={"X-Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "transfer_failed"


# ── No DB configured ──────────────────────────────────────────────────────────

@pytest.mark.asyncio
async def test_no_db_pool_returns_503():
    app = _make_app(pool=None)   # db_pool=None simulates pre-Docker state
    async with _client(app) as c:
        r = await c.post("/transfer",
                         json=_transfer_payload(),
                         headers={"X-Idempotency-Key": str(uuid.uuid4())})
    assert r.status_code == 503
    assert r.json()["error"]["type"] == "db_unavailable"
