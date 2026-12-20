"""Encryption for secrets stored in the database (users' Anthropic API keys).

AES-256-GCM with a server key that never touches the database. Each ciphertext
is bound to its owner's user id as associated data, so a key copied into
another user's row will not decrypt.

The server key comes from BOOKIT_SECRET_KEY (base64 of 32 random bytes; set it
from a SOPS secret in the cluster). Without it, a key is generated once into
<data dir>/secret.key, which suits a local docker compose instance: the API
and the worker share that volume.
"""

from __future__ import annotations

import base64
import os
from functools import lru_cache
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .settings import get_settings

_VERSION = b"\x01"


class KeyUnavailable(Exception):
    pass


def generate_key() -> str:
    return base64.b64encode(os.urandom(32)).decode()


def _load_or_create(path: Path) -> bytes:
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        except FileExistsError:
            pass  # another process created it first
        else:
            with os.fdopen(fd, "w") as f:
                f.write(generate_key())
    return base64.b64decode(path.read_text().strip())


@lru_cache
def _server_key() -> bytes:
    s = get_settings()
    key = base64.b64decode(s.secret_key) if s.secret_key else _load_or_create(s.data_dir / "secret.key")
    if len(key) != 32:
        raise KeyUnavailable("BOOKIT_SECRET_KEY must be base64 of exactly 32 bytes")
    return key


def _aad(user_id: str, purpose: str) -> bytes:
    return f"bookit:{purpose}:{user_id}".encode()


def encrypt(plaintext: str, user_id: str, purpose: str = "anthropic-key") -> bytes:
    nonce = os.urandom(12)
    return _VERSION + nonce + AESGCM(_server_key()).encrypt(nonce, plaintext.encode(), _aad(user_id, purpose))


def decrypt(blob: bytes, user_id: str, purpose: str = "anthropic-key") -> str:
    if not blob or blob[:1] != _VERSION:
        raise KeyUnavailable("unknown ciphertext format")
    nonce, ct = blob[1:13], blob[13:]
    return AESGCM(_server_key()).decrypt(nonce, ct, _aad(user_id, purpose)).decode()
