"""Database models."""

from datetime import date, datetime, timezone

from sqlalchemy import Boolean, Date, DateTime, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column
from sqlalchemy.types import TypeDecorator

from app.database import Base


class UTCDateTime(TypeDecorator):
    """Store UTC timestamps and return them timezone-aware (SQLite drops zones)."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return value.astimezone(timezone.utc).replace(tzinfo=None) if value else None

    def process_result_value(self, value, dialect):
        return value.replace(tzinfo=timezone.utc) if value else None


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Trial(Base):
    """One ClinicalTrials.gov study."""

    __tablename__ = "trials"

    id: Mapped[int] = mapped_column(primary_key=True)
    # unique=True creates the constraint that makes duplicates impossible.
    nct_id: Mapped[str] = mapped_column(String(11), unique=True, nullable=False)

    title: Mapped[str | None] = mapped_column(Text)
    brief_summary: Mapped[str | None] = mapped_column(Text)
    # A study can list several conditions; they are joined with " | ".
    condition: Mapped[str | None] = mapped_column(Text)
    # A study can have several phases, e.g. "PHASE1|PHASE2".
    phase: Mapped[str | None] = mapped_column(String(50), index=True)
    recruitment_status: Mapped[str | None] = mapped_column(String(40), index=True)
    sponsor: Mapped[str | None] = mapped_column(String(300), index=True)
    # The source may give only year or year-month, so these stay as text.
    start_date: Mapped[str | None] = mapped_column(String(10))
    completion_date: Mapped[str | None] = mapped_column(String(10))
    study_type: Mapped[str | None] = mapped_column(String(30))
    enrollment: Mapped[int | None] = mapped_column(Integer)
    last_updated: Mapped[date | None] = mapped_column(Date)

    # False once a sync no longer returns the study. Rows are never deleted.
    matches_criteria: Mapped[bool] = mapped_column(
        Boolean, default=True, nullable=False, index=True
    )

    created_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, nullable=False
    )
    updated_at: Mapped[datetime] = mapped_column(
        UTCDateTime, default=utcnow, onupdate=utcnow, nullable=False
    )
