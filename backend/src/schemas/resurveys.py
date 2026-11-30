from datetime import date, datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, model_validator

from src.enums import ResurveyState


class ResurveyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    incumbent_run_id: UUID
    candidate_run_id: UUID
    survey_date: date = Field(default_factory=date.today)
    quota: int = Field(ge=1, le=5000)
    seed: int | None = Field(default=None, ge=0, le=2**63 - 1)

    @model_validator(mode="after")
    def distinct_runs(self):
        if self.incumbent_run_id == self.candidate_run_id:
            raise ValueError("Incumbent and candidate runs must differ.")
        return self


class Measurement(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False, strict=True)
    point_id: str = Field(min_length=1, max_length=48)
    measured_wear_mm: float = Field(ge=0, le=35)


class ReceiptInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    measurements: list[Measurement] = Field(min_length=1, max_length=5000)


class ResurveyItem(BaseModel):
    id: UUID
    dataset_id: UUID
    incumbent_run_id: UUID
    candidate_run_id: UUID
    survey_date: date
    quota: int
    seed: int
    frame_size: int
    state: ResurveyState
    created_at: datetime
    assessed_at: datetime | None


class ResurveyDetail(ResurveyItem):
    strata: dict[str, Any]
    result: dict[str, Any] | None


class PointItem(BaseModel):
    point_id: str
    stratum: str
    selected: bool
    inclusion_probability: float | None
    incumbent_prediction_mm: float
    candidate_prediction_mm: float
    measured_wear_mm: float | None
    received_at: datetime | None


class PointPage(BaseModel):
    batch_id: UUID
    state: ResurveyState
    total: int
    offset: int
    items: list[PointItem]


class ReceiptOutcome(BaseModel):
    batch_id: UUID
    state: ResurveyState
    accepted: int
    replayed: int
    pending: int
    result: dict[str, Any] | None = None
