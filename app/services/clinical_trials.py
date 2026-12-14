"""Client for the ClinicalTrials.gov API v2 and parser for its study records."""

from dataclasses import dataclass
from datetime import date
from typing import Any

import requests
from pydantic import ValidationError
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from app.config import SEARCH_CONDITION, SEARCH_PHASE, Settings
from app.schemas import TrialData


class ClinicalTrialsAPIError(Exception):
    """The API could not be reached or returned something unusable."""


class ClinicalTrialsTimeoutError(ClinicalTrialsAPIError):
    """The API did not answer in time."""


class StudyParseError(Exception):
    """A single study record could not be converted."""

    def __init__(self, message: str, nct_id: str | None = None):
        super().__init__(message)
        self.nct_id = nct_id


@dataclass
class FetchResult:
    studies: list[Any]
    total_count: int | None  # as reported by the API with the first page


def build_session() -> requests.Session:
    """A session that retries rate limits, server errors and failed connects."""
    retry = Retry(
        total=3,
        read=False,  # surface a read timeout immediately as a timeout
        backoff_factor=1,
        status_forcelist=(429, 500, 502, 503, 504),
        allowed_methods=("GET",),
        raise_on_status=False,
    )
    session = requests.Session()
    session.mount("https://", HTTPAdapter(max_retries=retry))
    session.headers["Accept"] = "application/json"
    return session


class ClinicalTrialsClient:
    def __init__(
        self,
        settings: Settings,
        session: requests.Session | None = None,
        max_pages: int = 100,
    ):
        self.url = f"{settings.ctgov_base_url}/studies"
        self.timeout = settings.ctgov_timeout_seconds
        self.page_size = settings.ctgov_page_size
        self.session = session or build_session()
        self.max_pages = max_pages  # guard against endless pagination

    def fetch_studies(self) -> FetchResult:
        """Fetch every page of matching studies, or raise; never a partial list."""
        params = {
            "format": "json",
            "query.cond": SEARCH_CONDITION,
            "filter.advanced": f"AREA[Phase]{SEARCH_PHASE}",
            "pageSize": self.page_size,
            "countTotal": "true",
        }
        studies: list[Any] = []
        total_count = None
        seen_tokens: set[str] = set()

        for page_number in range(self.max_pages):
            payload = self._get_page(params)
            studies.extend(payload["studies"])
            if page_number == 0:
                total_count = payload.get("totalCount")

            token = payload.get("nextPageToken")
            if not token:
                return FetchResult(studies, total_count)
            if not isinstance(token, str) or token in seen_tokens:
                raise ClinicalTrialsAPIError("API returned an invalid page token")
            seen_tokens.add(token)
            params["pageToken"] = token

        raise ClinicalTrialsAPIError(f"More than {self.max_pages} pages returned")

    def _get_page(self, params: dict[str, Any]) -> dict[str, Any]:
        try:
            response = self.session.get(self.url, params=params, timeout=self.timeout)
            response.raise_for_status()
            payload = response.json()
        except requests.Timeout as exc:
            raise ClinicalTrialsTimeoutError("ClinicalTrials.gov timed out") from exc
        # JSONDecodeError is a subclass of RequestException, so catch it first.
        except ValueError as exc:
            raise ClinicalTrialsAPIError("API response was not valid JSON") from exc
        except requests.HTTPError as exc:
            raise ClinicalTrialsAPIError(
                f"ClinicalTrials.gov returned HTTP {response.status_code}"
            ) from exc
        except requests.RequestException as exc:
            # Keep connection internals in the log, not in the API response.
            raise ClinicalTrialsAPIError("Could not reach ClinicalTrials.gov") from exc

        if not isinstance(payload, dict) or not isinstance(payload.get("studies"), list):
            raise ClinicalTrialsAPIError("API response has no 'studies' list")
        return payload


def _dict(parent: Any, key: str) -> dict:
    """Return parent[key] if it is an object; otherwise an empty one."""
    value = parent.get(key) if isinstance(parent, dict) else None
    return value if isinstance(value, dict) else {}


def _join(values: Any, separator: str) -> str | None:
    if values is None:
        return None
    if not isinstance(values, list) or not all(isinstance(v, str) for v in values):
        raise ValueError("expected a list of strings")
    return separator.join(values) or None


def _parse_date(value: Any) -> date | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("expected a date string")
    return date.fromisoformat(value)


def parse_study(study: Any) -> TrialData:
    """Map one API study object to the fields we store. Missing values become None."""
    protocol = _dict(study, "protocolSection")
    identification = _dict(protocol, "identificationModule")
    status = _dict(protocol, "statusModule")
    design = _dict(protocol, "designModule")
    nct_id = identification.get("nctId")
    known_id = nct_id if isinstance(nct_id, str) else None

    try:
        return TrialData(
            nct_id=nct_id,
            title=identification.get("briefTitle")
            or identification.get("officialTitle"),
            brief_summary=_dict(protocol, "descriptionModule").get("briefSummary"),
            condition=_join(
                _dict(protocol, "conditionsModule").get("conditions"), " | "
            ),
            phase=_join(design.get("phases"), "|"),
            recruitment_status=status.get("overallStatus"),
            sponsor=_dict(
                _dict(protocol, "sponsorCollaboratorsModule"), "leadSponsor"
            ).get("name"),
            start_date=_dict(status, "startDateStruct").get("date"),
            completion_date=_dict(status, "completionDateStruct").get("date"),
            study_type=design.get("studyType"),
            enrollment=_dict(design, "enrollmentInfo").get("count"),
            last_updated=_parse_date(
                _dict(status, "lastUpdatePostDateStruct").get("date")
            ),
        )
    except (ValidationError, ValueError) as exc:
        raise StudyParseError(f"Invalid study record: {exc}", known_id) from exc
