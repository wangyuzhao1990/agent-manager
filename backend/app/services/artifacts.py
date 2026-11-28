"""Locate runner artifacts on the manager's read-only artifact volume.

The runner writes ``$TM_ARTIFACT_DIR/<task_id>/watchtower_logs.7z`` after the
benchmark finishes.  The manager Deployment mounts the same PVC at
``TM_ARTIFACT_LOCAL_DIR`` and serves the archive through the task API.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Optional, Tuple

from ..config import Settings

logger = logging.getLogger(__name__)

ARTIFACT_FILENAME = "watchtower_logs.7z"
ARTIFACT_MEDIA_TYPE = "application/x-7z-compressed"

_COMPONENT_RE = re.compile(r"[^A-Za-z0-9_.-]+")


def safe_component(value: object, fallback: str = "task") -> str:
    """Mirror ``main.py`` in the runner so both sides agree on the directory name."""
    text = _COMPONENT_RE.sub("_", str(value or "")).strip("._")
    return (text or fallback)[:80]


def artifact_path(settings: Settings, task_id: str) -> Optional[Path]:
    """Return the archive path for ``task_id``.

    ``None`` means artifact storage is not configured for this deployment.
    The resolved path must stay inside the configured root so a crafted task ID
    (or a symlink placed on the volume) cannot escape the mount.
    """
    root_value = (settings.artifact_local_dir or "").strip()
    if not root_value:
        return None
    try:
        root = Path(root_value).expanduser().resolve()
        candidate = (root / safe_component(task_id) / ARTIFACT_FILENAME).resolve()
    except (OSError, RuntimeError) as exc:
        logger.warning("cannot resolve artifact path: %s", exc)
        return None
    if root not in candidate.parents:
        logger.warning("artifact path escaped the configured root: %s", candidate)
        return None
    return candidate


def artifact_info(settings: Settings, task_id: str) -> Tuple[bool, Optional[int]]:
    """Return ``(available, size_bytes)`` for the task's Watchtower archive."""
    path = artifact_path(settings, task_id)
    if path is None:
        return False, None
    try:
        stat = path.stat()
    except OSError:
        return False, None
    if not path.is_file():
        return False, None
    return True, stat.st_size
