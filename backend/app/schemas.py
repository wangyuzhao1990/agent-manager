"""Pydantic request/response models and validation rules."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Dict, List, Literal, Optional
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator, model_validator

from .catalog import normalize_coding_tasks

USERNAME_RE = re.compile(r"^[a-zA-Z0-9](?:[a-zA-Z0-9_.-]{1,30}[a-zA-Z0-9])?$")
EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
ENV_NAME_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
IMAGE_RE = re.compile(r"^[a-z0-9][a-z0-9._\-/:@]*$")
CREDENTIAL_ID_RE = re.compile(r"^cred_[a-z0-9]{26}$")

CODING_PLATFORMS = Literal["testbed", "huawei", "siliconflow"]
BENCH_PHASES = Literal["dev", "debug", "eval", "all"]
BENCH_SUITES = Literal["coding", "claw"]
CLAW_APPROVAL_MODES = Literal["never", "auto_review"]

# Claw-Eval arguments are passed as an argv list (never through a shell), but
# still reject control characters and path traversal before persisting them.
_CLAW_TOKEN_RE = re.compile(r"^[A-Za-z0-9_.-]+(?:,[A-Za-z0-9_.-]+)*$")
_CLAW_IDS_RE = re.compile(r"^[A-Za-z0-9_,.-]+$")
_CLAW_PATH_RE = re.compile(r"^[A-Za-z0-9_./-]+$")


def clean_claw_path(value: Optional[str]) -> Optional[str]:
    """Normalize a workspace/dataset path and reject traversal/control chars."""
    if value is None:
        return None
    value = value.strip().replace("\\", "/")
    if not value:
        return None
    if len(value) > 256 or not _CLAW_PATH_RE.match(value):
        raise ValueError("invalid path (letters, digits, '_', '.', '/', '-' only)")
    if ".." in value.split("/"):
        raise ValueError("path must not contain '..'")
    return value


def clean_claw_tokens(value: Optional[str], *, field: str, max_length: int = 256) -> Optional[str]:
    if value is None:
        return None
    value = value.strip().replace("，", ",")
    if not value:
        return None
    if len(value) > max_length or not _CLAW_TOKEN_RE.match(value):
        raise ValueError(f"invalid {field}")
    return ",".join(part.strip() for part in value.split(",") if part.strip())



def clean_http_url(value: Optional[str]) -> Optional[str]:
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    if not (value.startswith("https://") or value.startswith("http://")):
        raise ValueError("URL must start with http:// or https://")
    parsed = urlsplit(value)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ValueError("URL must include a host")
    host = parsed.hostname or ""
    if not host:
        raise ValueError("URL must include a host")
    try:
        port = parsed.port
    except ValueError as exc:
        raise ValueError("URL contains an invalid port") from exc
    netloc = f"[{host}]" if ":" in host else host
    if port:
        netloc = f"{netloc}:{port}"
    # Never persist credentials, query strings or fragments: callers should
    # supply a base URL only, and secrets belong in the encrypted credential
    # store / per-task Secret, not in tasks.spec_json.
    path = parsed.path.rstrip("/")
    return f"{parsed.scheme}://{netloc}{path}"


class APIModel(BaseModel):
    # Do not strip globally: env values and passwords must be preserved
    # byte-for-byte.  Individual fields normalize themselves below.
    model_config = ConfigDict(extra="forbid")


class TimestampedModel(APIModel):
    @field_serializer("*", when_used="json")
    def _serialize_datetimes(self, value):  # noqa: ANN001, ANN202
        if isinstance(value, datetime):
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")
        return value


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


class RegisterRequest(APIModel):
    username: str = Field(min_length=3, max_length=32)
    email: Optional[str] = Field(default=None, max_length=254)
    password: str = Field(min_length=8, max_length=128)
    remember: bool = False

    @field_validator("username")
    @classmethod
    def _username(cls, value: str) -> str:
        value = value.strip().lower()
        if not USERNAME_RE.match(value):
            raise ValueError(
                "username must be 3-32 chars: letters, digits, '_', '.', '-' "
                "and must start/end with a letter or digit"
            )
        return value

    @field_validator("email")
    @classmethod
    def _email(cls, value: Optional[str]) -> Optional[str]:
        if value is None or not value.strip():
            return None
        value = value.strip().lower()
        if len(value) > 254 or not EMAIL_RE.match(value):
            raise ValueError("invalid email address")
        return value

    @field_validator("password")
    @classmethod
    def _password(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError("password must not begin or end with whitespace")
        if value.lower() in {"password", "12345678", "qwertyui"}:
            raise ValueError("password is too common")
        return value


class LoginRequest(APIModel):
    username: str = Field(min_length=1, max_length=254)
    password: str = Field(min_length=1, max_length=128)
    remember: bool = False

    @field_validator("username")
    @classmethod
    def _identifier(cls, value: str) -> str:
        return value.strip().lower()


class PasswordChangeRequest(APIModel):
    current_password: str = Field(min_length=1, max_length=128)
    new_password: str = Field(min_length=8, max_length=128)
    remember: bool = False


class UserOut(TimestampedModel):
    id: str
    username: str
    email: Optional[str] = None
    role: str
    created_at: datetime


class TokenResponse(TimestampedModel):
    access_token: str
    token_type: Literal["bearer"] = "bearer"
    expires_at: datetime
    user: UserOut


# ---------------------------------------------------------------------------
# Administration
# ---------------------------------------------------------------------------


class AdminUserOut(TimestampedModel):
    id: str
    username: str
    email: Optional[str] = None
    role: str
    is_active: bool
    created_at: datetime
    last_login_at: Optional[datetime] = None
    task_count: int = 0


class AdminUserList(APIModel):
    items: List[AdminUserOut]
    total: int
    limit: int
    offset: int


class AdminUserUpdate(APIModel):
    role: Optional[Literal["user", "admin"]] = None
    is_active: Optional[bool] = None

    @model_validator(mode="after")
    def _at_least_one(self) -> "AdminUserUpdate":
        if self.role is None and self.is_active is None:
            raise ValueError("at least one of role or is_active is required")
        return self


class AdminPasswordReset(APIModel):
    new_password: str = Field(min_length=8, max_length=128)


class AdminOverview(APIModel):
    users: int
    active_users: int
    admins: int
    tasks: int
    active_tasks: int


class AdminRunnerImages(APIModel):
    """Effective runner image configuration for the admin console."""

    current: str
    source: Literal["environment", "admin"]
    env_default: str
    options: List[str] = Field(default_factory=list)
    allowed_prefixes: List[str] = Field(default_factory=list)
    pull_policy: str
    updated_at: Optional[datetime] = None
    updated_by: Optional[str] = None


class AdminRunnerImageUpdate(APIModel):
    image: Optional[str] = Field(default=None, max_length=512)
    options: Optional[List[str]] = Field(default=None, max_length=50)
    reset: bool = False

    @field_validator("image")
    @classmethod
    def _image(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if not IMAGE_RE.match(value) or ".." in value:
            raise ValueError("invalid container image reference")
        return value

    @model_validator(mode="after")
    def _consistent(self) -> "AdminRunnerImageUpdate":
        if self.reset and (self.image is not None or self.options is not None):
            raise ValueError("reset cannot be combined with image or options")
        if not self.reset and self.image is None and self.options is None:
            raise ValueError("at least one of image, options or reset is required")
        return self


# ---------------------------------------------------------------------------
# Reusable provider credentials
# ---------------------------------------------------------------------------


class CredentialCreate(APIModel):
    label: str = Field(min_length=1, max_length=64)
    platform: CODING_PLATFORMS
    model: Optional[str] = Field(default=None, max_length=128)
    base_url: Optional[str] = Field(default=None, max_length=512)
    api_key: str = Field(min_length=1, max_length=512)

    @field_validator("label")
    @classmethod
    def _label(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(ch) < 32 for ch in value):
            raise ValueError("invalid credential label")
        return value

    @field_validator("model")
    @classmethod
    def _model(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("base_url")
    @classmethod
    def _base_url(cls, value: Optional[str]) -> Optional[str]:
        return clean_http_url(value)

    @field_validator("api_key")
    @classmethod
    def _api_key(cls, value: str) -> str:
        if value != value.strip():
            raise ValueError("api_key must not begin or end with whitespace")
        return value


class CredentialOut(TimestampedModel):
    id: str
    label: str
    platform: str
    model: Optional[str] = None
    base_url: Optional[str] = None
    key_mask: str = "••••••••"
    key_length: int = 0
    created_at: datetime
    last_used_at: Optional[datetime] = None


class CredentialList(APIModel):
    items: List[CredentialOut]
    total: int


# ---------------------------------------------------------------------------
# Saved model names
# ---------------------------------------------------------------------------


class ModelNameCreate(APIModel):
    name: str = Field(min_length=1, max_length=128)

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(ch) < 32 for ch in value):
            raise ValueError("invalid model name")
        return value


class ModelNameOut(TimestampedModel):
    id: str
    name: str
    created_at: datetime


class ModelNameList(APIModel):
    items: List[ModelNameOut]
    recommended: List[str] = Field(default_factory=list)
    total: int


class CatalogOut(APIModel):
    version: int = 0
    suites: List[Dict] = Field(default_factory=list)
    platforms: List[Dict] = Field(default_factory=list)
    complexity_model: Dict = Field(default_factory=dict)


# ---------------------------------------------------------------------------
# Tasks
# ---------------------------------------------------------------------------


class EnvVar(APIModel):
    name: str = Field(min_length=1, max_length=128)
    value: str = Field(default="", max_length=8192)
    secret: bool = False

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        if not ENV_NAME_RE.match(value):
            raise ValueError("env name must match [A-Za-z_][A-Za-z0-9_]*")
        return value

class ResourceSpec(APIModel):
    cpu_request: Optional[str] = Field(default=None, max_length=32)
    cpu_limit: Optional[str] = Field(default=None, max_length=32)
    memory_request: Optional[str] = Field(default=None, max_length=32)
    memory_limit: Optional[str] = Field(default=None, max_length=32)

    @field_validator("*")
    @classmethod
    def _clean_quantity(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        return value or None


class BenchmarkConfig(APIModel):
    """Structured benchmark selection for the agent_test runner.

    ``coding`` selects PRDBench tasks with compact ranges such as ``1-3``.
    ``claw`` selects Claw-Eval personal-assistant samples by level, limit,
    skip or ids.  The control plane normalizes the values and passes them as
    ``TM_BENCH_*`` env vars plus ``TM_TASK_SPEC``.
    """

    suite: BENCH_SUITES = "coding"

    # coding
    tasks: str = Field(default="1", min_length=1, max_length=512)
    phase: BENCH_PHASES = "dev"

    # shared
    repeat: int = Field(default=1, ge=1, le=100)
    platform: CODING_PLATFORMS = "huawei"
    provider_url: Optional[str] = Field(default=None, max_length=512)
    model: Optional[str] = Field(default=None, max_length=128)

    # claw (Claw-Eval / codex_claw_bench.py)
    dataset_dir: Optional[str] = Field(default=None, max_length=256)
    levels: Optional[str] = Field(default=None, max_length=256)
    limit: Optional[int] = Field(default=None, ge=1, le=100000)
    skip: Optional[int] = Field(default=None, ge=0, le=100000)
    ids: Optional[str] = Field(default=None, max_length=16384)
    workspace: Optional[str] = Field(default=None, max_length=256)
    fixtures_source: Optional[str] = Field(default=None, max_length=256)
    approval_mode: Optional[CLAW_APPROVAL_MODES] = None
    gap_sec: Optional[float] = Field(default=None, ge=0, le=3600)
    warmup: Optional[int] = Field(default=None, ge=0, le=1000)
    purge_workspace: Optional[bool] = None
    purge_between_samples: Optional[bool] = None
    purge_each_rep: bool = False
    purge_keep: Optional[str] = Field(default=None, max_length=256)
    restore_fixtures: Optional[bool] = None

    @field_validator("tasks")
    @classmethod
    def _tasks(cls, value: str) -> str:
        canonical, _ = normalize_coding_tasks(value)
        return canonical

    @field_validator("model")
    @classmethod
    def _model(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("provider_url")
    @classmethod
    def _provider_url(cls, value: Optional[str]) -> Optional[str]:
        return clean_http_url(value)

    @field_validator("dataset_dir", "workspace", "fixtures_source")
    @classmethod
    def _paths(cls, value: Optional[str]) -> Optional[str]:
        return clean_claw_path(value)

    @field_validator("levels")
    @classmethod
    def _levels(cls, value: Optional[str]) -> Optional[str]:
        return clean_claw_tokens(value, field="levels")

    @field_validator("purge_keep")
    @classmethod
    def _purge_keep(cls, value: Optional[str]) -> Optional[str]:
        return clean_claw_tokens(value, field="purge_keep")

    @field_validator("ids")
    @classmethod
    def _ids(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip().replace("，", ",")
        if not value:
            return None
        if len(value) > 16384 or not _CLAW_IDS_RE.match(value) or ".." in value:
            raise ValueError("invalid ids (use e.g. 1-3,5 or T001,T002)")
        return value

    @model_validator(mode="after")
    def _suite_selection(self) -> "BenchmarkConfig":
        if self.suite == "claw" and not self.levels and not self.ids:
            raise ValueError("claw benchmark requires levels or ids")
        return self


class RunnerConfig(APIModel):
    """Configuration consumed by the test image entrypoint.

    The image bundles the Codex SDK, cc-switch, watchtower and the test cases.
    Values are passed as environment variables *and* as a JSON task spec
    (``TM_TASK_SPEC``) so the image can evolve without controller changes.
    """

    test_cases: List[str] = Field(default_factory=list, max_length=300)
    model: Optional[str] = Field(default=None, max_length=128)
    api_base: Optional[str] = Field(default=None, max_length=512)
    api_key: Optional[str] = Field(default=None, max_length=512)
    provider_profile: Optional[str] = Field(default=None, max_length=128)
    switch_delay_seconds: int = Field(default=30, ge=0, le=600)
    watchtower_enabled: bool = True
    extra_args: List[str] = Field(default_factory=list, max_length=50)
    benchmark: Optional[BenchmarkConfig] = None
    credential_id: Optional[str] = Field(default=None, max_length=40)

    @field_validator("model", "provider_profile", "api_key", "credential_id")
    @classmethod
    def _strip_optional(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        return value or None

    @field_validator("credential_id")
    @classmethod
    def _credential_id(cls, value: Optional[str]) -> Optional[str]:
        if value is not None and not CREDENTIAL_ID_RE.match(value):
            raise ValueError("invalid credential_id")
        return value

    @field_validator("test_cases")
    @classmethod
    def _cases(cls, value: List[str]) -> List[str]:
        cleaned = []
        for case in value:
            case = case.strip()
            if not case:
                continue
            if len(case) > 256:
                raise ValueError("each test case id/name must be <= 256 chars")
            cleaned.append(case)
        if len(cleaned) != len(set(cleaned)):
            raise ValueError("duplicate test cases are not allowed")
        return cleaned

    @field_validator("api_base")
    @classmethod
    def _api_base(cls, value: Optional[str]) -> Optional[str]:
        return clean_http_url(value)

    @field_validator("extra_args")
    @classmethod
    def _extra_args(cls, value: List[str]) -> List[str]:
        for arg in value:
            if "\x00" in arg or len(arg) > 512:
                raise ValueError("invalid extra arg")
        return value

    @model_validator(mode="after")
    def _benchmark_consistency(self) -> "RunnerConfig":
        if self.credential_id and self.api_key:
            raise ValueError("use either api_key or credential_id, not both")
        if self.benchmark is not None:
            if self.model and self.benchmark.model and self.model != self.benchmark.model:
                raise ValueError("model and benchmark.model must match")
            if not self.benchmark.model:
                self.benchmark.model = self.model
            if not self.model:
                self.model = self.benchmark.model
            if not self.provider_profile:
                self.provider_profile = self.benchmark.platform
            if self.benchmark.suite == "coding":
                _, selected = normalize_coding_tasks(self.benchmark.tasks)
                if self.test_cases and set(self.test_cases) != set(selected):
                    raise ValueError("test_cases must match benchmark.tasks")
                if not self.test_cases:
                    self.test_cases = selected
            elif self.test_cases:
                # Claw-Eval selects samples by level/limit/ids, not test_cases.
                raise ValueError("test_cases is only valid for the coding suite")
        return self


class TaskCreate(APIModel):
    name: str = Field(min_length=1, max_length=63)
    # Omitted / empty / "default" resolves to the admin-configured runner image.
    image: Optional[str] = Field(default=None, max_length=512)
    command: List[str] = Field(default_factory=list, max_length=32)
    args: List[str] = Field(default_factory=list, max_length=64)
    env: List[EnvVar] = Field(default_factory=list, max_length=50)
    runner: RunnerConfig = Field(default_factory=RunnerConfig)
    resources: ResourceSpec = Field(default_factory=ResourceSpec)
    timeout_seconds: Optional[int] = Field(default=None, ge=60)
    backoff_limit: Optional[int] = Field(default=None, ge=0)
    ttl_seconds_after_finished: Optional[int] = Field(default=None, ge=0)
    image_pull_policy: Optional[Literal["Always", "IfNotPresent", "Never"]] = None

    @field_validator("name")
    @classmethod
    def _name(cls, value: str) -> str:
        value = value.strip()
        if not value or any(ord(ch) < 32 for ch in value):
            raise ValueError("invalid task name")
        return value

    @field_validator("image")
    @classmethod
    def _image(cls, value: Optional[str]) -> Optional[str]:
        if value is None:
            return None
        value = value.strip()
        if not value:
            return None
        if not IMAGE_RE.match(value) or ".." in value:
            raise ValueError("invalid container image reference")
        return value

    @field_validator("command", "args")
    @classmethod
    def _argv(cls, values: List[str]) -> List[str]:
        for item in values:
            if "\x00" in item or len(item) > 2048:
                raise ValueError("invalid command/arg")
        return values

    @model_validator(mode="after")
    def _unique_env(self) -> "TaskCreate":
        names = [item.name for item in self.env]
        if len(names) != len(set(names)):
            raise ValueError("duplicate env names")
        reserved = {"TM_TASK_ID", "TM_TASK_SPEC"}
        if reserved.intersection(names):
            raise ValueError(f"env names {sorted(reserved)} are reserved")
        return self


class TaskOut(TimestampedModel):
    id: str
    user_id: str
    owner_username: Optional[str] = None
    name: str
    image: str
    namespace: str
    job_name: str
    status: str
    message: Optional[str] = None
    spec: Dict = Field(default_factory=dict)
    created_at: datetime
    updated_at: datetime
    started_at: Optional[datetime] = None
    finished_at: Optional[datetime] = None
    # Watchtower 7z archive written by the runner and served by
    # GET /api/v1/tasks/{task_id}/artifact.
    artifact_available: bool = False
    artifact_size: Optional[int] = None


class TaskList(APIModel):
    items: List[TaskOut]
    total: int
    limit: int
    offset: int


class LogsOut(APIModel):
    task_id: str
    pod_name: Optional[str] = None
    container: str = "runner"
    logs: str = ""
    truncated: bool = False


class MessageOut(APIModel):
    message: str


# ---------------------------------------------------------------------------
# Meta
# ---------------------------------------------------------------------------


class MetaOut(APIModel):
    app_name: str
    version: str
    k8s_enabled: bool
    namespace: str
    default_image: str
    default_image_source: Literal["environment", "admin"] = "environment"
    runner_images: List[str] = Field(default_factory=list)
    image_pull_policy: str
    defaults: Dict
    limits: Dict
    runner_env_contract: Dict
