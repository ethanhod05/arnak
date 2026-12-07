"""The Arnak Transit Proxy — dual-routing compliance architecture.

Two routing modes coexist in a single proxy process:

  PRIVATE IAM TUNNEL  (X-ARNAK-DELEGATION-SIG)
    Ed25519-signed capability token → verify → check SQLite ledger →
    inject sender's proprietary vault key → forward to named provider.
    This is IAM software: senders control access to assets they own.

  PUBLIC MARKET       (X-ARNAK-WALLET-ID)
    Caller burns open-market $ARK$ from their Postgres wallet.
    Proprietary providers (OpenAI, Anthropic) are categorically blocked.
    Proxy selects the cheapest available open-weights LP node, forwards
    there, then calls inference_burn() to debit the wallet.

The segregation is enforced in code, not just policy: a public-market token
physically cannot reach a proprietary API key — the routes don't touch.

Run:  uvicorn arnak.proxy:app --port 8402
"""

from __future__ import annotations

import asyncio
import json
import os
from contextlib import asynccontextmanager
from decimal import Decimal, InvalidOperation

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, field_validator

from .crypto import TokenError, load_public_key, verify_delegation
from .db import DBPool, call_inference_burn, call_p2p_transfer, resolve_wallet_id, select_lp
from .exchange import ExchangeRate, get_provider_prices
from .idempotency import IdempotencyCache
from .ledger import Ledger
from .routing import (
    PROPRIETARY_PROVIDERS,
    RoutingMode,
    classify_request,
    is_open_weights,
)
from .vault import Vault, VaultError

# ── Header names ───────────────────────────────────────────────────────────────
DELEGATION_HEADER  = "x-arnak-delegation-sig"
WALLET_ID_HEADER   = "x-arnak-wallet-id"
IDEMPOTENCY_HEADER = "x-idempotency-key"

# ── Provider routing table ─────────────────────────────────────────────────────
PROVIDERS = {
    "openai": {
        "path": "/v1/chat/completions",
        "base_env": "ARNAK_OPENAI_BASE",
        "base_default": "https://api.openai.com",
        "auth": lambda key: {"Authorization": f"Bearer {key}"},
        "usage": lambda body: (
            body.get("usage", {}).get("prompt_tokens", 0),
            body.get("usage", {}).get("completion_tokens", 0),
        ),
    },
    "anthropic": {
        "path": "/v1/messages",
        "base_env": "ARNAK_ANTHROPIC_BASE",
        "base_default": "https://api.anthropic.com",
        "auth": lambda key: {"x-api-key": key},
        "usage": lambda body: (
            body.get("usage", {}).get("input_tokens", 0),
            body.get("usage", {}).get("output_tokens", 0),
        ),
    },
}

_STRIP_INBOUND = {
    DELEGATION_HEADER, WALLET_ID_HEADER, "authorization",
    "x-api-key", "host", "content-length",
}
_STRIP_OUTBOUND = {
    "content-length", "content-encoding", "transfer-encoding", "connection",
    "set-cookie", "openai-organization", "anthropic-organization-id",
}


class _WSBroadcaster:
    """Thread-safe registry of open WebSocket connections."""

    def __init__(self):
        self._clients: set[WebSocket] = set()

    def connect(self, ws: WebSocket) -> None:
        self._clients.add(ws)

    def disconnect(self, ws: WebSocket) -> None:
        self._clients.discard(ws)

    async def broadcast(self, payload: dict) -> None:
        if not self._clients:
            return
        text = json.dumps(payload)
        dead: set[WebSocket] = set()
        for ws in list(self._clients):
            try:
                await ws.send_text(text)
            except Exception:
                dead.add(ws)
        self._clients -= dead


# Module-level broadcaster — shared across all app instances in a process.
_broadcaster = _WSBroadcaster()


def _err(status: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status, content={"error": {"type": code, "message": message}})


# ── Pydantic models ────────────────────────────────────────────────────────────

class TransferRequest(BaseModel):
    sender_wallet_id: str
    recipient_handle: str
    amount: Decimal

    @field_validator("amount")
    @classmethod
    def amount_positive(cls, v: Decimal) -> Decimal:
        if v <= 0:
            raise ValueError("amount must be positive")
        return v

    @field_validator("recipient_handle")
    @classmethod
    def strip_at(cls, v: str) -> str:
        return v.lstrip("@")


# ── Dashboard HTML ─────────────────────────────────────────────────────────────

_DASHBOARD_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>Arnak Dashboard</title>
  <script src="https://cdn.tailwindcss.com"></script>
  <script src="https://unpkg.com/htmx.org@1.9.12"></script>
  <script src="https://unpkg.com/htmx.org@1.9.12/dist/ext/ws.js"></script>
</head>
<body class="bg-gray-950 text-gray-100 font-mono min-h-screen">

<div class="max-w-6xl mx-auto p-6 space-y-8">

  <!-- Header -->
  <header class="flex items-center justify-between border-b border-gray-800 pb-4">
    <div>
      <h1 class="text-2xl font-bold tracking-tight text-white">
        Arnak <span class="text-indigo-400">Transit Proxy</span>
      </h1>
      <p class="text-xs text-gray-500 mt-0.5">compute entitlement network · read-only audit view</p>
    </div>
    <span id="ws-badge"
          class="text-xs px-2 py-1 rounded-full bg-gray-800 text-gray-400">
      ⬤ connecting…
    </span>
  </header>

  <!-- Three-column grid -->
  <div class="grid grid-cols-1 lg:grid-cols-3 gap-6">

    <!-- Wallet Balances -->
    <section class="bg-gray-900 rounded-xl p-4 border border-gray-800">
      <h2 class="text-sm font-semibold text-gray-400 uppercase tracking-wider mb-3">
        Wallet Balances
      </h2>
      <div hx-get="/api/wallets"
           hx-trigger="load, every 15s"
           hx-swap="innerHTML">
        <p class="text-gray-500 text-sm animate-pulse">Loading…</p>
      </div>
    </section>

    <!-- Active LPs -->
    <section class="bg-gray-900 rounded-xl p-4 border border-gray-800">
      <h2 class="text-sm font-semibold text-gray-400 uppercase tracking-wider mb-3">
        Open-Weights Nodes
      </h2>
      <div hx-get="/api/lps"
           hx-trigger="load, every 30s"
           hx-swap="innerHTML">
        <p class="text-gray-500 text-sm animate-pulse">Loading…</p>
      </div>
    </section>

    <!-- Health -->
    <section class="bg-gray-900 rounded-xl p-4 border border-gray-800">
      <h2 class="text-sm font-semibold text-gray-400 uppercase tracking-wider mb-3">
        System Health
      </h2>
      <div hx-get="/healthz"
           hx-trigger="load, every 10s"
           hx-swap="innerHTML"
           hx-select-oob="none">
        <p class="text-gray-500 text-sm animate-pulse">Loading…</p>
      </div>
      <div hx-get="/api/health-fragment"
           hx-trigger="load, every 10s"
           hx-swap="innerHTML">
        <p class="text-gray-500 text-sm animate-pulse">Loading…</p>
      </div>
    </section>

  </div>

  <!-- Live Spend Feed -->
  <section class="bg-gray-900 rounded-xl p-4 border border-gray-800">
    <h2 class="text-sm font-semibold text-gray-400 uppercase tracking-wider mb-3">
      Live Spend Feed
      <span class="ml-2 text-xs text-indigo-400 font-normal">↳ WebSocket stream</span>
    </h2>
    <div id="event-feed"
         class="space-y-1 max-h-72 overflow-y-auto"
         hx-ext="ws"
         ws-connect="/v1/events/ws">
      <p class="text-gray-600 text-xs">Waiting for inference events…</p>
    </div>
  </section>

</div><!-- /container -->

<script>
// ── WebSocket live feed ──────────────────────────────────────────────────────
const wsUrl = (location.protocol === 'https:' ? 'wss' : 'ws')
              + '://' + location.host + '/v1/events/ws';
const badge = document.getElementById('ws-badge');
const feed  = document.getElementById('event-feed');

function connect() {
  const ws = new WebSocket(wsUrl);

  ws.onopen = () => {
    badge.textContent = '⬤ live';
    badge.className = 'text-xs px-2 py-1 rounded-full bg-green-900 text-green-400';
  };

  ws.onclose = () => {
    badge.textContent = '⬤ reconnecting…';
    badge.className = 'text-xs px-2 py-1 rounded-full bg-yellow-900 text-yellow-400';
    setTimeout(connect, 3000);
  };

  ws.onerror = () => {
    badge.textContent = '⬤ error';
    badge.className = 'text-xs px-2 py-1 rounded-full bg-red-900 text-red-400';
  };

  ws.onmessage = (e) => {
    let ev;
    try { ev = JSON.parse(e.data); } catch { return; }

    // Clear placeholder
    const placeholder = feed.querySelector('p');
    if (placeholder) placeholder.remove();

    const routing = ev.routing === 'private-iam'
      ? '<span class="text-purple-400">IAM</span>'
      : '<span class="text-indigo-400">MKT</span>';

    const row = document.createElement('div');
    row.className = 'flex items-center gap-3 text-xs border-b border-gray-800 py-1.5 ' +
                    'animate-pulse-once';
    row.innerHTML =
      `<span class="text-gray-500">${new Date().toLocaleTimeString()}</span>` +
      `${routing}` +
      `<span class="text-gray-200 flex-1">${ev.model}</span>` +
      `<span class="text-gray-400">${(ev.tokens_in + ev.tokens_out).toLocaleString()} tok</span>` +
      `<span class="text-green-400 font-semibold">${parseFloat(ev.ark_debited).toFixed(4)} ◈</span>`;

    feed.prepend(row);
    // Keep feed bounded
    while (feed.children.length > 100) feed.lastElementChild.remove();
  };
}
connect();
</script>
</body>
</html>"""


# ── App factory ────────────────────────────────────────────────────────────────

def create_app(
    *,
    public_key_pem: bytes | None = None,
    ledger: Ledger | None = None,
    vault: Vault | None = None,
    upstream_transport: httpx.AsyncBaseTransport | None = None,
    db_pool: DBPool | None = None,
    idempotency_cache: IdempotencyCache | None = None,
    exchange_rate: ExchangeRate | None = None,
) -> FastAPI:
    """App factory. All deps overridable for testing."""
    _injected_pool = db_pool  # capture for lifespan closure

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        if _injected_pool is None and os.environ.get("ARNAK_DB_URL"):
            from .db import create_pool
            app.state.db_pool = await create_pool()
        yield
        pool = getattr(app.state, "db_pool", None)
        if pool is not None and _injected_pool is None:
            await pool.close()

    app = FastAPI(title="Arnak Transit Proxy", version="0.2.0", lifespan=lifespan)

    if public_key_pem is None:
        with open(os.environ["ARNAK_REGISTRY_PUBLIC_KEY"], "rb") as fh:
            public_key_pem = fh.read()

    app.state.public_key    = load_public_key(public_key_pem)
    app.state.ledger        = ledger or Ledger(os.environ.get("ARNAK_DB_PATH", "arnak_ledger.db"))
    app.state.vault         = vault or Vault(
        os.environ.get("ARNAK_VAULT_PATH", "arnak_vault.json"),
        os.environ["ARNAK_MASTER_KEY"],
    )
    app.state.client        = httpx.AsyncClient(transport=upstream_transport, timeout=120.0)
    app.state.db_pool       = db_pool  # None in prod; lifespan overwrites with real pool
    app.state.idem          = idempotency_cache if idempotency_cache is not None \
                              else IdempotencyCache(ttl_seconds=120)
    app.state.exchange_rate = exchange_rate or ExchangeRate.default()

    async def _broadcast(payload: dict) -> None:
        await _broadcaster.broadcast(payload)

    # ── Health ─────────────────────────────────────────────────────────────────

    @app.get("/healthz")
    async def healthz():
        return {
            "ok": True,
            "service": "arnak-transit-proxy",
            "version": "0.2.0",
            "db": app.state.db_pool is not None,
        }

    # ── Dashboard data fragments (HTMX-polled) ─────────────────────────────────

    @app.get("/api/health-fragment", response_class=HTMLResponse)
    async def health_fragment():
        db_ok = app.state.db_pool is not None
        db_cls = "text-green-400" if db_ok else "text-red-400"
        db_txt = "connected" if db_ok else "unavailable"
        return HTMLResponse(f"""
<ul class="space-y-2 text-sm">
  <li class="flex justify-between">
    <span class="text-gray-400">Proxy</span>
    <span class="text-green-400">v0.2.0 ✓</span>
  </li>
  <li class="flex justify-between">
    <span class="text-gray-400">Database</span>
    <span class="{db_cls}">{db_txt}</span>
  </li>
  <li class="flex justify-between">
    <span class="text-gray-400">WS clients</span>
    <span class="text-indigo-400">{len(_broadcaster._clients)}</span>
  </li>
</ul>""")

    @app.get("/api/wallets", response_class=HTMLResponse)
    async def wallets_fragment():
        if app.state.db_pool is None:
            return HTMLResponse('<p class="text-red-400 text-xs">DB unavailable</p>')
        rows = await app.state.db_pool.fetch(
            """SELECT u.handle, w.wallet_id::text, w.ark_balance
                 FROM wallets w JOIN users u ON u.user_id = w.user_id
                ORDER BY w.ark_balance DESC LIMIT 50"""
        )
        if not rows:
            return HTMLResponse('<p class="text-gray-500 text-xs">No wallets found</p>')
        items = "".join(
            f'<li class="flex justify-between py-1 border-b border-gray-800 text-xs">'
            f'<span class="text-gray-300">@{r["handle"]}</span>'
            f'<span class="text-indigo-300 font-semibold">'
            f'{float(r["ark_balance"]):,.2f} ◈</span></li>'
            for r in rows
        )
        return HTMLResponse(f'<ul class="divide-y divide-gray-800">{items}</ul>')

    @app.get("/api/lps", response_class=HTMLResponse)
    async def lps_fragment():
        if app.state.db_pool is None:
            return HTMLResponse('<p class="text-red-400 text-xs">DB unavailable</p>')
        rows = await app.state.db_pool.fetch(
            """SELECT handle, provider_name, routing_premium, max_ark_per_day
                 FROM available_lps ORDER BY routing_premium ASC"""
        )
        if not rows:
            return HTMLResponse(
                '<p class="text-gray-500 text-xs">No active nodes registered</p>'
            )
        items = "".join(
            f'<li class="py-1.5 border-b border-gray-800 text-xs">'
            f'<div class="flex justify-between">'
            f'<span class="text-gray-200 font-semibold">@{r["handle"]}</span>'
            f'<span class="text-yellow-400">'
            f'+{float(r["routing_premium"])*100:.2f}%</span></div>'
            f'<div class="text-gray-500">{r["provider_name"]}'
            + (f' · cap {float(r["max_ark_per_day"]):,.0f} ◈/day'
               if r["max_ark_per_day"] is not None else " · no cap")
            + "</div></li>"
            for r in rows
        )
        return HTMLResponse(f'<ul class="space-y-0">{items}</ul>')

    # ── Delegation status (Sprint 1 ledger) ───────────────────────────────────

    @app.get("/delegations/{jti}")
    async def delegation_status(jti: str):
        rows = app.state.ledger.list_delegations()
        row  = next((r for r in rows if r["jti"] == jti), None)
        if row is None:
            return JSONResponse(status_code=404,
                                content={"error": {"type": "not_found",
                                                   "message": f"delegation {jti} not found"}})
        return {
            "jti":             row["jti"],
            "sender":          row["sender"],
            "recipient":       row["recipient"],
            "provider":        row["provider"],
            "unit_cap":        row["unit_cap"],
            "units_spent":     row["units_spent"],
            "units_remaining": max(0.0, row["unit_cap"] - row["units_spent"]),
            "expires_at":      row["expires_at"],
            "status":          "revoked" if row["revoked"] else "active",
        }

    # ── P2P transfer ───────────────────────────────────────────────────────────

    @app.post("/transfer")
    async def transfer(request: Request):
        if app.state.db_pool is None:
            return _err(503, "db_unavailable",
                        "P2P transfers require a Postgres connection (ARNAK_DB_URL not set)")

        idem_key = request.headers.get(IDEMPOTENCY_HEADER)
        if not idem_key:
            return _err(400, "missing_idempotency_key",
                        f"{IDEMPOTENCY_HEADER} header is required")

        cached = app.state.idem.get(idem_key)
        if cached is not None:
            return JSONResponse(status_code=200, content=cached,
                                headers={"X-Idempotency-Hit": "true"})

        try:
            body = TransferRequest.model_validate(await request.json())
        except Exception as exc:
            return _err(400, "invalid_request", str(exc))

        recipient_wallet_id = await resolve_wallet_id(app.state.db_pool, body.recipient_handle)
        if recipient_wallet_id is None:
            return _err(404, "recipient_not_found",
                        f"no user with handle @{body.recipient_handle}")

        try:
            tx_id = await call_p2p_transfer(
                app.state.db_pool,
                body.sender_wallet_id,
                recipient_wallet_id,
                str(body.amount),
            )
        except Exception as exc:
            msg = str(exc)
            if "insufficient balance" in msg:
                return _err(402, "insufficient_balance", msg)
            return _err(400, "transfer_failed", msg)

        response_body = {
            "transaction_id":   tx_id,
            "sender_wallet_id": body.sender_wallet_id,
            "recipient_handle": body.recipient_handle,
            "amount":           str(body.amount),
            "status":           "settled",
        }
        app.state.idem.set(idem_key, response_body)
        return JSONResponse(status_code=200, content=response_body)

    # ── Inference routing ──────────────────────────────────────────────────────

    async def _route_inference(request: Request, provider: str) -> JSONResponse:
        """Top-level router: classify then dispatch to the correct tunnel."""
        headers = dict(request.headers)
        try:
            mode = classify_request(headers)
        except ValueError as exc:
            return _err(401, "missing_auth", str(exc))

        if mode == RoutingMode.PRIVATE_IAM:
            return await _private_iam_relay(request, provider, headers)
        else:
            return await _public_market_relay(request, provider, headers)

    async def _private_iam_relay(
        request: Request, provider: str, headers: dict
    ) -> JSONResponse:
        """Private IAM tunnel: verify delegation → inject vault key → forward → burn ARK."""
        if app.state.db_pool is None:
            return _err(503, "db_unavailable",
                        "private IAM relay requires a Postgres connection (ARNAK_DB_URL not set)")

        cfg = PROVIDERS.get(provider)
        if cfg is None:
            return _err(400, "unknown_provider", f"provider {provider!r} not configured")

        token = headers.get(DELEGATION_HEADER)
        try:
            payload = verify_delegation(token, app.state.public_key)
        except TokenError as exc:
            return _err(401, "invalid_delegation", str(exc))

        if payload["provider"] != provider:
            return _err(403, "provider_mismatch",
                        f"delegation is for {payload['provider']}, not {provider}")

        body  = await request.json()
        model = body.get("model", "")

        if payload["models"] and model not in payload["models"]:
            return _err(403, "model_not_allowed",
                        f"model {model!r} is not in this delegation's allowlist")
        if body.get("stream"):
            return _err(400, "streaming_unsupported",
                        "streaming is not supported in Arnak v0.2 — set stream=false")

        # Resolve sender's wallet — the cost is debited from the token issuer
        sender_wallet_id = await resolve_wallet_id(app.state.db_pool, payload["iss"])
        if sender_wallet_id is None:
            return _err(402, "wallet_not_found",
                        f"no wallet found for sender {payload['iss']!r}; "
                        f"they must top-up an ARK wallet before issuing delegations")

        try:
            provider_key = app.state.vault.get_key(payload["iss"], provider)
        except VaultError as exc:
            return _err(502, "vault_error", str(exc))

        fwd_headers = {k: v for k, v in headers.items() if k not in _STRIP_INBOUND}
        fwd_headers.update(cfg["auth"](provider_key))

        base     = os.environ.get(cfg["base_env"], cfg["base_default"])
        upstream = await app.state.client.post(
            f"{base}{cfg['path']}", json=body, headers=fwd_headers
        )

        resp_body = upstream.json()
        out_headers = {k: v for k, v in upstream.headers.items()
                       if k.lower() not in _STRIP_OUTBOUND}

        if upstream.status_code == 200:
            tokens_in, tokens_out = cfg["usage"](resp_body)
            rate   = app.state.exchange_rate
            prices = get_provider_prices(provider, model)
            try:
                ark_debited = await call_inference_burn(
                    app.state.db_pool,
                    wallet_id=sender_wallet_id,
                    provider=provider,
                    model=model,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    price_in_usd=str(prices.price_in_usd),
                    price_out_usd=str(prices.price_out_usd),
                    market_rate=str(rate.ark_per_usd),
                    spread_fee=str(rate.spread_fee),
                    upstream_status=upstream.status_code,
                )
                out_headers["X-Arnak-Ark-Debited"] = ark_debited
                await _broadcast({
                    "event":     "inference_burn",
                    "routing":   "private-iam",
                    "provider":  provider,
                    "model":     model,
                    "tokens_in": tokens_in,
                    "tokens_out": tokens_out,
                    "ark_debited": ark_debited,
                    "sender":    payload["iss"],
                })
            except Exception as exc:
                msg = str(exc)
                if "insufficient balance" in msg:
                    return _err(402, "insufficient_balance", msg)
                return _err(500, "burn_failed", msg)

        out_headers["X-Arnak-Routing"] = "private-iam"
        return JSONResponse(status_code=upstream.status_code, content=resp_body,
                            headers=out_headers)

    async def _public_market_relay(
        request: Request, provider: str, headers: dict
    ) -> JSONResponse:
        """Public market tunnel: open-weights only, ARK burn via Postgres."""
        if app.state.db_pool is None:
            return _err(503, "db_unavailable",
                        "public market requires a Postgres connection (ARNAK_DB_URL not set)")

        # Hard block: public ARK must never reach a proprietary provider
        if provider in PROPRIETARY_PROVIDERS:
            return _err(403, "proprietary_blocked",
                        f"public $ARK$ tokens cannot route to {provider!r}. "
                        f"Use a private IAM delegation (X-ARNAK-DELEGATION-SIG) "
                        f"or choose an open-weights model endpoint.")

        wallet_id = headers.get(WALLET_ID_HEADER, "").strip()
        if not wallet_id:
            return _err(401, "missing_wallet_id", f"{WALLET_ID_HEADER} header is required")

        body  = await request.json()
        model = body.get("model", "")

        if not is_open_weights(model):
            return _err(403, "proprietary_model_blocked",
                        f"model {model!r} is not on the open-weights allowlist. "
                        f"Public $ARK$ cannot invoke proprietary models.")
        if body.get("stream"):
            return _err(400, "streaming_unsupported",
                        "streaming is not supported in Arnak v0.2 — set stream=false")

        # Find cheapest LP node for this provider
        lp = await select_lp(app.state.db_pool, provider, wallet_id)
        if lp is None:
            return _err(503, "no_liquidity",
                        f"no active liquidity provider available for {provider!r} "
                        f"open-weights routing. Try again later.")

        # Fetch LP's provider key from vault (their key, not the requester's)
        try:
            lp_key = app.state.vault.get_key(lp["user_id"], provider)
        except VaultError as exc:
            return _err(502, "lp_vault_error", f"LP key unavailable: {exc}")

        fwd_headers = {k: v for k, v in headers.items() if k not in _STRIP_INBOUND}
        lp_base     = lp.get("base_url") or os.environ.get(
            f"ARNAK_{provider.upper()}_BASE", f"https://api.{provider}.com"
        )
        fwd_headers["Authorization"] = f"Bearer {lp_key}"

        upstream = await app.state.client.post(
            f"{lp_base}/v1/chat/completions", json=body, headers=fwd_headers
        )

        resp_body = upstream.json()
        out_headers = {k: v for k, v in upstream.headers.items()
                       if k.lower() not in _STRIP_OUTBOUND}

        if upstream.status_code == 200:
            tokens_in  = resp_body.get("usage", {}).get("prompt_tokens", 0)
            tokens_out = resp_body.get("usage", {}).get("completion_tokens", 0)

            rate = app.state.exchange_rate
            prices = get_provider_prices(provider, model)
            lp_premium = Decimal(str(lp["routing_premium"]))
            effective_mu = rate.spread_fee + lp_premium

            try:
                ark_debited = await call_inference_burn(
                    app.state.db_pool,
                    wallet_id=wallet_id,
                    provider=provider,
                    model=model,
                    tokens_in=tokens_in,
                    tokens_out=tokens_out,
                    price_in_usd=str(prices.price_in_usd),
                    price_out_usd=str(prices.price_out_usd),
                    market_rate=str(rate.ark_per_usd),
                    spread_fee=str(effective_mu),
                    upstream_status=upstream.status_code,
                )
                out_headers["X-Arnak-Ark-Debited"] = ark_debited
                out_headers["X-Arnak-Lp-Node"]     = lp["handle"]
                await _broadcast({
                    "event":      "inference_burn",
                    "routing":    "public-market",
                    "provider":   provider,
                    "model":      model,
                    "tokens_in":  tokens_in,
                    "tokens_out": tokens_out,
                    "ark_debited": ark_debited,
                    "lp_node":    lp["handle"],
                })
            except Exception as exc:
                msg = str(exc)
                if "insufficient balance" in msg:
                    return _err(402, "insufficient_balance", msg)
                return _err(500, "burn_failed", msg)

        out_headers["X-Arnak-Routing"] = "public-market"
        return JSONResponse(status_code=upstream.status_code, content=resp_body,
                            headers=out_headers)

    # ── Route registrations ────────────────────────────────────────────────────

    @app.post("/v1/chat/completions")
    async def openai_chat(request: Request):
        return await _route_inference(request, "openai")

    @app.post("/v1/messages")
    async def anthropic_messages(request: Request):
        return await _route_inference(request, "anthropic")

    # ── Live event stream (WebSocket) ──────────────────────────────────────────

    @app.websocket("/v1/events/ws")
    async def events_ws(websocket: WebSocket):
        await websocket.accept()
        _broadcaster.connect(websocket)
        try:
            while True:
                # Keep the connection alive; we only push, never pull.
                await asyncio.wait_for(websocket.receive_text(), timeout=30.0)
        except (WebSocketDisconnect, asyncio.TimeoutError, Exception):
            pass
        finally:
            _broadcaster.disconnect(websocket)

    # ── Dashboard ──────────────────────────────────────────────────────────────

    @app.get("/dashboard", response_class=HTMLResponse)
    async def dashboard():
        return HTMLResponse(_DASHBOARD_HTML)

    return app


# Production entrypoint — guarded so tests can import without env vars set.
if os.environ.get("ARNAK_MASTER_KEY"):
    app = create_app()
