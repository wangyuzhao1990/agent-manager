"""Reusable provider credentials, encrypted at rest.

The browser only ever receives labels and provider metadata.  Plaintext API
keys are decrypted in-process when a task is created and are injected into the
per-task Kubernetes Secret via the existing runner contract.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Optional

from cryptography.fernet import Fernet, InvalidToken
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import Settings
from ..ids import new_credential_id
from ..models import ApiCredential, User, utcnow
from ..schemas import CredentialCreate, CredentialOut

logger = logging.getLogger(__name__)

KEY_FILENAME = "credential.key"
MAX_CREDENTIALS_PER_USER = 50
KEY_MASK = "••••••••"


class CredentialError(Exception):
    """Base class for credential failures."""


class CredentialNotFound(CredentialError):
    pass


class CredentialConflict(CredentialError):
    pass


class CredentialUnavailable(CredentialError):
    pass


def _load_key(settings: Settings) -> bytes:
    raw = (settings.credential_key or "").strip()
    if raw:
        try:
            Fernet(raw.encode("ascii"))
        except (ValueError, TypeError) as exc:
            raise CredentialUnavailable(
                "TM_CREDENTIAL_KEY must be a valid Fernet key"
            ) from exc
        return raw.encode("ascii")

    path = Path(settings.data_dir) / KEY_FILENAME
    try:
        data = path.read_bytes().strip()
        if data:
            return data
    except FileNotFoundError:
        pass
    except OSError as exc:
        raise CredentialUnavailable(f"cannot read credential key: {exc}") from exc

    path.parent.mkdir(parents=True, exist_ok=True)
    key = Fernet.generate_key()
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        return path.read_bytes().strip()
    except OSError as exc:
        raise CredentialUnavailable(f"cannot create credential key: {exc}") from exc
    try:
        with os.fdopen(fd, "wb") as handle:
            handle.write(key)
    except OSError as exc:
        raise CredentialUnavailable(f"cannot write credential key: {exc}") from exc
    logger.info("generated credential encryption key at %s", path)
    return key


def _fernet(settings: Settings) -> Fernet:
    try:
        return Fernet(_load_key(settings))
    except CredentialUnavailable:
        raise
    except Exception as exc:  # noqa: BLE001
        raise CredentialUnavailable("cannot initialize credential cipher") from exc


def decrypt_key(settings: Settings, credential: ApiCredential) -> str:
    cipher = _fernet(settings)
    try:
        return cipher.decrypt(credential.key_ciphertext.encode("ascii")).decode("utf-8")
    except (InvalidToken, UnicodeDecodeError, ValueError) as exc:
        raise CredentialUnavailable(
            "stored credential cannot be decrypted; re-save the API key"
        ) from exc


def _to_out(credential: ApiCredential) -> CredentialOut:
    return CredentialOut(
        id=credential.id,
        label=credential.label,
        platform=credential.platform,
        model=credential.model,
        base_url=credential.base_url,
        key_mask=KEY_MASK,
        key_length=credential.key_length,
        created_at=credential.created_at,
        last_used_at=credential.last_used_at,
    )


def list_credentials(db: Session, user: User) -> list[CredentialOut]:
    rows = db.scalars(
        select(ApiCredential)
        .where(ApiCredential.user_id == user.id)
        .order_by(
            ApiCredential.last_used_at.desc(),
            ApiCredential.created_at.desc(),
        )
    ).all()
    return [_to_out(row) for row in rows]


def create_credential(
    db: Session, settings: Settings, user: User, payload: CredentialCreate
) -> CredentialOut:
    total = db.scalar(
        select(func.count()).select_from(ApiCredential).where(
            ApiCredential.user_id == user.id
        )
    ) or 0
    if total >= MAX_CREDENTIALS_PER_USER:
        raise CredentialConflict(f"at most {MAX_CREDENTIALS_PER_USER} credentials per user")

    cipher = _fernet(settings)
    credential = ApiCredential(
        id=new_credential_id(),
        user_id=user.id,
        label=payload.label,
        platform=payload.platform,
        model=payload.model,
        base_url=payload.base_url,
        key_ciphertext=cipher.encrypt(payload.api_key.encode("utf-8")).decode("ascii"),
        key_length=len(payload.api_key),
        created_at=utcnow(),
    )
    db.add(credential)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise CredentialConflict(f"credential label already exists: {payload.label}") from exc
    db.refresh(credential)
    logger.info("credential %s created for user %s (platform=%s)", credential.id, user.id, credential.platform)
    return _to_out(credential)


def get_for_user(db: Session, user: User, credential_id: str) -> ApiCredential:
    credential = db.get(ApiCredential, credential_id)
    if credential is None or credential.user_id != user.id:
        raise CredentialNotFound("credential not found")
    return credential


def delete_credential(db: Session, user: User, credential_id: str) -> None:
    credential = get_for_user(db, user, credential_id)
    db.delete(credential)
    db.commit()


def mark_used(db: Session, credential: ApiCredential, when: Optional[datetime] = None) -> None:
    credential.last_used_at = when or utcnow()
    db.commit()
