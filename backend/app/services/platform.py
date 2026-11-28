"""Runtime platform configuration editable from the admin UI.

Environment variables provide the defaults; administrator changes are stored
in the ``settings`` table so they survive restarts without a ConfigMap edit.

Currently only the runner image (and the list of selectable versions) is
runtime-configurable.  Tasks resolve the active image at creation time, so a
switch applies to new tasks while running/finished tasks keep their image.
"""

from __future__ import annotations

import json
import logging
from typing import Any, List, Optional

from sqlalchemy.orm import Session

from ..config import Settings
from ..models import Setting, User
from ..schemas import IMAGE_RE

logger = logging.getLogger(__name__)

RUNNER_IMAGE_KEY = "runner_image"
RUNNER_IMAGE_OPTIONS_KEY = "runner_image_options"
MAX_OPTIONS = 50


class RunnerImageError(ValueError):
    """Invalid runner image configuration."""


def image_allowed(settings: Settings, image: str) -> bool:
    """Return True when ``image`` matches an allowed registry prefix."""
    if not settings.allowed_image_prefixes:
        return True
    for prefix in settings.allowed_image_prefixes:
        base = prefix.rstrip("/")
        if image == base or image.startswith(base + "/") or image.startswith(base + ":"):
            return True
    return False


def clean_image(settings: Settings, value: str) -> str:
    image = (value or "").strip()
    if not image:
        raise RunnerImageError("image must not be blank")
    if len(image) > 512 or not IMAGE_RE.match(image) or ".." in image:
        raise RunnerImageError(f"invalid container image reference: {image}")
    if not image_allowed(settings, image):
        raise RunnerImageError(f"image is not in an allowed registry/prefix: {image}")
    return image


def _row(db: Session, key: str) -> Optional[Setting]:
    return db.get(Setting, key)


def _json_value(db: Session, key: str, default: Any) -> Any:
    row = _row(db, key)
    if row is None:
        return default
    try:
        return json.loads(row.value)
    except (TypeError, ValueError):
        return default


def stored_runner_image(db: Session) -> str:
    row = _row(db, RUNNER_IMAGE_KEY)
    return (row.value or "").strip() if row else ""


def active_runner_image(db: Session, settings: Settings) -> str:
    """Effective runner image: the admin override, else the env default."""
    image = stored_runner_image(db)
    if image:
        if image_allowed(settings, image):
            return image
        logger.warning(
            "stored runner image %r is outside TM_ALLOWED_IMAGE_PREFIXES; "
            "falling back to TM_DEFAULT_JOB_IMAGE",
            image,
        )
    return settings.default_job_image


def runner_image_options(db: Session, settings: Settings) -> List[str]:
    """Configured selectable versions, always containing the active image."""
    raw = _json_value(db, RUNNER_IMAGE_OPTIONS_KEY, [])
    options: List[str] = []
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, str):
            continue
        item = item.strip()
        if not item or item in options:
            continue
        if len(item) > 512 or not IMAGE_RE.match(item) or ".." in item:
            continue
        if not image_allowed(settings, item):
            continue
        options.append(item)
    active = active_runner_image(db, settings)
    if active:
        if active in options:
            options.remove(active)
        options.insert(0, active)
    return options[:MAX_OPTIONS]


def runner_image_state(db: Session, settings: Settings) -> dict:
    rows = [
        row
        for row in (_row(db, RUNNER_IMAGE_KEY), _row(db, RUNNER_IMAGE_OPTIONS_KEY))
        if row is not None and row.updated_at is not None
    ]
    latest = max(rows, key=lambda row: row.updated_at) if rows else None
    stored = stored_runner_image(db)
    source = "admin" if stored and image_allowed(settings, stored) else "environment"
    updated_by: Optional[str] = None
    updated_at: Optional[str] = None
    if latest is not None:
        if latest.updated_by:
            user = db.get(User, latest.updated_by)
            updated_by = user.username if user else latest.updated_by
        updated_at = latest.updated_at.replace(microsecond=0).isoformat() + "Z"
    return {
        "current": active_runner_image(db, settings),
        "source": source,
        "env_default": settings.default_job_image,
        "options": runner_image_options(db, settings),
        "allowed_prefixes": list(settings.allowed_image_prefixes),
        "pull_policy": settings.k8s_image_pull_policy,
        "updated_at": updated_at,
        "updated_by": updated_by,
    }


def _store(db: Session, key: str, value: str, admin: User) -> None:
    row = db.get(Setting, key)
    if row is None:
        row = Setting(key=key, value=value, updated_by=admin.id)
        db.add(row)
    else:
        row.value = value
        row.updated_by = admin.id
    db.flush()


def update_runner_images(
    db: Session,
    settings: Settings,
    admin: User,
    *,
    image: Optional[str] = None,
    options: Optional[List[str]] = None,
    reset: bool = False,
) -> None:
    """Apply an admin update; ``reset`` clears the override."""
    if reset:
        row = _row(db, RUNNER_IMAGE_KEY)
        if row is not None:
            db.delete(row)
            db.flush()
        logger.info("admin %s reset runner image to TM_DEFAULT_JOB_IMAGE", admin.username)
        return

    if image is not None:
        cleaned = clean_image(settings, image)
        _store(db, RUNNER_IMAGE_KEY, cleaned, admin)
        current_options = runner_image_options(db, settings)
        if cleaned not in current_options:
            _store(
                db,
                RUNNER_IMAGE_OPTIONS_KEY,
                json.dumps([cleaned] + current_options),
                admin,
            )
        logger.info("admin %s switched runner image to %s", admin.username, cleaned)

    if options is not None:
        if len(options) > MAX_OPTIONS:
            raise RunnerImageError(f"at most {MAX_OPTIONS} image versions can be saved")
        cleaned_options: List[str] = []
        for item in options:
            cleaned_item = clean_image(settings, item)
            if cleaned_item not in cleaned_options:
                cleaned_options.append(cleaned_item)
        _store(db, RUNNER_IMAGE_OPTIONS_KEY, json.dumps(cleaned_options), admin)
        logger.info(
            "admin %s updated runner image options (%d entries)",
            admin.username,
            len(cleaned_options),
        )
