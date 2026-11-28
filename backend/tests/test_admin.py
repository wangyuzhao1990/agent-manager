from dataclasses import replace

from fastapi.testclient import TestClient

from app.main import create_app
from app.models import User

from conftest import PASSWORD, auth_headers, register, task_payload


def _promote(app, user_id: str, role: str = "admin") -> None:
    with app.state.db.session() as session:
        user = session.get(User, user_id)
        assert user is not None
        user.role = role
        session.commit()


def _admin(client, app, username: str = "root"):
    token, user = register(client, username)
    _promote(app, user["id"])
    return token, user


def _create_task(client, token, name: str):
    response = client.post(
        "/api/v1/tasks",
        headers=auth_headers(token),
        json=task_payload(name=name),
    )
    assert response.status_code == 201, response.text
    return response.json()


def test_admin_user_directory_and_management(client, app):
    admin_token, admin = _admin(client, app)
    alice_token, alice = register(client, "alice")
    _create_task(client, alice_token, "alice-task")

    forbidden = client.get("/api/v1/admin/users", headers=auth_headers(alice_token))
    assert forbidden.status_code == 403

    listing = client.get("/api/v1/admin/users", headers=auth_headers(admin_token))
    assert listing.status_code == 200, listing.text
    body = listing.json()
    assert body["total"] == 2
    by_name = {item["username"]: item for item in body["items"]}
    assert by_name["alice"]["task_count"] == 1
    assert by_name["alice"]["role"] == "user"
    assert by_name["alice"]["is_active"] is True
    assert by_name["root"]["role"] == "admin"

    filtered = client.get(
        "/api/v1/admin/users?search=ali&role=user&is_active=true",
        headers=auth_headers(admin_token),
    ).json()
    assert filtered["total"] == 1
    assert filtered["items"][0]["id"] == alice["id"]

    disabled = client.patch(
        f"/api/v1/admin/users/{alice['id']}",
        headers=auth_headers(admin_token),
        json={"is_active": False},
    )
    assert disabled.status_code == 200, disabled.text
    assert disabled.json()["is_active"] is False
    assert client.get("/api/v1/auth/me", headers=auth_headers(alice_token)).status_code == 401
    assert client.post(
        "/api/v1/auth/login", json={"username": "alice", "password": PASSWORD}
    ).status_code == 401

    enabled = client.patch(
        f"/api/v1/admin/users/{alice['id']}",
        headers=auth_headers(admin_token),
        json={"is_active": True, "role": "admin"},
    )
    assert enabled.status_code == 200, enabled.text
    assert enabled.json()["is_active"] is True
    assert enabled.json()["role"] == "admin"
    assert client.get("/api/v1/admin/users", headers=auth_headers(alice_token)).status_code == 200

    self_disable = client.patch(
        f"/api/v1/admin/users/{admin['id']}",
        headers=auth_headers(admin_token),
        json={"is_active": False},
    )
    assert self_disable.status_code == 400
    self_demote = client.patch(
        f"/api/v1/admin/users/{admin['id']}",
        headers=auth_headers(admin_token),
        json={"role": "user"},
    )
    assert self_demote.status_code == 400

    missing = client.patch(
        "/api/v1/admin/users/usr_missing",
        headers=auth_headers(admin_token),
        json={"is_active": False},
    )
    assert missing.status_code == 404
    empty = client.patch(
        f"/api/v1/admin/users/{alice['id']}",
        headers=auth_headers(admin_token),
        json={},
    )
    assert empty.status_code == 422

    overview = client.get("/api/v1/admin/overview", headers=auth_headers(admin_token)).json()
    assert overview["users"] == 2
    assert overview["active_users"] == 2
    assert overview["admins"] == 2
    assert overview["tasks"] == 1
    assert overview["active_tasks"] == 1
    assert client.get("/api/v1/admin/overview", headers=auth_headers(alice_token)).status_code == 200


def test_admin_password_reset_and_self_password_change(client, app):
    admin_token, admin = _admin(client, app)
    alice_token, alice = register(client, "alice")

    self_reset = client.post(
        f"/api/v1/admin/users/{admin['id']}/password",
        headers=auth_headers(admin_token),
        json={"new_password": "Admin-Reset-123"},
    )
    assert self_reset.status_code == 400

    reset = client.post(
        f"/api/v1/admin/users/{alice['id']}/password",
        headers=auth_headers(admin_token),
        json={"new_password": "Alice-Reset-123"},
    )
    assert reset.status_code == 200, reset.text
    assert client.get("/api/v1/auth/me", headers=auth_headers(alice_token)).status_code == 401
    assert client.post(
        "/api/v1/auth/login", json={"username": "alice", "password": PASSWORD}
    ).status_code == 401

    login = client.post(
        "/api/v1/auth/login",
        json={"username": "alice", "password": "Alice-Reset-123"},
    )
    assert login.status_code == 200, login.text
    new_token = login.json()["access_token"]

    wrong_current = client.post(
        "/api/v1/auth/password",
        headers=auth_headers(new_token),
        json={
            "current_password": "not-the-password",
            "new_password": "Alice-Changed-456",
        },
    )
    assert wrong_current.status_code == 400

    too_common = client.post(
        "/api/v1/auth/password",
        headers=auth_headers(new_token),
        json={
            "current_password": "Alice-Reset-123",
            "new_password": "Hw123456",
        },
    )
    assert too_common.status_code == 400

    changed = client.post(
        "/api/v1/auth/password",
        headers=auth_headers(new_token),
        json={
            "current_password": "Alice-Reset-123",
            "new_password": "Alice-Changed-456",
        },
    )
    assert changed.status_code == 200, changed.text
    rotated_token = changed.json()["access_token"]
    assert rotated_token != new_token
    assert changed.json()["user"]["id"] == alice["id"]

    assert client.get("/api/v1/auth/me", headers=auth_headers(new_token)).status_code == 401
    assert client.get("/api/v1/auth/me", headers=auth_headers(rotated_token)).status_code == 200
    assert client.post(
        "/api/v1/auth/login",
        json={"username": "alice", "password": "Alice-Reset-123"},
    ).status_code == 401
    assert client.post(
        "/api/v1/auth/login",
        json={"username": "alice", "password": "Alice-Changed-456"},
    ).status_code == 200


def test_admin_can_view_every_users_tasks(client, app):
    admin_token, _ = _admin(client, app)
    alice_token, _ = register(client, "alice")
    bob_token, _ = register(client, "bob")

    alice_task = _create_task(client, alice_token, "alice-task")
    bob_task = _create_task(client, bob_token, "bob-task")

    alice_list = client.get("/api/v1/tasks", headers=auth_headers(alice_token)).json()
    assert alice_list["total"] == 1
    assert alice_list["items"][0]["owner_username"] == "alice"

    admin_list = client.get("/api/v1/tasks?limit=100", headers=auth_headers(admin_token))
    assert admin_list.status_code == 200
    body = admin_list.json()
    assert body["total"] == 2
    assert {item["owner_username"] for item in body["items"]} == {"alice", "bob"}
    assert {item["id"] for item in body["items"]} == {alice_task["id"], bob_task["id"]}

    detail = client.get(
        f"/api/v1/tasks/{alice_task['id']}", headers=auth_headers(admin_token)
    )
    assert detail.status_code == 200
    assert detail.json()["spec"]["runner"]["test_cases"] == ["case-a", "case-b"]
    logs = client.get(
        f"/api/v1/tasks/{alice_task['id']}/logs", headers=auth_headers(admin_token)
    )
    assert logs.status_code == 200

    assert client.get(
        f"/api/v1/tasks/{alice_task['id']}", headers=auth_headers(bob_token)
    ).status_code == 404


def test_default_admin_bootstrap_and_first_login_password_change(settings, fake_jobs):
    configured = replace(
        settings,
        bootstrap_admin_username="admin",
        bootstrap_admin_password="Hw123456",
        bootstrap_admin_email="admin@example.com",
    )
    app = create_app(configured, jobs=fake_jobs)
    with TestClient(app) as client:
        login = client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "Hw123456"},
        )
        assert login.status_code == 200, login.text
        body = login.json()
        assert body["user"]["role"] == "admin"
        assert body["user"]["email"] == "admin@example.com"
        token = body["access_token"]

        users = client.get("/api/v1/admin/users", headers=auth_headers(token))
        assert users.status_code == 200
        assert users.json()["total"] == 1

        changed = client.post(
            "/api/v1/auth/password",
            headers=auth_headers(token),
            json={
                "current_password": "Hw123456",
                "new_password": "Admin-Changed-789",
            },
        )
        assert changed.status_code == 200, changed.text
        assert client.get("/api/v1/auth/me", headers=auth_headers(token)).status_code == 401
        assert client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "Hw123456"},
        ).status_code == 401
        assert client.post(
            "/api/v1/auth/login",
            json={"username": "admin", "password": "Admin-Changed-789"},
        ).status_code == 200


def test_admin_runner_image_switch(client, app):
    admin_token, admin = _admin(client, app)
    alice_token, _ = register(client, "alice")

    assert client.get(
        "/api/v1/admin/runner-images", headers=auth_headers(alice_token)
    ).status_code == 403

    state = client.get(
        "/api/v1/admin/runner-images", headers=auth_headers(admin_token)
    ).json()
    assert state["current"] == "registry.local/test-runner:latest"
    assert state["source"] == "environment"
    assert state["env_default"] == "registry.local/test-runner:latest"
    assert state["options"] == ["registry.local/test-runner:latest"]

    # Persisting the version list keeps the active image first.
    options = client.put(
        "/api/v1/admin/runner-images",
        headers=auth_headers(admin_token),
        json={
            "options": [
                "registry.local/test-runner:latest",
                "registry.local/test-runner:2.0.0",
            ]
        },
    )
    assert options.status_code == 200, options.text
    assert options.json()["options"] == [
        "registry.local/test-runner:latest",
        "registry.local/test-runner:2.0.0",
    ]
    assert options.json()["current"] == "registry.local/test-runner:latest"

    switched = client.put(
        "/api/v1/admin/runner-images",
        headers=auth_headers(admin_token),
        json={"image": "registry.local/test-runner:2.0.0"},
    )
    assert switched.status_code == 200, switched.text
    body = switched.json()
    assert body["current"] == "registry.local/test-runner:2.0.0"
    assert body["source"] == "admin"
    assert body["updated_by"] == "root"
    assert body["updated_at"]
    assert body["options"][0] == "registry.local/test-runner:2.0.0"

    # The public meta endpoint and new tasks use the switched image.
    meta = client.get("/api/v1/meta").json()
    assert meta["default_image"] == "registry.local/test-runner:2.0.0"
    assert meta["default_image_source"] == "admin"
    assert "registry.local/test-runner:2.0.0" in meta["runner_images"]

    explicit = _create_task(client, alice_token, "alice-explicit")
    assert explicit["image"] == "registry.local/test-runner:1.4.0"

    bob_token, _ = register(client, "bob")
    tasks = []
    for name, token in (("alice-default", alice_token), ("bob-omitted", bob_token)):
        payload = task_payload(name=name)
        if name == "alice-default":
            payload["image"] = "default"
        else:
            payload.pop("image")
        response = client.post("/api/v1/tasks", headers=auth_headers(token), json=payload)
        assert response.status_code == 201, response.text
        tasks.append(response.json())
    for task in tasks:
        assert task["image"] == "registry.local/test-runner:2.0.0"

    # Images outside the allowlist are rejected even for administrators.
    rejected = client.put(
        "/api/v1/admin/runner-images",
        headers=auth_headers(admin_token),
        json={"image": "ghcr.io/other/runner:latest"},
    )
    assert rejected.status_code == 400
    assert "allowed" in rejected.json()["detail"]

    invalid = client.put(
        "/api/v1/admin/runner-images",
        headers=auth_headers(admin_token),
        json={"options": ["registry.local/../escape:latest"]},
    )
    assert invalid.status_code in {400, 422}

    # Removing a version keeps the current one in the list.
    trimmed = client.put(
        "/api/v1/admin/runner-images",
        headers=auth_headers(admin_token),
        json={"options": ["registry.local/test-runner:2.0.0"]},
    )
    assert trimmed.status_code == 200, trimmed.text
    assert trimmed.json()["options"] == ["registry.local/test-runner:2.0.0"]

    reset = client.put(
        "/api/v1/admin/runner-images",
        headers=auth_headers(admin_token),
        json={"reset": True},
    )
    assert reset.status_code == 200, reset.text
    assert reset.json()["current"] == "registry.local/test-runner:latest"
    assert reset.json()["source"] == "environment"

    empty = client.put(
        "/api/v1/admin/runner-images",
        headers=auth_headers(admin_token),
        json={},
    )
    assert empty.status_code == 422
