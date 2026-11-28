"""Kubernetes Job handlers.

All cluster interaction for test tasks lives here: create the env Secret and
the batch/v1 Job, read live status, stream logs, and delete resources.  The
HTTP layer never touches the Kubernetes API directly, which keeps RBAC
requirements and error handling in one place.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from kubernetes.client.rest import ApiException

from ..config import Settings
from ..schemas import TaskCreate
from .client import K8sConnection, K8sRequestError, K8sUnavailable
from .manifest import (
    CONTAINER_NAME,
    RuntimeBundle,
    build_job_manifest,
    build_secret_manifest,
)

logger = logging.getLogger(__name__)


@dataclass
class JobStatus:
    phase: str  # queued|pending|running|succeeded|failed|missing
    message: Optional[str] = None
    pod_name: Optional[str] = None
    pod_phase: Optional[str] = None
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    job_uid: Optional[str] = None


def _naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    if value is None:
        return None
    if value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


def _short(text: Optional[str], limit: int = 1024) -> Optional[str]:
    if not text:
        return None
    text = " ".join(str(text).split())
    return text[:limit]


def _pod_finished_at(pod) -> Optional[datetime]:
    """Latest container termination timestamp for a finished Pod."""
    status = getattr(pod, "status", None)
    if status is None:
        return None
    times = []
    for container in getattr(status, "container_statuses", None) or []:
        terminated = getattr(getattr(container, "state", None), "terminated", None)
        if terminated is not None and getattr(terminated, "finished_at", None) is not None:
            times.append(terminated.finished_at)
    return _naive_utc(max(times)) if times else None


class JobManager:
    def __init__(self, settings: Settings, connection: Optional[K8sConnection] = None) -> None:
        self.settings = settings
        self.connection = connection or K8sConnection(settings)

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------
    @property
    def namespace(self) -> str:
        return self.settings.k8s_namespace

    def _wrap(self, operation: str, exc: Exception) -> K8sRequestError:
        if isinstance(exc, ApiException):
            reason = getattr(exc, "reason", None) or "kubernetes API error"
            logger.warning("k8s %s failed: status=%s reason=%s", operation, exc.status, reason)
            return K8sRequestError(operation, exc.status, str(reason))
        logger.exception("k8s %s failed: %s", operation, exc)
        return K8sRequestError(operation, None, type(exc).__name__)

    def ping(self) -> bool:
        try:
            self.connection.core.list_namespaced_pod(self.namespace, limit=1)
            return True
        except (K8sUnavailable, K8sRequestError):
            return False
        except ApiException as exc:
            logger.warning("kubernetes ping failed: %s", exc.status)
            return False
        except Exception:  # noqa: BLE001
            logger.exception("kubernetes ping failed")
            return False

    # ------------------------------------------------------------------
    # create
    # ------------------------------------------------------------------
    def create_secret(
        self, *, secret_name: str, task_id: str, user_id: str, data: Dict[str, str]
    ) -> None:
        secret = build_secret_manifest(
            secret_name=secret_name,
            namespace=self.namespace,
            task_id=task_id,
            user_id=user_id,
            data=data,
        )
        try:
            self.connection.core.create_namespaced_secret(self.namespace, secret)
        except Exception as exc:  # noqa: BLE001
            raise self._wrap("create secret", exc) from exc

    def create_job(
        self,
        *,
        job_name: str,
        task_id: str,
        user_id: str,
        payload: TaskCreate,
        runtime: RuntimeBundle,
        secret_name: Optional[str],
    ) -> Optional[str]:
        manifest = build_job_manifest(
            job_name=job_name,
            task_id=task_id,
            user_id=user_id,
            payload=payload,
            runtime=runtime,
            settings=self.settings,
            secret_name=secret_name,
        )
        try:
            created = self.connection.batch.create_namespaced_job(self.namespace, manifest)
            return getattr(getattr(created, "metadata", None), "uid", None)
        except Exception as exc:  # noqa: BLE001
            raise self._wrap("create job", exc) from exc

    # ------------------------------------------------------------------
    # read
    # ------------------------------------------------------------------
    def get_job(self, job_name: str):
        try:
            return self.connection.batch.read_namespaced_job(job_name, self.namespace)
        except ApiException as exc:
            if exc.status == 404:
                return None
            raise self._wrap("get job", exc) from exc
        except K8sUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._wrap("get job", exc) from exc

    def list_pods(self, job_name: str) -> List:
        selector = f"job-name={job_name}"
        try:
            pods = self.connection.core.list_namespaced_pod(
                self.namespace, label_selector=selector
            ).items
        except ApiException as exc:
            if exc.status == 404:
                return []
            raise self._wrap("list pods", exc) from exc
        except K8sUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._wrap("list pods", exc) from exc

        pods.sort(key=lambda p: getattr(p.metadata, "creation_timestamp", None) or datetime.min, reverse=True)
        return pods

    def get_status(self, job_name: str) -> JobStatus:
        job = self.get_job(job_name)
        if job is None:
            return JobStatus(phase="missing", message="kubernetes Job no longer exists")

        uid = getattr(job.metadata, "uid", None)
        start_time = _naive_utc(getattr(job.status, "start_time", None))
        completion_time = _naive_utc(getattr(job.status, "completion_time", None))
        conditions = {c.type: c for c in (getattr(job.status, "conditions", None) or [])}

        pods = self.list_pods(job_name)
        pod = pods[0] if pods else None
        pod_phase = getattr(getattr(pod, "status", None), "phase", None)
        pod_name = getattr(getattr(pod, "metadata", None), "name", None) if pod else None
        pod_message = self._pod_message(pod) if pod else None

        complete = conditions.get("Complete")
        failed = conditions.get("Failed")
        if complete is not None and complete.status == "True":
            return JobStatus(
                phase="succeeded",
                message=_short(complete.message) or "test run completed",
                pod_name=pod_name,
                pod_phase=pod_phase,
                started_at=start_time,
                finished_at=completion_time or _naive_utc(complete.last_transition_time),
                job_uid=uid,
            )
        if failed is not None and failed.status == "True":
            return JobStatus(
                phase="failed",
                message=_short(failed.message or failed.reason) or "test run failed",
                pod_name=pod_name,
                pod_phase=pod_phase,
                started_at=start_time,
                finished_at=completion_time or _naive_utc(failed.last_transition_time),
                job_uid=uid,
            )

        active = getattr(job.status, "active", 0) or 0
        if active > 0 or pod_phase == "Running":
            return JobStatus(
                phase="running",
                message=pod_message or "test run in progress",
                pod_name=pod_name,
                pod_phase=pod_phase,
                started_at=start_time,
                job_uid=uid,
            )
        if pod_phase == "Pending":
            return JobStatus(
                phase="pending",
                message=pod_message or "waiting for pod scheduling",
                pod_name=pod_name,
                pod_phase=pod_phase,
                started_at=start_time,
                job_uid=uid,
            )
        if pod_phase == "Succeeded":
            return JobStatus(
                phase="succeeded",
                message="pod completed",
                pod_name=pod_name,
                pod_phase=pod_phase,
                started_at=start_time,
                finished_at=_pod_finished_at(pod),
                job_uid=uid,
            )
        if pod_phase == "Failed":
            # A failed pod may still be retried (backoffLimit).  Only report a
            # terminal failure once the Job has exhausted its retries.
            failed_count = getattr(job.status, "failed", 0) or 0
            backoff_limit = 6
            if getattr(job.spec, "backoff_limit", None) is not None:
                backoff_limit = job.spec.backoff_limit
            if failed_count > backoff_limit:
                return JobStatus(
                    phase="failed",
                    message=pod_message or "pod failed",
                    pod_name=pod_name,
                    pod_phase=pod_phase,
                    started_at=start_time,
                    finished_at=_pod_finished_at(pod),
                    job_uid=uid,
                )
            return JobStatus(
                phase="pending",
                message=(f"{pod_message} (retrying)" if pod_message else "pod failed, waiting for a retry"),
                pod_name=pod_name,
                pod_phase=pod_phase,
                started_at=start_time,
                job_uid=uid,
            )
        return JobStatus(
            phase="pending",
            message=pod_message or "job accepted, waiting for a runner pod",
            pod_name=pod_name,
            pod_phase=pod_phase,
            started_at=start_time,
            job_uid=uid,
        )

    @staticmethod
    def _pod_message(pod) -> Optional[str]:
        status = getattr(pod, "status", None)
        if status is None:
            return None
        for condition in getattr(status, "conditions", None) or []:
            if condition.type == "PodScheduled" and condition.status == "False":
                return _short(f"not scheduled: {condition.reason}: {condition.message}")
        for container in getattr(status, "container_statuses", None) or []:
            state = getattr(container, "state", None)
            if state is None:
                continue
            if getattr(state, "waiting", None):
                waiting = state.waiting
                return _short(f"{waiting.reason}: {waiting.message}" if waiting.message else waiting.reason)
            if getattr(state, "terminated", None):
                terminated = state.terminated
                detail = f"{terminated.reason} (exit {terminated.exit_code})"
                if terminated.message:
                    detail = f"{detail}: {terminated.message}"
                return _short(detail)
        if getattr(status, "message", None):
            return _short(status.message)
        if getattr(status, "reason", None):
            return _short(status.reason)
        return None

    # ------------------------------------------------------------------
    # logs
    # ------------------------------------------------------------------
    def get_logs(
        self,
        job_name: str,
        *,
        tail_lines: int = 500,
        timestamps: bool = False,
        container: str = CONTAINER_NAME,
    ) -> Tuple[Optional[str], str]:
        pods = self.list_pods(job_name)
        if not pods:
            return None, ""
        # Prefer the most recent pod that has started containers.
        pod = pods[0]
        for candidate in pods:
            phase = getattr(getattr(candidate, "status", None), "phase", None)
            if phase in {"Running", "Succeeded", "Failed"}:
                pod = candidate
                break
        pod_name = pod.metadata.name
        try:
            logs = self.connection.core.read_namespaced_pod_log(
                name=pod_name,
                namespace=self.namespace,
                container=container,
                tail_lines=max(1, min(tail_lines, 5000)),
                timestamps=timestamps,
            )
            return pod_name, logs or ""
        except ApiException as exc:
            if exc.status in {400, 404}:  # container not started / pod gone
                return pod_name, ""
            raise self._wrap("read logs", exc) from exc
        except K8sUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._wrap("read logs", exc) from exc

    # ------------------------------------------------------------------
    # delete
    # ------------------------------------------------------------------
    def delete_job(self, job_name: str, *, propagation: str = "Background") -> bool:
        try:
            self.connection.batch.delete_namespaced_job(
                name=job_name,
                namespace=self.namespace,
                propagation_policy=propagation,
            )
            return True
        except ApiException as exc:
            if exc.status == 404:
                return False
            raise self._wrap("delete job", exc) from exc
        except K8sUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._wrap("delete job", exc) from exc

    def delete_pods(self, job_name: str, *, grace_period_seconds: int = 0) -> int:
        """Delete every Pod owned by ``job_name`` immediately.

        Deleting the Job normally cascades to its Pod, but the garbage
        collector is asynchronous and can leave a terminating Pod behind.  The
        cancel/delete endpoints call this explicitly so the Pod is gone as
        soon as the API returns.
        """
        deleted = 0
        for pod in self.list_pods(job_name):
            pod_name = getattr(getattr(pod, "metadata", None), "name", None)
            if not pod_name:
                continue
            try:
                self.connection.core.delete_namespaced_pod(
                    name=pod_name,
                    namespace=self.namespace,
                    grace_period_seconds=grace_period_seconds,
                )
                deleted += 1
            except ApiException as exc:
                if exc.status == 404:
                    continue
                raise self._wrap("delete pod", exc) from exc
            except K8sUnavailable:
                raise
            except Exception as exc:  # noqa: BLE001
                raise self._wrap("delete pod", exc) from exc
        return deleted

    def delete_secret(self, secret_name: Optional[str]) -> bool:
        if not secret_name:
            return False
        try:
            self.connection.core.delete_namespaced_secret(secret_name, self.namespace)
            return True
        except ApiException as exc:
            if exc.status == 404:
                return False
            raise self._wrap("delete secret", exc) from exc
        except K8sUnavailable:
            raise
        except Exception as exc:  # noqa: BLE001
            raise self._wrap("delete secret", exc) from exc
