"""Per-account model names used by the task form.

Only display names are stored.  Provider credentials keep their own ``model``
field, so deleting a name from this list never invalidates a saved credential.
"""

from __future__ import annotations

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..ids import new_model_id
from ..models import ModelName, User, utcnow
from ..schemas import ModelNameCreate, ModelNameOut

MAX_MODEL_NAMES_PER_USER = 100

# Built-in suggestions that are always available.  They are not rows in the
# database, so users cannot delete them and they never need a migration.
RECOMMENDED_MODELS = [
    "glm-5.3",
    "deepseek-ai/DeepSeek-V4.1-Flash",
]


class ModelNameError(Exception):
    """Base class for model-name failures."""


class ModelNameNotFound(ModelNameError):
    pass


class ModelNameConflict(ModelNameError):
    pass


def _to_out(row: ModelName) -> ModelNameOut:
    return ModelNameOut(id=row.id, name=row.name, created_at=row.created_at)


def list_model_names(db: Session, user: User) -> list[ModelNameOut]:
    rows = db.scalars(
        select(ModelName)
        .where(ModelName.user_id == user.id)
        .order_by(ModelName.created_at.asc(), ModelName.name.asc())
    ).all()
    return [_to_out(row) for row in rows]


def create_model_name(
    db: Session, user: User, payload: ModelNameCreate
) -> ModelNameOut:
    if payload.name in RECOMMENDED_MODELS:
        raise ModelNameConflict("model name is already recommended")
    total = db.scalar(
        select(func.count()).select_from(ModelName).where(ModelName.user_id == user.id)
    ) or 0
    if total >= MAX_MODEL_NAMES_PER_USER:
        raise ModelNameConflict(f"at most {MAX_MODEL_NAMES_PER_USER} model names per user")

    row = ModelName(
        id=new_model_id(),
        user_id=user.id,
        name=payload.name,
        created_at=utcnow(),
    )
    db.add(row)
    try:
        db.commit()
    except IntegrityError as exc:
        db.rollback()
        raise ModelNameConflict(f"model name already exists: {payload.name}") from exc
    db.refresh(row)
    return _to_out(row)


def delete_model_name(db: Session, user: User, model_id: str) -> None:
    row = db.get(ModelName, model_id)
    if row is None or row.user_id != user.id:
        raise ModelNameNotFound("model name not found")
    db.delete(row)
    db.commit()
