"""Synchronization, parsing and API client behaviour."""

from unittest.mock import Mock

import pytest
import requests
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.config import load_settings
from app.models import Trial
from app.services.clinical_trials import (
    ClinicalTrialsAPIError,
    ClinicalTrialsClient,
    ClinicalTrialsTimeoutError,
    parse_study,
)
from app.services.sync_service import sync_trials
from tests.conftest import make_study


@pytest.fixture
def run_sync(session_factory, fake_api):
    def run(*studies):
        fake_api.studies = list(studies)
        with session_factory() as db:
            return sync_trials(db, fake_api)

    return run


def stored(session_factory, number=1):
    with session_factory() as db:
        return db.scalar(select(Trial).where(Trial.nct_id == f"NCT{number:08d}"))


def count(session_factory):
    with session_factory() as db:
        return db.scalar(select(func.count()).select_from(Trial))


# --- insert / update / duplicates -------------------------------------------


def test_inserts_new_trials(run_sync, session_factory):
    summary = run_sync(make_study(1), make_study(2))

    assert (summary.total_fetched, summary.inserted, summary.failed) == (2, 2, 0)
    trial = stored(session_factory)
    assert trial.title == "Synthetic study"
    assert trial.condition == "Rheumatoid Arthritis"
    assert trial.phase == "PHASE2"
    assert trial.sponsor == "Example Sponsor"
    assert trial.start_date == "2023-03"  # partial date kept as given
    assert trial.enrollment == 40
    assert trial.last_updated.isoformat() == "2024-01-15"
    assert trial.created_at.tzinfo is not None


def test_updates_changed_trial(run_sync, session_factory):
    run_sync(make_study(1))
    before = stored(session_factory)

    summary = run_sync(
        make_study(1, status="COMPLETED", last_update="2024-06-01")
    )

    after = stored(session_factory)
    assert (summary.inserted, summary.updated, summary.unchanged) == (0, 1, 0)
    assert after.recruitment_status == "COMPLETED"
    assert after.id == before.id
    assert after.created_at == before.created_at
    assert after.updated_at > before.updated_at


def test_detects_change_even_if_source_date_is_the_same(run_sync, session_factory):
    run_sync(make_study(1))
    summary = run_sync(make_study(1, title="Corrected title"))

    assert summary.updated == 1
    assert stored(session_factory).title == "Corrected title"


def test_unchanged_trial_is_not_modified(run_sync, session_factory):
    run_sync(make_study(1))
    before = stored(session_factory)

    summary = run_sync(make_study(1))

    assert (summary.inserted, summary.updated, summary.unchanged) == (0, 0, 1)
    assert stored(session_factory).updated_at == before.updated_at


def test_repeated_syncs_and_repeated_records_create_no_duplicates(
    run_sync, session_factory
):
    first = run_sync(make_study(1), make_study(1))  # same study on two pages
    run_sync(make_study(1))
    run_sync(make_study(1))

    assert (first.total_fetched, first.inserted) == (1, 1)
    assert count(session_factory) == 1


def test_database_rejects_duplicate_nct_id(session_factory):
    with session_factory() as db:
        db.add_all([Trial(nct_id="NCT00000001"), Trial(nct_id="NCT00000001")])
        with pytest.raises(IntegrityError):
            db.commit()


def test_database_failure_rolls_back_whole_sync(
    run_sync, session_factory, monkeypatch
):
    run_sync(make_study(1))

    def fail(self, *args):
        raise RuntimeError("disk full")

    monkeypatch.setattr("sqlalchemy.orm.SessionTransaction.commit", fail)
    with pytest.raises(RuntimeError):
        run_sync(make_study(1, title="New title"), make_study(2))
    monkeypatch.undo()

    assert count(session_factory) == 1
    assert stored(session_factory).title == "Synthetic study"


# --- studies that stop matching ----------------------------------------------


def test_missing_trial_is_flagged_not_deleted_and_can_return(
    run_sync, session_factory
):
    run_sync(make_study(1), make_study(2))

    summary = run_sync(make_study(1))
    assert summary.no_longer_matching == 1
    assert count(session_factory) == 2
    assert stored(session_factory, 2).matches_criteria is False

    assert run_sync(make_study(1)).no_longer_matching == 0  # idempotent

    back = run_sync(make_study(1), make_study(2))
    assert back.updated == 1
    assert stored(session_factory, 2).matches_criteria is True


def test_nothing_is_flagged_when_results_look_incomplete(
    run_sync, session_factory, fake_api
):
    run_sync(make_study(1), make_study(2))

    fake_api.total_count = 2  # API says two, but only one arrives
    assert run_sync(make_study(1)).no_longer_matching == 0

    fake_api.total_count = None
    assert run_sync().no_longer_matching == 0  # empty result
    assert run_sync(make_study(1), {}).no_longer_matching == 0  # unidentifiable
    assert stored(session_factory, 2).matches_criteria is True


def test_unparseable_known_trial_is_not_flagged(run_sync, session_factory):
    run_sync(make_study(1), make_study(2))
    broken = make_study(2, last_update="not-a-date")

    summary = run_sync(make_study(1), broken)

    assert (summary.total_fetched, summary.failed) == (2, 1)
    assert summary.no_longer_matching == 0
    assert stored(session_factory, 2).matches_criteria is True


# --- missing and malformed fields --------------------------------------------


def test_missing_fields_become_null(run_sync, session_factory):
    summary = run_sync(
        {"protocolSection": {"identificationModule": {"nctId": "NCT00000001"}}}
    )

    trial = stored(session_factory)
    assert summary.inserted == 1
    for field in (
        "title", "brief_summary", "condition", "phase", "recruitment_status",
        "sponsor", "start_date", "completion_date", "study_type",
        "enrollment", "last_updated",
    ):  # fmt: skip
        assert getattr(trial, field) is None, field


def test_null_and_wrongly_typed_modules_are_tolerated():
    data = parse_study(
        {
            "protocolSection": {
                "identificationModule": {"nctId": "NCT00000001"},
                "statusModule": None,
                "designModule": "unexpected",
                "conditionsModule": {"conditions": []},
            }
        }
    )
    assert data.phase is None and data.condition is None


def test_bad_records_are_counted_and_do_not_block_good_ones(run_sync):
    no_id = {"protocolSection": {}}
    bad_type = make_study(3, title=123)

    summary = run_sync(make_study(1), no_id, bad_type, "junk")

    assert (summary.total_fetched, summary.inserted, summary.failed) == (4, 1, 3)


# --- API client ---------------------------------------------------------------


def response(payload=None, *, status=200, bad_json=False):
    res = Mock()
    if status >= 400:
        res.raise_for_status.side_effect = requests.HTTPError(f"{status} error")
    res.json.return_value = payload
    if bad_json:
        res.json.side_effect = requests.JSONDecodeError("bad", "<html>", 0)
    return res


def api_client(*responses, **kwargs):
    session = Mock()
    session.get.side_effect = list(responses)
    return ClinicalTrialsClient(load_settings(), session=session, **kwargs), session


def test_client_follows_pagination_and_sends_filters():
    sent = []
    pages = iter(
        [
            response(
                {"studies": [make_study(1)], "totalCount": 2, "nextPageToken": "t1"}
            ),
            response({"studies": [], "nextPageToken": "t2"}),  # empty page is legal
            response({"studies": [make_study(2)]}),
        ]
    )
    session = Mock()

    def get(url, params, timeout):
        sent.append(dict(params))
        return next(pages)

    session.get.side_effect = get
    result = ClinicalTrialsClient(load_settings(), session=session).fetch_studies()

    assert (len(result.studies), result.total_count) == (2, 2)
    assert [p.get("pageToken") for p in sent] == [None, "t1", "t2"]
    for params in sent:
        assert params["query.cond"] == "rheumatoid arthritis"
        assert params["filter.advanced"] == "AREA[Phase]PHASE2"


@pytest.mark.parametrize(
    "bad",
    [
        response(status=400),
        response(status=503),
        response(bad_json=True),
        response({"unexpected": True}),
        response(["not", "an", "object"]),
        requests.ConnectionError("unreachable"),
    ],
    ids=["400", "503", "not-json", "no-studies", "not-object", "connection"],
)
def test_client_failures_raise_api_error(bad):
    client, _ = api_client(bad)
    with pytest.raises(ClinicalTrialsAPIError):
        client.fetch_studies()


def test_client_timeout_is_distinguished():
    client, _ = api_client(requests.ReadTimeout())
    with pytest.raises(ClinicalTrialsTimeoutError):
        client.fetch_studies()


def test_client_stops_on_repeated_token():
    page = response({"studies": [], "nextPageToken": "same"})
    client, session = api_client(page, page, page)
    with pytest.raises(ClinicalTrialsAPIError):
        client.fetch_studies()
    assert session.get.call_count == 2


def test_client_enforces_page_limit():
    pages = [response({"studies": [], "nextPageToken": str(i)}) for i in range(3)]
    client, _ = api_client(*pages, max_pages=2)
    with pytest.raises(ClinicalTrialsAPIError):
        client.fetch_studies()


def test_failure_on_later_page_writes_nothing(session_factory):
    client, _ = api_client(
        response({"studies": [make_study(1)], "nextPageToken": "t1"}),
        requests.ConnectionError("dropped"),
    )
    with session_factory() as db, pytest.raises(ClinicalTrialsAPIError):
        sync_trials(db, client)
    assert count(session_factory) == 0
