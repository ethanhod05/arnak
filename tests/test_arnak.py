"""End-to-end tests for the Arnak Transit Proxy (mocked upstream + mocked DB).

All SQLite ledger usage has been retired. The private IAM relay now resolves
the sender's wallet via Postgres (mocked DBPool) and calls inference_burn().
"""

import json
import uuid
from decimal import Decimal
from unittest.mock import AsyncMock, MagicMock

import httpx
import pytest
from cryptography.fernet import Fernet

from arnak.crypto import (
    TokenError,
    generate_keypair,
    issue_delegation,
    load_private_key,
    load_public_key,
    verify_delegation,
)
from arnak.exchange import ExchangeRate
from arnak.proxy import create_app
from arnak.vault import Vault

SENDER, RECIPIENT = "acme-corp", "agency@vendor.com"
SENDER_WALLET     = str(uuid.uuid4())
FAKE_OPENAI_KEY   = "sk-test-master-key-123"
FAKE_ANTHROPIC_KEY = "sk-ant-test-456"
ARK_DEBITED       = "0.984000"

OPENAI_RESPONSE = {
    "id": "chatcmpl-test",
    "object": "chat.completion",
    "model": "gpt-5",
    "choices": [{"index": 0, "message": {"role": "assistant", "content": "hi"},
                 "finish_reason": "stop"}],
    "usage": {"prompt_tokens": 600, "completion_tokens": 400, "total_tokens": 1000},
}

ANTHROPIC_RESPONSE = {
    "id": "msg_test",
    "type": "message",
    "role": "assistant",
    "content": [{"type": "text", "text": "hi"}],
    "model": "claude-sonnet-4-6",
    "stop_reason": "end_turn",
    "usage": {"input_tokens": 600, "output_tokens": 400},
}

captured_upstream_requests = []


def fake_upstream(request: httpx.Request) -> httpx.Response:
    captured_upstream_requests.append(request)
    if request.url.path == "/v1/messages":
        return httpx.Response(200, json=ANTHROPIC_RESPONSE)
    return httpx.Response(200, json=OPENAI_RESPONSE)


# ── DB pool mock factory ──────────────────────────────────────────────────────

def _make_pool(
    *,
    wallet_id: str | None = SENDER_WALLET,
    burn_result: str = ARK_DEBITED,
    burn_exc: Exception | None = None,
):
    """Mock asyncpg-like pool for private IAM tests."""
    pool = MagicMock()
    pool.fetch = AsyncMock(return_value=[])
    # resolve_wallet_id — fetchrow
    pool.fetchrow = AsyncMock(
        return_value={"wallet_id": wallet_id} if wallet_id else None
    )
    # inference_burn — fetchval
    if burn_exc:
        pool.fetchval = AsyncMock(side_effect=burn_exc)
    else:
        pool.fetchval = AsyncMock(return_value=burn_result)
    return pool


# ── Fixtures ──────────────────────────────────────────────────────────────────

@pytest.fixture()
def env(tmp_path):
    """Fresh keys, vault, app, and a signed 3-unit delegation."""
    captured_upstream_requests.clear()
    priv_pem, pub_pem = generate_keypair()
    vault = Vault(tmp_path / "vault.json", Fernet.generate_key().decode())
    vault.store_key(SENDER, "openai", FAKE_OPENAI_KEY)
    vault.store_key(SENDER, "anthropic", FAKE_ANTHROPIC_KEY)
    pool = _make_pool()
    app = create_app(
        public_key_pem=pub_pem,
        vault=vault,
        upstream_transport=httpx.MockTransport(fake_upstream),
        db_pool=pool,
        exchange_rate=ExchangeRate.default(),
    )
    token, payload = issue_delegation(
        load_private_key(priv_pem),
        sender=SENDER, recipient=RECIPIENT, provider="openai",
        unit_cap=3.0, ttl_seconds=3600,
    )
    return {
        "app": app, "pool": pool, "token": token, "payload": payload,
        "priv_pem": priv_pem, "pub_pem": pub_pem,
    }


def client(app) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                             base_url="http://arnak.test")


def chat_body(model="gpt-5", **kw):
    return {"model": model, "messages": [{"role": "user", "content": "hello"}], **kw}


# ── Crypto unit tests (no proxy, no DB) ───────────────────────────────────────

def test_sign_and_verify_roundtrip():
    priv_pem, pub_pem = generate_keypair()
    token, payload = issue_delegation(
        load_private_key(priv_pem), sender="a", recipient="b",
        provider="openai", unit_cap=10, ttl_seconds=60)
    assert verify_delegation(token, load_public_key(pub_pem))["jti"] == payload["jti"]


def test_wrong_key_rejected():
    priv_pem, _ = generate_keypair()
    _, other_pub = generate_keypair()
    token, _ = issue_delegation(load_private_key(priv_pem), sender="a", recipient="b",
                                provider="openai", unit_cap=10, ttl_seconds=60)
    with pytest.raises(TokenError, match="invalid signature"):
        verify_delegation(token, load_public_key(other_pub))


def test_tampered_payload_rejected():
    priv_pem, pub_pem = generate_keypair()
    token, _ = issue_delegation(load_private_key(priv_pem), sender="a", recipient="b",
                                provider="openai", unit_cap=10, ttl_seconds=60)
    import base64
    body_b64, sig_b64 = token.split(".")
    payload = json.loads(base64.urlsafe_b64decode(body_b64 + "=" * (-len(body_b64) % 4)))
    payload["unit_cap"] = 10_000_000
    forged = base64.urlsafe_b64encode(
        json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    ).rstrip(b"=").decode()
    with pytest.raises(TokenError):
        verify_delegation(f"{forged}.{sig_b64}", load_public_key(pub_pem))


# ── Private IAM relay — happy paths ───────────────────────────────────────────

@pytest.mark.asyncio
async def test_happy_path_injects_key_and_burns_ark(env):
    async with client(env["app"]) as c:
        r = await c.post("/v1/chat/completions", json=chat_body(),
                         headers={"X-ARNAK-DELEGATION-SIG": env["token"]})
    assert r.status_code == 200
    assert r.json()["choices"][0]["message"]["content"] == "hi"
    # ARK debit header returned (replaces old X-Arnak-Units-Remaining)
    assert r.headers["X-Arnak-Ark-Debited"] == ARK_DEBITED
    assert r.headers["X-Arnak-Routing"] == "private-iam"
    # Correct upstream key injected
    assert captured_upstream_requests[0].headers["authorization"] == \
           f"Bearer {FAKE_OPENAI_KEY}"
    # Delegation header stripped before leaving Arnak
    assert "x-arnak-delegation-sig" not in captured_upstream_requests[0].headers
    # inference_burn was called
    env["pool"].fetchval.assert_awaited_once()


@pytest.mark.asyncio
async def test_inference_burn_called_with_sender_wallet(env):
    async with client(env["app"]) as c:
        await c.post("/v1/chat/completions", json=chat_body(),
                     headers={"X-ARNAK-DELEGATION-SIG": env["token"]})
    # fetchval is the inference_burn call
    call_args = env["pool"].fetchval.call_args[0]
    assert SENDER_WALLET in call_args


@pytest.mark.asyncio
async def test_anthropic_happy_path(env):
    token, _ = issue_delegation(
        load_private_key(env["priv_pem"]), sender=SENDER, recipient=RECIPIENT,
        provider="anthropic", unit_cap=3.0, ttl_seconds=3600,
        models=["claude-sonnet-4-6"],
    )
    body = {"model": "claude-sonnet-4-6", "max_tokens": 100,
            "messages": [{"role": "user", "content": "hello"}]}
    async with client(env["app"]) as c:
        r = await c.post("/v1/messages", json=body,
                         headers={"X-ARNAK-DELEGATION-SIG": token})
    assert r.status_code == 200
    assert r.json()["content"][0]["text"] == "hi"
    assert r.headers["X-Arnak-Ark-Debited"] == ARK_DEBITED
    assert captured_upstream_requests[0].headers["x-api-key"] == FAKE_ANTHROPIC_KEY
    assert "x-arnak-delegation-sig" not in captured_upstream_requests[0].headers


# ── Private IAM relay — auth failures ─────────────────────────────────────────

@pytest.mark.asyncio
async def test_missing_and_invalid_signature(env):
    async with client(env["app"]) as c:
        r1 = await c.post("/v1/chat/completions", json=chat_body())
        r2 = await c.post("/v1/chat/completions", json=chat_body(),
                          headers={"X-ARNAK-DELEGATION-SIG": "garbage.token"})
    assert r1.status_code == 401
    assert r2.status_code == 401
    assert captured_upstream_requests == []


@pytest.mark.asyncio
async def test_expired_delegation(env):
    token, _ = issue_delegation(
        load_private_key(env["priv_pem"]), sender=SENDER, recipient=RECIPIENT,
        provider="openai", unit_cap=3.0, ttl_seconds=-10)
    async with client(env["app"]) as c:
        r = await c.post("/v1/chat/completions", json=chat_body(),
                         headers={"X-ARNAK-DELEGATION-SIG": token})
    assert r.status_code == 401
    assert "expired" in r.json()["error"]["message"]


@pytest.mark.asyncio
async def test_provider_mismatch_blocked(env):
    async with client(env["app"]) as c:
        r = await c.post("/v1/messages", json=chat_body(model="claude-sonnet-4-6"),
                         headers={"X-ARNAK-DELEGATION-SIG": env["token"]})
    assert r.status_code == 403


@pytest.mark.asyncio
async def test_model_allowlist_enforced(env):
    token, _ = issue_delegation(
        load_private_key(env["priv_pem"]), sender=SENDER, recipient=RECIPIENT,
        provider="openai", unit_cap=3.0, ttl_seconds=3600, models=["gpt-5-mini"])
    async with client(env["app"]) as c:
        r = await c.post("/v1/chat/completions", json=chat_body(model="gpt-5"),
                         headers={"X-ARNAK-DELEGATION-SIG": token})
    assert r.status_code == 403
    assert r.json()["error"]["type"] == "model_not_allowed"


@pytest.mark.asyncio
async def test_streaming_rejected(env):
    async with client(env["app"]) as c:
        r = await c.post("/v1/chat/completions", json=chat_body(stream=True),
                         headers={"X-ARNAK-DELEGATION-SIG": env["token"]})
    assert r.status_code == 400
    assert r.json()["error"]["type"] == "streaming_unsupported"
    assert captured_upstream_requests == []


# ── Private IAM relay — wallet / balance failures ─────────────────────────────

@pytest.mark.asyncio
async def test_sender_wallet_not_found_returns_402(tmp_path):
    """If the sender has no Postgres wallet, delegation is rejected with 402."""
    priv_pem, pub_pem = generate_keypair()
    vault = Vault(tmp_path / "vault.json", Fernet.generate_key().decode())
    vault.store_key(SENDER, "openai", FAKE_OPENAI_KEY)
    pool = _make_pool(wallet_id=None)   # wallet lookup returns None
    app = create_app(
        public_key_pem=pub_pem, vault=vault,
        upstream_transport=httpx.MockTransport(fake_upstream),
        db_pool=pool, exchange_rate=ExchangeRate.default(),
    )
    token, _ = issue_delegation(
        load_private_key(priv_pem), sender=SENDER, recipient=RECIPIENT,
        provider="openai", unit_cap=3.0, ttl_seconds=3600,
    )
    async with client(app) as c:
        r = await c.post("/v1/chat/completions", json=chat_body(),
                         headers={"X-ARNAK-DELEGATION-SIG": token})
    assert r.status_code == 402
    assert r.json()["error"]["type"] == "wallet_not_found"
    assert captured_upstream_requests == []   # upstream never reached


@pytest.mark.asyncio
async def test_insufficient_balance_returns_402(tmp_path):
    """inference_burn raises → proxy returns 402."""
    priv_pem, pub_pem = generate_keypair()
    vault = Vault(tmp_path / "vault.json", Fernet.generate_key().decode())
    vault.store_key(SENDER, "openai", FAKE_OPENAI_KEY)
    exc = Exception("insufficient balance: have 0.500000 ARK, need 0.984000 ARK")
    pool = _make_pool(burn_exc=exc)
    app = create_app(
        public_key_pem=pub_pem, vault=vault,
        upstream_transport=httpx.MockTransport(fake_upstream),
        db_pool=pool, exchange_rate=ExchangeRate.default(),
    )
    token, _ = issue_delegation(
        load_private_key(priv_pem), sender=SENDER, recipient=RECIPIENT,
        provider="openai", unit_cap=3.0, ttl_seconds=3600,
    )
    async with client(app) as c:
        r = await c.post("/v1/chat/completions", json=chat_body(),
                         headers={"X-ARNAK-DELEGATION-SIG": token})
    assert r.status_code == 402
    assert r.json()["error"]["type"] == "insufficient_balance"


@pytest.mark.asyncio
async def test_no_db_pool_returns_503(tmp_path):
    """Private IAM relay requires a Postgres pool. Returns 503 without one."""
    _, pub_pem = generate_keypair()
    priv_pem, _ = generate_keypair()
    vault = Vault(tmp_path / "vault.json", Fernet.generate_key().decode())
    app = create_app(
        public_key_pem=pub_pem, vault=vault,
        upstream_transport=httpx.MockTransport(fake_upstream),
        db_pool=None, exchange_rate=ExchangeRate.default(),
    )
    # Issue a valid token (signature check passes before DB check)
    token, _ = issue_delegation(
        load_private_key(priv_pem), sender=SENDER, recipient=RECIPIENT,
        provider="openai", unit_cap=3.0, ttl_seconds=3600,
    )
    async with client(app) as c:
        r = await c.post("/v1/chat/completions", json=chat_body(),
                         headers={"X-ARNAK-DELEGATION-SIG": token})
    assert r.status_code == 503
    assert r.json()["error"]["type"] == "db_unavailable"
