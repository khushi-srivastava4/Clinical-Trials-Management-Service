"""Synchronize the database with the studies currently returned by the API."""

import logging

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Trial
from app.schemas import SyncSummary, TrialData
from app.services.clinical_trials import (
    ClinicalTrialsClient,
    StudyParseError,
    parse_study,
)

logger = logging.getLogger(__name__)


def sync_trials(db: Session, client: ClinicalTrialsClient) -> SyncSummary:
    """Insert new trials, update changed ones and flag ones no longer returned.

    All pages are fetched before the database is touched, and all writes are
    committed in one transaction.
    """
    result = client.fetch_studies()

    parsed: dict[str, TrialData] = {}  # keyed by NCT ID, so repeats collapse
    failed_ids: set[str] = set()
    failed = unidentified = 0
    for study in result.studies:
        try:
            data = parse_study(study)
        except StudyParseError as exc:
            logger.warning("Skipping study %s: %s", exc.nct_id, exc)
            failed += 1
            if exc.nct_id:
                failed_ids.add(exc.nct_id)
            else:
                unidentified += 1
            continue
        parsed[data.nct_id] = data

    seen_ids = parsed.keys() | failed_ids
    # Only trust "this trial is missing" if we know we saw the whole result set.
    complete = (
        bool(parsed)
        and unidentified == 0
        and result.total_count is not None
        and len(seen_ids) >= result.total_count
    )

    inserted = updated = unchanged = no_longer_matching = 0
    with db.begin():  # commits on success, rolls back on any exception
        existing = {
            trial.nct_id: trial
            for trial in db.scalars(select(Trial).where(Trial.nct_id.in_(parsed)))
        }
        for nct_id, data in parsed.items():
            values = data.model_dump() | {"matches_criteria": True}
            trial = existing.get(nct_id)
            if trial is None:
                db.add(Trial(**values))
                inserted += 1
                continue
            changes = {k: v for k, v in values.items() if getattr(trial, k) != v}
            if changes:
                for field, value in changes.items():
                    setattr(trial, field, value)
                updated += 1
            else:
                unchanged += 1  # nothing assigned, so updated_at is untouched

        if complete:
            stale = db.scalars(
                select(Trial).where(
                    Trial.matches_criteria, Trial.nct_id.not_in(seen_ids)
                )
            )
            for trial in stale:
                trial.matches_criteria = False
                no_longer_matching += 1

    return SyncSummary(
        total_fetched=len(parsed) + failed,
        inserted=inserted,
        updated=updated,
        unchanged=unchanged,
        failed=failed,
        no_longer_matching=no_longer_matching,
    )
