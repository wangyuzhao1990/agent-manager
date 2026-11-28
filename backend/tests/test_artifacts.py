"""Watchtower 7z archive discovery and download API."""

import re
from pathlib import Path

from app.models import User
from app.services.artifacts import artifact_path, safe_component

from conftest import auth_headers, register, task_payload


def _create_task(client, token: str) -> dict:
    response = client.post(
        "/api/v1/tasks", headers=auth_headers(token), json=task_payload()
    )
    assert response.status_code == 201, response.text
    return response.json()


def _write_archive(settings, task_id: str, payload: bytes = b"7z archive bytes") -> Path:
    path = Path(settings.artifact_local_dir) / safe_component(task_id) / "watchtower_logs.7z"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)
    return path


def test_download_and_availability_flag(client, settings):
    token, _ = register(client, "alice")
    task = _create_task(client, token)
    assert task["artifact_available"] is False
    assert task["artifact_size"] is None

    payload = b"7z\xbc\xaf\x27\x1cpayload"
    _write_archive(settings, task["id"], payload)

    detail = client.get(f"/api/v1/tasks/{task['id']}", headers=auth_headers(token))
    assert detail.status_code == 200
    body = detail.json()
    assert body["artifact_available"] is True
    assert body["artifact_size"] == len(payload)

    listed = client.get("/api/v1/tasks", headers=auth_headers(token)).json()
    assert listed["items"][0]["artifact_available"] is True

    download = client.get(
        f"/api/v1/tasks/{task['id']}/artifact", headers=auth_headers(token)
    )
    assert download.status_code == 200
    assert download.content == payload
    assert download.headers["content-type"].startswith("application/x-7z-compressed")
    disposition = download.headers["content-disposition"]
    assert disposition.startswith("attachment;")
    assert task["job_name"] in disposition
    # Download name carries the run timestamp: ...-watchtower-logs-YYYYMMDDHH.7z
    assert re.search(r"-watchtower-logs-\d{10}\.7z", disposition)


def test_artifact_is_owner_or_admin_only(client, app):
    alice_token, alice = register(client, "alice")
    bob_token, _ = register(client, "bob")
    task = _create_task(client, alice_token)
    _write_archive(app.state.settings, task["id"])

    denied = client.get(
        f"/api/v1/tasks/{task['id']}/artifact", headers=auth_headers(bob_token)
    )
    assert denied.status_code == 404

    with app.state.db.session() as session:
        user = session.get(User, alice["id"])
        user.role = "admin"
        session.commit()

    allowed = client.get(
        f"/api/v1/tasks/{task['id']}/artifact", headers=auth_headers(alice_token)
    )
    assert allowed.status_code == 200


def test_missing_or_unauthorized_artifact_returns_404_or_401(client):
    token, _ = register(client, "alice")
    task = _create_task(client, token)

    missing = client.get(
        f"/api/v1/tasks/{task['id']}/artifact", headers=auth_headers(token)
    )
    assert missing.status_code == 404
    assert client.get(f"/api/v1/tasks/{task['id']}/artifact").status_code == 401
    assert (
        client.get(
            "/api/v1/tasks/tsk_missing/artifact", headers=auth_headers(token)
        ).status_code
        == 404
    )


def test_artifact_paths_stay_inside_the_root(settings):
    root = Path(settings.artifact_local_dir).resolve()
    for task_id in ("tsk_abc", "../../etc/passwd", "", "a" * 200):
        path = artifact_path(settings, task_id)
        assert path is not None
        assert root in path.parents
        assert path.name == "watchtower_logs.7z"


def test_safe_component_matches_runner_rules():
    assert safe_component("tsk_01abc") == "tsk_01abc"
    assert safe_component("../../etc") == "etc"
    assert safe_component("") == "task"
    assert len(safe_component("x" * 200)) == 80


def test_artifact_disabled_without_local_dir(client, app):
    token, _ = register(client, "alice")
    task = _create_task(client, token)
    _write_archive(app.state.settings, task["id"])
    app.state.settings.artifact_local_dir = ""
    response = client.get(
        f"/api/v1/tasks/{task['id']}/artifact", headers=auth_headers(token)
    )
    assert response.status_code == 404
