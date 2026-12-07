"""Tests for arnakctl wallet and market sub-commands.

All Postgres and HTTP calls are mocked — no live DB or proxy required.
"""

from __future__ import annotations

import sys
import uuid
from decimal import Decimal
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest

# Import the functions under test directly (bypass argparse)
sys.path.insert(0, ".")
from arnakctl import (
    cmd_market_list,
    cmd_wallet_balance,
    cmd_wallet_send,
)


# ── helpers ───────────────────────────────────────────────────────────────────

WALLET_ID = str(uuid.uuid4())

def _args(**kw):
    """Build a minimal Namespace for the command under test."""
    return SimpleNamespace(**kw)


def _mock_conn(rows=None, one_row=None):
    """Return a mock psycopg2 connection whose cursor yields controlled data."""
    cur = MagicMock()
    cur.fetchone.return_value = one_row
    cur.fetchall.return_value = rows or []
    cur.__enter__ = lambda s: s
    cur.__exit__ = MagicMock(return_value=False)
    conn = MagicMock()
    conn.cursor.return_value = cur
    return conn, cur


# ── wallet balance ────────────────────────────────────────────────────────────

class TestWalletBalance:
    def test_prints_balance(self, capsys):
        conn, _ = _mock_conn(one_row={"ark_balance": Decimal("1234.567890")})
        with patch("arnakctl._pg_connect", return_value=conn):
            cmd_wallet_balance(_args(wallet_id=WALLET_ID))
        out = capsys.readouterr().out
        assert "1,234.567890" in out
        assert "$ARK$" in out
        assert WALLET_ID in out

    def test_zero_balance(self, capsys):
        conn, _ = _mock_conn(one_row={"ark_balance": Decimal("0")})
        with patch("arnakctl._pg_connect", return_value=conn):
            cmd_wallet_balance(_args(wallet_id=WALLET_ID))
        assert "0.000000" in capsys.readouterr().out

    def test_wallet_not_found_exits(self):
        conn, _ = _mock_conn(one_row=None)
        with patch("arnakctl._pg_connect", return_value=conn):
            with pytest.raises(SystemExit, match="not found"):
                cmd_wallet_balance(_args(wallet_id=WALLET_ID))

    def test_large_balance_formatted(self, capsys):
        conn, _ = _mock_conn(one_row={"ark_balance": Decimal("1000000.000001")})
        with patch("arnakctl._pg_connect", return_value=conn):
            cmd_wallet_balance(_args(wallet_id=WALLET_ID))
        assert "1,000,000.000001" in capsys.readouterr().out


# ── wallet send ───────────────────────────────────────────────────────────────

class TestWalletSend:
    def _mock_response(self, status=200, body=None, headers=None):
        import httpx
        body = body or {
            "transaction_id": str(uuid.uuid4()),
            "sender_wallet_id": WALLET_ID,
            "recipient_handle": "alice",
            "amount": "50.000000",
            "status": "settled",
        }
        return MagicMock(
            status_code=status,
            json=MagicMock(return_value=body),
            headers=MagicMock(get=MagicMock(return_value="false")),
            text=str(body),
        )

    def test_successful_transfer(self, capsys):
        resp = self._mock_response()
        with patch("httpx.post", return_value=resp) as mock_post:
            cmd_wallet_send(_args(
                wallet_id=WALLET_ID,
                recipient_handle="alice",
                amount="50",
            ))
        out = capsys.readouterr().out
        assert "Transfer settled" in out
        assert "Transaction" in out
        # Verify idempotency key was sent
        _, kwargs = mock_post.call_args
        assert "X-Idempotency-Key" in kwargs["headers"]
        idem = kwargs["headers"]["X-Idempotency-Key"]
        uuid.UUID(idem)  # raises ValueError if not a valid UUID

    def test_amount_uses_decimal(self):
        """Amount is sent as a decimal string, not a float."""
        resp = self._mock_response()
        with patch("httpx.post", return_value=resp) as mock_post:
            cmd_wallet_send(_args(
                wallet_id=WALLET_ID,
                recipient_handle="alice",
                amount="0.000001",
            ))
        _, kwargs = mock_post.call_args
        assert kwargs["json"]["amount"] == "0.000001"

    def test_idempotency_key_is_uuid(self):
        resp = self._mock_response()
        keys_seen = []
        def capture_post(url, *, json, headers, timeout):
            keys_seen.append(headers["X-Idempotency-Key"])
            return resp
        with patch("httpx.post", side_effect=capture_post):
            cmd_wallet_send(_args(wallet_id=WALLET_ID, recipient_handle="bob", amount="1"))
        assert len(keys_seen) == 1
        uuid.UUID(keys_seen[0])  # must be valid UUID4

    def test_two_calls_get_different_keys(self):
        resp = self._mock_response()
        keys_seen = []
        def capture(url, *, json, headers, timeout):
            keys_seen.append(headers["X-Idempotency-Key"])
            return resp
        with patch("httpx.post", side_effect=capture):
            cmd_wallet_send(_args(wallet_id=WALLET_ID, recipient_handle="bob", amount="1"))
            cmd_wallet_send(_args(wallet_id=WALLET_ID, recipient_handle="bob", amount="1"))
        assert keys_seen[0] != keys_seen[1]

    def test_invalid_amount_exits(self):
        with pytest.raises(SystemExit, match="not a valid decimal"):
            cmd_wallet_send(_args(wallet_id=WALLET_ID, recipient_handle="bob", amount="abc"))

    def test_negative_amount_exits(self):
        with pytest.raises(SystemExit, match="must be positive"):
            cmd_wallet_send(_args(wallet_id=WALLET_ID, recipient_handle="bob", amount="-5"))

    def test_zero_amount_exits(self):
        with pytest.raises(SystemExit, match="must be positive"):
            cmd_wallet_send(_args(wallet_id=WALLET_ID, recipient_handle="bob", amount="0"))

    def test_proxy_error_exits(self):
        err_resp = self._mock_response(
            status=402,
            body={"error": {"type": "insufficient_balance", "message": "not enough ARK"}},
        )
        with patch("httpx.post", return_value=err_resp):
            with pytest.raises(SystemExit, match="insufficient_balance"):
                cmd_wallet_send(_args(wallet_id=WALLET_ID, recipient_handle="bob", amount="999"))

    def test_idempotency_hit_shown(self, capsys):
        resp = self._mock_response()
        resp.headers.get = lambda k, d=None: "true" if k == "X-Idempotency-Hit" else d
        with patch("httpx.post", return_value=resp):
            cmd_wallet_send(_args(wallet_id=WALLET_ID, recipient_handle="alice", amount="10"))
        assert "idempotency hit" in capsys.readouterr().out


# ── market list ───────────────────────────────────────────────────────────────

class TestMarketList:
    _LP_ROWS = [
        {"handle": "fast-node", "provider_name": "ollama",
         "routing_premium": Decimal("0.005"), "daily_cap_usd": Decimal("100.00"),
         "base_url": "http://fast.internal"},
        {"handle": "budget-node", "provider_name": "ollama",
         "routing_premium": Decimal("0.020"), "daily_cap_usd": None,
         "base_url": None},
    ]

    def test_lists_nodes(self, capsys):
        conn, _ = _mock_conn(rows=self._LP_ROWS)
        with patch("arnakctl._pg_connect", return_value=conn):
            cmd_market_list(_args())
        out = capsys.readouterr().out
        assert "fast-node" in out
        assert "budget-node" in out
        assert "ollama" in out

    def test_premium_shown_as_percent(self, capsys):
        conn, _ = _mock_conn(rows=self._LP_ROWS)
        with patch("arnakctl._pg_connect", return_value=conn):
            cmd_market_list(_args())
        out = capsys.readouterr().out
        assert "0.500%" in out   # 0.005 * 100
        assert "2.000%" in out   # 0.020 * 100

    def test_none_cap_shown_as_unlimited(self, capsys):
        conn, _ = _mock_conn(rows=self._LP_ROWS)
        with patch("arnakctl._pg_connect", return_value=conn):
            cmd_market_list(_args())
        assert "unlimited" in capsys.readouterr().out

    def test_cap_formatted_with_dollar(self, capsys):
        conn, _ = _mock_conn(rows=self._LP_ROWS)
        with patch("arnakctl._pg_connect", return_value=conn):
            cmd_market_list(_args())
        assert "$100.00" in capsys.readouterr().out

    def test_node_count_footer(self, capsys):
        conn, _ = _mock_conn(rows=self._LP_ROWS)
        with patch("arnakctl._pg_connect", return_value=conn):
            cmd_market_list(_args())
        assert "2 active nodes" in capsys.readouterr().out

    def test_singular_node_count(self, capsys):
        conn, _ = _mock_conn(rows=[self._LP_ROWS[0]])
        with patch("arnakctl._pg_connect", return_value=conn):
            cmd_market_list(_args())
        assert "1 active node" in capsys.readouterr().out
        assert "1 active nodes" not in capsys.readouterr().out

    def test_no_lps_message(self, capsys):
        conn, _ = _mock_conn(rows=[])
        with patch("arnakctl._pg_connect", return_value=conn):
            cmd_market_list(_args())
        assert "No active" in capsys.readouterr().out

    def test_header_row_present(self, capsys):
        conn, _ = _mock_conn(rows=self._LP_ROWS)
        with patch("arnakctl._pg_connect", return_value=conn):
            cmd_market_list(_args())
        out = capsys.readouterr().out
        assert "HANDLE" in out
        assert "PROVIDER" in out
        assert "PREMIUM" in out
