"""Registration, login and session lifecycle."""

from __future__ import annotations

import logging
import threading
import time
from collections import defaultdict, deque
from datetime import timedelta
from typing import Deque, Dict, Optional, Tuple

from sqlalchemy import or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import Settings
from ..ids import new_session_id, new_user_id
from ..models import SessionToken, User, utcnow
from ..schemas import LoginRequest, RegisterRequest
from ..security import (
    hash_password,
    hash_session_token,
    needs_rehash,
    new_session_token,
    verify_password,
)

logger = logging.getLogger(__name__)


class RegistrationConflict(Exception):
    pass


class InvalidCredentials(Exception):
    pass


class RateLimited(Exception):
    def __init__(self, retry_after: int) -> None:
        self.retry_after = retry_after


# ---------------------------------------------------------------------------
# Very small in-process failure limiter.  Single-replica deployments only;
# a shared Redis is the natural upgrade path.
# ---------------------------------------------------------------------------
_FAILURE_WINDOW_SECONDS = 900
_MAX_FAILURES = 10
_MAX_REGISTRATIONS = 20
_failures: Dict[str, Deque[float]] = defaultdict(deque)
_registrations: Dict[str, Deque[float]] = defaultdict(deque)
_failures_lock = threading.Lock()


def _rate_key(ip: str, identifier: str) -> str:
    return f"{ip}|{identifier}"


def _prune(bucket: Deque[float], now: float) -> None:
    while bucket and now - bucket[0] > _FAILURE_WINDOW_SECONDS:
        bucket.popleft()


def check_login_rate(ip: str, identifier: str) -> None:
    now = time.monotonic()
    key = _rate_key(ip, identifier)
    with _failures_lock:
        bucket = _failures[key]
        _prune(bucket, now)
        if len(bucket) >= _MAX_FAILURES:
            retry_after = int(_FAILURE_WINDOW_SECONDS - (now - bucket[0])) + 1
            raise RateLimited(retry_after=max(1, retry_after))


def record_login_failure(ip: str, identifier: str) -> None:
    with _failures_lock:
        _failures[_rate_key(ip, identifier)].append(time.monotonic())


def clear_login_failures(ip: str, identifier: str) -> None:
    with _failures_lock:
        _failures.pop(_rate_key(ip, identifier), None)


def check_register_rate(ip: str) -> None:
    """Cap account creation per source IP to blunt argon2 CPU/memory abuse."""
    now = time.monotonic()
    key = ip or "unknown"
    with _failures_lock:
        bucket = _registrations[key]
        _prune(bucket, now)
        if len(bucket) >= _MAX_REGISTRATIONS:
            retry_after = int(_FAILURE_WINDOW_SECONDS - (now - bucket[0])) + 1
            raise RateLimited(retry_after=max(1, retry_after))
        bucket.append(now)


def reset_rate_limits() -> None:
    """Test hook; also useful after a configuration change."""
    with _failures_lock:
        _failures.clear()
        _registrations.clear()


_dummy_hashes: Dict[Tuple[int, int, int], str] = {}


def _dummy_hash(settings: Settings) -> str:
    key = (settings.argon2_time_cost, settings.argon2_memory_cost, settings.argon2_parallelism)
    if key not in _dummy_hashes:
        _dummy_hashes[key] = hash_password(settings, "dummy-password-for-timing")
    return _dummy_hashes[key]


_COMMON_PASSWORDS = {
    "password",
    "12345678",
    "qwertyui",
    "hw123456",
    "admin123",
    "letmein1",
}


def check_password_policy(settings: Settings, password: str) -> None:
    if len(password) < settings.password_min_length:
        raise ValueError(f"password must be at least {settings.password_min_length} characters")
    if password != password.strip():
        raise ValueError("password must not begin or end with whitespace")
    if password.lower() in _COMMON_PASSWORDS:
        raise ValueError("password is too common")


def register_user(
    db: Session, settings: Settings, payload: RegisterRequest, ip: str = ""
) -> Tuple[User, str, SessionToken]:
    check_password_policy(settings, payload.password)
    existing_username = db.execute(
        select(User.id).where(User.username == payload.username)
    ).scalar_one_or_none()
    if existing_username is not None:
        raise RegistrationConflict("username is already taken")
    if payload.email:
        existing_email = db.execute(
            select(User.id).where(User.email == payload.email)
        ).scalar_one_or_none()
        if existing_email is not None:
            raise RegistrationConflict("email is already registered")

    user = User(
        id=new_user_id(),
        username=payload.username,
        email=payload.email,
        password_hash=hash_password(settings, payload.password),
        role="user",
        is_active=True,
    )
    db.add(user)
    try:
        db.flush()
    except IntegrityError as exc:
        db.rollback()
        raise RegistrationConflict("username or email is already registered") from exc

    token, record = create_session(db, settings, user, remember=payload.remember)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise RegistrationConflict("username or email is already registered") from exc
    logger.info("registered user %s (id=%s)", user.username, user.id)
    return user, token, record


def authenticate(
    db: Session, settings: Settings, payload: LoginRequest, ip: str = ""
) -> Tuple[User, str, SessionToken]:
    identifier = payload.username
    check_login_rate(ip, identifier)
    user = db.execute(
        select(User).where(
            or_(User.username == identifier, User.email == identifier),
        )
    ).scalar_one_or_none()

    if user is None:
        # Constant-ish work whether or not the account exists.
        verify_password(settings, _dummy_hash(settings), payload.password)
        record_login_failure(ip, identifier)
        raise InvalidCredentials("invalid username or password")

    if not verify_password(settings, user.password_hash, payload.password):
        record_login_failure(ip, identifier)
        raise InvalidCredentials("invalid username or password")

    if not user.is_active:
        raise InvalidCredentials("account is disabled")

    clear_login_failures(ip, identifier)
    user.last_login_at = utcnow()
    if needs_rehash(settings, user.password_hash):
        user.password_hash = hash_password(settings, payload.password)

    token, record = create_session(db, settings, user, remember=payload.remember)
    db.commit()
    logger.info("login user %s (id=%s)", user.username, user.id)
    return user, token, record


def create_session(
    db: Session, settings: Settings, user: User, *, remember: bool
) -> Tuple[str, SessionToken]:
    raw_token = new_session_token()
    ttl_days = settings.remember_ttl_days if remember else settings.session_ttl_days
    now = utcnow()
    record = SessionToken(
        id=new_session_id(),
        user_id=user.id,
        token_hash=hash_session_token(raw_token),
        created_at=now,
        expires_at=now + timedelta(days=ttl_days),
    )
    db.add(record)
    return raw_token, record


def find_session(db: Session, raw_token: str) -> Optional[SessionToken]:
    if not raw_token:
        return None
    return db.execute(
        select(SessionToken).where(SessionToken.token_hash == hash_session_token(raw_token))
    ).scalar_one_or_none()


def revoke_session(db: Session, record: Optional[SessionToken]) -> None:
    if record is None:
        return
    record.revoked_at = utcnow()
    db.commit()


def _revoke_all_sessions(db: Session, user_id: str) -> None:
    """Invalidate every outstanding token for a user (password changes)."""
    db.execute(
        update(SessionToken)
        .where(SessionToken.user_id == user_id, SessionToken.revoked_at.is_(None))
        .values(revoked_at=utcnow())
    )


def change_password(
    db: Session,
    settings: Settings,
    user: User,
    current_password: str,
    new_password: str,
    *,
    remember: bool = False,
) -> Tuple[str, SessionToken]:
    """Change the caller's password and rotate their session.

    All previously issued tokens are revoked.  A fresh token is returned so
    the current browser stays signed in while other devices are logged out.
    """
    if not verify_password(settings, user.password_hash, current_password):
        raise InvalidCredentials("current password is incorrect")
    if current_password == new_password:
        raise ValueError("new password must differ from the current password")
    check_password_policy(settings, new_password)

    user.password_hash = hash_password(settings, new_password)
    _revoke_all_sessions(db, user.id)
    token, record = create_session(db, settings, user, remember=remember)
    db.commit()
    logger.info("password changed for user %s (id=%s)", user.username, user.id)
    return token, record


def reset_password(
    db: Session,
    settings: Settings,
    user: User,
    new_password: str,
) -> None:
    """Administrator-assisted password reset (no current-password check)."""
    check_password_policy(settings, new_password)
    user.password_hash = hash_password(settings, new_password)
    _revoke_all_sessions(db, user.id)
    db.commit()
    logger.info("password reset by an administrator for user %s (id=%s)", user.username, user.id)


def bootstrap_admin(db: Session, settings: Settings) -> None:
    if not settings.bootstrap_admin_username or not settings.bootstrap_admin_password:
        return
    username = settings.bootstrap_admin_username.strip().lower()
    if len(settings.bootstrap_admin_password) < settings.password_min_length:
        logger.error(
            "bootstrap admin %s was not created: password is shorter than %s characters",
            username,
            settings.password_min_length,
        )
        return
    existing = db.execute(select(User).where(User.username == username)).scalar_one_or_none()
    if existing is not None:
        if existing.role == "admin":
            logger.info("bootstrap admin %s already exists", username)
        else:
            # Never silently escalate a pre-existing account: an attacker could
            # register the bootstrap username before the operator initializes
            # the deployment.
            logger.error(
                "bootstrap admin %s already exists as a non-admin account; "
                "no administrator was provisioned",
                username,
            )
        return
    user = User(
        id=new_user_id(),
        username=username,
        email=(settings.bootstrap_admin_email.strip().lower() or None),
        password_hash=hash_password(settings, settings.bootstrap_admin_password),
        role="admin",
        is_active=True,
    )
    db.add(user)
    try:
        db.commit()
        logger.info("bootstrap admin %s created (id=%s)", username, user.id)
        if settings.bootstrap_admin_password == "Hw123456":
            logger.warning(
                "administrator %s is using the initial password; change it immediately "
                "through the web UI",
                username,
            )
    except IntegrityError:
        db.rollback()
        logger.warning("bootstrap admin %s already exists", username)
