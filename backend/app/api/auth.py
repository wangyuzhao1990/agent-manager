"""Registration, login, logout and identity endpoints."""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.orm import Session

from ..config import Settings
from ..deps import bearer_scheme, get_app_settings, get_current_user, get_db
from ..schemas import (
    LoginRequest,
    MessageOut,
    PasswordChangeRequest,
    RegisterRequest,
    TokenResponse,
    UserOut,
)
from ..services import auth as auth_service
from ..services.serializers import user_to_out

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


def _client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _token_response(user, raw_token: str, record) -> TokenResponse:
    return TokenResponse(
        access_token=raw_token,
        expires_at=record.expires_at,
        user=user_to_out(user),
    )


@router.post("/register", response_model=TokenResponse, status_code=status.HTTP_201_CREATED)
def register(
    payload: RegisterRequest,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> TokenResponse:
    try:
        auth_service.check_register_rate(_client_ip(request))
        user, token, record = auth_service.register_user(db, settings, payload, ip=_client_ip(request))
    except auth_service.RateLimited as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many registrations from this address, try again later",
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc
    except auth_service.RegistrationConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _token_response(user, token, record)


@router.post("/login", response_model=TokenResponse)
def login(
    payload: LoginRequest,
    request: Request,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> TokenResponse:
    try:
        user, token, record = auth_service.authenticate(
            db, settings, payload, ip=_client_ip(request)
        )
    except auth_service.RateLimited as exc:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="too many failed login attempts, try again later",
            headers={"Retry-After": str(exc.retry_after)},
        ) from exc
    except auth_service.InvalidCredentials as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc
    return _token_response(user, token, record)


@router.get("/me", response_model=UserOut)
def me(user=Depends(get_current_user)) -> UserOut:
    return user_to_out(user)


@router.post("/password", response_model=TokenResponse)
def change_password(
    payload: PasswordChangeRequest,
    user=Depends(get_current_user),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> TokenResponse:
    try:
        token, record = auth_service.change_password(
            db,
            settings,
            user,
            payload.current_password,
            payload.new_password,
            remember=payload.remember,
        )
    except auth_service.InvalidCredentials as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    return _token_response(user, token, record)


@router.post("/logout", response_model=MessageOut)
def logout(
    user=Depends(get_current_user),
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
    db: Session = Depends(get_db),
) -> MessageOut:
    if credentials is not None:
        record = auth_service.find_session(db, credentials.credentials)
        auth_service.revoke_session(db, record)
    return MessageOut(message="logged out")
