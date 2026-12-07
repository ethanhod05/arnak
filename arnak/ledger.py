"""Sprint-1 ledger: SQLite mirror of the Postgres schema in schema.sql.

Tracks delegation balances in Arnak Units (1 Unit = 1,000 provider tokens)
and writes an append-only usage log.
"""

from __future__ import annotations

import sqlite3
import time
from pathlib import Path

UNIT_TOKENS = 1_000  # provider tokens per Arnak Unit


class LedgerError(Exception):
    pass


class DelegationRevoked(LedgerError):
    pass


class UnitsExhausted(LedgerError):
    pass


_SCHEMA = """
CREATE TABLE IF NOT EXISTS delegations (
    jti         TEXT PRIMARY KEY,
    sender      TEXT NOT NULL,
    recipient   TEXT NOT NULL,
    provider    TEXT NOT NULL,
    unit_cap    REAL NOT NULL,
    units_spent REAL NOT NULL DEFAULT 0,
    expires_at  INTEGER NOT NULL,
    revoked     INTEGER NOT NULL DEFAULT 0,
    created_at  INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS usage_events (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    time            INTEGER NOT NULL,
    jti             TEXT NOT NULL,
    model           TEXT NOT NULL,
    prompt_tokens   INTEGER NOT NULL,
    output_tokens   INTEGER NOT NULL,
    units           REAL NOT NULL,
    upstream_status INTEGER NOT NULL
);
"""


class Ledger:
    def __init__(self, db_path: str | Path):
        self.db_path = str(db_path)
        with self._conn() as conn:
            conn.executescript(_SCHEMA)

    def _conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        return conn

    def register(self, payload: dict) -> None:
        """Idempotently register a verified delegation token in the ledger."""
        with self._conn() as conn:
            conn.execute(
                """INSERT OR IGNORE INTO delegations
                   (jti, sender, recipient, provider, unit_cap, expires_at, created_at)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (
                    payload["jti"],
                    payload["iss"],
                    payload["sub"],
                    payload["provider"],
                    payload["unit_cap"],
                    payload["exp"],
                    int(time.time()),
                ),
            )

    def remaining(self, jti: str) -> float:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT unit_cap, units_spent, revoked FROM delegations WHERE jti = ?",
                (jti,),
            ).fetchone()
        if row is None:
            raise LedgerError(f"unknown delegation {jti}")
        if row["revoked"]:
            raise DelegationRevoked(f"delegation {jti} was revoked by sender")
        remaining = row["unit_cap"] - row["units_spent"]
        if remaining <= 0:
            raise UnitsExhausted(f"delegation {jti} has no units remaining")
        return remaining

    def record_usage(
        self,
        jti: str,
        model: str,
        prompt_tokens: int,
        output_tokens: int,
        upstream_status: int,
    ) -> float:
        """Deduct usage atomically. Returns remaining units."""
        units = (prompt_tokens + output_tokens) / UNIT_TOKENS
        with self._conn() as conn:
            conn.execute(
                "UPDATE delegations SET units_spent = units_spent + ? WHERE jti = ?",
                (units, jti),
            )
            conn.execute(
                """INSERT INTO usage_events
                   (time, jti, model, prompt_tokens, output_tokens, units, upstream_status)
                   VALUES (?, ?, ?, ?, ?, ?, ?)""",
                (int(time.time()), jti, model, prompt_tokens, output_tokens, units, upstream_status),
            )
            row = conn.execute(
                "SELECT unit_cap - units_spent AS rem FROM delegations WHERE jti = ?",
                (jti,),
            ).fetchone()
        return row["rem"]

    def revoke(self, jti: str) -> None:
        with self._conn() as conn:
            conn.execute("UPDATE delegations SET revoked = 1 WHERE jti = ?", (jti,))

    def list_delegations(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM delegations ORDER BY created_at DESC"
            ).fetchall()
        return [dict(r) for r in rows]
