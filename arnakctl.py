#!/usr/bin/env python3
"""arnakctl — operator CLI for the Arnak registry.

  python arnakctl.py init
  python arnakctl.py add-key   --owner acme-corp --provider anthropic --api-key sk-ant-...
  python arnakctl.py delegate  --sender acme-corp --recipient agency@vendor.com \
                               --provider anthropic --units 5000000 --days 30 \
                               --models claude-sonnet-4-6
  python arnakctl.py status
  python arnakctl.py revoke    --jti <jti>

  python arnakctl.py wallet balance --wallet-id <uuid>
  python arnakctl.py wallet send    --wallet-id <uuid> <recipient_handle> <amount>

  python arnakctl.py market list
"""

from __future__ import annotations

import argparse
import os
import sys
import uuid
from decimal import Decimal, InvalidOperation
from pathlib import Path

from cryptography.fernet import Fernet

from arnak.crypto import generate_keypair, issue_delegation, load_private_key
from arnak.ledger import Ledger
from arnak.vault import Vault


def _env(name: str, default: str | None = None) -> str:
    val = os.environ.get(name, default)
    if val is None:
        sys.exit(f"error: set {name} (run `arnakctl.py init` first, see .env.example)")
    return val


def _db_url() -> str:
    return _env("ARNAK_DB_URL", "postgresql://arnak:arnak_dev@localhost:5432/arnak")


def _proxy_url() -> str:
    return _env("ARNAK_PROXY_URL", "http://localhost:8402")


# ── Postgres helpers (sync via psycopg2 so no async event loop needed) ──────


def _pg_connect():
    try:
        import psycopg2
        import psycopg2.extras
    except ImportError:
        sys.exit("error: psycopg2-binary is required — pip install psycopg2-binary")
    conn = psycopg2.connect(_db_url(), cursor_factory=psycopg2.extras.RealDictCursor)
    conn.autocommit = True
    return conn


# ── Original commands ────────────────────────────────────────────────────────


def cmd_init(_args) -> None:
    keys = Path("keys")
    keys.mkdir(exist_ok=True)
    priv_path, pub_path = keys / "registry_private.pem", keys / "registry_public.pem"
    if priv_path.exists():
        sys.exit("error: keys/registry_private.pem already exists — refusing to overwrite")
    priv, pub = generate_keypair()
    priv_path.write_bytes(priv)
    priv_path.chmod(0o600)
    pub_path.write_bytes(pub)
    print("Registry keypair written to keys/")
    print("\nAdd to your .env:")
    print(f"ARNAK_MASTER_KEY={Fernet.generate_key().decode()}")
    print(f"ARNAK_REGISTRY_PRIVATE_KEY={priv_path}")
    print(f"ARNAK_REGISTRY_PUBLIC_KEY={pub_path}")


def cmd_add_key(args) -> None:
    vault = Vault(_env("ARNAK_VAULT_PATH", "arnak_vault.json"), _env("ARNAK_MASTER_KEY"))
    vault.store_key(args.owner, args.provider, args.api_key)
    print(f"Stored encrypted {args.provider} key for {args.owner}")


def cmd_delegate(args) -> None:
    pem = Path(_env("ARNAK_REGISTRY_PRIVATE_KEY", "keys/registry_private.pem")).read_bytes()
    token, payload = issue_delegation(
        load_private_key(pem),
        sender=args.sender,
        recipient=args.recipient,
        provider=args.provider,
        unit_cap=args.units,
        ttl_seconds=args.days * 86_400,
        models=args.models.split(",") if args.models else None,
    )
    Ledger(_env("ARNAK_DB_PATH", "arnak_ledger.db")).register(payload)
    print(f"Delegation {payload['jti']} created.")
    print(f"  {args.sender} -> {args.recipient}: {args.units:,} units, "
          f"{args.provider}, expires in {args.days}d")
    print("\nSend this token to the recipient (they set it as "
          "X-ARNAK-DELEGATION-SIG):\n")
    print(token)


def cmd_status(_args) -> None:
    rows = Ledger(_env("ARNAK_DB_PATH", "arnak_ledger.db")).list_delegations()
    if not rows:
        print("No delegations.")
        return
    for r in rows:
        state = "REVOKED" if r["revoked"] else "active"
        print(f"{r['jti'][:8]}  {r['sender']} -> {r['recipient']}  "
              f"{r['units_spent']:.1f}/{r['unit_cap']:.0f} units  "
              f"{r['provider']}  [{state}]")


def cmd_revoke(args) -> None:
    Ledger(_env("ARNAK_DB_PATH", "arnak_ledger.db")).revoke(args.jti)
    print(f"Delegation {args.jti} revoked.")


# ── wallet balance ────────────────────────────────────────────────────────────


def _resolve_wallet(conn, wallet_or_handle: str) -> tuple[str, str]:
    """Return (wallet_id, handle) for a UUID wallet-id or @handle string.

    Exits with a clear error if not found.
    """
    handle = wallet_or_handle.lstrip("@")
    with conn.cursor() as cur:
        # Try handle first (cheaper and more user-friendly)
        cur.execute(
            """SELECT w.wallet_id::text, u.handle
                 FROM wallets w JOIN users u ON u.user_id = w.user_id
                WHERE u.handle = %s""",
            (handle,),
        )
        row = cur.fetchone()
        if row:
            return row["wallet_id"], row["handle"]

        # Fall back to UUID lookup
        try:
            uuid.UUID(wallet_or_handle)
        except ValueError:
            sys.exit(f"error: no user with handle @{handle!r} and {wallet_or_handle!r} "
                     f"is not a valid UUID")
        cur.execute(
            """SELECT w.wallet_id::text, u.handle
                 FROM wallets w JOIN users u ON u.user_id = w.user_id
                WHERE w.wallet_id = %s::uuid""",
            (wallet_or_handle,),
        )
        row = cur.fetchone()
        if row is None:
            sys.exit(f"error: wallet {wallet_or_handle!r} not found")
        return row["wallet_id"], row["handle"]


def cmd_wallet_balance(args) -> None:
    """Query Postgres for the wallet's current $ARK$ balance."""
    conn = _pg_connect()
    wallet_id, handle = _resolve_wallet(conn, args.wallet_id)
    with conn.cursor() as cur:
        cur.execute("SELECT ark_balance FROM wallets WHERE wallet_id = %s::uuid", (wallet_id,))
        row = cur.fetchone()
    conn.close()

    balance = Decimal(str(row["ark_balance"]))
    print(f"Wallet  : {wallet_id}")
    print(f"Handle  : @{handle}")
    print(f"Balance : {balance:,.6f} $ARK$")


# ── wallet send ───────────────────────────────────────────────────────────────


def cmd_wallet_send(args) -> None:
    """POST /transfer to the proxy; auto-generates an idempotency key."""
    try:
        amount = Decimal(args.amount)
    except InvalidOperation:
        sys.exit(f"error: {args.amount!r} is not a valid decimal amount")
    if amount <= 0:
        sys.exit("error: amount must be positive")

    try:
        import httpx
    except ImportError:
        sys.exit("error: httpx is required — pip install httpx")

    # Resolve sender handle → wallet UUID if needed
    conn = _pg_connect()
    sender_wallet_id, sender_handle = _resolve_wallet(conn, args.wallet_id)
    conn.close()

    idem_key = str(uuid.uuid4())
    payload = {
        "sender_wallet_id": sender_wallet_id,
        "recipient_handle": args.recipient_handle,
        "amount": str(amount),
    }

    r = httpx.post(
        f"{_proxy_url()}/transfer",
        json=payload,
        headers={"X-Idempotency-Key": idem_key},
        timeout=30.0,
    )

    if r.status_code == 200:
        body = r.json()
        hit = r.headers.get("X-Idempotency-Hit", "false")
        print(f"Transfer settled{' (idempotency hit)' if hit == 'true' else ''}")
        print(f"  Transaction : {body['transaction_id']}")
        print(f"  From        : @{sender_handle}  ({sender_wallet_id})")
        print(f"  To          : @{body['recipient_handle']}")
        print(f"  Amount      : {Decimal(body['amount']):,.6f} $ARK$")
        print(f"  Idem key    : {idem_key}")
    else:
        err = r.json().get("error", {})
        sys.exit(f"error [{r.status_code}] {err.get('type','')}: {err.get('message', r.text)}")


# ── market list ───────────────────────────────────────────────────────────────


def cmd_market_list(_args) -> None:
    """Print active open-weights LP nodes from the available_lps view."""
    conn = _pg_connect()
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT handle, provider_name, routing_premium, max_ark_per_day
              FROM available_lps
             ORDER BY routing_premium ASC, handle ASC
            """
        )
        rows = cur.fetchall()
    conn.close()

    if not rows:
        print("No active liquidity providers registered.")
        return

    col_w = [20, 20, 10, 12]
    header = (
        f"{'HANDLE':<{col_w[0]}}  {'PROVIDER':<{col_w[1]}}  "
        f"{'PREMIUM':>{col_w[2]}}  {'DAILY CAP':>{col_w[3]}}"
    )
    print(header)
    print("─" * (sum(col_w) + 6))

    for r in rows:
        premium = Decimal(str(r["routing_premium"]))
        cap = Decimal(str(r["max_ark_per_day"])) if r["max_ark_per_day"] is not None else None
        cap_str = f"{cap:,.0f} ◈/day" if cap is not None else "unlimited"
        print(
            f"{'@' + r['handle']:<{col_w[0]}}  "
            f"{r['provider_name']:<{col_w[1]}}  "
            f"{float(premium)*100:>{col_w[2]-1}.3f}%  "
            f"{cap_str:>{col_w[3]}}"
        )

    print(f"\n{len(rows)} active node{'s' if len(rows) != 1 else ''}")


# ── CLI wiring ────────────────────────────────────────────────────────────────


def main() -> None:
    p = argparse.ArgumentParser(prog="arnakctl")
    sub = p.add_subparsers(dest="cmd", required=True)

    # ── original sub-commands ────────────────────────────────────────────────
    sub.add_parser("init").set_defaults(fn=cmd_init)

    ak = sub.add_parser("add-key")
    ak.add_argument("--owner", required=True)
    ak.add_argument("--provider", required=True, choices=["openai", "anthropic"])
    ak.add_argument("--api-key", required=True)
    ak.set_defaults(fn=cmd_add_key)

    d = sub.add_parser("delegate")
    d.add_argument("--sender", required=True)
    d.add_argument("--recipient", required=True)
    d.add_argument("--provider", required=True, choices=["openai", "anthropic"])
    d.add_argument("--units", required=True, type=float)
    d.add_argument("--days", type=int, default=30)
    d.add_argument("--models", help="comma-separated allowlist (default: all)")
    d.set_defaults(fn=cmd_delegate)

    sub.add_parser("status").set_defaults(fn=cmd_status)

    rv = sub.add_parser("revoke")
    rv.add_argument("--jti", required=True)
    rv.set_defaults(fn=cmd_revoke)

    # ── wallet sub-command group ─────────────────────────────────────────────
    wallet_p = sub.add_parser("wallet", help="manage $ARK$ wallets")
    wallet_sub = wallet_p.add_subparsers(dest="wallet_cmd", required=True)

    wb = wallet_sub.add_parser("balance", help="show $ARK$ balance",
                               usage="arnakctl wallet balance <handle|uuid>")
    wb.add_argument("wallet_id", metavar="handle|uuid",
                    help="@handle or wallet UUID")
    wb.set_defaults(fn=cmd_wallet_balance)

    ws = wallet_sub.add_parser("send", help="send $ARK$ to another user",
                               usage="arnakctl wallet send <sender> <recipient> <amount>")
    ws.add_argument("wallet_id", metavar="sender",
                    help="sender @handle or wallet UUID")
    ws.add_argument("recipient_handle", metavar="recipient",
                    help="recipient @handle")
    ws.add_argument("amount", help="$ARK$ amount (decimal)")
    ws.set_defaults(fn=cmd_wallet_send)

    # ── market sub-command group ─────────────────────────────────────────────
    market_p = sub.add_parser("market", help="open-weights compute market")
    market_sub = market_p.add_subparsers(dest="market_cmd", required=True)

    ml = market_sub.add_parser("list", help="list active LP nodes")
    ml.set_defaults(fn=cmd_market_list)

    args = p.parse_args()
    args.fn(args)


if __name__ == "__main__":
    main()
