"""Globally unique, sortable identifiers.

Users and tasks get a ULID (Crockford base32, 48-bit millisecond timestamp +
80 bits of randomness) with a type prefix.  The UUID-grade random component
makes collisions negligible, and the database primary key / unique constraints
are the final authority on global uniqueness.
"""

from __future__ import annotations

import os
import time

_CROCKFORD = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_TIMESTAMP_LEN = 10
_RANDOM_LEN = 16


def _encode(value: int, length: int) -> str:
    chars = []
    for _ in range(length):
        chars.append(_CROCKFORD[value & 0x1F])
        value >>= 5
    return "".join(reversed(chars))


def new_ulid() -> str:
    """Return a 26-character ULID string (lowercase)."""
    timestamp_ms = int(time.time() * 1000)
    randomness = int.from_bytes(os.urandom(10), "big")
    return (_encode(timestamp_ms, _TIMESTAMP_LEN) + _encode(randomness, _RANDOM_LEN)).lower()


def new_user_id() -> str:
    return f"usr_{new_ulid()}"


def new_task_id() -> str:
    return f"tsk_{new_ulid()}"


def new_session_id() -> str:
    return f"ses_{new_ulid()}"


def new_credential_id() -> str:
    return f"cred_{new_ulid()}"


def new_model_id() -> str:
    return f"mdl_{new_ulid()}"


def job_name_for(task_id: str) -> str:
    """K8s Job name for a task.

    Must be a DNS-1123 label (lowercase alphanumeric and ``-``, max 63 chars),
    so the ``tsk_`` prefix is replaced by ``tm-``.
    """
    suffix = task_id[4:] if task_id.startswith("tsk_") else task_id
    suffix = "".join(ch for ch in suffix.lower() if ch.isalnum())
    return f"tm-{suffix}"[:63]


def secret_name_for(job_name: str) -> str:
    return f"{job_name}-env"[:63]
