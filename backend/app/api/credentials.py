"""Reusable API credentials for provider configuration.

Plaintext keys enter only through ``POST /api/v1/credentials`` and are
immediately encrypted.  No endpoint returns a key or a fragment of one.
"""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Response, status
from sqlalchemy.orm import Session

from ..config import Settings
from ..deps import get_app_settings, get_current_user, get_db
from ..models import User
from ..schemas import CredentialCreate, CredentialList, CredentialOut
from ..services import credentials as credential_service

router = APIRouter(prefix="/api/v1/credentials", tags=["credentials"])


@router.get("", response_model=CredentialList)
def list_credentials(
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> CredentialList:
    items = credential_service.list_credentials(db, user)
    return CredentialList(items=items, total=len(items))


@router.post("", response_model=CredentialOut, status_code=status.HTTP_201_CREATED)
def create_credential(
    payload: CredentialCreate,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
    user: User = Depends(get_current_user),
) -> CredentialOut:
    try:
        return credential_service.create_credential(db, settings, user, payload)
    except credential_service.CredentialConflict as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except credential_service.CredentialUnavailable as exc:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE, detail=str(exc)
        ) from exc


@router.delete("/{credential_id}", status_code=status.HTTP_204_NO_CONTENT)
def delete_credential(
    credential_id: str,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
) -> Response:
    try:
        credential_service.delete_credential(db, user, credential_id)
    except credential_service.CredentialNotFound as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="credential not found") from exc
    return Response(status_code=status.HTTP_204_NO_CONTENT)
