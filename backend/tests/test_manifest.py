"""Manifest-level tests: no API server needed."""

from kubernetes.client import ApiClient

from app.config import Settings
from app.k8s.manifest import build_job_manifest, build_runtime, build_secret_manifest
from app.schemas import TaskCreate
from conftest import task_payload


def _settings() -> Settings:
    return Settings(
        env="test",
        k8s_mode="disabled",
        k8s_namespace="agents-test",
        k8s_job_service_account="test-runner",
        k8s_image_pull_secrets=["registry-cred"],
        k8s_node_selector={"kubernetes.io/hostname": "192.168.0.209"},
        k8s_run_as_non_root=True,
        k8s_read_only_root_fs=True,
        default_timeout_seconds=1200,
        default_ttl_seconds_after_finished=3600,
    )


def _manifest(settings: Settings | None = None):
    settings = settings or _settings()
    payload = TaskCreate(**task_payload())
    runtime = build_runtime(payload, settings, task_id="tsk_testtask", user_id="usr_testuser")
    job = build_job_manifest(
        job_name="tm-testtask",
        task_id="tsk_testtask",
        user_id="usr_testuser",
        payload=payload,
        runtime=runtime,
        settings=settings,
        secret_name="tm-testtask-env",
    )
    return settings, payload, runtime, job, ApiClient().sanitize_for_serialization(job)


def test_job_metadata_and_policy():
    settings, payload, runtime, job, manifest = _manifest()
    assert manifest["apiVersion"] == "batch/v1"
    assert manifest["kind"] == "Job"
    assert manifest["metadata"]["name"] == "tm-testtask"
    assert manifest["metadata"]["namespace"] == "agents-test"
    assert manifest["metadata"]["labels"]["app.kubernetes.io/managed-by"] == "test-manager"
    assert manifest["metadata"]["labels"]["test-manager/task-id"] == "tsk_testtask"

    spec = manifest["spec"]
    assert spec["backoffLimit"] == settings.default_backoff_limit
    assert spec["activeDeadlineSeconds"] == 1200
    assert spec["ttlSecondsAfterFinished"] == 3600
    assert spec["completions"] == 1
    assert spec["parallelism"] == 1

    pod = spec["template"]["spec"]
    assert pod["restartPolicy"] == "Never"
    assert pod["serviceAccountName"] == "test-runner"
    assert pod["automountServiceAccountToken"] is False
    assert pod["imagePullSecrets"] == [{"name": "registry-cred"}]
    assert pod["nodeSelector"] == {"kubernetes.io/hostname": "192.168.0.209"}
    assert pod["securityContext"]["runAsNonRoot"] is True
    assert pod["securityContext"]["seccompProfile"]["type"] == "RuntimeDefault"


def test_container_env_and_secret_injection():
    _, payload, runtime, _, manifest = _manifest()
    env = {entry["name"]: entry for entry in manifest["spec"]["template"]["spec"]["containers"][0]["env"]}

    assert env["TM_TASK_ID"]["value"] == "tsk_testtask"
    assert env["TM_USER_ID"]["value"] == "usr_testuser"
    assert env["CODEX_MODEL"]["value"] == "gpt-5.1-codex"
    assert env["OPENAI_BASE_URL"]["value"] == "https://api.example.com/v1"
    assert env["CC_SWITCH_PROFILE"]["value"] == "prod"
    assert env["TM_TEST_CASES"]["value"] == "case-a\ncase-b"
    assert "line" not in env["TM_TASK_SPEC"]["value"]  # spec is JSON, one line

    # API key never appears inline; it is a secretKeyRef.
    assert env["OPENAI_API_KEY"]["valueFrom"]["secretKeyRef"]["name"] == "tm-testtask-env"
    assert env["OPENAI_API_KEY"]["valueFrom"]["secretKeyRef"]["key"] == "OPENAI_API_KEY"
    flat = str(manifest)
    assert "sk-do-not-log-me" not in flat
    assert "sk-do-not-log-me" not in str(runtime.task_spec)
    assert runtime.secrets["OPENAI_API_KEY"] == "sk-do-not-log-me"


def test_container_resources_and_hardening():
    _, _, _, _, manifest = _manifest()
    container = manifest["spec"]["template"]["spec"]["containers"][0]
    assert container["name"] == "runner"
    assert container["imagePullPolicy"] == "IfNotPresent"
    assert container["resources"]["requests"] == {"cpu": "500m", "memory": "512Mi"}
    assert container["resources"]["limits"] == {"cpu": "2", "memory": "4Gi"}
    assert container["securityContext"]["allowPrivilegeEscalation"] is False
    assert container["securityContext"]["readOnlyRootFilesystem"] is True
    assert container["securityContext"]["capabilities"]["drop"] == ["ALL"]
    mounts = {mount["mountPath"] for mount in container["volumeMounts"]}
    assert mounts == {"/tmp", "/workspace"}


def test_artifact_pvc_mount_and_env():
    settings = _settings()
    settings.k8s_artifact_pvc = "test-runner-artifacts"
    settings.k8s_artifact_mount_path = "/artifacts"
    _, _, runtime, _, manifest = _manifest(settings)

    pod = manifest["spec"]["template"]["spec"]
    container = pod["containers"][0]
    env = {entry["name"]: entry for entry in container["env"]}
    assert env["TM_ARTIFACT_DIR"]["value"] == "/artifacts"
    assert any(item["name"] == "TM_ARTIFACT_DIR" for item in runtime.env)

    mounts = {mount["mountPath"]: mount for mount in container["volumeMounts"]}
    assert set(mounts) == {"/tmp", "/workspace", "/artifacts"}
    assert mounts["/artifacts"]["name"] == "artifacts"

    volumes = {volume["name"]: volume for volume in pod["volumes"]}
    assert volumes["artifacts"]["persistentVolumeClaim"]["claimName"] == "test-runner-artifacts"
    assert all("hostPath" not in volume for volume in volumes.values())


def test_artifact_mount_disabled_without_pvc():
    _, _, runtime, _, manifest = _manifest()
    container = manifest["spec"]["template"]["spec"]["containers"][0]
    env = {entry["name"]: entry for entry in container["env"]}
    assert "TM_ARTIFACT_DIR" not in env
    mounts = {mount["mountPath"] for mount in container["volumeMounts"]}
    assert mounts == {"/tmp", "/workspace"}
    assert all(item["name"] != "TM_ARTIFACT_DIR" for item in runtime.env)


def test_artifact_reserved_env_and_invalid_mount_rejected():
    payload_dict = task_payload()
    payload_dict["env"] = [{"name": "TM_ARTIFACT_DIR", "value": "/tmp"}]
    try:
        build_runtime(
            TaskCreate(**payload_dict),
            _settings(),
            task_id="tsk_testtask",
            user_id="usr_testuser",
        )
    except ValueError as exc:
        assert "reserved" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("reserved artifact env accepted")

    settings = _settings()
    settings.k8s_artifact_pvc = "test-runner-artifacts"
    settings.k8s_artifact_mount_path = "/workspace"
    try:
        build_job_manifest(
            job_name="tm-testtask",
            task_id="tsk_testtask",
            user_id="usr_testuser",
            payload=TaskCreate(**task_payload()),
            runtime=build_runtime(
                TaskCreate(**task_payload()),
                settings,
                task_id="tsk_testtask",
                user_id="usr_testuser",
            ),
            settings=settings,
            secret_name="tm-testtask-env",
        )
    except ValueError as exc:
        assert "conflicts" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("conflicting artifact mount accepted")


def test_secret_manifest():
    secret = build_secret_manifest(
        secret_name="tm-testtask-env",
        namespace="agents-test",
        task_id="tsk_testtask",
        user_id="usr_testuser",
        data={"OPENAI_API_KEY": "secret"},
    )
    dumped = ApiClient().sanitize_for_serialization(secret)
    assert dumped["metadata"]["namespace"] == "agents-test"
    assert dumped["stringData"] == {"OPENAI_API_KEY": "secret"}
    assert dumped["type"] == "Opaque"


def test_user_secret_env_is_redacted_from_spec():
    payload_dict = task_payload()
    payload_dict["env"] = [
        {"name": "MY_SECRET", "value": "hunter2", "secret": True},
        {"name": "PLAIN", "value": "visible", "secret": False},
    ]
    payload = TaskCreate(**payload_dict)
    runtime = build_runtime(payload, _settings(), task_id="tsk_x", user_id="usr_y")
    assert runtime.secrets["MY_SECRET"] == "hunter2"
    serialized = str(runtime.task_spec)
    assert "hunter2" not in serialized
    assert "visible" in serialized
    assert "OPENAI_API_KEY" in runtime.secrets


def test_env_values_are_preserved_verbatim():
    payload_dict = task_payload()
    payload_dict["env"] = [
        {"name": "CERT_PEM", "value": "  -----BEGIN-----\nabc\n-----END-----  ", "secret": False}
    ]
    payload = TaskCreate(**payload_dict)
    runtime = build_runtime(payload, _settings(), task_id="tsk_x", user_id="usr_y")
    env = {entry["name"]: entry["value"] for entry in runtime.env}
    assert env["CERT_PEM"] == "  -----BEGIN-----\nabc\n-----END-----  "


def test_reserved_env_rejected():
    payload_dict = task_payload()
    payload_dict["env"] = [{"name": "TM_TASK_ID", "value": "spoof"}]
    try:
        TaskCreate(**payload_dict)
    except ValueError as exc:
        assert "reserved" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("reserved env accepted")
