"""Task API: submit, list, inspect, logs, cancel and delete test Jobs."""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from ..config import Settings
from ..deps import get_app_settings, get_current_user, get_db, get_jobs
from ..k8s.client import K8sRequestError, K8sUnavailable
from ..k8s.jobs import JobManager
from ..k8s.manifest import CONTAINER_NAME
from ..models import ALL_STATUSES, Task, User
from ..schemas import LogsOut, TaskCreate, TaskList, TaskOut
from ..services import tasks as task_service
from ..services.artifacts import ARTIFACT_MEDIA_TYPE, artifact_path
from ..services.serializers import task_to_out

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/tasks", tags=["tasks"])


def _k8s_http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, K8sUnavailable):
        return HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=f"kubernetes is unavailable: {exc}",
        )
    if isinstance(exc, K8sRequestError):
        detail = f"kubernetes {exc.operation} failed"
        if exc.status:
            detail += f" (HTTP {exc.status})"
        if exc.reason:
            detail += f": {exc.reason}"
        return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=detail)
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail="kubernetes error")


@router.post("", response_model=TaskOut, status_code=status.HTTP_201_CREATED)
def submit_task(
    payload: TaskCreate,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    jobs: JobManager = Depends(get_jobs),
    user: User = Depends(get_current_user),
) -> TaskOut:
    try:
        task = task_service.create_task(db, settings, jobs, user, payload)
    except task_service.TaskLimitExceeded as exc:
        raise HTTPException(status_code=status.HTTP_429_TOO_MANY_REQUESTS, detail=str(exc)) from exc
    except (task_service.TaskValidationError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except (K8sUnavailable, K8sRequestError) as exc:
        logger.warning("task submission failed for user %s: %s", user.id, exc)
        raise _k8s_http_error(exc) from exc
    return task_to_out(task, settings)


@router.get("", response_model=TaskList)
def list_tasks(
    status_filter: Optional[str] = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    user: User = Depends(get_current_user),
) -> TaskList:
    if status_filter is not None and status_filter not in ALL_STATUSES:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"status must be one of {', '.join(ALL_STATUSES)}",
        )
    items, total = task_service.list_tasks(
        db, user, status=status_filter, limit=limit, offset=offset
    )
    return TaskList(
        items=[task_to_out(item, settings) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


def _get_task_or_404(db: Session, user: User, task_id: str) -> Task:
    try:
        return task_service.get_task(db, user, task_id)
    except task_service.TaskNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="task not found") from exc


@router.get("/{task_id}", response_model=TaskOut)
def get_task(
    task_id: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    jobs: JobManager = Depends(get_jobs),
    user: User = Depends(get_current_user),
) -> TaskOut:
    task = _get_task_or_404(db, user, task_id)
    # Refresh from the cluster on demand; a transient K8s error must not hide
    # the last known state.
    try:
        task_service.sync_task(db, settings, jobs, task)
    except (K8sUnavailable, K8sRequestError) as exc:
        logger.warning("live status refresh failed for task %s: %s", task.id, exc)
    return task_to_out(task, settings)


@router.get("/{task_id}/logs", response_model=LogsOut)
def get_logs(
    task_id: str,
    tail_lines: int = Query(default=500, ge=1, le=5000),
    timestamps: bool = Query(default=False),
    db: Session = Depends(get_db),
    jobs: JobManager = Depends(get_jobs),
    user: User = Depends(get_current_user),
) -> LogsOut:
    task = _get_task_or_404(db, user, task_id)
    try:
        pod_name, logs = jobs.get_logs(
            task.job_name, tail_lines=tail_lines, timestamps=timestamps, container=CONTAINER_NAME
        )
    except (K8sUnavailable, K8sRequestError) as exc:
        logger.warning("log fetch failed for task %s: %s", task.id, exc)
        raise _k8s_http_error(exc) from exc
    return LogsOut(
        task_id=task.id,
        pod_name=pod_name,
        container=CONTAINER_NAME,
        logs=logs,
        truncated=False,
    )


def _artifact_filename(task: Task) -> str:
    """Name the download after the run: ``<job>-watchtower-logs-YYYYMMDDHH.7z``."""
    source = task.finished_at or task.started_at or task.created_at
    stamp = source.strftime("%Y%m%d%H") if source is not None else ""
    suffix = f"-{stamp}" if stamp else ""
    return f"{task.job_name}-watchtower-logs{suffix}.7z"


@router.get("/{task_id}/artifact", response_class=FileResponse)
def download_artifact(
    task_id: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    user: User = Depends(get_current_user),
) -> FileResponse:
    """Download the Watchtower 7z archive produced by the runner.

    The archive lives on the artifact PVC mounted read-only into this pod.
    Access is restricted to the task owner and administrators.
    """
    task = _get_task_or_404(db, user, task_id)
    path = artifact_path(settings, task.id)
    if path is None or not path.is_file():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="watchtower log archive is not available for this task",
        )
    try:
        # Touch the file so a permission/race problem surfaces as 404, not a
        # half-written response.
        path.stat()
    except OSError as exc:
        logger.warning("artifact %s is not readable: %s", path, exc)
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="watchtower log archive is not available for this task",
        ) from exc
    return FileResponse(
        path,
        media_type=ARTIFACT_MEDIA_TYPE,
        filename=_artifact_filename(task),
    )


@router.post("/{task_id}/cancel", response_model=TaskOut)
def cancel_task(
    task_id: str,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    jobs: JobManager = Depends(get_jobs),
    user: User = Depends(get_current_user),
) -> TaskOut:
    task = _get_task_or_404(db, user, task_id)
    if task.status in {"succeeded", "failed", "cancelled", "lost"}:
        return task_to_out(task, settings)
    try:
        task = task_service.cancel_task(db, jobs, task)
    except (K8sUnavailable, K8sRequestError) as exc:
        logger.warning("cancel failed for task %s: %s", task.id, exc)
        raise _k8s_http_error(exc) from exc
    return task_to_out(task, settings)


@router.delete("/{task_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_task(
    task_id: str,
    force: bool = Query(default=False),
    db: Session = Depends(get_db),
    jobs: JobManager = Depends(get_jobs),
    user: User = Depends(get_current_user),
) -> Response:
    task = _get_task_or_404(db, user, task_id)
    try:
        task_service.delete_task(db, jobs, task, force=force)
    except (K8sUnavailable, K8sRequestError) as exc:
        logger.warning("delete failed for task %s: %s", task.id, exc)
        raise _k8s_http_error(exc) from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
