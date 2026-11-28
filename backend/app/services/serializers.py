"""Pydantic serializers shared by the API routers."""

from __future__ import annotations

import json
import logging
from typing import Any, Dict, Optional

from ..config import Settings
from ..models import Task, User
from ..schemas import TaskOut, UserOut
from .artifacts import artifact_info

logger = logging.getLogger(__name__)


def user_to_out(user: User) -> UserOut:
    return UserOut(
        id=user.id,
        username=user.username,
        email=user.email,
        role=user.role,
        created_at=user.created_at,
    )


def parse_spec(task: Task) -> Dict[str, Any]:
    try:
        value = json.loads(task.spec_json or "{}")
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        logger.warning("task %s has an invalid spec_json", task.id)
        return {}


def task_to_out(task: Task, settings: Optional[Settings] = None) -> TaskOut:
    if settings is None:
        artifact_available, artifact_size = False, None
    else:
        artifact_available, artifact_size = artifact_info(settings, task.id)
    return TaskOut(
        id=task.id,
        user_id=task.user_id,
        owner_username=task.user.username if task.user is not None else None,
        name=task.name,
        image=task.image,
        namespace=task.namespace,
        job_name=task.job_name,
        status=task.status,
        message=task.message,
        spec=parse_spec(task),
        created_at=task.created_at,
        updated_at=task.updated_at,
        started_at=task.started_at,
        finished_at=task.finished_at,
        artifact_available=artifact_available,
        artifact_size=artifact_size,
    )
