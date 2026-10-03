"""Symmetric encryption for secrets at rest (Fernet / AES-128-CBC + HMAC-SHA256)."""
from __future__ import annotations

import base64
import hashlib
import logging

from cryptography.fernet import Fernet, InvalidToken

from app.core.config import settings

logger = logging.getLogger(__name__)
_fernet: Fernet | None = None


def _get_fernet() -> Fernet:
    global _fernet
    if _fernet is None:
        key = settings.encryption_key
        if not key:
            if settings.environment == "production":
                raise RuntimeError("ENCRYPTION_KEY must be set in production")
            logger.warning("ENCRYPTION_KEY not set; deriving a development key from SECRET_KEY")
            key = base64.urlsafe_b64encode(hashlib.sha256(settings.secret_key.encode()).digest()).decode()
        _fernet = Fernet(key.encode() if isinstance(key, str) else key)
    return _fernet


def encrypt(plaintext: str) -> str:
    return _get_fernet().encrypt(plaintext.encode("utf-8")).decode("ascii")


def decrypt(ciphertext: str) -> str:
    try:
        return _get_fernet().decrypt(ciphertext.encode("ascii")).decode("utf-8")
    except InvalidToken as exc:  # pragma: no cover - indicates key rotation/misconfig
        raise ValueError("Unable to decrypt secret: invalid key or corrupted data") from exc
