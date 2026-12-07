# Arnak — Compute Entitlement Network

> **Exploratory prototype** · Built to learn, think, and experiment with one question:
> *What does it look like when compute becomes a natively transferable asset?*

---

## Why I Built This

We are entering an era where AI agents will autonomously consume compute — spinning up models, chaining calls, paying for inference — without a human approving each request. That future raises a question I find genuinely fascinating:

**How do you govern access to compute the way you govern access to money?**

Today, sharing AI API access means handing over a raw secret key. There is no concept of a spending limit, a time-bound grant, or a revocable credential. It is all-or-nothing. That is not how financial infrastructure works, and I do not think it is how compute infrastructure will work either.

Arnak is my attempt to prototype what comes next: a system where compute credits can be **delegated, metered, transferred, and burned on-chain** — without the holder ever seeing the underlying key.

This is not production software. It is a learning artifact, a working system I tried to build to reason concretely about primitives that I believe will matter a great deal as agentic workflows become the default mode of AI interaction.

---

## What Arnak Does

```
┌─────────────────────────────────────────────────────────────────┐
│                         ARNAK SYSTEM                            │
│                                                                 │
│  ┌──────────┐   signs delegation token   ┌──────────────────┐  │
│  │  Sender  │ ─────────────────────────► │  Arnak Registry  │  │
│  │ (acme)   │                            │  (Ed25519 keys)  │  │
│  └──────────┘                            └──────────────────┘  │
│       │                                                         │
│       │  gives token to                                         │
│       ▼                                                         │
│  ┌──────────┐   X-ARNAK-DELEGATION-SIG   ┌──────────────────┐  │
│  │Recipient │ ─────────────────────────► │  Transit Proxy   │  │
│  │ (agency) │                            │  :8402           │  │
│  └──────────┘        or                  └────────┬─────────┘  │
│                 X-ARNAK-WALLET-ID                 │            │
│                 (public market)                   │ injects key│
│                                                   ▼            │
│                                          ┌──────────────────┐  │
│                                          │  AI Provider     │  │
│                                          │  (OpenAI / LP)   │  │
│                                          └──────────────────┘  │
│                                                                 │
│  Postgres ledger tracks every burn. $ARK$ debited per call.     │
└─────────────────────────────────────────────────────────────────┘
```

There are two routing modes:

| Mode | Auth header | Who pays | Allowed providers |
|---|---|---|---|
| **Private IAM** | `X-ARNAK-DELEGATION-SIG` | Token issuer's ARK wallet | Any (OpenAI, Anthropic, …) |
| **Public Market** | `X-ARNAK-WALLET-ID` | Caller's ARK wallet | Open-weights only (Llama, DeepSeek, Mistral) |

The segregation is enforced in code. A public ARK token **physically cannot reach** a proprietary provider key — the routes do not touch.

---

## The $ARK$ Token

$ARK$ is the universal unit of compute credit in this prototype:

```
C_ark = ((T_in × P_in) + (T_out × P_out)) × R_market × (1 + μ)
```

Where:
- `T_in / T_out` — prompt and completion token counts
- `P_in / P_out` — provider's USD price per token
- `R_market` — ARK/USD exchange rate (configurable, default 1000 ARK/USD)
- `μ` — spread fee + LP routing premium

Every inference call burns ARK from the sender's wallet via a PostgreSQL stored procedure with `SELECT FOR UPDATE` row-locking. No double-spends. No float drift (all arithmetic is `Decimal`).

---

## What Is Actually Built

This is a working system, not a mockup.

| Component | Description |
|---|---|
| **Ed25519 delegation tokens** | Signed capability grants with TTL, unit cap, and optional model allowlist |
| **Fernet-encrypted vault** | Non-custodial: each user owns their own encrypted key row |
| **FastAPI proxy** (`arnak/proxy.py`) | Dual-routing engine with lifespan Postgres pool, WebSocket broadcaster |
| **PostgreSQL schema** | `wallets`, `transactions`, `inference_logs`, `liquidity_providers`, `available_lps` view |
| **Atomic stored procedures** | `p2p_transfer()` and `inference_burn()` with row-level locking |
| **ARK exchange router** (`arnak/exchange.py`) | Decimal cost engine, LP selection by cheapest premium |
| **Idempotency cache** | TTL cache with injectable clock — blocks double-submit on `/transfer` |
| **P2P transfer endpoint** | `POST /transfer` — wallet-to-wallet ARK with idempotency guard |
| **Live dashboard** (`GET /dashboard`) | Tailwind + HTMX — wallet balances, LP nodes, real-time spend feed via WebSocket |
| **CLI** (`arnakctl.py`) | `wallet balance`, `wallet send`, `market list`, `delegate`, `revoke` |
| **Docker Compose** | Postgres 16 + proxy, auto-migrates on first boot |
| **82 tests** | Full mock coverage via `DBPool` protocol — no live DB required for CI |

---

## Quickstart

```bash
# 1. Clone and install
git clone https://github.com/EthanHodgkin/arnak.git
cd arnak
pip install -r requirements.txt

# 2. Generate keys and master encryption key
python arnakctl.py init
# Copy the printed lines into .env

# 3. Spin up Postgres + proxy
docker compose up -d

# 4. Verify the database
python scripts/verify_db.py
```

The proxy is now running at `http://localhost:8402`.
The dashboard is at `http://localhost:8402/dashboard`.

---

## CLI Usage

```bash
# Check a wallet balance
python arnakctl.py wallet balance acme-corp

# Transfer ARK between wallets
python arnakctl.py wallet send acme-corp alice 250.00

# List active open-weights compute nodes
python arnakctl.py market list

# Issue a delegation token (private IAM path)
python arnakctl.py delegate \
  --sender acme-corp \
  --recipient agency@vendor.com \
  --provider openai \
  --units 5000 \
  --days 30
```

---

## Project Layout

```
arnak/
├── crypto.py          Ed25519 token issuance and verification
├── vault.py           Fernet-encrypted provider key storage (non-custodial)
├── ledger.py          SQLite delegation ledger (Sprint 1 / private IAM audit)
├── db.py              asyncpg pool, DBPool protocol, stored proc helpers
├── exchange.py        ARK cost engine, LP router, Decimal arithmetic
├── idempotency.py     TTL cache with injectable clock
├── routing.py         Dual-routing classifier, open-weights allowlist
└── proxy.py           FastAPI app factory — all deps injectable

migrations/
├── 001_schema.sql     Full Postgres schema (tables, views, stored procs)
└── 002_seed.sql       Default exchange rate + arnak-node user

tests/
├── test_arnak.py      Private IAM relay (14 tests)
├── test_exchange.py   ARK cost engine (14 tests)
├── test_routing.py    Dual-routing compliance (22 tests)
├── test_transfer.py   P2P transfer + idempotency (11 tests)
└── test_arnakctl.py   CLI wallet + market commands (21 tests)

arnakctl.py            Operator CLI
docker-compose.yml     Postgres 16 + proxy stack
schema.sql             Canonical schema reference
STRATEGY.md            Market positioning memo
```

---

## Run the Tests

```bash
pytest tests/ -v
# 82 passed
```

No live database required — all Postgres calls are mocked via the `DBPool` protocol.

---

## What I Am Thinking About

Building this surfaced a set of questions I keep returning to:

**On agentic payments:**
Agents will need to pay for compute at inference time, not at billing-cycle time. The latency between "request" and "payment authorization" is currently unbounded. That gap is where fraud lives. A credential that is simultaneously an authorization token *and* a spend limit — cryptographically enforced — collapses that gap.

**On non-custodial compute:**
The design decision I am most proud of here is the vault schema: `UNIQUE(user_id, provider_name)`. Arnak never holds a master key. Each user's provider credentials are encrypted with *their own* Fernet key. The proxy operator cannot impersonate users. This matters enormously for the trust model of any infrastructure layer sitting between enterprises and their AI providers.

**On the open-weights / proprietary split:**
The routing architecture enforces a hard compliance boundary: public ARK cannot reach OpenAI or Anthropic keys. This is not a policy rule stored in a database — it is a code path that does not exist. I think this structural separation will become a standard pattern as AI infrastructure matures and ToS enforcement becomes more sophisticated.

**On liquidity providers:**
The LP model (open-weights nodes that stake capacity in exchange for routing premiums) is the most speculative piece. But compute is becoming a commodity, and commodity markets develop intermediaries. The interesting question is not *whether* LP markets for inference will exist — it is what the clearing mechanism looks like.

---

## Limitations (Deliberate Scope Cuts)

- No streaming (`stream: true` returns `400`) — needs SSE chunk parsing
- No token-bucket reservation — parallel bursts can slightly overshoot caps before the burn lands
- Vault is an encrypted file, not an HSM — fine for prototyping, not for production
- Single registry signing key — per-sender keys and Verifiable Credential support are on the roadmap
- $ARK$ is not an on-chain token — the ledger is Postgres, not a smart contract

---

## Legal Note

Arnak is IAM software: users govern access to API credentials they already own. Cross-organization delegation of proprietary provider access may implicate provider Terms of Service. The public market path is architecturally restricted to open-weights models for this reason. Review with counsel before any production use.

---

*Built by Ethan Hodgkin as an exploratory prototype — summer 2025.*
*Excited about where agentic payments and compute markets are going.*
