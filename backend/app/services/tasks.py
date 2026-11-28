"""Task lifecycle: create K8s resources, mirror status into the database."""

from __future__ import annotations

import json
import logging
from datetime import timedelta
from typing import List, Optional, Tuple

from sqlalchemy import func, select
from sqlalchemy.orm import Session, selectinload

from ..config import Settings
from ..ids import job_name_for, new_task_id, secret_name_for
from ..k8s.client import K8sRequestError, K8sUnavailable
from ..k8s.jobs import JobManager, JobStatus
from ..k8s.manifest import build_runtime
from ..models import ACTIVE_STATUSES, TERMINAL_STATUSES, Task, User, utcnow
from ..schemas import TaskCreate
from . import credentials as credential_service
from . import platform as platform_service

logger = logging.getLogger(__name__)


class TaskValidationError(ValueError):
    pass


class TaskLimitExceeded(Exception):
    pass


class TaskNotFound(Exception):
    pass


ADMIN_ONLY_TASK_FIELDS = (
    "resources",
    "timeout_seconds",
    "backoff_limit",
    "ttl_seconds_after_finished",
    "image_pull_policy",
)
ADMIN_ONLY_RUNNER_FIELDS = ("switch_delay_seconds", "watchtower_enabled")


def _enforce_admin_only_config(user: User, payload: TaskCreate) -> None:
    """Resources, Job policy and runner runtime knobs are admin-managed.

    Regular users get the server defaults; hiding the controls in the UI is
    not enough, so reject explicit overrides from non-admin API clients.
    """
    if user.role == "admin":
        return
    configured = [
        field
        for field in ADMIN_ONLY_TASK_FIELDS
        if field in payload.model_fields_set
        and (field != "resources" or payload.resources.model_fields_set)
    ]
    configured.extend(
        f"runner.{field}"
        for field in ADMIN_ONLY_RUNNER_FIELDS
        if field in payload.runner.model_fields_set
    )
    if configured:
        raise TaskValidationError(
            "only administrators may configure " + ", ".join(configured)
        )


def _resolve_image(settings: Settings, requested: Optional[str], runtime_default: str) -> str:
    image = (requested or "").strip()
    if not image or image == "default":
        image = runtime_default
    if not image:
        raise TaskValidationError(
            "no container image specified and no runner image is configured "
            "(set one in the admin console or TM_DEFAULT_JOB_IMAGE)"
        )
    if not platform_service.image_allowed(settings, image):
        raise TaskValidationError("container image is not in an allowed registry/prefix")
    return image


def _quota_check(db: Session, settings: Settings, user: User) -> None:
    active = db.scalar(
        select(func.count()).select_from(Task).where(
            Task.user_id == user.id, Task.status.in_(ACTIVE_STATUSES)
        )
    ) or 0
    if active >= settings.max_active_tasks_per_user:
        raise TaskLimitExceeded(
            f"user already has {active} active tasks (limit {settings.max_active_tasks_per_user})"
        )
    pending = db.scalar(
        select(func.count()).select_from(Task).where(
            Task.user_id == user.id, Task.status.in_(("queued", "pending"))
        )
    ) or 0
    if pending >= settings.max_pending_tasks_per_user:
        raise TaskLimitExceeded(
            f"user already has {pending} queued/pending tasks (limit {settings.max_pending_tasks_per_user})"
        )


def create_task(
    db: Session,
    settings: Settings,
    jobs: JobManager,
    user: User,
    payload: TaskCreate,
) -> Task:
    _enforce_admin_only_config(user, payload)
    image = _resolve_image(
        settings, payload.image, platform_service.active_runner_image(db, settings)
    )
    payload = payload.model_copy(update={"image": image})
    _quota_check(db, settings, user)

    credential = None
    credential_label = None
    if payload.runner.credential_id:
        try:
            credential = credential_service.get_for_user(
                db, user, payload.runner.credential_id
            )
        except credential_service.CredentialNotFound as exc:
            raise TaskValidationError("credential not found") from exc
        if (
            payload.runner.benchmark is not None
            and credential.platform != payload.runner.benchmark.platform
        ):
            raise TaskValidationError(
                "credential platform does not match benchmark.platform"
            )
        try:
            api_key = credential_service.decrypt_key(settings, credential)
        except credential_service.CredentialUnavailable as exc:
            raise TaskValidationError(str(exc)) from exc
        credential_label = credential.label
        # A saved credential is a full provider profile: use its model / URL
        # for any field the caller left out, while explicit values still win.
        runner_update = {"api_key": api_key}
        runner = payload.runner
        benchmark = runner.benchmark
        if benchmark is None and not runner.api_base and credential.base_url:
            runner_update["api_base"] = credential.base_url
        if not runner.model and credential.model:
            runner_update["model"] = credential.model
        if benchmark is not None:
            benchmark_update = {}
            if not benchmark.provider_url and credential.base_url:
                benchmark_update["provider_url"] = credential.base_url
            if not benchmark.model and credential.model:
                benchmark_update["model"] = credential.model
            if benchmark_update:
                benchmark = benchmark.model_copy(update=benchmark_update)
                runner_update["benchmark"] = benchmark
        if not runner.model and benchmark is not None and benchmark.model:
            runner_update["model"] = benchmark.model
        payload = payload.model_copy(
            update={"runner": runner.model_copy(update=runner_update)}
        )

    task_id = new_task_id()
    job_name = job_name_for(task_id)
    runtime = build_runtime(
        payload,
        settings,
        task_id=task_id,
        user_id=user.id,
        credential_label=credential_label,
    )
    secret_name = secret_name_for(job_name) if runtime.secrets else None

    created_job = False
    try:
        if secret_name:
            jobs.create_secret(
                secret_name=secret_name,
                task_id=task_id,
                user_id=user.id,
                data=runtime.secrets,
            )
        k8s_uid = jobs.create_job(
            job_name=job_name,
            task_id=task_id,
            user_id=user.id,
            payload=payload,
            runtime=runtime,
            secret_name=secret_name,
        )
        created_job = True
    except Exception:
        # Best-effort compensation for a half-created workload.
        if not created_job and secret_name:
            try:
                jobs.delete_secret(secret_name)
            except Exception:  # noqa: BLE001
                logger.exception("failed to clean up secret %s after job creation error", secret_name)
        raise

    task = Task(
        id=task_id,
        user_id=user.id,
        name=payload.name,
        image=image,
        namespace=settings.k8s_namespace,
        job_name=job_name,
        secret_name=secret_name,
        status="queued",
        message="submitted to kubernetes",
        spec_json=json.dumps(runtime.task_spec, ensure_ascii=False, separators=(",", ":")),
        k8s_uid=k8s_uid,
        created_at=utcnow(),
        updated_at=utcnow(),
    )
    db.add(task)
    try:
        db.commit()
    except Exception:
        db.rollback()
        # Never leave a running Job that the platform has no record of.
        try:
            jobs.delete_job(job_name)
        except Exception:  # noqa: BLE001
            logger.exception("failed to delete orphaned job %s", job_name)
        if secret_name:
            try:
                jobs.delete_secret(secret_name)
            except Exception:  # noqa: BLE001
                logger.exception("failed to delete orphaned secret %s", secret_name)
        raise
    if credential is not None:
        try:
            credential_service.mark_used(db, credential)
        except Exception:  # noqa: BLE001
            logger.warning("failed to update last_used_at for credential %s", credential.id)
    logger.info("task %s created (job=%s, user=%s)", task.id, job_name, user.id)
    return task


def get_task(db: Session, user: User, task_id: str) -> Task:
    task = db.get(Task, task_id)
    if task is None or (task.user_id != user.id and user.role != "admin"):
        raise TaskNotFound("task not found")
    return task


def list_tasks(
    db: Session,
    user: User,
    *,
    status: Optional[str] = None,
    limit: int = 50,
    offset: int = 0,
) -> Tuple[List[Task], int]:
    conditions = [] if user.role == "admin" else [Task.user_id == user.id]
    if status:
        conditions.append(Task.status == status)
    count_stmt = select(func.count()).select_from(Task)
    list_stmt = select(Task).options(selectinload(Task.user))
    if conditions:
        count_stmt = count_stmt.where(*conditions)
        list_stmt = list_stmt.where(*conditions)
    total = db.scalar(count_stmt) or 0
    tasks = list(
        db.scalars(
            list_stmt.order_by(Task.created_at.desc()).limit(limit).offset(offset)
        ).all()
    )
    return tasks, int(total)


def apply_status(db: Session, task: Task, status: JobStatus, settings: Settings) -> bool:
    """Merge a live K8s status into the task row.  Returns True if changed."""
    now = utcnow()
    previous = task.status
    previous_message = task.message
    message = status.message

    # Terminal states are final: never let a later poll (e.g. a Job removed by
    # TTL, or a deleted pod) rewrite the recorded outcome.
    if task.status in TERMINAL_STATUSES and status.phase != task.status:
        return False

    if status.phase == "missing":
        created = task.created_at or now
        if now - created < timedelta(seconds=settings.controller_missing_job_grace_seconds):
            return False
        new_status = "lost"
        message = message or "kubernetes Job disappeared"
    elif status.phase in {"queued", "pending", "running", "succeeded", "failed"}:
        new_status = status.phase
    else:
        new_status = task.status
        message = message or "unknown kubernetes status"

    if task.status in TERMINAL_STATUSES and new_status != task.status:
        return False

    task.status = new_status
    if message:
        task.message = message[:2048]
    task.last_synced_at = now
    if status.job_uid and not task.k8s_uid:
        task.k8s_uid = status.job_uid
    if status.started_at and not task.started_at:
        task.started_at = status.started_at
    elif new_status == "running" and not task.started_at:
        task.started_at = now
    if new_status in TERMINAL_STATUSES and task.finished_at is None:
        task.finished_at = status.finished_at or now

    return new_status != previous or (bool(message) and message != previous_message)


def sync_task(
    db: Session,
    settings: Settings,
    jobs: JobManager,
    task: Task,
    *,
    force: bool = False,
) -> Task:
    if task.status in TERMINAL_STATUSES and not force:
        return task
    status = jobs.get_status(task.job_name)
    apply_status(db, task, status, settings)
    db.commit()
    return task


def cancel_task(db: Session, jobs: JobManager, task: Task) -> Task:
    if task.status in TERMINAL_STATUSES:
        return task
    # Mark the Job for deletion first (Background returns immediately), then
    # force-delete the Pod so the pod does not wait for the async GC.
    jobs.delete_job(task.job_name, propagation="Background")
    try:
        removed = jobs.delete_pods(task.job_name)
        if removed:
            logger.info("deleted %s pod(s) for cancelled task %s", removed, task.id)
    except (K8sRequestError, K8sUnavailable) as exc:
        # The Job is already gone; do not turn a successful cancellation into
        # a failure just because an orphan Pod could not be removed.
        logger.warning("pod cleanup deferred for cancelled task %s: %s", task.id, exc)
    if task.secret_name:
        try:
            jobs.delete_secret(task.secret_name)
            task.secret_name = None
        except Exception:  # noqa: BLE001
            logger.exception("failed to delete secret %s for cancelled task %s", task.secret_name, task.id)
    task.status = "cancelled"
    task.message = "cancelled by user"
    task.finished_at = utcnow()
    task.last_synced_at = utcnow()
    db.commit()
    logger.info("task %s cancelled", task.id)
    return task


def delete_task(db: Session, jobs: JobManager, task: Task, *, force: bool = False) -> None:
    errors: list[str] = []
    job_removed = False
    try:
        jobs.delete_job(task.job_name, propagation="Background")
        job_removed = True
    except (K8sRequestError, K8sUnavailable) as exc:
        errors.append(str(exc))
    if job_removed:
        try:
            jobs.delete_pods(task.job_name)
        except (K8sRequestError, K8sUnavailable) as exc:
            # The Job is already marked for deletion; the garbage collector
            # will still remove its Pod.  Do not block history cleanup on the
            # optional explicit Pod delete (e.g. missing RBAC).
            logger.warning("pod cleanup deferred for deleted task %s: %s", task.id, exc)
    if task.secret_name:
        try:
            jobs.delete_secret(task.secret_name)
        except (K8sRequestError, K8sUnavailable) as exc:
            errors.append(str(exc))
    if errors and not force:
        raise K8sRequestError("delete task resources", None, "; ".join(errors))
    if errors:
        logger.warning("force-deleting task %s despite errors: %s", task.id, errors)
    db.delete(task)
    db.commit()
    logger.info("task %s deleted", task.id)


def sync_active_tasks(db: Session, settings: Settings, jobs: JobManager, limit: int = 200) -> int:
    tasks = list(
        db.scalars(
            select(Task)
            .where(Task.status.in_(ACTIVE_STATUSES))
            .order_by(Task.updated_at.asc())
            .limit(limit)
        ).all()
    )
    synced = 0
    for task in tasks:
        try:
            sync_task(db, settings, jobs, task)
            synced += 1
        except (K8sUnavailable, K8sRequestError) as exc:
            logger.warning("could not sync task %s: %s", task.id, exc)
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("unexpected error syncing task %s", task.id)
    return synced


def cleanup_terminal_secrets(db: Session, jobs: JobManager, limit: int = 50) -> int:
    tasks = list(
        db.scalars(
            select(Task)
            .where(Task.status.in_(TERMINAL_STATUSES), Task.secret_name.is_not(None))
            .order_by(Task.updated_at.asc())
            .limit(limit)
        ).all()
    )
    cleaned = 0
    for task in tasks:
        try:
            jobs.delete_secret(task.secret_name)
            task.secret_name = None
            db.commit()
            cleaned += 1
        except (K8sUnavailable, K8sRequestError) as exc:
            logger.debug("secret cleanup deferred for task %s: %s", task.id, exc)
        except Exception:  # noqa: BLE001
            db.rollback()
            logger.exception("unexpected error cleaning secret for task %s", task.id)
    return cleaned
