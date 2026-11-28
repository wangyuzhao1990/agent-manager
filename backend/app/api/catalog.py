"""Benchmark catalog advertised to the web client."""

from __future__ import annotations

from fastapi import APIRouter, Depends

from ..catalog import load_catalog
from ..deps import get_current_user
from ..models import User
from ..schemas import CatalogOut

router = APIRouter(prefix="/api/v1", tags=["catalog"])


@router.get("/catalog", response_model=CatalogOut)
def catalog(user: User = Depends(get_current_user)) -> CatalogOut:
    return CatalogOut(**load_catalog())
