"""Read queries. All values are passed as bound parameters by SQLAlchemy."""

from sqlalchemy import func, literal, select
from sqlalchemy.orm import Session

from app.models import Trial
from app.schemas import Stats


def list_trials(
    db: Session,
    *,
    condition: str | None = None,
    phase: str | None = None,
    recruitment_status: str | None = None,
    sponsor: str | None = None,
    include_unmatched: bool = False,
    skip: int = 0,
    limit: int = 20,
) -> tuple[int, list[Trial]]:
    """Return (total matches, one page of trials). Filters are combined with AND."""
    filters = []
    if not include_unmatched:
        filters.append(Trial.matches_criteria)
    if condition:
        # autoescape treats % and _ typed by the user as ordinary characters.
        filters.append(Trial.condition.icontains(condition, autoescape=True))
    if phase:
        # Delimit both sides so PHASE1 does not match EARLY_PHASE1.
        delimited = literal("|") + Trial.phase + literal("|")
        filters.append(delimited.contains(f"|{phase}|", autoescape=True))
    if recruitment_status:
        filters.append(Trial.recruitment_status == recruitment_status)
    if sponsor:
        filters.append(Trial.sponsor.icontains(sponsor, autoescape=True))

    total = db.scalar(select(func.count()).select_from(Trial).where(*filters))
    query = (
        select(Trial).where(*filters).order_by(Trial.nct_id).offset(skip).limit(limit)
    )
    return total, list(db.scalars(query))


def get_trial(db: Session, nct_id: str) -> Trial | None:
    return db.scalar(select(Trial).where(Trial.nct_id == nct_id))


def get_stats(db: Session) -> Stats:
    """Counts over all stored trials, including ones no longer matching."""

    def grouped(column) -> dict[str, int]:
        rows = db.execute(select(column, func.count()).group_by(column))
        return {value or "NOT_REPORTED": count for value, count in rows}

    total = db.scalar(select(func.count()).select_from(Trial))
    matching = db.scalar(
        select(func.count()).select_from(Trial).where(Trial.matches_criteria)
    )
    return Stats(
        total_trials=total,
        matching_criteria=matching,
        no_longer_matching=total - matching,
        by_recruitment_status=grouped(Trial.recruitment_status),
        by_phase=grouped(Trial.phase),
    )
