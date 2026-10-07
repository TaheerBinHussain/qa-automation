"""Secret store with pluggable backends.

Credential material is never stored on the `credentials` row; only an opaque
reference (`local:<id>` or `vault:<path>`) is. The local backend keeps
Fernet-encrypted ciphertext in a dedicated `secrets` table; the Vault backend
uses HashiCorp Vault KV v2 (recommended for production per the security spec).
Every value read back is registered with the log-redaction registry.
"""
from __future__ import annotations

import json
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.crypto import decrypt, encrypt
from app.core.redaction import secret_registry
from app.models import Secret


# Parts of a browser session that describe where a cookie lives, not what it holds. Treated as secrets they scrubbed
# the site's own address from every result ("[REDACTED]/", Pilot 3 saucedemo).
_NOT_SECRET_KEYS = {"name", "domain", "path", "origin", "sameSite", "expires", "httpOnly", "secure", "url"}


def _register_values(value: Any) -> None:
    if isinstance(value, dict):
        rec = value.get("recorded")
        if isinstance(rec, dict):
            # Record login: only what was typed into secret fields (and the session itself) is secret; the steps'
            # selectors, page addresses and other field values describe the site and must not be scrubbed from it.
            for st in rec.get("steps") or []:
                v = st.get("value") or ""
                if v and (st.get("secret") or (st.get("action") == "fill" and "@" in v)):
                    secret_registry.register(v)  # an email address is personal data and stays hidden
            _register_values(rec.get("storage_state") or {})
            value = {k: v for k, v in value.items() if k != "recorded"}
        for k, v in value.items():
            if k in _NOT_SECRET_KEYS and not isinstance(v, (dict, list)):
                continue
            if k == "username" and isinstance(v, str) and "@" not in v:
                continue  # a user name is not a secret (an email address is personal data and stays hidden)
            _register_values(v)
    elif isinstance(value, list):
        for v in value:
            _register_values(v)
    elif isinstance(value, str):
        secret_registry.register(value)


class SecretStore:
    def put(self, db: Session, org_id: str, value: dict, ttl: timedelta | None = None) -> str:
        if settings.secret_backend == "vault":
            return self._vault_put(org_id, value)
        row = Secret(
            org_id=org_id,
            ciphertext=encrypt(json.dumps(value)),
            expires_at=(datetime.now(timezone.utc) + ttl) if ttl else None,
        )
        db.add(row)
        db.flush()
        return f"local:{row.id}"

    def get(self, db: Session, ref: str) -> dict:
        if ref.startswith("vault:"):
            value = self._vault_get(ref[len("vault:"):])
        elif ref.startswith("local:"):
            row = db.get(Secret, ref[len("local:"):])
            if row is None:
                raise KeyError("secret not found")
            if row.expires_at and row.expires_at < datetime.now(timezone.utc):
                raise KeyError("secret expired")
            value = json.loads(decrypt(row.ciphertext))
        else:
            raise KeyError("unknown secret reference")
        _register_values(value)
        return value

    def delete(self, db: Session, ref: str) -> None:
        if ref.startswith("vault:"):
            self._vault_delete(ref[len("vault:"):])
        elif ref.startswith("local:"):
            row = db.get(Secret, ref[len("local:"):])
            if row is not None:
                db.delete(row)

    # --- HashiCorp Vault KV v2 ---
    def _vault_headers(self) -> dict:
        return {"X-Vault-Token": settings.vault_token}

    def _vault_put(self, org_id: str, value: dict) -> str:
        path = f"qa-platform/{org_id}/{uuid.uuid4()}"
        r = httpx.post(
            f"{settings.vault_addr}/v1/{settings.vault_mount}/data/{path}",
            headers=self._vault_headers(), json={"data": value}, timeout=10,
        )
        r.raise_for_status()
        return f"vault:{path}"

    def _vault_get(self, path: str) -> dict:
        r = httpx.get(f"{settings.vault_addr}/v1/{settings.vault_mount}/data/{path}", headers=self._vault_headers(), timeout=10)
        r.raise_for_status()
        return r.json()["data"]["data"]

    def _vault_delete(self, path: str) -> None:
        httpx.delete(f"{settings.vault_addr}/v1/{settings.vault_mount}/metadata/{path}", headers=self._vault_headers(), timeout=10)


secret_store = SecretStore()
