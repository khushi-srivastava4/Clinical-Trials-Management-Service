"""End-to-end check of a running server against the real ClinicalTrials.gov API.

Usage (with the server running):  python -m scripts.verify_live

It syncs twice, checks for duplicates, deliberately alters one stored row to
prove that the next sync repairs it, and exercises every filter. Use it only on
a development database.
"""

import argparse
import sqlite3
import sys

import requests
from sqlalchemy.engine import make_url

from app.config import settings

failures: list[str] = []


def check(label: str, ok: bool, detail: str = "") -> None:
    print(f"[{'PASS' if ok else 'FAIL'}] {label} {detail}".rstrip())
    if not ok:
        failures.append(label)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default="http://127.0.0.1:8000")
    base = parser.parse_args().base_url.rstrip("/")
    http = requests.Session()

    def get(path: str, **params):
        response = http.get(base + path, params=params, timeout=30)
        response.raise_for_status()
        return response.json()

    def sync():
        response = http.post(base + "/sync", timeout=600)
        if response.status_code != 200:
            sys.exit(f"Sync failed: {response.status_code} {response.text}")
        print("  summary:", response.json())
        return response.json()

    def all_trials(**params):
        items, total = [], 1
        while len(items) < total:
            page = get("/trials", skip=len(items), limit=100, **params)
            total = page["total"]
            items += page["items"]
            if not page["items"]:
                break
        return items

    check("health", get("/health")["status"] == "ok")

    first = sync()
    check("first sync fetched trials", first["total_fetched"] > 0)
    check("no records failed to parse", first["failed"] == 0)
    count_before = get("/stats")["total_trials"]

    second = sync()
    check("second sync inserts nothing", second["inserted"] == 0)
    check("row count unchanged", get("/stats")["total_trials"] == count_before)

    trials = all_trials()
    nct_ids = [t["nct_id"] for t in trials]
    check("NCT IDs are unique", len(nct_ids) == len(set(nct_ids)), f"({len(nct_ids)})")
    check(
        "every stored trial includes PHASE2",
        all("PHASE2" in (t["phase"] or "").split("|") for t in trials),
    )
    if not trials:
        sys.exit("No trials stored; stopping.")

    # Simulate a source change by making the local copy out of date.
    database = make_url(settings.database_url).database
    target = trials[0]
    with sqlite3.connect(database) as conn:
        conn.execute(
            "UPDATE trials SET title = 'STALE TEST VALUE' WHERE nct_id = ?",
            (target["nct_id"],),
        )
    conn.close()
    stale = get(f"/trials/{target['nct_id']}")["title"]
    check("server reads the database that was altered", stale == "STALE TEST VALUE")
    third = sync()
    check("changed record is counted as updated", third["updated"] >= 1)
    repaired = get(f"/trials/{target['nct_id']}")["title"]
    check("changed record is restored from source", repaired == target["title"])

    sample = next(
        (t for t in trials if t["sponsor"] and t["recruitment_status"]), trials[0]
    )
    filters = {
        "condition": "rheumatoid",
        "phase": "PHASE2",
        "recruitment_status": sample["recruitment_status"],
        "sponsor": sample["sponsor"],
    }
    matchers = {
        "condition": lambda t, v: v in (t["condition"] or "").lower(),
        "phase": lambda t, v: v in (t["phase"] or "").split("|"),
        "recruitment_status": lambda t, v: t["recruitment_status"] == v,
        "sponsor": lambda t, v: v.lower() in (t["sponsor"] or "").lower(),
    }
    combinations = [{k: v} for k, v in filters.items() if v] + [
        {k: v for k, v in filters.items() if v and k != "condition"}
    ]
    for params in combinations:
        results = all_trials(**params)
        expected = [
            t for t in trials if all(matchers[k](t, v) for k, v in params.items())
        ]
        check(
            f"filter {params}",
            {t["nct_id"] for t in results} == {t["nct_id"] for t in expected},
            f"-> {len(results)} trials",
        )

    missing = http.get(f"{base}/trials/NCT00000000", timeout=30)
    check("unknown NCT ID returns 404", missing.status_code == 404)

    print("\nStats:", get("/stats"))
    if failures:
        sys.exit(f"\n{len(failures)} check(s) failed")
    print("\nAll checks passed")


if __name__ == "__main__":
    main()
