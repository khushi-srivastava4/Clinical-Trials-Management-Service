"""FastAPI application and routes."""

import logging
import threading
from contextlib import asynccontextmanager
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Path, Query, Request
from fastapi.responses import JSONResponse
from pydantic import BeforeValidator
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app import crud
from app.config import settings
from app.database import get_db, init_db
from app.schemas import (
    Health,
    Phase,
    RecruitmentStatus,
    Stats,
    SyncSummary,
    TrialList,
    TrialOut,
)
from app.services.clinical_trials import (
    ClinicalTrialsAPIError,
    ClinicalTrialsClient,
    ClinicalTrialsTimeoutError,
)
from app.services.sync_service import sync_trials

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

# Prevents two syncs running at once within this process.
sync_lock = threading.Lock()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="Clinical Trials Management Service",
    description="Phase 2 rheumatoid arthritis trials from ClinicalTrials.gov",
    version="1.0.0",
    lifespan=lifespan,
)

DbSession = Annotated[Session, Depends(get_db)]


def get_client() -> ClinicalTrialsClient:
    return ClinicalTrialsClient(settings)


def _upper(value):
    return value.upper() if isinstance(value, str) else value


PhaseParam = Annotated[Phase | None, BeforeValidator(_upper)]
StatusParam = Annotated[RecruitmentStatus | None, BeforeValidator(_upper)]
TextParam = Annotated[str | None, Query(min_length=1, max_length=200)]


@app.exception_handler(ClinicalTrialsAPIError)
def handle_api_error(request: Request, exc: ClinicalTrialsAPIError) -> JSONResponse:
    logger.error("Sync failed: %s", exc, exc_info=exc)
    status = 504 if isinstance(exc, ClinicalTrialsTimeoutError) else 502
    return JSONResponse(status_code=status, content={"detail": str(exc)})


@app.exception_handler(SQLAlchemyError)
def handle_database_error(request: Request, exc: SQLAlchemyError) -> JSONResponse:
    logger.error("Database error", exc_info=exc)
    return JSONResponse(status_code=500, content={"detail": "Database error"})


@app.post("/sync", response_model=SyncSummary)
def sync(
    db: DbSession,
    client: Annotated[ClinicalTrialsClient, Depends(get_client)],
):
    """Fetch matching studies and bring the database up to date."""
    if not sync_lock.acquire(blocking=False):
        raise HTTPException(409, "A synchronization is already running")
    try:
        return sync_trials(db, client)
    finally:
        sync_lock.release()


@app.get("/trials", response_model=TrialList)
def read_trials(
    db: DbSession,
    condition: TextParam = None,
    phase: PhaseParam = None,
    recruitment_status: StatusParam = None,
    sponsor: TextParam = None,
    include_unmatched: bool = False,
    skip: Annotated[int, Query(ge=0, le=1_000_000)] = 0,
    limit: Annotated[int, Query(ge=1, le=100)] = 20,
):
    """List trials. All supplied filters must match."""
    total, items = crud.list_trials(
        db,
        condition=condition,
        phase=phase,
        recruitment_status=recruitment_status,
        sponsor=sponsor,
        include_unmatched=include_unmatched,
        skip=skip,
        limit=limit,
    )
    return {"total": total, "skip": skip, "limit": limit, "items": items}


@app.get("/trials/{nct_id}", response_model=TrialOut)
def read_trial(
    db: DbSession,
    nct_id: Annotated[str, Path(pattern=r"^(?i:NCT)\d{8}$")],
):
    trial = crud.get_trial(db, nct_id.upper())
    if trial is None:
        raise HTTPException(404, "Trial not found")
    return trial


@app.get("/stats", response_model=Stats)
def read_stats(db: DbSession):
    return crud.get_stats(db)


@app.get("/health", response_model=Health)
def health(db: DbSession):
    """Liveness plus a database round trip. Does not call the external API."""
    try:
        db.execute(text("SELECT 1 FROM trials LIMIT 1"))
    except SQLAlchemyError:
        logger.exception("Health check failed")
        return JSONResponse(
            status_code=503, content={"status": "error", "database": "unavailable"}
        )
    return {"status": "ok", "database": "ok"}
