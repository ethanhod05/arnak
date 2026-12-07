#!/usr/bin/env python3
"""Verify the Arnak Postgres instance is alive and the schema is correct.

Usage:
    python scripts/verify_db.py
    # or with a custom DSN:
    ARNAK_DB_URL=postgresql://user:pass@host:5432/arnak python scripts/verify_db.py
"""

import os
import sys

try:
    import psycopg2
except ImportError:
    sys.exit("pip install psycopg2-binary first")

DSN = os.environ.get("ARNAK_DB_URL", "postgresql://arnak:arnak_dev@localhost:5432/arnak")

GREEN, RED, RESET = "\033[32m", "\033[31m", "\033[0m"
ok  = lambda s: print(f"  {GREEN}✓{RESET} {s}")
err = lambda s: print(f"  {RED}✗{RESET} {s}")

EXPECTED_TABLES = [
    "users", "wallets", "exchange_rates", "provider_vault",
    "transactions", "inference_logs", "liquidity_providers",
]

EXPECTED_FUNCTIONS = ["p2p_transfer", "inference_burn"]

def run():
    print(f"\nConnecting to {DSN.split('@')[-1]} …")
    try:
        conn = psycopg2.connect(DSN)
    except Exception as e:
        err(f"Connection failed: {e}")
        sys.exit(1)
    ok("Connected")

    cur = conn.cursor()

    # Tables
    cur.execute("""
        SELECT table_name FROM information_schema.tables
        WHERE table_schema = 'public' AND table_type = 'BASE TABLE'
    """)
    found_tables = {r[0] for r in cur.fetchall()}
    for t in EXPECTED_TABLES:
        if t in found_tables:
            ok(f"table {t!r} exists")
        else:
            err(f"table {t!r} MISSING")

    # Stored procedures
    cur.execute("""
        SELECT routine_name FROM information_schema.routines
        WHERE routine_schema = 'public' AND routine_type = 'FUNCTION'
    """)
    found_fns = {r[0] for r in cur.fetchall()}
    for f in EXPECTED_FUNCTIONS:
        if f in found_fns:
            ok(f"function {f}() exists")
        else:
            err(f"function {f}() MISSING")

    # Seed data
    cur.execute("SELECT ark_per_usd, spread_fee, set_by FROM exchange_rates ORDER BY effective_from LIMIT 1")
    row = cur.fetchone()
    if row:
        ok(f"exchange_rates seed: 1 USD = {row[0]} ARK, spread={row[1]}, set_by={row[2]!r}")
    else:
        err("exchange_rates is empty — seed data missing")

    # Quick p2p_transfer smoke test (rolls back)
    try:
        cur.execute("BEGIN")
        cur.execute("""
            WITH
              a AS (INSERT INTO users (handle, email) VALUES ('_test_a', '_a@test') RETURNING user_id),
              b AS (INSERT INTO users (handle, email) VALUES ('_test_b', '_b@test') RETURNING user_id),
              wa AS (INSERT INTO wallets (user_id, ark_balance) SELECT user_id, 100 FROM a RETURNING wallet_id),
              wb AS (INSERT INTO wallets (user_id)              SELECT user_id       FROM b RETURNING wallet_id)
            SELECT p2p_transfer(wa.wallet_id, wb.wallet_id, 42)
              FROM wa, wb
        """)
        cur.execute("ROLLBACK")
        ok("p2p_transfer() smoke test passed (rolled back)")
    except Exception as e:
        cur.execute("ROLLBACK")
        err(f"p2p_transfer() smoke test failed: {e}")

    conn.close()
    print()

if __name__ == "__main__":
    run()
