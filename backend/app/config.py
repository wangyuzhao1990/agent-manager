"""Runtime configuration, sourced from environment variables (prefix ``TM_``).

A ``.env`` file next to the process working directory is loaded when
python-dotenv is available.  The first administrator is provisioned on startup
with ``admin`` / ``Hw123456`` unless overridden by ``TM_BOOTSTRAP_ADMIN_*``;
change that password immediately after the first login.  Set both bootstrap
variables to an empty string to disable automatic administrator provisioning.
"""

from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import List

logger = logging.getLogger(__name__)

try:  # optional, keeps the dependency list tiny in tests
    from dotenv import load_dotenv

    load_dotenv()
except Exception:  # pragma: no cover - dotenv is optional
    pass


def _env(name: str, default: str = "") -> str:
    return os.environ.get(name, default).strip()


def _int(name: str, default: int) -> int:
    raw = _env(name)
    if not raw:
        return default
    try:
        return int(raw)
    except ValueError:
        logger.warning("invalid integer for %s=%r, using %s", name, raw, default)
        return default


def _bool(name: str, default: bool) -> bool:
    raw = _env(name).lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


def _list(name: str, default: "list[str] | None" = None) -> List[str]:
    raw = _env(name)
    if not raw:
        return list(default or [])
    return [item.strip() for item in raw.split(",") if item.strip()]


def _selector(name: str) -> dict:
    raw = _env(name)
    result: dict = {}
    if not raw:
        return result
    for item in raw.split(","):
        item = item.strip()
        if not item:
            continue
        if "=" not in item:
            logger.warning("ignoring node selector entry without '=': %r", item)
            continue
        key, value = item.split("=", 1)
        key, value = key.strip(), value.strip()
        if not key or not value:
            logger.warning("ignoring blank node selector entry: %r", item)
            continue
        result[key] = value
    return result


@dataclass
class Settings:
    # --- general -----------------------------------------------------------
    env: str = "development"
    app_name: str = "test-manager"
    log_level: str = "INFO"

    # --- storage -----------------------------------------------------------
    data_dir: Path = Path("./data")
    database_url: str = ""
    db_echo: bool = False

    # --- auth --------------------------------------------------------------
    session_ttl_days: int = 7
    remember_ttl_days: int = 30
    password_min_length: int = 8
    argon2_time_cost: int = 3
    argon2_memory_cost: int = 65536
    argon2_parallelism: int = 4
    bootstrap_admin_username: str = ""
    bootstrap_admin_password: str = ""
    bootstrap_admin_email: str = ""

    # --- tasks / limits ----------------------------------------------------
    max_pending_tasks_per_user: int = 2
    max_active_tasks_per_user: int = 3
    max_cases_per_task: int = 300
    default_timeout_seconds: int = 6 * 60 * 60
    max_timeout_seconds: int = 24 * 60 * 60
    default_ttl_seconds_after_finished: int = 24 * 60 * 60
    max_ttl_seconds_after_finished: int = 7 * 24 * 60 * 60
    default_backoff_limit: int = 1
    max_backoff_limit: int = 5
    default_job_image: str = ""
    allowed_image_prefixes: List[str] = field(default_factory=list)
    max_repeat_per_task: int = 20
    credential_key: str = ""

    # --- kubernetes --------------------------------------------------------
    k8s_mode: str = "auto"  # auto | in-cluster | kubeconfig | disabled
    kubeconfig_path: str = ""
    k8s_namespace: str = "test-manager"
    k8s_job_service_account: str = "test-runner"
    k8s_image_pull_policy: str = "IfNotPresent"
    k8s_image_pull_secrets: List[str] = field(default_factory=list)
    k8s_node_selector: dict = field(default_factory=dict)
    k8s_run_as_non_root: bool = True
    k8s_read_only_root_fs: bool = False
    k8s_job_cpu_request: str = "500m"
    k8s_job_cpu_limit: str = "2"
    k8s_job_memory_request: str = "512Mi"
    k8s_job_memory_limit: str = "4Gi"
    # Optional PVC mounted into runner Jobs for persisted artifacts (for
    # example the Watchtower 7z archive).  Empty disables the mount.
    k8s_artifact_pvc: str = ""
    k8s_artifact_mount_path: str = "/artifacts"
    # Path where the manager itself sees the artifact volume (the same PVC is
    # mounted read-only into this Deployment).  Empty disables artifact
    # downloads in the API and UI.
    artifact_local_dir: str = ""
    k8s_pod_ttl_seconds: int = 3600

    # --- controller --------------------------------------------------------
    controller_enabled: bool = True
    controller_interval_seconds: int = 5
    controller_missing_job_grace_seconds: int = 60

    # --- http --------------------------------------------------------------
    cors_origins: List[str] = field(default_factory=list)
    static_dir: str = ""

    # ------------------------------------------------------------------
    @property
    def resolved_database_url(self) -> str:
        if self.database_url:
            return self.database_url
        return f"sqlite:///{Path(self.data_dir) / 'test_manager.db'}"

    @property
    def production(self) -> bool:
        return self.env.lower() in {"production", "prod"}

    def validate(self) -> None:
        if self.session_ttl_days <= 0 or self.remember_ttl_days <= 0:
            raise ValueError("session TTLs must be positive")
        if self.password_min_length < 8:
            raise ValueError("TM_PASSWORD_MIN_LENGTH must be >= 8")
        if self.max_repeat_per_task < 1 or self.max_repeat_per_task > 100:
            raise ValueError("TM_MAX_REPEAT_PER_TASK must be between 1 and 100")
        if self.k8s_mode not in {"auto", "in-cluster", "kubeconfig", "disabled"}:
            raise ValueError("TM_K8S_MODE must be auto|in-cluster|kubeconfig|disabled")
        if self.production and not self.k8s_mode == "disabled" and not self.k8s_namespace:
            raise ValueError("TM_K8S_NAMESPACE is required in production")
        if bool(self.bootstrap_admin_username) != bool(self.bootstrap_admin_password):
            raise ValueError(
                "TM_BOOTSTRAP_ADMIN_USERNAME and TM_BOOTSTRAP_ADMIN_PASSWORD "
                "must be set together (or both left empty)"
            )
        if self.bootstrap_admin_username and len(self.bootstrap_admin_password) < self.password_min_length:
            raise ValueError(
                "TM_BOOTSTRAP_ADMIN_PASSWORD must be at least "
                f"{self.password_min_length} characters"
            )
        for prefix in self.allowed_image_prefixes:
            if not prefix or prefix != prefix.strip():
                raise ValueError("TM_ALLOWED_IMAGE_PREFIXES contains a blank entry")
        if self.k8s_artifact_pvc:
            pvc = self.k8s_artifact_pvc
            if (
                len(pvc) > 253
                or ".." in pvc
                or not re.fullmatch(r"[a-z0-9]([-a-z0-9.]*[a-z0-9])?", pvc)
            ):
                raise ValueError("TM_K8S_ARTIFACT_PVC must be a valid PVC name")
            mount = self.k8s_artifact_mount_path
            if (
                not mount.startswith("/")
                or mount == "/"
                or ".." in Path(mount).parts
                or any(ch.isspace() or ord(ch) < 32 for ch in mount)
            ):
                raise ValueError("TM_K8S_ARTIFACT_MOUNT_PATH must be an absolute path")
            if mount.rstrip("/") in {"/tmp", "/workspace"}:
                raise ValueError("TM_K8S_ARTIFACT_MOUNT_PATH conflicts with a reserved mount")
        if self.artifact_local_dir:
            local = self.artifact_local_dir
            if (
                not local.startswith("/")
                or local == "/"
                or ".." in Path(local).parts
                or any(ch.isspace() or ord(ch) < 32 for ch in local)
            ):
                raise ValueError("TM_ARTIFACT_LOCAL_DIR must be an absolute path")


def load_settings() -> Settings:
    data_dir = Path(_env("TM_DATA_DIR", "./data")).expanduser()

    settings = Settings(
        env=_env("TM_ENV", "development"),
        app_name=_env("TM_APP_NAME", "test-manager"),
        log_level=_env("TM_LOG_LEVEL", "INFO").upper(),
        data_dir=data_dir,
        database_url=_env("TM_DATABASE_URL"),
        db_echo=_bool("TM_DB_ECHO", False),
        session_ttl_days=_int("TM_SESSION_TTL_DAYS", 7),
        remember_ttl_days=_int("TM_REMEMBER_TTL_DAYS", 30),
        password_min_length=_int("TM_PASSWORD_MIN_LENGTH", 8),
        argon2_time_cost=_int("TM_ARGON2_TIME_COST", 3),
        argon2_memory_cost=_int("TM_ARGON2_MEMORY_COST", 65536),
        argon2_parallelism=_int("TM_ARGON2_PARALLELISM", 4),
        bootstrap_admin_username=_env("TM_BOOTSTRAP_ADMIN_USERNAME", "admin"),
        # Requested default administrator credential.  Everyone deploying this
        # service must change it after the first login (the web UI exposes
        # "修改密码"); set TM_BOOTSTRAP_ADMIN_PASSWORD to override it, or set
        # both bootstrap variables to an empty value to disable provisioning.
        bootstrap_admin_password=_env("TM_BOOTSTRAP_ADMIN_PASSWORD", "Hw123456"),
        bootstrap_admin_email=_env("TM_BOOTSTRAP_ADMIN_EMAIL"),
        max_pending_tasks_per_user=_int("TM_MAX_PENDING_TASKS", 2),
        max_active_tasks_per_user=_int("TM_MAX_ACTIVE_TASKS", 3),
        max_cases_per_task=_int("TM_MAX_CASES_PER_TASK", 300),
        default_timeout_seconds=_int("TM_DEFAULT_TIMEOUT_SECONDS", 6 * 60 * 60),
        max_timeout_seconds=_int("TM_MAX_TIMEOUT_SECONDS", 24 * 60 * 60),
        default_ttl_seconds_after_finished=_int("TM_DEFAULT_TTL_SECONDS", 24 * 60 * 60),
        max_ttl_seconds_after_finished=_int("TM_MAX_TTL_SECONDS", 7 * 24 * 60 * 60),
        default_backoff_limit=_int("TM_DEFAULT_BACKOFF_LIMIT", 1),
        max_backoff_limit=_int("TM_MAX_BACKOFF_LIMIT", 5),
        default_job_image=_env("TM_DEFAULT_JOB_IMAGE"),
        allowed_image_prefixes=_list("TM_ALLOWED_IMAGE_PREFIXES"),
        max_repeat_per_task=_int("TM_MAX_REPEAT_PER_TASK", 20),
        # Fernet key used for reusable API credentials.  Empty = generate and
        # persist <TM_DATA_DIR>/credential.key (0600) on first use.
        credential_key=_env("TM_CREDENTIAL_KEY"),
        k8s_mode=_env("TM_K8S_MODE", "auto").lower(),
        kubeconfig_path=_env("TM_KUBECONFIG"),
        k8s_namespace=_env("TM_K8S_NAMESPACE", "test-manager"),
        k8s_job_service_account=_env("TM_K8S_JOB_SERVICE_ACCOUNT", "test-runner"),
        k8s_image_pull_policy=_env("TM_K8S_IMAGE_PULL_POLICY", "IfNotPresent"),
        k8s_image_pull_secrets=_list("TM_K8S_IMAGE_PULL_SECRETS"),
        k8s_node_selector=_selector("TM_K8S_NODE_SELECTOR"),
        k8s_run_as_non_root=_bool("TM_K8S_RUN_AS_NON_ROOT", True),
        k8s_read_only_root_fs=_bool("TM_K8S_READ_ONLY_ROOT_FS", False),
        k8s_job_cpu_request=_env("TM_K8S_CPU_REQUEST", "500m"),
        k8s_job_cpu_limit=_env("TM_K8S_CPU_LIMIT", "2"),
        k8s_job_memory_request=_env("TM_K8S_MEMORY_REQUEST", "512Mi"),
        k8s_job_memory_limit=_env("TM_K8S_MEMORY_LIMIT", "4Gi"),
        k8s_artifact_pvc=_env("TM_K8S_ARTIFACT_PVC"),
        k8s_artifact_mount_path=_env("TM_K8S_ARTIFACT_MOUNT_PATH", "/artifacts"),
        artifact_local_dir=_env("TM_ARTIFACT_LOCAL_DIR"),
        controller_enabled=_bool("TM_CONTROLLER_ENABLED", True),
        controller_interval_seconds=_int("TM_CONTROLLER_INTERVAL_SECONDS", 5),
        controller_missing_job_grace_seconds=_int("TM_CONTROLLER_MISSING_JOB_GRACE_SECONDS", 60),
        cors_origins=_list("TM_CORS_ORIGINS"),
        static_dir=_env("TM_STATIC_DIR"),
    )
    settings.validate()
    return settings


_settings: "Settings | None" = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = load_settings()
    return _settings


def reset_settings_cache() -> None:
    """Test hook."""
    global _settings
    _settings = None
