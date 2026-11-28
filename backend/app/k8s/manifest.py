"""Build Kubernetes objects for a test task.

This module is intentionally free of API-server calls so the manifest can be
unit-tested without a cluster.

The runner image contract (environment variables):

``TM_TASK_ID`` / ``TM_TASK_NAME`` / ``TM_USER_ID``
    Identity of the run.
``TM_TASK_SPEC``
    JSON document with the full sanitized configuration (never contains the
    API key).  The entrypoint may use this instead of parsing individual vars.
``TM_TEST_CASES``
    Newline-separated test case identifiers, when provided.
``CODEX_MODEL``, ``OPENAI_BASE_URL``, ``CC_SWITCH_PROFILE``
    Codex SDK / cc-switch settings.
``OPENAI_API_KEY``
    Injected from a per-task Secret via ``secretKeyRef`` (never inline).
``TM_SWITCH_DELAY_SECONDS``, ``TM_WATCHTOWER_ENABLED``
    cc-switch settle time and watchtower reporting toggle.
``TM_ARTIFACT_DIR``
    Mounted PVC path used by the runner to persist its Watchtower 7z archive.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from kubernetes import client

from ..config import Settings
from ..schemas import TaskCreate

GENERATED_ENV_NAMES = {
    "TM_TASK_ID",
    "TM_TASK_NAME",
    "TM_USER_ID",
    "TM_TASK_SPEC",
    "TM_TEST_CASES",
    "CODEX_MODEL",
    "OPENAI_BASE_URL",
    "CC_SWITCH_PROFILE",
    "OPENAI_API_KEY",
    "TM_SWITCH_DELAY_SECONDS",
    "TM_WATCHTOWER_ENABLED",
    "TM_ARTIFACT_DIR",
    "TM_BENCH_SUITE",
    "TM_BENCH_TASKS",
    "TM_BENCH_REPEAT",
    "TM_BENCH_PHASE",
    "TM_BENCH_PLATFORM",
    "TM_BENCH_PROVIDER_URL",
    "TM_BENCH_MODEL",
    "TM_BENCH_DATASET_DIR",
    "TM_BENCH_LEVELS",
    "TM_BENCH_LIMIT",
    "TM_BENCH_SKIP",
    "TM_BENCH_IDS",
    "TM_BENCH_WORKSPACE",
    "TM_BENCH_FIXTURES_SOURCE",
    "TM_BENCH_APPROVAL_MODE",
    "TM_BENCH_GAP_SEC",
    "TM_BENCH_WARMUP",
    "TM_BENCH_PURGE_WORKSPACE",
    "TM_BENCH_PURGE_BETWEEN_SAMPLES",
    "TM_BENCH_PURGE_EACH_REP",
    "TM_BENCH_PURGE_KEEP",
    "TM_BENCH_RESTORE_FIXTURES",
}

CONTAINER_NAME = "runner"
WORKSPACE_MOUNT = "/workspace"
TMP_MOUNT = "/tmp"
ARTIFACT_VOLUME = "artifacts"


def managed_labels(task_id: str, user_id: str) -> Dict[str, str]:
    return {
        "app.kubernetes.io/name": "test-manager",
        "app.kubernetes.io/component": "test-runner",
        "app.kubernetes.io/managed-by": "test-manager",
        "test-manager/task-id": task_id,
        "test-manager/user-id": user_id,
    }


@dataclass
class RuntimeBundle:
    """Container environment plus the matching Secret payload."""

    env: List[Dict[str, str]] = field(default_factory=list)
    secrets: Dict[str, str] = field(default_factory=dict)
    task_spec: Dict[str, Any] = field(default_factory=dict)


def _merged_resources(payload: TaskCreate, settings: Settings) -> Dict[str, str]:
    res = payload.resources
    return {
        "cpu_request": res.cpu_request or settings.k8s_job_cpu_request,
        "cpu_limit": res.cpu_limit or settings.k8s_job_cpu_limit,
        "memory_request": res.memory_request or settings.k8s_job_memory_request,
        "memory_limit": res.memory_limit or settings.k8s_job_memory_limit,
    }


def _bounded(name: str, value: Optional[int], default: int, maximum: int) -> int:
    resolved = default if value is None else value
    if resolved < 0 or resolved > maximum:
        raise ValueError(f"{name} must be between 0 and {maximum}")
    return resolved


def build_runtime(
    payload: TaskCreate,
    settings: Settings,
    *,
    task_id: str,
    user_id: str,
    credential_label: Optional[str] = None,
) -> RuntimeBundle:
    """Validate limits and materialize env/secret/task-spec structures."""
    runner = payload.runner
    if len(runner.test_cases) > settings.max_cases_per_task:
        raise ValueError(f"too many test cases (max {settings.max_cases_per_task})")

    resources = _merged_resources(payload, settings)
    timeout = payload.timeout_seconds or settings.default_timeout_seconds
    if timeout > settings.max_timeout_seconds:
        raise ValueError(f"timeout_seconds must be <= {settings.max_timeout_seconds}")
    ttl = settings.default_ttl_seconds_after_finished
    if payload.ttl_seconds_after_finished is not None:
        ttl = payload.ttl_seconds_after_finished
    if ttl > settings.max_ttl_seconds_after_finished:
        raise ValueError(f"ttl_seconds_after_finished must be <= {settings.max_ttl_seconds_after_finished}")
    backoff = settings.default_backoff_limit
    if payload.backoff_limit is not None:
        backoff = payload.backoff_limit
    if backoff > settings.max_backoff_limit:
        raise ValueError(f"backoff_limit must be <= {settings.max_backoff_limit}")

    pull_policy = payload.image_pull_policy or settings.k8s_image_pull_policy
    if pull_policy not in {"Always", "IfNotPresent", "Never"}:
        raise ValueError("invalid image_pull_policy")

    for item in payload.env:
        if item.name in GENERATED_ENV_NAMES:
            raise ValueError(f"env name {item.name} is reserved by the controller")

    task_spec: Dict[str, Any] = {
        "task_id": task_id,
        "user_id": user_id,
        "name": payload.name,
        "image": payload.image,
        "command": payload.command,
        "args": payload.args,
        "runner": {
            "test_cases": runner.test_cases,
            "model": runner.model,
            "api_base": runner.api_base,
            "provider_profile": runner.provider_profile,
            "switch_delay_seconds": runner.switch_delay_seconds,
            "watchtower_enabled": runner.watchtower_enabled,
            "extra_args": runner.extra_args,
            "has_api_key": bool(runner.api_key),
            "benchmark": (
                runner.benchmark.model_dump() if runner.benchmark is not None else None
            ),
            "credential_id": runner.credential_id,
            "credential_label": credential_label,
        },
        "env": [
            {"name": item.name, "secret": item.secret, "value": None if item.secret else item.value}
            for item in payload.env
        ],
        "resources": resources,
        "timeout_seconds": timeout,
        "backoff_limit": backoff,
        "ttl_seconds_after_finished": ttl,
        "image_pull_policy": pull_policy,
    }

    env: List[Dict[str, str]] = [
        {"name": "TM_TASK_ID", "value": task_id},
        {"name": "TM_TASK_NAME", "value": payload.name},
        {"name": "TM_USER_ID", "value": user_id},
        {"name": "TM_TASK_SPEC", "value": json.dumps(task_spec, ensure_ascii=False, separators=(",", ":"))},
        {"name": "TM_SWITCH_DELAY_SECONDS", "value": str(runner.switch_delay_seconds)},
        {"name": "TM_WATCHTOWER_ENABLED", "value": "1" if runner.watchtower_enabled else "0"},
    ]
    if settings.k8s_artifact_pvc:
        env.append(
            {
                "name": "TM_ARTIFACT_DIR",
                "value": settings.k8s_artifact_mount_path,
            }
        )
    secrets: Dict[str, str] = {}

    if runner.test_cases:
        env.append({"name": "TM_TEST_CASES", "value": "\n".join(runner.test_cases)})
    if runner.model:
        env.append({"name": "CODEX_MODEL", "value": runner.model})
    if runner.api_base:
        env.append({"name": "OPENAI_BASE_URL", "value": runner.api_base})
    if runner.provider_profile:
        env.append({"name": "CC_SWITCH_PROFILE", "value": runner.provider_profile})
    if runner.benchmark is not None:
        benchmark = runner.benchmark
        env.extend(
            [
                {"name": "TM_BENCH_SUITE", "value": benchmark.suite},
                {"name": "TM_BENCH_REPEAT", "value": str(benchmark.repeat)},
                {"name": "TM_BENCH_PLATFORM", "value": benchmark.platform},
            ]
        )
        if benchmark.suite == "coding":
            env.extend(
                [
                    {"name": "TM_BENCH_TASKS", "value": benchmark.tasks},
                    {"name": "TM_BENCH_PHASE", "value": benchmark.phase},
                ]
            )
        else:
            claw_env = {
                "TM_BENCH_DATASET_DIR": benchmark.dataset_dir,
                "TM_BENCH_LEVELS": benchmark.levels,
                "TM_BENCH_LIMIT": benchmark.limit,
                "TM_BENCH_SKIP": benchmark.skip,
                "TM_BENCH_IDS": benchmark.ids,
                "TM_BENCH_WORKSPACE": benchmark.workspace,
                "TM_BENCH_FIXTURES_SOURCE": benchmark.fixtures_source,
                "TM_BENCH_APPROVAL_MODE": benchmark.approval_mode,
                "TM_BENCH_GAP_SEC": benchmark.gap_sec,
                "TM_BENCH_WARMUP": benchmark.warmup,
                "TM_BENCH_PURGE_WORKSPACE": (
                    None if benchmark.purge_workspace is None else str(int(benchmark.purge_workspace))
                ),
                "TM_BENCH_PURGE_BETWEEN_SAMPLES": (
                    None
                    if benchmark.purge_between_samples is None
                    else str(int(benchmark.purge_between_samples))
                ),
                "TM_BENCH_PURGE_EACH_REP": str(int(benchmark.purge_each_rep)),
                "TM_BENCH_PURGE_KEEP": benchmark.purge_keep,
                "TM_BENCH_RESTORE_FIXTURES": (
                    None if benchmark.restore_fixtures is None else str(int(benchmark.restore_fixtures))
                ),
            }
            for name, value in claw_env.items():
                if value is not None:
                    env.append({"name": name, "value": str(value)})
        if benchmark.provider_url:
            env.append({"name": "TM_BENCH_PROVIDER_URL", "value": benchmark.provider_url})
        if benchmark.model:
            env.append({"name": "TM_BENCH_MODEL", "value": benchmark.model})
    if runner.api_key:
        secrets["OPENAI_API_KEY"] = runner.api_key

    for item in payload.env:
        if item.secret:
            secrets[item.name] = item.value
        else:
            env.append({"name": item.name, "value": item.value})

    return RuntimeBundle(env=env, secrets=secrets, task_spec=task_spec)


def _container_env(bundle: RuntimeBundle, secret_name: Optional[str]) -> List[client.V1EnvVar]:
    env = [client.V1EnvVar(name=e["name"], value=e["value"]) for e in bundle.env]
    for name in bundle.secrets:
        if not secret_name:
            raise ValueError("secrets exist but no Secret name was provided")
        env.append(
            client.V1EnvVar(
                name=name,
                value_from=client.V1EnvVarSource(
                    secret_key_ref=client.V1SecretKeySelector(name=secret_name, key=name, optional=False)
                ),
            )
        )
    return env


def build_job_manifest(
    *,
    job_name: str,
    task_id: str,
    user_id: str,
    payload: TaskCreate,
    runtime: RuntimeBundle,
    settings: Settings,
    secret_name: Optional[str],
) -> client.V1Job:
    labels = managed_labels(task_id, user_id)
    annotations = {
        "test-manager/task-name": payload.name,
        "test-manager/user-id": user_id,
    }

    resources = runtime.task_spec["resources"]
    pull_policy = runtime.task_spec["image_pull_policy"]

    volume_mounts = [
        client.V1VolumeMount(name="tmp", mount_path=TMP_MOUNT),
        client.V1VolumeMount(name="workspace", mount_path=WORKSPACE_MOUNT),
    ]
    volumes = [
        client.V1Volume(name="tmp", empty_dir=client.V1EmptyDirVolumeSource()),
        client.V1Volume(name="workspace", empty_dir=client.V1EmptyDirVolumeSource()),
    ]
    if settings.k8s_artifact_pvc:
        artifact_mount = settings.k8s_artifact_mount_path
        if artifact_mount in {TMP_MOUNT, WORKSPACE_MOUNT}:
            raise ValueError("artifact mount path conflicts with a reserved mount")
        volume_mounts.append(
            client.V1VolumeMount(name=ARTIFACT_VOLUME, mount_path=artifact_mount)
        )
        volumes.append(
            client.V1Volume(
                name=ARTIFACT_VOLUME,
                persistent_volume_claim=client.V1PersistentVolumeClaimVolumeSource(
                    claim_name=settings.k8s_artifact_pvc
                ),
            )
        )

    container = client.V1Container(
        name=CONTAINER_NAME,
        image=payload.image,
        image_pull_policy=pull_policy,
        command=payload.command or None,
        args=payload.args or None,
        env=_container_env(runtime, secret_name),
        resources=client.V1ResourceRequirements(
            requests={"cpu": resources["cpu_request"], "memory": resources["memory_request"]},
            limits={"cpu": resources["cpu_limit"], "memory": resources["memory_limit"]},
        ),
        security_context=client.V1SecurityContext(
            allow_privilege_escalation=False,
            read_only_root_filesystem=settings.k8s_read_only_root_fs,
            run_as_non_root=settings.k8s_run_as_non_root,
            capabilities=client.V1Capabilities(drop=["ALL"]),
        ),
        volume_mounts=volume_mounts,
    )

    pod_spec = client.V1PodSpec(
        restart_policy="Never",
        containers=[container],
        termination_grace_period_seconds=30,
        security_context=client.V1PodSecurityContext(
            run_as_non_root=settings.k8s_run_as_non_root,
            run_as_user=10001 if settings.k8s_run_as_non_root else None,
            run_as_group=10001 if settings.k8s_run_as_non_root else None,
            fs_group=10001 if settings.k8s_run_as_non_root else None,
            seccomp_profile=client.V1SeccompProfile(type="RuntimeDefault"),
        ),
        volumes=volumes,
        image_pull_secrets=(
            [client.V1LocalObjectReference(name=name) for name in settings.k8s_image_pull_secrets]
            or None
        ),
        service_account_name=settings.k8s_job_service_account or None,
        node_selector=settings.k8s_node_selector or None,
        automount_service_account_token=False,
        enable_service_links=False,
    )

    return client.V1Job(
        api_version="batch/v1",
        kind="Job",
        metadata=client.V1ObjectMeta(
            name=job_name,
            namespace=settings.k8s_namespace,
            labels=labels,
            annotations=annotations,
        ),
        spec=client.V1JobSpec(
            backoff_limit=runtime.task_spec["backoff_limit"],
            active_deadline_seconds=runtime.task_spec["timeout_seconds"],
            ttl_seconds_after_finished=runtime.task_spec["ttl_seconds_after_finished"],
            completions=1,
            parallelism=1,
            template=client.V1PodTemplateSpec(
                metadata=client.V1ObjectMeta(labels=labels, annotations=annotations),
                spec=pod_spec,
            ),
        ),
    )


def build_secret_manifest(
    *,
    secret_name: str,
    namespace: str,
    task_id: str,
    user_id: str,
    data: Dict[str, str],
) -> client.V1Secret:
    return client.V1Secret(
        api_version="v1",
        kind="Secret",
        metadata=client.V1ObjectMeta(
            name=secret_name,
            namespace=namespace,
            labels=managed_labels(task_id, user_id),
        ),
        type="Opaque",
        string_data=data,
    )
