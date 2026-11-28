"""Job status derivation and task status merge tests (no API server)."""

from datetime import datetime
from types import SimpleNamespace

from kubernetes import client
from kubernetes.client.rest import ApiException

from app.config import Settings
from app.k8s.jobs import JobManager, JobStatus
from app.models import Task, utcnow
from app.services.tasks import apply_status

NS = "test-manager"


def _manager() -> JobManager:
    return JobManager(Settings(k8s_mode="disabled", k8s_namespace=NS))


def _job(*, active=0, failed=0, backoff=1, conditions=None):
    return client.V1Job(
        metadata=client.V1ObjectMeta(name="tm-x", uid="uid-1"),
        spec=client.V1JobSpec(
            backoff_limit=backoff,
            template=client.V1PodTemplateSpec(
                spec=client.V1PodSpec(
                    restart_policy="Never",
                    containers=[client.V1Container(name="runner", image="runner:latest")],
                )
            ),
        ),
        status=client.V1JobStatus(
            active=active,
            failed=failed,
            conditions=conditions or [],
            start_time=datetime(2026, 1, 1, 0, 0, 0),
        ),
    )


def _pod(phase, *, finished_at=None):
    state = None
    if phase in {"Failed", "Succeeded"}:
        state = client.V1ContainerState(
            terminated=client.V1ContainerStateTerminated(
                exit_code=0 if phase == "Succeeded" else 1,
                reason="Completed" if phase == "Succeeded" else "Error",
                message=None if phase == "Succeeded" else "suite crashed",
                finished_at=finished_at,
            )
        )
    return client.V1Pod(
        metadata=client.V1ObjectMeta(
            name="tm-x-pod", creation_timestamp=datetime(2026, 1, 1, 0, 0, 0)
        ),
        status=client.V1PodStatus(
            phase=phase,
            container_statuses=[
                client.V1ContainerStatus(
                    name="runner",
                    ready=False,
                    restart_count=0,
                    image="runner:latest",
                    image_id="",
                    state=state,
                )
            ],
        ),
    )


def _status(manager, job, pod=None):
    manager.get_job = lambda name: job
    manager.list_pods = lambda name: [pod] if pod else []
    return manager.get_status("tm-x")


def test_running_job():
    status = _status(_manager(), _job(active=1), _pod("Running"))
    assert status.phase == "running"
    assert status.started_at == datetime(2026, 1, 1, 0, 0, 0)


def test_pending_pod_message():
    status = _status(_manager(), _job(), _pod("Pending"))
    assert status.phase == "pending"


def test_failed_pod_is_retried_until_backoff_exhausted():
    manager = _manager()
    status = _status(manager, _job(failed=1, backoff=1), _pod("Failed"))
    assert status.phase == "pending"
    assert "retry" in status.message

    status = _status(manager, _job(failed=2, backoff=1), _pod("Failed"))
    assert status.phase == "failed"
    assert "suite crashed" in status.message

    status = _status(manager, _job(failed=1, backoff=0), _pod("Failed"))
    assert status.phase == "failed"


def test_complete_and_failed_conditions_are_authoritative():
    complete = client.V1JobCondition(type="Complete", status="True", message="all good")
    status = _status(_manager(), _job(conditions=[complete]), _pod("Running"))
    assert status.phase == "succeeded"

    failed = client.V1JobCondition(type="Failed", status="True", reason="BackoffLimitExceeded")
    status = _status(_manager(), _job(conditions=[failed]), None)
    assert status.phase == "failed"
    assert "BackoffLimitExceeded" in status.message


def test_pod_success_is_reported():
    finished = datetime(2026, 1, 1, 1, 2, 3)
    status = _status(_manager(), _job(), _pod("Succeeded", finished_at=finished))
    assert status.phase == "succeeded"
    assert status.finished_at == finished


def test_missing_job():
    manager = _manager()
    manager.get_job = lambda name: None
    status = manager.get_status("tm-x")
    assert status.phase == "missing"


def _task(status: str, created_at: datetime = datetime(2026, 1, 1, 0, 0, 0)) -> Task:
    return Task(
        id="tsk_x",
        user_id="usr_x",
        name="x",
        image="runner",
        namespace=NS,
        job_name="tm-x",
        status=status,
        spec_json="{}",
        created_at=created_at,
        updated_at=created_at,
    )


def test_terminal_task_is_not_downgraded():
    settings = Settings(env="test", k8s_mode="disabled", controller_missing_job_grace_seconds=0)
    task = _task("succeeded")
    changed = apply_status(None, task, JobStatus(phase="lost", message="gone"), settings)  # type: ignore[arg-type]
    assert changed is False
    assert task.status == "succeeded"


def test_missing_job_becomes_lost_after_grace():
    settings = Settings(env="test", k8s_mode="disabled", controller_missing_job_grace_seconds=60)
    task = _task("running", created_at=utcnow())
    changed = apply_status(None, task, JobStatus(phase="missing"), settings)  # type: ignore[arg-type]
    assert changed is False
    assert task.status == "running"

    task.created_at = datetime(2020, 1, 1, 0, 0, 0)
    changed = apply_status(None, task, JobStatus(phase="missing"), settings)  # type: ignore[arg-type]
    assert changed is True
    assert task.status == "lost"
    assert task.finished_at is not None


def test_delete_pods_removes_every_pod_and_ignores_404():
    class FakeCore:
        def __init__(self):
            self.deleted = []
            self.missing = {"tm-x-pod-2"}

        def delete_namespaced_pod(self, *, name, namespace, grace_period_seconds):
            if name in self.missing:
                raise ApiException(status=404, reason="Not Found")
            self.deleted.append((namespace, name, grace_period_seconds))

    manager = _manager()
    core = FakeCore()
    manager.connection = SimpleNamespace(core=core)
    manager.list_pods = lambda name: [
        client.V1Pod(metadata=client.V1ObjectMeta(name="tm-x-pod-1")),
        client.V1Pod(metadata=client.V1ObjectMeta(name="tm-x-pod-2")),
    ]

    removed = manager.delete_pods("tm-x")

    assert removed == 1
    assert core.deleted == [(NS, "tm-x-pod-1", 0)]
