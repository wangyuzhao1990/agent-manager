"""Password hashing (argon2id) and opaque session tokens.

Session tokens are random 256-bit values returned to the client once; only
their SHA-256 digest is stored, so a database leak does not yield usable
tokens.  Revocation is a row update -- no JWT invalidation problems.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerifyMismatchError

from .config import Settings

_hasher_cache: dict[tuple[int, int, int], PasswordHasher] = {}


def _hasher(settings: Settings) -> PasswordHasher:
    key = (settings.argon2_time_cost, settings.argon2_memory_cost, settings.argon2_parallelism)
    if key not in _hasher_cache:
        _hasher_cache[key] = PasswordHasher(
            time_cost=key[0], memory_cost=key[1], parallelism=key[2], hash_len=32, salt_len=16
        )
    return _hasher_cache[key]


def hash_password(settings: Settings, password: str) -> str:
    return _hasher(settings).hash(password)


def verify_password(settings: Settings, password_hash: str, password: str) -> bool:
    try:
        return _hasher(settings).verify(password_hash, password)
    except (VerifyMismatchError, InvalidHashError, ValueError):
        return False


def needs_rehash(settings: Settings, password_hash: str) -> bool:
    try:
        return _hasher(settings).check_needs_rehash(password_hash)
    except (InvalidHashError, ValueError):
        return False


def new_session_token() -> str:
    return secrets.token_urlsafe(32)


def hash_session_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def constant_time_equals(a: str, b: str) -> bool:
    return hmac.compare_digest(a.encode("utf-8"), b.encode("utf-8"))
