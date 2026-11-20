"""Austin open data (Socrata, datahub.austintexas.gov) acquisition.

Austin publishes case-level records only. Review comments live in AB+C
(abc.austintexas.gov), which blocks automated clients (Imperva bot protection,
Nov 2026), so they are not collected here.

Per dataset: the dataset metadata (column names, descriptions, last update),
then the rows as CSV pages ordered by Socrata row id, so pages are stable.
Column names in the CSV are Austin's own field names: that is the format
Export A matches.

Anonymous requests are throttled hard (Nov 2026: pages stalled, then
connections refused). Set SOCRATA_APP_TOKEN (free, from a Socrata account's
Developer Settings); it is sent as X-App-Token and never stored.

Run:  SOCRATA_APP_TOKEN=... uv run python -m noetic.adapters.austin.opendata
"""

from __future__ import annotations

import csv
import io
import json
import os
from pathlib import Path
from urllib.parse import urlencode

from noetic import rawstore
from noetic.fetch import Fetcher

CITY = "austin"
SOURCE = "opendata_austin"
HOST = "https://datahub.austintexas.gov"
PAGE = 5_000  # 50k-row pages stall on the server (Nov 2026); 5k return in ~2 s

# name -> (Socrata dataset id, row filter). Commercial scope, matching San Antonio.
DATASETS = {
    "plan_review_cases": ("n8ck-xkda", "starts_with(sub_type, 'C-')"),
    "site_plan_cases": ("mavg-96ck", None),
}


def page_url(dataset_id: str, where: str | None, offset: int, limit: int = PAGE) -> str:
    q = {"$order": ":id", "$limit": limit, "$offset": offset}
    if where:
        q["$where"] = where
    return f"{HOST}/resource/{dataset_id}.csv?{urlencode(q)}"


def _row_count(data: bytes) -> int:
    return max(sum(1 for _ in csv.reader(io.StringIO(data.decode("utf-8")))) - 1, 0)


def acquire(datasets: dict = DATASETS, *, root: Path = rawstore.DEFAULT_ROOT,
            fetcher: Fetcher | None = None, page: int = PAGE) -> list[dict]:
    """Download metadata + all row pages. Returns one result row per file."""
    f = fetcher or Fetcher(source=SOURCE, city=CITY, root=root, timeout=120)
    token = os.environ.get("SOCRATA_APP_TOKEN")
    headers = {"X-App-Token": token} if token else None
    results = []
    try:
        for name, (dsid, where) in datasets.items():
            meta_sha = f.fetch(f"{HOST}/api/views/{dsid}.json", native_id=dsid,
                               note=f"socrata metadata | {name}", headers=headers)
            results.append({"dataset": name, "file": "(metadata)", "rows": None,
                            "sha256": meta_sha})
            if meta_sha is None:
                continue
            updated = json.loads(rawstore.open_raw(meta_sha, f.root)).get("rowsUpdatedAt")
            offset = 0
            while True:
                sha = f.fetch(page_url(dsid, where, offset, page),
                              native_id=f"{dsid}/rows/{offset}",
                              note=f"{name} | where={where} | city rowsUpdatedAt={updated}",
                              headers=headers)
                rows = _row_count(rawstore.open_raw(sha, f.root)) if sha else None
                results.append({"dataset": name, "file": f"rows {offset}+",
                                "rows": rows, "sha256": sha})
                if rows is None or rows < page:
                    break
                offset += page
    finally:
        if fetcher is None:
            f.close()
    return results


if __name__ == "__main__":
    for r in acquire():
        status = r["sha256"][:12] if r["sha256"] else "FAILED"
        print(f"{status:14} {r['dataset']:18} {r['file']:12} {r['rows'] if r['rows'] is not None else ''}")
