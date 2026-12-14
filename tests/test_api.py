"""HTTP endpoint behaviour."""

import pytest
from sqlalchemy import text

from app.main import sync_lock
from app.services.clinical_trials import (
    ClinicalTrialsAPIError,
    ClinicalTrialsTimeoutError,
)
from tests.conftest import make_study


@pytest.fixture
def seeded(client, fake_api):
    fake_api.studies = [
        make_study(1, sponsor="Alpha Pharma"),
        make_study(2, status="COMPLETED", sponsor="Beta University"),
        make_study(
            3,
            phases=("PHASE1", "PHASE2"),
            conditions=("Lupus", "Psoriasis"),
            sponsor="Alpha Pharma",
        ),
        make_study(4, phases=("EARLY_PHASE1",), sponsor="100% Health"),
    ]
    assert client.post("/sync").status_code == 200
    return client


def ids(response):
    assert response.status_code == 200, response.text
    return [int(item["nct_id"][3:]) for item in response.json()["items"]]


@pytest.mark.parametrize(
    "query, expected",
    [
        ("", [1, 2, 3, 4]),
        ("condition=rheumatoid", [1, 2, 4]),
        ("condition=psoriasis", [3]),
        ("phase=PHASE2", [1, 2, 3]),
        ("phase=phase1", [3]),  # must not match EARLY_PHASE1
        ("recruitment_status=COMPLETED", [2]),
        ("recruitment_status=recruiting", [1, 3, 4]),
        ("sponsor=alpha", [1, 3]),
        ("sponsor=%25", [4]),  # a literal %, not a wildcard
        ("sponsor=_", []),
        ("sponsor=' OR 1=1 --", []),
        (
            "condition=Rheumatoid%20Arthritis&phase=PHASE2"
            "&recruitment_status=RECRUITING",
            [1],
        ),
        ("sponsor=alpha&phase=PHASE1&condition=lupus", [3]),
        ("sponsor=beta&recruitment_status=RECRUITING", []),
    ],
)
def test_filtering(seeded, query, expected):
    assert ids(seeded.get(f"/trials?{query}")) == expected


def test_pagination(seeded):
    response = seeded.get("/trials?skip=1&limit=2")
    assert ids(response) == [2, 3]
    assert response.json()["total"] == 4


@pytest.mark.parametrize(
    "query",
    ["phase=PHASE9", "recruitment_status=OPEN", "limit=0", "limit=101",
     "skip=-1", "sponsor=", "condition=" + "x" * 201],
)  # fmt: skip
def test_invalid_parameters_are_rejected(client, query):
    assert client.get(f"/trials?{query}").status_code == 422


def test_get_trial_by_nct_id(seeded):
    body = seeded.get("/trials/nct00000002").json()
    assert body["nct_id"] == "NCT00000002"
    assert body["sponsor"] == "Beta University"


def test_get_trial_errors(client):
    assert client.get("/trials/NCT99999999").status_code == 404
    assert client.get("/trials/abc").status_code == 422


def test_unmatched_trials_are_hidden_by_default_but_retrievable(seeded, fake_api):
    fake_api.studies = fake_api.studies[:3]
    assert seeded.post("/sync").json()["no_longer_matching"] == 1

    assert ids(seeded.get("/trials")) == [1, 2, 3]
    assert ids(seeded.get("/trials?include_unmatched=true")) == [1, 2, 3, 4]
    assert seeded.get("/trials/NCT00000004").json()["matches_criteria"] is False
    stats = seeded.get("/stats").json()
    assert (stats["total_trials"], stats["no_longer_matching"]) == (4, 1)


def test_sync_summary(client, fake_api):
    fake_api.studies = [make_study(1)]
    assert client.post("/sync").json() == {
        "total_fetched": 1, "inserted": 1, "updated": 0,
        "unchanged": 0, "failed": 0, "no_longer_matching": 0,
    }  # fmt: skip


@pytest.mark.parametrize(
    "error, status",
    [(ClinicalTrialsAPIError("down"), 502), (ClinicalTrialsTimeoutError("slow"), 504)],
)
def test_sync_reports_api_failure(seeded, fake_api, error, status):
    fake_api.error = error
    assert seeded.post("/sync").status_code == status
    assert len(ids(seeded.get("/trials"))) == 4  # existing data untouched
    assert not sync_lock.locked()


def test_concurrent_sync_is_refused(client):
    with sync_lock:
        assert client.post("/sync").status_code == 409


def test_stats(seeded):
    assert seeded.get("/stats").json() == {
        "total_trials": 4,
        "matching_criteria": 4,
        "no_longer_matching": 0,
        "by_recruitment_status": {"COMPLETED": 1, "RECRUITING": 3},
        "by_phase": {"EARLY_PHASE1": 1, "PHASE1|PHASE2": 1, "PHASE2": 2},
    }


def test_health(client, session_factory):
    assert client.get("/health").json() == {"status": "ok", "database": "ok"}

    with session_factory() as db:
        db.execute(text("DROP TABLE trials"))
        db.commit()
    assert client.get("/health").status_code == 503
    assert client.get("/stats").status_code == 500
