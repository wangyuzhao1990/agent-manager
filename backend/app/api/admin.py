"""Administrator API: account directory, lifecycle controls and overview."""

from __future__ import annotations

import logging
from typing import Literal, Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from ..config import Settings
from ..deps import get_app_settings, get_db, require_admin
from ..models import User
from ..schemas import (
    AdminOverview,
    AdminPasswordReset,
    AdminRunnerImageUpdate,
    AdminRunnerImages,
    AdminUserList,
    AdminUserOut,
    AdminUserUpdate,
    MessageOut,
)
from ..services import admin as admin_service
from ..services import auth as auth_service
from ..services import platform as platform_service

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


@router.get("/overview", response_model=AdminOverview)
def overview(
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> AdminOverview:
    return AdminOverview(**admin_service.overview(db))


@router.get("/runner-images", response_model=AdminRunnerImages)
def get_runner_images(
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    admin: User = Depends(require_admin),
) -> AdminRunnerImages:
    return AdminRunnerImages(**platform_service.runner_image_state(db, settings))


@router.put("/runner-images", response_model=AdminRunnerImages)
def update_runner_images(
    payload: AdminRunnerImageUpdate,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    admin: User = Depends(require_admin),
) -> AdminRunnerImages:
    try:
        platform_service.update_runner_images(
            db,
            settings,
            admin,
            image=payload.image,
            options=payload.options,
            reset=payload.reset,
        )
    except platform_service.RunnerImageError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    db.commit()
    return AdminRunnerImages(**platform_service.runner_image_state(db, settings))


@router.get("/users", response_model=AdminUserList)
def list_users(
    search: Optional[str] = Query(default=None, max_length=254),
    role: Optional[Literal["user", "admin"]] = Query(default=None),
    is_active: Optional[bool] = Query(default=None),
    limit: int = Query(default=100, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> AdminUserList:
    items, total = admin_service.list_users(
        db,
        search=search,
        role=role,
        is_active=is_active,
        limit=limit,
        offset=offset,
    )
    return AdminUserList(items=items, total=total, limit=limit, offset=offset)


@router.patch("/users/{user_id}", response_model=AdminUserOut)
def update_user(
    user_id: str,
    payload: AdminUserUpdate,
    db: Session = Depends(get_db),
    admin: User = Depends(require_admin),
) -> AdminUserOut:
    try:
        target = admin_service.update_user(db, admin, user_id, payload)
    except admin_service.AdminUserNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="user not found"
        ) from exc
    except admin_service.AdminOperationError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc

    return admin_service.get_user_out(db, target.id)


@router.post("/users/{user_id}/password", response_model=MessageOut)
def reset_password(
    user_id: str,
    payload: AdminPasswordReset,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    admin: User = Depends(require_admin),
) -> MessageOut:
    try:
        target = admin_service.get_user(db, user_id)
    except admin_service.AdminUserNotFound as exc:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="user not found"
        ) from exc

    if target.id == admin.id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="use the change-password endpoint for your own account",
        )

    try:
        auth_service.reset_password(db, settings, target, payload.new_password)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)
        ) from exc
    logger.info("admin %s reset password for %s", admin.username, target.username)
    return MessageOut(message=f"password reset for {target.username}")
