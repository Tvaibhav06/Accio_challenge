from __future__ import annotations

import base64
import hashlib
import hmac
import json
from typing import Any

from cryptography.fernet import Fernet, InvalidToken


def hmac_sha256(value: str, secret: str) -> str:
    """Compute a deterministic HMAC-SHA256 hex digest for credential or phone lookup."""
    return hmac.new(
        secret.encode("utf-8"),
        value.encode("utf-8"),
        hashlib.sha256,
    ).hexdigest()


def _normalize_fernet_key(secret: str) -> bytes:
    """Accept either a standard Fernet base64 key or derive a 32-byte key deterministically."""
    raw = secret.encode("utf-8")
    try:
        Fernet(raw)
        return raw
    except (ValueError, TypeError):
        digest = hashlib.sha256(raw).digest()
        return base64.urlsafe_b64encode(digest)


class FieldEncryptor:
    """Application-layer AEAD (Fernet) encryption for sensitive DB columns at rest."""

    def __init__(self, secret: str) -> None:
        self._fernet = Fernet(_normalize_fernet_key(secret))

    def encrypt_bytes(self, plaintext: bytes) -> bytes:
        return self._fernet.encrypt(plaintext)

    def decrypt_bytes(self, ciphertext: bytes) -> bytes:
        try:
            return self._fernet.decrypt(ciphertext)
        except InvalidToken as exc:
            raise ValueError("Unable to decrypt stored sensitive payload (invalid key or corrupt ciphertext).") from exc

    def encrypt_text(self, plaintext: str) -> bytes:
        return self.encrypt_bytes(plaintext.encode("utf-8"))

    def decrypt_text(self, ciphertext: bytes) -> str:
        return self.decrypt_bytes(ciphertext).decode("utf-8")

    def encrypt_json(self, payload: dict[str, Any] | list[Any]) -> bytes:
        serialized = json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        return self.encrypt_text(serialized)

    def decrypt_json(self, ciphertext: bytes) -> Any:
        return json.loads(self.decrypt_text(ciphertext))
