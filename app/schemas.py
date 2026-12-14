"""Pydantic models for parsed source data and API responses."""

from datetime import date, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field


class Phase(StrEnum):
    """Phase values defined by the ClinicalTrials.gov API."""

    NA = "NA"
    EARLY_PHASE1 = "EARLY_PHASE1"
    PHASE1 = "PHASE1"
    PHASE2 = "PHASE2"
    PHASE3 = "PHASE3"
    PHASE4 = "PHASE4"


class RecruitmentStatus(StrEnum):
    """Overall status values defined by the ClinicalTrials.gov API."""

    ACTIVE_NOT_RECRUITING = "ACTIVE_NOT_RECRUITING"
    COMPLETED = "COMPLETED"
    ENROLLING_BY_INVITATION = "ENROLLING_BY_INVITATION"
    NOT_YET_RECRUITING = "NOT_YET_RECRUITING"
    RECRUITING = "RECRUITING"
    SUSPENDED = "SUSPENDED"
    TERMINATED = "TERMINATED"
    WITHDRAWN = "WITHDRAWN"
    AVAILABLE = "AVAILABLE"
    NO_LONGER_AVAILABLE = "NO_LONGER_AVAILABLE"
    TEMPORARILY_NOT_AVAILABLE = "TEMPORARILY_NOT_AVAILABLE"
    APPROVED_FOR_MARKETING = "APPROVED_FOR_MARKETING"
    WITHHELD = "WITHHELD"
    UNKNOWN = "UNKNOWN"


class TrialData(BaseModel):
    """The source-owned fields of a trial, as extracted from one API study."""

    # strict: an unexpected type (say, a number for a title) is an error,
    # not something to convert silently.
    model_config = ConfigDict(strict=True)

    nct_id: str = Field(pattern=r"^NCT\d{8}$")
    title: str | None = None
    brief_summary: str | None = None
    condition: str | None = None
    phase: str | None = None
    recruitment_status: str | None = None
    sponsor: str | None = None
    start_date: str | None = None
    completion_date: str | None = None
    study_type: str | None = None
    enrollment: int | None = Field(default=None, ge=0)
    last_updated: date | None = None


class TrialOut(TrialData):
    """A stored trial as returned by the API."""

    model_config = ConfigDict(from_attributes=True, strict=False)

    id: int
    matches_criteria: bool
    created_at: datetime
    updated_at: datetime


class TrialList(BaseModel):
    total: int = Field(description="Number of trials matching the filters")
    skip: int
    limit: int
    items: list[TrialOut]


class SyncSummary(BaseModel):
    total_fetched: int
    inserted: int
    updated: int
    unchanged: int
    failed: int
    no_longer_matching: int = Field(
        description="Stored trials newly flagged because the API stopped returning them"
    )


class Stats(BaseModel):
    total_trials: int
    matching_criteria: int
    no_longer_matching: int
    by_recruitment_status: dict[str, int]
    by_phase: dict[str, int]


class Health(BaseModel):
    status: str
    database: str
