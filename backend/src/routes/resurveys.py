from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.resurveys import (
    PointPage,
    ReceiptInput,
    ReceiptOutcome,
    ResurveyDetail,
    ResurveyInput,
    ResurveyItem,
)
from src.services import resurveys


router = APIRouter(prefix="/resurveys", tags=["Field resurvey"])


@router.post("", response_model=ResurveyDetail, status_code=201)
def plan(
    data: ResurveyInput,
    key: Annotated[str | None, Header(alias="Idempotency-Key", min_length=1, max_length=96)] = None,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"resurvey:{user['id']}", 12):
        raise Problem(429, "resurvey_limited", "Resurvey quota reached.")
    return resurveys.plan(data, user["id"], key)


@router.get("", response_model=list[ResurveyItem])
def list_resurveys(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return resurveys.list_batches(limit, offset)


@router.get("/{batch_id}", response_model=ResurveyDetail)
def detail(batch_id: UUID, _user=Depends(current_user)):
    return resurveys.detail(batch_id)


@router.get("/{batch_id}/points", response_model=PointPage)
def points(
    batch_id: UUID,
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return resurveys.point_page(batch_id, limit, offset)


@router.post("/{batch_id}/receipts", response_model=ReceiptOutcome)
def receipts(batch_id: UUID, data: ReceiptInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"receipt:{user['id']}", 30):
        raise Problem(429, "receipt_limited", "Receipt quota reached.")
    return resurveys.record_receipts(batch_id, data, user["id"])
