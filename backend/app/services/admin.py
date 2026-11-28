"""Administrator-only account management and aggregate counters."""

from __future__ import annotations

import logging
from typing import List, Optional, Tuple

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from ..models import ACTIVE_STATUSES, Task, User
from ..schemas import AdminUserOut, AdminUserUpdate

logger = logging.getLogger(__name__)


class AdminUserNotFound(Exception):
    pass


class AdminOperationError(ValueError):
    pass


def _task_count_subquery():
    return (
        select(func.count(Task.id))
        .where(Task.user_id == User.id)
        .correlate(User)
        .scalar_subquery()
    )


def _to_admin_user(user: User, task_count: int) -> AdminUserOut:
    return AdminUserOut(
        id=user.id,
        username=user.username,
        email=user.email,
        role=user.role,
        is_active=user.is_active,
        created_at=user.created_at,
        last_login_at=user.last_login_at,
        task_count=int(task_count or 0),
    )


def list_users(
    db: Session,
    *,
    search: Optional[str] = None,
    role: Optional[str] = None,
    is_active: Optional[bool] = None,
    limit: int = 50,
    offset: int = 0,
) -> Tuple[List[AdminUserOut], int]:
    conditions = []
    if search and search.strip():
        pattern = f"%{search.strip()}%"
        conditions.append(
            or_(User.username.ilike(pattern), User.email.ilike(pattern))
        )
    if role:
        conditions.append(User.role == role)
    if is_active is not None:
        conditions.append(User.is_active.is_(is_active))

    count_stmt = select(func.count()).select_from(User)
    stmt = select(User, _task_count_subquery().label("task_count"))
    if conditions:
        count_stmt = count_stmt.where(*conditions)
        stmt = stmt.where(*conditions)

    total = db.scalar(count_stmt) or 0
    rows = db.execute(
        stmt.order_by(User.created_at.desc()).limit(limit).offset(offset)
    ).all()
    return [_to_admin_user(user, count) for user, count in rows], int(total)


def get_user(db: Session, user_id: str) -> User:
    user = db.get(User, user_id)
    if user is None:
        raise AdminUserNotFound("user not found")
    return user


def get_user_out(db: Session, user_id: str) -> AdminUserOut:
    user = get_user(db, user_id)
    count = db.scalar(
        select(func.count()).select_from(Task).where(Task.user_id == user.id)
    ) or 0
    return _to_admin_user(user, count)


def update_user(
    db: Session,
    actor: User,
    user_id: str,
    payload: AdminUserUpdate,
) -> User:
    target = get_user(db, user_id)

    if target.id == actor.id:
        if payload.role is not None and payload.role != target.role:
            raise AdminOperationError("you cannot change your own role")
        if payload.is_active is False:
            raise AdminOperationError("you cannot disable your own account")

    loses_admin = (
        target.role == "admin"
        and target.is_active
        and (
            (payload.role is not None and payload.role != "admin")
            or payload.is_active is False
        )
    )
    if loses_admin:
        other_active_admins = db.scalar(
            select(func.count())
            .select_from(User)
            .where(
                User.role == "admin",
                User.is_active.is_(True),
                User.id != target.id,
            )
        ) or 0
        if other_active_admins == 0:
            raise AdminOperationError("at least one active administrator must remain")

    if payload.role is not None:
        target.role = payload.role
    if payload.is_active is not None:
        target.is_active = payload.is_active
    db.commit()
    logger.info(
        "admin %s updated user %s (role=%s, active=%s)",
        actor.username,
        target.username,
        target.role,
        target.is_active,
    )
    return target


def overview(db: Session) -> dict:
    users = db.scalar(select(func.count()).select_from(User)) or 0
    active_users = db.scalar(
        select(func.count()).select_from(User).where(User.is_active.is_(True))
    ) or 0
    admins = db.scalar(
        select(func.count())
        .select_from(User)
        .where(User.role == "admin", User.is_active.is_(True))
    ) or 0
    tasks = db.scalar(select(func.count()).select_from(Task)) or 0
    active_tasks = db.scalar(
        select(func.count()).select_from(Task).where(Task.status.in_(ACTIVE_STATUSES))
    ) or 0
    return {
        "users": int(users),
        "active_users": int(active_users),
        "admins": int(admins),
        "tasks": int(tasks),
        "active_tasks": int(active_tasks),
    }
