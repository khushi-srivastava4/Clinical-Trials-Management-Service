"""Application settings, read from environment variables (or a local .env file)."""

import os
from dataclasses import dataclass

from dotenv import load_dotenv

load_dotenv()

# The fixed scope of this service.
SEARCH_CONDITION = "rheumatoid arthritis"
SEARCH_PHASE = "PHASE2"


@dataclass(frozen=True)
class Settings:
    database_url: str
    ctgov_base_url: str
    ctgov_timeout_seconds: float
    ctgov_page_size: int


def load_settings() -> Settings:
    return Settings(
        database_url=os.getenv("DATABASE_URL", "sqlite:///./clinical_trials.db"),
        ctgov_base_url=os.getenv(
            "CTGOV_BASE_URL", "https://clinicaltrials.gov/api/v2"
        ).rstrip("/"),
        ctgov_timeout_seconds=float(os.getenv("CTGOV_TIMEOUT_SECONDS", "30")),
        # The API caps pageSize at 1000.
        ctgov_page_size=min(max(int(os.getenv("CTGOV_PAGE_SIZE", "100")), 1), 1000),
    )


settings = load_settings()
