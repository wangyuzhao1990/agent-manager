"""Per-account model-name list for the task form."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from ..deps import get_current_user, get_db
from ..models import User
from ..schemas import ModelNameCreate, ModelNameList, ModelNameOut
from ..services import models as model_service

router = APIRouter(prefix="/api/v1/models", tags=["models"])


@router.get("", response_model=ModelNameList)
def list_model_names(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ModelNameList:
    items = model_service.list_model_names(db, user)
    return ModelNameList(
        items=items,
        recommended=list(model_service.RECOMMENDED_MODELS),
        total=len(items),
    )


@router.post("", response_model=ModelNameOut, status_code=status.HTTP_201_CREATED)
def create_model_name(
    payload: ModelNameCreate,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> ModelNameOut:
    try:
        return model_service.create_model_name(db, user, payload)
    except model_service.ModelNameConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc


@router.delete("/{model_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_model_name(
    model_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    try:
        model_service.delete_model_name(db, user, model_id)
    except model_service.ModelNameNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="model name not found") from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
