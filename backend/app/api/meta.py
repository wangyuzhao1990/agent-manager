"""Deployment metadata for the web UI (public, no secrets)."""

from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from .. import __version__
from ..config import Settings
from ..deps import get_app_settings, get_db
from ..schemas import MetaOut
from ..k8s.manifest import CONTAINER_NAME, GENERATED_ENV_NAMES
from ..services import platform as platform_service

router = APIRouter(prefix="/api/v1", tags=["meta"])


@router.get("/meta", response_model=MetaOut)
def meta(
    settings: Settings = Depends(get_app_settings),
    db: Session = Depends(get_db),
) -> MetaOut:
    runner_state = platform_service.runner_image_state(db, settings)
    return MetaOut(
        app_name=settings.app_name,
        version=__version__,
        k8s_enabled=settings.k8s_mode != "disabled",
        namespace=settings.k8s_namespace,
        default_image=runner_state["current"],
        default_image_source=runner_state["source"],
        runner_images=runner_state["options"],
        image_pull_policy=settings.k8s_image_pull_policy,
        defaults={
            "timeout_seconds": settings.default_timeout_seconds,
            "ttl_seconds_after_finished": settings.default_ttl_seconds_after_finished,
            "backoff_limit": settings.default_backoff_limit,
            "cpu_request": settings.k8s_job_cpu_request,
            "cpu_limit": settings.k8s_job_cpu_limit,
            "memory_request": settings.k8s_job_memory_request,
            "memory_limit": settings.k8s_job_memory_limit,
            "switch_delay_seconds": 30,
        },
        limits={
            "max_cases_per_task": settings.max_cases_per_task,
            "max_timeout_seconds": settings.max_timeout_seconds,
            "max_ttl_seconds_after_finished": settings.max_ttl_seconds_after_finished,
            "max_backoff_limit": settings.max_backoff_limit,
            "max_repeat_per_task": settings.max_repeat_per_task,
            "max_active_tasks_per_user": settings.max_active_tasks_per_user,
            "max_pending_tasks_per_user": settings.max_pending_tasks_per_user,
            "password_min_length": settings.password_min_length,
        },
        runner_env_contract={
            "container": CONTAINER_NAME,
            "TM_TASK_ID": "task identifier",
            "TM_TASK_NAME": "display name",
            "TM_USER_ID": "owner user id (ULID)",
            "TM_TASK_SPEC": "JSON with sanitized runner configuration",
            "TM_TEST_CASES": "newline-separated test case ids",
            "CODEX_MODEL": "model name for the Codex SDK",
            "OPENAI_BASE_URL": "API base URL used by the Codex SDK",
            "OPENAI_API_KEY": "API key, injected via secretKeyRef",
            "CC_SWITCH_PROFILE": "cc-switch provider profile",
            "TM_SWITCH_DELAY_SECONDS": "settle time after provider switch",
            "TM_WATCHTOWER_ENABLED": "1/0 watchtower reporting toggle",
            "TM_BENCH_SUITE": "structured benchmark suite id (coding)",
            "TM_BENCH_TASKS": "canonical task selection, e.g. 1-3",
            "TM_BENCH_REPEAT": "repeat count",
            "TM_BENCH_PHASE": "dev | debug | eval | all",
            "TM_BENCH_PLATFORM": "testbed | huawei | siliconflow",
            "TM_BENCH_PROVIDER_URL": "upstream provider base URL",
            "TM_BENCH_MODEL": "benchmark model name",
            "TM_BENCH_DATASET_DIR": "claw: Claw-Eval dataset root",
            "TM_BENCH_LEVELS": "claw: comma-separated levels (general,multi_turn,multimodal)",
            "TM_BENCH_LIMIT": "claw: samples per level",
            "TM_BENCH_SKIP": "claw: samples to skip per level",
            "TM_BENCH_IDS": "claw: sample index/id selection",
            "TM_BENCH_WORKSPACE": "claw: Codex work directory",
            "TM_BENCH_FIXTURES_SOURCE": "claw: read-only fixture master directory",
            "TM_BENCH_APPROVAL_MODE": "claw: never | auto_review",
            "TM_BENCH_GAP_SEC": "claw: delay between samples",
            "TM_BENCH_WARMUP": "claw: uncounted warm-up requests",
            "TM_BENCH_PURGE_WORKSPACE": "claw: 1/0 purge workspace before run",
            "TM_BENCH_PURGE_BETWEEN_SAMPLES": "claw: 1/0 purge between samples",
            "TM_BENCH_PURGE_EACH_REP": "claw: 1/0 purge before every repetition",
            "TM_BENCH_PURGE_KEEP": "claw: extra names preserved during purge",
            "TM_BENCH_RESTORE_FIXTURES": "claw: 1/0 restore fixtures per sample",
            "reserved_env_names": sorted(GENERATED_ENV_NAMES),
        },
    )
