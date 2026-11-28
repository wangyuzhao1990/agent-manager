"""Coding benchmark catalog, reusable credentials, and task spec safety."""

from __future__ import annotations

import json
import re

from sqlalchemy import select

from app.catalog import claw_cases
from app.models import ApiCredential
from tests.conftest import auth_headers, register


def _credential(
    client,
    token,
    *,
    label="hw-prod",
    platform="huawei",
    model="glm-5.3",
    key="sk-live-secret-123456",
):
    response = client.post(
        "/api/v1/credentials",
        headers=auth_headers(token),
        json={
            "label": label,
            "platform": platform,
            "model": model,
            "base_url": "https://api.example.com/v2",
            "api_key": key,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _task_body(credential_id: str, **overrides):
    body = {
        "name": "coding benchmark 1-3",
        "image": "registry.local/test-runner:2.0.0",
        "runner": {
            "benchmark": {
                "suite": "coding",
                "tasks": "1-3",
                "repeat": 2,
                "phase": "dev",
                "platform": "huawei",
                "provider_url": "https://api.example.com/v2",
                "model": "glm-5.3",
            },
            "credential_id": credential_id,
        },
    }
    body.update(overrides)
    return body


def test_catalog_requires_auth_and_lists_coding_cases(client):
    assert client.get("/api/v1/catalog").status_code == 401
    token, _ = register(client)
    response = client.get("/api/v1/catalog", headers=auth_headers(token))
    assert response.status_code == 200
    body = response.json()
    suites = {suite["id"]: suite for suite in body["suites"]}
    assert "coding" in suites
    cases = suites["coding"]["cases"]
    assert len(cases) >= 50
    assert {case["id"] for case in cases} >= {"1", "2", "3", "50"}
    assert [int(case["id"]) for case in cases] == sorted(int(case["id"]) for case in cases)
    for case in cases:
        complexity = case["complexity"]
        assert complexity["level"] in {"低", "中", "高", "超高"}
        assert 0 <= complexity["score"] <= 100
        assert set(complexity["dimensions"]) == {
            "requirement",
            "verification",
            "interaction",
            "data",
            "output",
        }
    platforms = {item["id"]: item for item in body["platforms"]}
    assert platforms["huawei"]["provider_url"].endswith("/v2")


def test_credential_is_encrypted_and_never_returned(client, app):
    token, user = register(client)
    secret = "sk-never-return-this-123456789"
    created = _credential(client, token, key=secret)
    assert created["key_mask"] == "••••••••"
    assert created["key_length"] == len(secret)
    assert created["model"] == "glm-5.3"
    assert "api_key" not in created
    assert secret not in json.dumps(created)

    listed = client.get("/api/v1/credentials", headers=auth_headers(token))
    assert listed.status_code == 200
    assert secret not in listed.text
    assert listed.json()["total"] == 1

    with app.state.db.session() as session:
        row = session.scalar(select(ApiCredential))
        assert row is not None
        assert row.user_id == user["id"]
        assert secret not in row.key_ciphertext
        assert row.key_length == len(secret)


def test_credentials_are_per_user(client):
    alice_token, _ = register(client, "alice")
    bob_token, _ = register(client, "bob")
    created = _credential(client, alice_token)
    assert client.get("/api/v1/credentials", headers=auth_headers(bob_token)).json()["total"] == 0
    response = client.delete(
        f"/api/v1/credentials/{created['id']}", headers=auth_headers(bob_token)
    )
    assert response.status_code == 404
    response = client.delete(
        f"/api/v1/credentials/{created['id']}", headers=auth_headers(alice_token)
    )
    assert response.status_code == 204


def test_duplicate_credential_label_conflicts(client):
    token, _ = register(client)
    _credential(client, token)
    response = client.post(
        "/api/v1/credentials",
        headers=auth_headers(token),
        json={"label": "hw-prod", "platform": "huawei", "api_key": "sk-other-key"},
    )
    assert response.status_code == 409


def test_task_with_credential_keeps_key_out_of_spec(client, fake_jobs, app):
    token, _ = register(client)
    secret = "sk-task-secret-value-abcdef"
    credential = _credential(client, token, key=secret)
    response = client.post(
        "/api/v1/tasks", headers=auth_headers(token), json=_task_body(credential["id"])
    )
    assert response.status_code == 201, response.text
    task = response.json()

    spec = task["spec"]
    runner = spec["runner"]
    assert runner["benchmark"]["tasks"] == "1-3"
    assert runner["benchmark"]["repeat"] == 2
    assert runner["benchmark"]["platform"] == "huawei"
    assert runner["test_cases"] == ["1", "2", "3"]
    assert runner["credential_id"] == credential["id"]
    assert runner["credential_label"] == "hw-prod"
    assert runner["has_api_key"] is True
    assert "api_key" not in runner
    assert secret not in response.text
    assert secret not in json.dumps(spec)

    job = next(iter(fake_jobs.jobs.values()))
    assert job["runtime"].secrets == {"OPENAI_API_KEY": secret}
    assert job["secret_name"]
    assert "OPENAI_API_KEY" not in {item["name"] for item in job["runtime"].env}
    assert "TM_BENCH_TASKS" in {item["name"] for item in job["runtime"].env}
    assert "TM_BENCH_PLATFORM" in {item["name"] for item in job["runtime"].env}

    with app.state.db.session() as session:
        row = session.get(ApiCredential, credential["id"])
        assert row is not None and row.last_used_at is not None


def test_credential_profile_fills_missing_provider_fields(client, fake_jobs):
    token, _ = register(client)
    credential = _credential(client, token, model="glm-5.3")
    body = _task_body(credential["id"])
    body["runner"]["benchmark"].pop("model")
    body["runner"]["benchmark"].pop("provider_url")
    response = client.post("/api/v1/tasks", headers=auth_headers(token), json=body)
    assert response.status_code == 201, response.text
    runner = response.json()["spec"]["runner"]
    assert runner["model"] == "glm-5.3"
    assert runner["benchmark"]["model"] == "glm-5.3"
    assert runner["benchmark"]["provider_url"] == "https://api.example.com/v2"


def test_task_rejects_credential_platform_mismatch(client):
    token, _ = register(client)
    credential = _credential(client, token, platform="siliconflow")
    response = client.post(
        "/api/v1/tasks", headers=auth_headers(token), json=_task_body(credential["id"])
    )
    assert response.status_code == 400
    assert "platform" in response.json()["detail"]


def test_task_rejects_api_key_and_credential_together(client):
    token, _ = register(client)
    credential = _credential(client, token)
    body = _task_body(credential["id"])
    body["runner"]["api_key"] = "sk-both"
    response = client.post("/api/v1/tasks", headers=auth_headers(token), json=body)
    assert response.status_code == 422


def test_task_rejects_unknown_case_and_bad_repeat(client):
    token, _ = register(client)
    credential = _credential(client, token)
    body = _task_body(credential["id"])
    body["runner"]["benchmark"]["tasks"] = "999"
    response = client.post("/api/v1/tasks", headers=auth_headers(token), json=body)
    assert response.status_code == 422

    body = _task_body(credential["id"])
    body["runner"]["benchmark"]["repeat"] = 101
    response = client.post("/api/v1/tasks", headers=auth_headers(token), json=body)
    assert response.status_code == 422


def test_task_with_raw_key_still_uses_secret(client, fake_jobs):
    token, _ = register(client)

    unknown = _task_body("cred_00000000000000000000000000")
    response = client.post("/api/v1/tasks", headers=auth_headers(token), json=unknown)
    assert response.status_code == 400

    body = _task_body("cred_00000000000000000000000000")
    body["runner"].pop("credential_id")
    body["runner"]["api_key"] = "sk-raw-inline-key"
    response = client.post("/api/v1/tasks", headers=auth_headers(token), json=body)
    assert response.status_code == 201, response.text
    assert "sk-raw-inline-key" not in response.text
    job = next(iter(fake_jobs.jobs.values()))
    assert job["runtime"].secrets == {"OPENAI_API_KEY": "sk-raw-inline-key"}


def test_provider_url_embedded_secrets_are_stripped(client, fake_jobs):
    token, _ = register(client)
    credential = _credential(client, token)
    leaked = "sk-url-secret-987654321"
    body = _task_body(credential["id"])
    body["runner"]["benchmark"]["provider_url"] = (
        f"https://user:{leaked}@api.example.com/v2?api_key={leaked}#frag"
    )
    response = client.post("/api/v1/tasks", headers=auth_headers(token), json=body)
    assert response.status_code == 201, response.text
    assert leaked not in response.text
    assert response.json()["spec"]["runner"]["benchmark"]["provider_url"] == (
        "https://api.example.com/v2"
    )
    job = next(iter(fake_jobs.jobs.values()))
    payload = job["payload"].model_dump() if hasattr(job["payload"], "model_dump") else job["payload"]
    assert leaked not in json.dumps(payload)
    assert leaked not in json.dumps([item for item in job["runtime"].env])


def test_model_names_crud_and_recommended(client):
    token, _ = register(client)
    listed = client.get("/api/v1/models", headers=auth_headers(token))
    assert listed.status_code == 200
    body = listed.json()
    assert body["total"] == 0
    assert body["items"] == []
    assert "glm-5.3" in body["recommended"]

    created = client.post(
        "/api/v1/models",
        headers=auth_headers(token),
        json={"name": "  my-model-v1  "},
    )
    assert created.status_code == 201, created.text
    model = created.json()
    assert model["name"] == "my-model-v1"
    assert model["id"].startswith("mdl_")

    duplicate = client.post(
        "/api/v1/models",
        headers=auth_headers(token),
        json={"name": "my-model-v1"},
    )
    assert duplicate.status_code == 409

    recommended = client.post(
        "/api/v1/models",
        headers=auth_headers(token),
        json={"name": "glm-5.3"},
    )
    assert recommended.status_code == 409

    listed = client.get("/api/v1/models", headers=auth_headers(token)).json()
    assert listed["total"] == 1
    assert listed["items"][0]["name"] == "my-model-v1"

    deleted = client.delete(
        f"/api/v1/models/{model['id']}", headers=auth_headers(token)
    )
    assert deleted.status_code == 204
    assert client.get("/api/v1/models", headers=auth_headers(token)).json()["total"] == 0


def test_model_names_are_per_user_and_validated(client):
    alice, _ = register(client, "alice")
    bob, _ = register(client, "bob")
    created = client.post(
        "/api/v1/models", headers=auth_headers(alice), json={"name": "alice-model"}
    )
    assert created.status_code == 201
    model = created.json()

    assert client.get("/api/v1/models", headers=auth_headers(bob)).json()["total"] == 0
    assert (
        client.delete(f"/api/v1/models/{model['id']}", headers=auth_headers(bob)).status_code
        == 404
    )

    for name in ("", "   ", "bad\x00name", "bad\nname"):
        response = client.post(
            "/api/v1/models", headers=auth_headers(alice), json={"name": name}
        )
        assert response.status_code == 422, (name, response.text)

    assert client.get("/api/v1/models").status_code == 401


def _claw_body(credential_id: str, **overrides):
    body = {
        "name": "claw general",
        "image": "registry.local/test-runner:2.0.0",
        "runner": {
            "benchmark": {
                "suite": "claw",
                "levels": "general",
                "limit": 1,
                "repeat": 1,
                "platform": "siliconflow",
                "provider_url": "https://api.example.com/v1",
                "model": "deepseek-ai/DeepSeek-V4.1-Flash",
                "dataset_dir": "claw-eval",
                "workspace": "codex_workspace",
                "fixtures_source": "claw-eval",
                "approval_mode": "never",
                "gap_sec": 1.5,
                "warmup": 0,
                "purge_workspace": True,
                "purge_between_samples": True,
                "purge_each_rep": False,
                "restore_fixtures": True,
            },
            "credential_id": credential_id,
        },
    }
    body.update(overrides)
    return body


def test_catalog_lists_claw_suite_levels(client):
    token, _ = register(client)
    body = client.get("/api/v1/catalog", headers=auth_headers(token)).json()
    suites = {suite["id"]: suite for suite in body["suites"]}
    assert "claw" in suites
    levels = {item["id"]: item for item in suites["claw"]["levels"]}
    assert {"general", "multi_turn", "multimodal"} <= set(levels)
    assert suites["claw"]["defaults"]["levels"] == "general"

    cases = suites["claw"]["cases"]
    assert len(cases) >= 300
    for level, item in levels.items():
        level_cases = [case for case in cases if case["level"] == level]
        assert level_cases
        assert item["case_count"] == len(level_cases)
        assert sum(item["complexity_counts"].values()) == len(level_cases)
        numbers = [int(re.match(r"^[A-Za-z]+(\d+)", case["id"]).group(1)) for case in level_cases]
        assert numbers == sorted(numbers)
    for case in cases:
        assert case["level"] in levels
        assert case["title"] and case["description"]
        assert isinstance(case["index"], int) and case["index"] >= 1
        complexity = case["complexity"]
        assert complexity["level"] in {"低", "中", "高", "超高"}
        assert 0 <= complexity["score"] <= 100
        assert set(complexity["dimensions"]) == {
            "instruction",
            "input",
            "interaction",
            "domain",
            "output",
        }


def test_claw_ids_accept_a_large_case_selection(client, fake_jobs):
    token, _ = register(client)
    credential = _credential(
        client, token, label="sf-claw", platform="siliconflow", key="sk-claw-long-ids-123456"
    )
    ids = ",".join(list(claw_cases())[:120])
    assert len(ids) > 512
    body = _claw_body(credential["id"])
    body["runner"]["benchmark"]["ids"] = ids
    body["runner"]["benchmark"]["limit"] = None
    response = client.post("/api/v1/tasks", headers=auth_headers(token), json=body)
    assert response.status_code == 201, response.text
    job = next(iter(fake_jobs.jobs.values()))
    env = {item["name"]: item.get("value") for item in job["runtime"].env}
    assert env["TM_BENCH_IDS"] == ids


def test_claw_task_spec_and_env_are_sanitized(client, fake_jobs):
    token, _ = register(client)
    secret = "sk-claw-secret-abcdef-123456"
    credential = _credential(
        client, token, label="sf-claw", platform="siliconflow", key=secret
    )
    response = client.post(
        "/api/v1/tasks", headers=auth_headers(token), json=_claw_body(credential["id"])
    )
    assert response.status_code == 201, response.text
    task = response.json()
    spec = task["spec"]
    benchmark = spec["runner"]["benchmark"]
    assert benchmark["suite"] == "claw"
    assert benchmark["levels"] == "general"
    assert benchmark["limit"] == 1
    assert benchmark["workspace"] == "codex_workspace"
    assert benchmark["fixtures_source"] == "claw-eval"
    assert benchmark["purge_workspace"] is True
    assert benchmark["purge_each_rep"] is False
    assert spec["runner"]["test_cases"] == []
    assert secret not in response.text
    assert secret not in json.dumps(spec)

    job = next(iter(fake_jobs.jobs.values()))
    env = {item["name"]: item.get("value") for item in job["runtime"].env}
    assert env["TM_BENCH_SUITE"] == "claw"
    assert env["TM_BENCH_LEVELS"] == "general"
    assert env["TM_BENCH_LIMIT"] == "1"
    assert env["TM_BENCH_GAP_SEC"] == "1.5"
    assert env["TM_BENCH_PURGE_WORKSPACE"] == "1"
    assert env["TM_BENCH_RESTORE_FIXTURES"] == "1"
    assert "TM_BENCH_TASKS" not in env
    assert "TM_BENCH_PHASE" not in env
    assert "TM_TEST_CASES" not in env
    assert job["runtime"].secrets == {"OPENAI_API_KEY": secret}


def test_claw_ids_only_and_path_validation(client):
    token, _ = register(client)
    credential = _credential(
        client, token, label="sf-claw", platform="siliconflow"
    )
    body = _claw_body(credential["id"])
    body["runner"]["benchmark"].pop("levels")
    body["runner"]["benchmark"]["ids"] = "1-3,5"
    response = client.post(
        "/api/v1/tasks", headers=auth_headers(token), json=body
    )
    assert response.status_code == 201, response.text
    assert response.json()["spec"]["runner"]["benchmark"]["ids"] == "1-3,5"

    for field, value in (
        ("workspace", "../escape"),
        ("dataset_dir", "claw-eval\n--bad"),
        ("fixtures_source", "/tmp/../etc"),
    ):
        bad = _claw_body(credential["id"])
        bad["runner"]["benchmark"][field] = value
        response = client.post(
            "/api/v1/tasks", headers=auth_headers(token), json=bad
        )
        assert response.status_code == 422, (field, response.text)


def test_claw_requires_levels_or_ids_and_rejects_test_cases(client):
    token, _ = register(client)
    credential = _credential(
        client, token, label="sf-claw", platform="siliconflow"
    )
    body = _claw_body(credential["id"])
    body["runner"]["benchmark"].pop("levels")
    response = client.post(
        "/api/v1/tasks", headers=auth_headers(token), json=body
    )
    assert response.status_code == 422

    body = _claw_body(credential["id"])
    body["runner"]["test_cases"] = ["T001"]
    response = client.post(
        "/api/v1/tasks", headers=auth_headers(token), json=body
    )
    assert response.status_code == 422
