from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from src.enums import BlindState


class BlindInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    dataset_id: UUID
    candidate_ids: list[str] | None = Field(default=None, min_length=2, max_length=8)


class BlindView(BaseModel):
    id: UUID
    dataset_id: UUID
    state: BlindState
    holdout_days: list[int]
    candidate_ids: list[str]
    created_by: UUID
    created_at: datetime
    updated_at: datetime | None
    sealed_at: datetime | None
    issued_at: datetime | None
    failure: str | None
    scores_sealed: bool
    scores: dict[str, Any] | None
    ranking: list[dict[str, Any]] | None


class BlindDetail(BlindView):
    contamination: list[dict[str, Any]] = Field(default_factory=list)
