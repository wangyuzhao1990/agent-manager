"""FastAPI dependencies: DB session, settings, K8s manager, auth."""

from __future__ import annotations

import logging
from datetime import timedelta
from typing import Iterator, Optional

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from .config import Settings
from .k8s.jobs import JobManager
from .models import User, utcnow
from .services import auth as auth_service

logger = logging.getLogger(__name__)

bearer_scheme = HTTPBearer(auto_error=False, description="Session token from /api/v1/auth/login")


def get_db(request: Request) -> Iterator[Session]:
    session: Session = request.app.state.db.session_factory()
    try:
        yield session
    finally:
        session.close()


def get_app_settings(request: Request) -> Settings:
    return request.app.state.settings


def get_jobs(request: Request) -> JobManager:
    return request.app.state.jobs


def _unauthorized(detail: str = "invalid or expired session") -> HTTPException:
    return HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail=detail,
        headers={"WWW-Authenticate": "Bearer"},
    )


def get_current_user(
    request: Request,
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> User:
    if credentials is None or not credentials.credentials:
        raise _unauthorized("missing bearer token")
    record = auth_service.find_session(db, credentials.credentials)
    if record is None:
        raise _unauthorized()
    now = utcnow()
    if record.revoked_at is not None:
        raise _unauthorized()
    if record.expires_at <= now:
        record.revoked_at = now
        db.commit()
        raise _unauthorized("session expired")
    user = db.get(User, record.user_id)
    if user is None or not user.is_active:
        raise _unauthorized("account is unavailable")
    if record.last_seen_at is None or now - record.last_seen_at > timedelta(minutes=5):
        record.last_seen_at = now
        db.commit()
    return user


def require_admin(user: User = Depends(get_current_user)) -> User:
    if user.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="administrator privileges required",
        )
    return user
