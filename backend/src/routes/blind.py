from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas.blind import BlindDetail, BlindInput, BlindView
from src.services import blind


router = APIRouter(prefix="/blind-tests", tags=["Sealed blind comparison"])


@router.post("", response_model=BlindView, status_code=202)
def create_blind(data: BlindInput, user=Depends(require(Role.ANALYST))):
    if not write_allowed(f"blind:{user['id']}", 10):
        raise Problem(429, "blind_limited", "Blind test quota reached.")
    return blind.create(data, user["id"])


@router.get("", response_model=list[BlindView])
def list_blind(
    limit: Annotated[int, Query(ge=1, le=100)] = 30,
    offset: Annotated[int, Query(ge=0)] = 0,
    _user=Depends(current_user),
):
    return blind.list_tests(limit, offset)


@router.get("/{blind_id}", response_model=BlindDetail)
def read_blind(blind_id: UUID, _user=Depends(current_user)):
    return blind.detail(blind_id, _user)


@router.put("/{blind_id}/issue", response_model=BlindDetail)
def issue_blind(blind_id: UUID, user=Depends(require(Role.REVIEWER))):
    return blind.issue(blind_id, user["id"])


@router.post("/{blind_id}/retry", response_model=BlindView, status_code=202)
def retry_blind(blind_id: UUID, user=Depends(require(Role.ANALYST))):
    return blind.retry(blind_id, user["id"])
