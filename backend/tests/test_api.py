from datetime import datetime, timedelta

from app.k8s.jobs import JobStatus
from app.models import SessionToken, User, utcnow

from conftest import PASSWORD, auth_headers, register, task_payload


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


def test_register_login_me_logout(client):
    token, user = register(client, "alice", "alice@example.com")
    assert user["id"].startswith("usr_")
    assert user["email"] == "alice@example.com"
    assert user["role"] == "user"

    me = client.get("/api/v1/auth/me", headers=auth_headers(token))
    assert me.status_code == 200
    assert me.json()["username"] == "alice"
    assert me.json()["created_at"].endswith("Z")

    login = client.post(
        "/api/v1/auth/login", json={"username": "ALICE", "password": PASSWORD}
    )
    assert login.status_code == 200
    assert login.json()["user"]["id"] == user["id"]

    logout = client.post("/api/v1/auth/logout", headers=auth_headers(token))
    assert logout.status_code == 200
    assert client.get("/api/v1/auth/me", headers=auth_headers(token)).status_code == 401


def test_duplicate_registration_and_bad_password(client):
    register(client, "alice")
    duplicate = client.post(
        "/api/v1/auth/register", json={"username": "ALICE", "password": PASSWORD}
    )
    assert duplicate.status_code == 409

    wrong = client.post(
        "/api/v1/auth/login", json={"username": "alice", "password": "wrong-but-long-enough"}
    )
    assert wrong.status_code == 401

    assert client.get("/api/v1/auth/me").status_code == 401
    assert client.get("/api/v1/auth/me", headers=auth_headers("bad-token")).status_code == 401


def test_expired_session_is_rejected(client, app):
    token, user = register(client, "alice")
    with app.state.db.session() as session:
        record = session.query(SessionToken).filter_by(user_id=user["id"]).one()
        record.expires_at = utcnow() - timedelta(seconds=1)
    assert client.get("/api/v1/auth/me", headers=auth_headers(token)).status_code == 401


def test_login_rate_limit(client):
    username = "rate-limit-user"
    for _ in range(10):
        response = client.post(
            "/api/v1/auth/login", json={"username": username, "password": "not-the-password"}
        )
        assert response.status_code == 401
    blocked = client.post(
        "/api/v1/auth/login", json={"username": username, "password": "not-the-password"}
    )
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


def test_register_rate_limit(client):
    for index in range(20):
        response = client.post(
            "/api/v1/auth/register",
            json={"username": f"bulk-{index}", "password": PASSWORD},
        )
        assert response.status_code == 201, response.text
    blocked = client.post(
        "/api/v1/auth/register",
        json={"username": "bulk-final", "password": PASSWORD},
    )
    assert blocked.status_code == 429
    assert "Retry-After" in blocked.headers


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


def _create(client, token, **overrides):
    response = client.post("/api/v1/tasks", headers=auth_headers(token), json=task_payload(**overrides))
    return response


def test_create_task_builds_job_and_secret(client, fake_jobs):
    token, user = register(client, "alice")
    response = _create(client, token)
    assert response.status_code == 201, response.text
    task = response.json()
    assert task["status"] == "queued"
    assert task["job_name"].startswith("tm-")
    assert task["user_id"] == user["id"]
    assert task["spec"]["runner"]["model"] == "gpt-5.1-codex"
    assert "api_key" not in task["spec"]["runner"]
    assert task["spec"]["runner"]["has_api_key"] is True

    stored = fake_jobs.jobs[task["job_name"]]
    assert stored["secret_name"] in fake_jobs.secrets
    assert fake_jobs.secrets[stored["secret_name"]]["data"]["OPENAI_API_KEY"] == "sk-do-not-log-me"
    assert stored["runtime"].task_spec["task_id"] == task["id"]


def test_create_task_uses_default_image(client):
    token, _ = register(client, "alice")
    response = _create(client, token, image="default")
    assert response.status_code == 201, response.text
    assert response.json()["image"] == "registry.local/test-runner:latest"


def test_non_admin_cannot_configure_resources_or_policies(client, fake_jobs):
    token, _ = register(client, "alice")
    for field, value in (
        ("resources", {"cpu_limit": "2"}),
        ("timeout_seconds", 600),
        ("backoff_limit", 2),
        ("ttl_seconds_after_finished", 600),
        ("image_pull_policy", "Never"),
    ):
        response = _create(client, token, **{field: value})
        assert response.status_code == 400, (field, response.text)
        assert "only administrators" in response.json()["detail"]

    for field, value in (
        ("switch_delay_seconds", 0),
        ("watchtower_enabled", False),
    ):
        body = task_payload()
        body["runner"][field] = value
        response = client.post(
            "/api/v1/tasks", headers=auth_headers(token), json=body
        )
        assert response.status_code == 400, (field, response.text)
        assert "only administrators" in response.json()["detail"]

    assert fake_jobs.jobs == {}


def test_admin_can_configure_resources_and_policies(client, app):
    token, user = register(client, "root")
    with app.state.db.session() as session:
        record = session.get(User, user["id"])
        assert record is not None
        record.role = "admin"
        session.commit()

    body = task_payload(
        resources={"cpu_request": "500m", "cpu_limit": "2"},
        timeout_seconds=600,
        backoff_limit=2,
        ttl_seconds_after_finished=600,
        image_pull_policy="Never",
    )
    body["runner"]["switch_delay_seconds"] = 0
    body["runner"]["watchtower_enabled"] = False
    response = client.post("/api/v1/tasks", headers=auth_headers(token), json=body)
    assert response.status_code == 201, response.text
    spec = response.json()["spec"]
    assert spec["resources"]["cpu_request"] == "500m"
    assert spec["resources"]["cpu_limit"] == "2"
    assert spec["timeout_seconds"] == 600
    assert spec["backoff_limit"] == 2
    assert spec["ttl_seconds_after_finished"] == 600
    assert spec["image_pull_policy"] == "Never"
    assert spec["runner"]["switch_delay_seconds"] == 0
    assert spec["runner"]["watchtower_enabled"] is False


def test_create_task_validation(client, fake_jobs):
    token, _ = register(client, "alice")

    bad_registry = _create(client, token, image="ghcr.io/other/runner:latest")
    assert bad_registry.status_code == 400
    assert "allowed" in bad_registry.json()["detail"]

    # A hostname that merely shares a string prefix must not pass the allowlist.
    lookalike = _create(client, token, image="registry.local.evil/runner:latest")
    assert lookalike.status_code == 400

    bad_env = _create(
        client, token, env=[{"name": "BAD-NAME", "value": "x"}]
    )
    assert bad_env.status_code == 422

    too_many_cases = _create(
        client,
        token,
        runner={"test_cases": ["a", "b", "c", "d", "e", "f"]},
    )
    assert too_many_cases.status_code == 400

    too_long = _create(client, token, timeout_seconds=10**9)
    assert too_long.status_code == 400

    assert fake_jobs.jobs == {}


def test_live_status_sync_and_logs(client, fake_jobs):
    token, _ = register(client, "alice")
    task = _create(client, token).json()
    job_name = task["job_name"]

    fake_jobs.statuses[job_name] = JobStatus(
        phase="running",
        message="suite executing",
        pod_name="tm-pod-1",
        pod_phase="Running",
        started_at=datetime(2026, 1, 2, 3, 4, 5),
    )
    detail = client.get(f"/api/v1/tasks/{task['id']}", headers=auth_headers(token))
    assert detail.status_code == 200
    body = detail.json()
    assert body["status"] == "running"
    assert body["message"] == "suite executing"
    assert body["started_at"].startswith("2026-01-02T03:04:05")

    logs = client.get(f"/api/v1/tasks/{task['id']}/logs", headers=auth_headers(token))
    assert logs.status_code == 200
    assert logs.json()["pod_name"] == "fake-pod"
    assert "line one" in logs.json()["logs"]

    fake_jobs.statuses[job_name] = JobStatus(
        phase="succeeded", message="done", finished_at=datetime(2026, 1, 2, 3, 30, 0)
    )
    done = client.get(f"/api/v1/tasks/{task['id']}", headers=auth_headers(token)).json()
    assert done["status"] == "succeeded"
    assert done["finished_at"].startswith("2026-01-02T03:30:00")


def test_cancel_and_delete(client, fake_jobs, app):
    token, _ = register(client, "alice")
    task = _create(client, token).json()
    with app.state.db.session() as session:
        from app.models import Task

        row = session.get(Task, task["id"])
        row.status = "running"
        row.secret_name = f"{task['job_name']}-env"

    cancelled = client.post(f"/api/v1/tasks/{task['id']}/cancel", headers=auth_headers(token))
    assert cancelled.status_code == 200
    assert cancelled.json()["status"] == "cancelled"
    assert task["job_name"] not in fake_jobs.jobs
    assert fake_jobs.propagations[-1] == "Background"
    assert fake_jobs.deleted_pods[-1][0] == task["job_name"]

    deleted = client.delete(f"/api/v1/tasks/{task['id']}", headers=auth_headers(token))
    assert deleted.status_code == 204
    assert client.get(f"/api/v1/tasks/{task['id']}", headers=auth_headers(token)).status_code == 404


def test_task_isolation_between_users(client):
    alice, _ = register(client, "alice")
    bob, _ = register(client, "bob")
    task = _create(client, alice).json()

    assert client.get(f"/api/v1/tasks/{task['id']}", headers=auth_headers(bob)).status_code == 404
    assert client.get("/api/v1/tasks", headers=auth_headers(bob)).json()["total"] == 0
    assert client.delete(f"/api/v1/tasks/{task['id']}", headers=auth_headers(bob)).status_code == 404


def test_quota(client):
    token, _ = register(client, "alice")
    assert _create(client, token).status_code == 201
    assert _create(client, token).status_code == 201
    third = _create(client, token)
    assert third.status_code == 429
    assert "queued/pending" in third.json()["detail"]


def test_list_filters_and_pagination(client):
    token, _ = register(client, "alice")
    for index in range(2):
        response = _create(client, token, name=f"task-{index}")
        assert response.status_code == 201
    listing = client.get("/api/v1/tasks?limit=1&offset=0", headers=auth_headers(token)).json()
    assert listing["total"] == 2
    assert len(listing["items"]) == 1
    second_page = client.get("/api/v1/tasks?limit=1&offset=1", headers=auth_headers(token)).json()
    assert len(second_page["items"]) == 1
    assert second_page["items"][0]["id"] != listing["items"][0]["id"]
    assert client.get("/api/v1/tasks?status=bogus", headers=auth_headers(token)).status_code == 400
