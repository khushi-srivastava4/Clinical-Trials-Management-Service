# Clinical-Trials-Management-Service
# Clinical Trials Management Service

A small REST service that pulls **Phase 2 rheumatoid arthritis** studies from the
[ClinicalTrials.gov API v2](https://clinicaltrials.gov/data-api/api), stores them
in SQLite, keeps them up to date without duplicates, and lets you query them.

## Problem statement

Registry records change over time. The service must fetch matching trials, store
them, update the ones that changed, never duplicate one, and support queries by
condition, phase, recruitment status and sponsor.

## Technology stack

Python 3.11+, FastAPI, Uvicorn, SQLite, SQLAlchemy 2, Pydantic 2, Requests, Pytest.

## Architecture

```
HTTP client
    |
app/main.py                     routes, validation, error mapping
    |-- app/crud.py             read queries (filters, stats)
    |-- app/services/sync_service.py   insert / update / flag
    |       `-- app/services/clinical_trials.py   fetch pages, parse records
    |
app/models.py + app/database.py  ->  SQLite
app/schemas.py (Pydantic)   app/config.py (environment)
scripts/verify_live.py      end-to-end check against the real API
tests/                      offline tests (API mocked)
```

## Database schema

One table, `trials`.

| Column | Type | Meaning | Source path (under `protocolSection`) |
|---|---|---|---|
| `id` | integer, PK | Internal key | |
| `nct_id` | string, **unique**, not null | Registry identifier | `identificationModule.nctId` |
| `title` | text | Brief title, else official title | `identificationModule.briefTitle` / `officialTitle` |
| `brief_summary` | text | Short description | `descriptionModule.briefSummary` |
| `condition` | text | All conditions, joined with ` \| ` | `conditionsModule.conditions[]` |
| `phase` | string, indexed | All phases, e.g. `PHASE1\|PHASE2` | `designModule.phases[]` |
| `recruitment_status` | string, indexed | e.g. `RECRUITING` | `statusModule.overallStatus` |
| `sponsor` | string, indexed | Lead sponsor | `sponsorCollaboratorsModule.leadSponsor.name` |
| `start_date` | string | `YYYY`, `YYYY-MM` or `YYYY-MM-DD` | `statusModule.startDateStruct.date` |
| `completion_date` | string | Same formats | `statusModule.completionDateStruct.date` |
| `study_type` | string | e.g. `INTERVENTIONAL` | `designModule.studyType` |
| `enrollment` | integer | Participant count (actual or estimated) | `designModule.enrollmentInfo.count` |
| `last_updated` | date | Latest update posted by the registry | `statusModule.lastUpdatePostDateStruct.date` |
| `matches_criteria` | boolean, indexed | `false` once a sync stops returning it | set by sync |
| `created_at` | datetime (UTC) | Row inserted | set by app |
| `updated_at` | datetime (UTC) | Row last changed | set by app |

Every source field except `nct_id` is nullable, because the API omits what it
does not have.

### Design decisions

- **Conditions and sponsors are not normalized.** Only the lead sponsor is
  stored (one per trial). Conditions are many per trial, but the only query is a
  text match and they are always rewritten together with the trial, so a child
  table would add joins and sync code without a benefit at this size. Normalize
  them if you need per-condition counts, a controlled vocabulary or collaborators.
- **Dates from the source are strings** because they can be partial; inventing a
  day would be wrong. `last_updated` is always a full date.
- **Indexes:** the unique constraint indexes `nct_id`; `phase`,
  `recruitment_status`, `sponsor` and `matches_criteria` are indexed. The sponsor
  and phase filters are substring matches, which a B-tree index cannot speed up;
  only exact lookups such as `recruitment_status` really benefit. For a few
  hundred or thousand rows a scan is fine.

## API integration

`GET https://clinicaltrials.gov/api/v2/studies`

| Parameter | Value |
|---|---|
| `query.cond` | `rheumatoid arthritis` |
| `filter.advanced` | `AREA[Phase]PHASE2` (there is no `filter.phase` parameter) |
| `pageSize` | `100` (configurable, maximum 1000) |
| `countTotal` | `true` |
| `pageToken` | previous response's `nextPageToken` |
| `format` | `json` |

- Pagination continues until `nextPageToken` is absent. An empty page with a
  token is followed; a repeated token or more than 100 pages is an error.
- Rate limits (429), server errors and failed connections are retried up to
  three times with backoff. A read timeout returns 504 and other failures 502.
- A response that is not JSON, or has no `studies` list, is rejected.
- A single bad record is counted in `failed` and skipped.

`query.cond` is a search that also matches synonyms, and `AREA[Phase]PHASE2`
includes combined Phase 1/2 and 2/3 studies. Both are kept as matches.

**How this was verified:** parameter and field names were checked against a
[GitHub copy of the OpenAPI specification](https://github.com/jrenewhite/clinical-trials-api-wrapper/blob/master/docs/ctg-oas-v2.yaml)
(version 2.0.0, February 2024). The `AREA[Phase]` syntax was checked against a
[third-party article](https://dev.to/fetchsmith/the-clinicaltrialsgov-api-silently-caps-pagesize-at-1000-and-its-phase-filter-doesnt-exist-4ca4).
The environment used for development could not reach clinicaltrials.gov, so run
`python -m scripts.verify_live` to confirm the integration against the live API.

## Synchronization and upsert logic

1. Fetch **every** page. If any page fails, stop; the database is untouched.
2. Parse each study, keyed by NCT ID, so a repeat across pages collapses.
3. In one transaction, load the existing rows for those IDs and:
   - **insert** IDs not yet stored;
   - compare every source field and **update** only rows that differ;
   - leave identical rows completely alone, so `updated_at` does not move.
4. **Flag** stored trials that were not returned (`matches_criteria = false`).

Fields are compared directly instead of trusting `last_updated`, which has only
day precision.

### Trials that stop matching

Nothing is deleted. The row is flagged, hidden from `GET /trials` unless
`include_unmatched=true`, still available by NCT ID, and unflagged if it returns.
Flagging is skipped when the result might be incomplete: no results, fewer
records than the API's `totalCount`, no `totalCount`, or a record whose NCT ID
could not be read. A flagged row keeps its last known values; it is no longer
refreshed.

### Summary fields

`total_fetched = inserted + updated + unchanged + failed`. `no_longer_matching`
counts rows newly flagged by this run.

## Duplicate prevention

1. A `UNIQUE` constraint on `nct_id` (the final guarantee).
2. Fetched records are de-duplicated by NCT ID.
3. Existing rows are looked up before inserting.
4. A lock makes a second concurrent `/sync` return 409. The lock is per process,
   so run a single Uvicorn worker; with more, the constraint still prevents
   duplicates, but one of the two syncs would fail and roll back.

## Installation

```bash
python3 -m venv .venv
source .venv/bin/activate          # Windows PowerShell: .venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

Optional: `cp .env.example .env` to change the database location or timeouts.

## Run

```bash
uvicorn app.main:app --reload
```

The database and table are created at startup. Interactive documentation is at
<http://127.0.0.1:8000/docs>.

## Synchronize data

```bash
curl -X POST http://127.0.0.1:8000/sync
```

(In Windows PowerShell, use `curl.exe`.)

## Endpoints

| Method and path | Purpose | Errors |
|---|---|---|
| `POST /sync` | Fetch and synchronize | 409, 500, 502, 504 |
| `GET /trials` | List and filter | 422 |
| `GET /trials/{nct_id}` | One trial | 404, 422 |
| `GET /stats` | Totals by status and phase | 500 |
| `GET /health` | App and database health | 503 |

`GET /trials` parameters (all optional, combined with AND):

| Parameter | Matching |
|---|---|
| `condition` | case-insensitive substring of the stored conditions |
| `sponsor` | case-insensitive substring of the lead sponsor |
| `phase` | `NA`, `EARLY_PHASE1`, `PHASE1` ... `PHASE4`; combined phases match |
| `recruitment_status` | exact API status, e.g. `RECRUITING`, `COMPLETED` |
| `include_unmatched` | default `false` |
| `skip`, `limit` | default 0 and 20; `limit` at most 100 |

### Example requests

```bash
curl "http://127.0.0.1:8000/trials?limit=5"
curl "http://127.0.0.1:8000/trials?condition=Rheumatoid%20Arthritis&phase=PHASE2&recruitment_status=RECRUITING"
curl "http://127.0.0.1:8000/trials?sponsor=pfizer"
curl "http://127.0.0.1:8000/trials/NCT00000000"   # replace with a stored ID
curl "http://127.0.0.1:8000/stats"
curl "http://127.0.0.1:8000/health"
```

Response shape of `GET /trials`: `{"total": ..., "skip": ..., "limit": ..., "items": [...]}`.

## Tests

```bash
python -m pytest
```

The tests are offline, use synthetic records and a temporary database per test.

End-to-end check against the live API (server running, development database):

```bash
python -m scripts.verify_live
```

## Assumptions and limitations

- The condition and phase are fixed in `app/config.py`.
- The `condition` filter matches the text each study lists. A study found by the
  API through a synonym (say "Arthritis, Rheumatoid") may not match
  `condition=Rheumatoid Arthritis`; `condition=arthritis` is broader.
- No authentication or rate limiting. Do not expose `POST /sync` publicly as is.
- `/sync` is synchronous: the request waits until the sync finishes.
- No migrations. After changing the model, delete the database and sync again,
  or add Alembic.
- Change history is not kept; only the latest version of each trial.
- SQLite suits one writer. Case-insensitive matching covers ASCII only.
