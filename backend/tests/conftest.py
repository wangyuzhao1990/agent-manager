"""Shared pytest fixtures.  No Kubernetes cluster is required."""

from __future__ import annotations

import itertools
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.k8s.jobs import JobStatus
from app.main import create_app
from app.services import auth as auth_service

PASSWORD = "correct-horse-battery-staple"


@pytest.fixture(autouse=True)
def _isolated_rate_limits():
    auth_service.reset_rate_limits()
    yield
    auth_service.reset_rate_limits()


class FakeJobManager:
    """In-memory stand-in for JobManager with the same public surface."""

    def __init__(self) -> None:
        self._ids = itertools.count(1)
        self.jobs = {}
        self.secrets = {}
        self.statuses = {}
        self.logs = "line one\nline two\n"
        self.deleted = []
        self.deleted_pods = []
        self.propagations = []

    def create_secret(self, *, secret_name, task_id, user_id, data):
        if secret_name in self.secrets:
            raise AssertionError("duplicate secret")
        self.secrets[secret_name] = {"data": dict(data), "task_id": task_id, "user_id": user_id}

    def create_job(self, *, job_name, task_id, user_id, payload, runtime, secret_name):
        if job_name in self.jobs:
            raise AssertionError("duplicate job")
        self.jobs[job_name] = {
            "task_id": task_id,
            "user_id": user_id,
            "payload": payload,
            "runtime": runtime,
            "secret_name": secret_name,
        }
        self.statuses.setdefault(job_name, JobStatus(phase="pending", message="container creating"))
        return f"fake-uid-{next(self._ids)}"

    def get_status(self, job_name):
        if job_name not in self.jobs:
            return JobStatus(phase="missing", message="job not found")
        return self.statuses[job_name]

    def get_logs(self, job_name, *, tail_lines=500, timestamps=False, container="runner"):
        if job_name not in self.jobs:
            return None, ""
        return "fake-pod", self.logs

    def delete_job(self, job_name, *, propagation="Background"):
        self.deleted.append(job_name)
        self.propagations.append(propagation)
        existed = self.jobs.pop(job_name, None) is not None
        self.statuses.pop(job_name, None)
        return existed

    def delete_pods(self, job_name, *, grace_period_seconds=0):
        self.deleted_pods.append((job_name, grace_period_seconds))
        return 1 if job_name in self.jobs else 0

    def delete_secret(self, secret_name):
        if not secret_name:
            return False
        return self.secrets.pop(secret_name, None) is not None

    def ping(self):
        return True


@pytest.fixture()
def settings(tmp_path: Path) -> Settings:
    return Settings(
        env="test",
        data_dir=tmp_path,
        database_url=f"sqlite:///{tmp_path / 'test.db'}",
        k8s_mode="disabled",
        controller_enabled=False,
        default_job_image="registry.local/test-runner:latest",
        allowed_image_prefixes=["registry.local/"],
        max_active_tasks_per_user=3,
        max_pending_tasks_per_user=2,
        max_cases_per_task=5,
        artifact_local_dir=str(tmp_path / "artifacts"),
        argon2_time_cost=1,
        argon2_memory_cost=8192,
        argon2_parallelism=1,
    )


@pytest.fixture()
def fake_jobs() -> FakeJobManager:
    return FakeJobManager()


@pytest.fixture()
def app(settings: Settings, fake_jobs: FakeJobManager):
    return create_app(settings, jobs=fake_jobs)


@pytest.fixture()
def client(app):
    with TestClient(app) as test_client:
        yield test_client


def register(client: TestClient, username: str = "alice", email: str | None = None):
    response = client.post(
        "/api/v1/auth/register",
        json={"username": username, "email": email, "password": PASSWORD},
    )
    assert response.status_code == 201, response.text
    body = response.json()
    return body["access_token"], body["user"]


def auth_headers(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


def task_payload(**overrides) -> dict:
    payload = {
        "name": "nightly codex suite",
        "image": "registry.local/test-runner:1.4.0",
        "runner": {
            "test_cases": ["case-a", "case-b"],
            "model": "gpt-5.1-codex",
            "api_base": "https://api.example.com/v1",
            "api_key": "sk-do-not-log-me",
            "provider_profile": "prod",
        },
    }
    payload.update(overrides)
    return payload
