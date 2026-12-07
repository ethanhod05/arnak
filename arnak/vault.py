"""Encrypted provider-key vault.

v0.1: Fernet-encrypted JSON file. Raw provider keys exist in plaintext only
inside the proxy process at injection time — never on disk, never in the
ledger, never in logs.

Roadmap: hardware enclave / KMS-backed storage (see PRD §2 Component B).
"""

from __future__ import annotations

import json
import os
from pathlib import Path

from cryptography.fernet import Fernet


class VaultError(Exception):
    pass


class Vault:
    def __init__(self, path: str | Path, master_key: str):
        self.path = Path(path)
        self._fernet = Fernet(master_key.encode())

    def _read(self) -> dict:
        if not self.path.exists():
            return {}
        return json.loads(self.path.read_text())

    def _write(self, data: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2))
        os.replace(tmp, self.path)

    def store_key(self, owner: str, provider: str, api_key: str) -> None:
        data = self._read()
        data.setdefault(owner, {})[provider] = self._fernet.encrypt(
            api_key.encode()
        ).decode()
        self._write(data)

    def get_key(self, owner: str, provider: str) -> str:
        data = self._read()
        try:
            ciphertext = data[owner][provider]
        except KeyError as exc:
            raise VaultError(f"no {provider} key in vault for owner {owner!r}") from exc
        return self._fernet.decrypt(ciphertext.encode()).decode()
