"""Shared fixtures. All study records here are synthetic test data, not real trials."""

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.orm import sessionmaker

from app.database import Base, get_db, make_engine
from app.main import app, get_client
from app.services.clinical_trials import FetchResult


def make_study(
    number=1,
    *,
    title="Synthetic study",
    conditions=("Rheumatoid Arthritis",),
    phases=("PHASE2",),
    status="RECRUITING",
    sponsor="Example Sponsor",
    last_update="2024-01-15",
):
    """Build a study in the shape of the API v2 `Study` object."""
    return {
        "protocolSection": {
            "identificationModule": {
                "nctId": f"NCT{number:08d}",
                "briefTitle": title,
            },
            "statusModule": {
                "overallStatus": status,
                "startDateStruct": {"date": "2023-03"},
                "completionDateStruct": {"date": "2025-12-31"},
                "lastUpdatePostDateStruct": {"date": last_update},
            },
            "sponsorCollaboratorsModule": {"leadSponsor": {"name": sponsor}},
            "descriptionModule": {"briefSummary": "A synthetic summary."},
            "conditionsModule": {"conditions": list(conditions)},
            "designModule": {
                "studyType": "INTERVENTIONAL",
                "phases": list(phases),
                "enrollmentInfo": {"count": 40},
            },
        }
    }


class FakeClient:
    """Stands in for ClinicalTrialsClient so no test touches the network."""

    def __init__(self):
        self.studies = []
        self.total_count = None  # None means "report the true count"
        self.error = None

    def fetch_studies(self):
        if self.error:
            raise self.error
        total = len(self.studies) if self.total_count is None else self.total_count
        return FetchResult(list(self.studies), total)


@pytest.fixture
def session_factory(tmp_path):
    engine = make_engine(f"sqlite:///{tmp_path / 'test.db'}")
    Base.metadata.create_all(engine)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture
def fake_api():
    return FakeClient()


@pytest.fixture
def client(session_factory, fake_api):
    def override_db():
        with session_factory() as session:
            yield session

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_client] = lambda: fake_api
    # Not used as a context manager, so startup never touches the real database.
    yield TestClient(app)
    app.dependency_overrides.clear()
