"""BuildSA (Accela Citizen Access) record pages -> raw store.

Public, logged-out access only. Per record, two requests in one session:
  1. GET the global search with the exact permit number. A single match
     redirects to the record page (CapDetail.aspx): details, Record Status,
     Related Records. If related records also match (~4%), the results list is
     shown instead, and the exact row is opened with the page's own postback.
  2. POST CapDetail.aspx/GetProcessingData, the ASP.NET page method the page
     calls to fill its Processing Status tab. It answers for the record last
     opened in this session, so it is only called after step 1 is confirmed.

Both responses are stored untouched; parsing is step 3.3.
Checked Nov 2026: no robots.txt (404), no CAPTCHA, no automated-access terms
in the city disclaimer. Fetcher spaces requests 2 s apart.

Run:  uv run python -m noetic.adapters.san_antonio.buildsa --sample 20
"""

from __future__ import annotations

import argparse
import html
import re
from pathlib import Path
from urllib.parse import quote

from noetic import db, rawstore
from noetic.fetch import Fetcher

CITY = "san_antonio"
SOURCE = "buildsa"
ORIGIN = "https://aca-prod.accela.com"
BASE = ORIGIN + "/COSA/Cap"
SEARCH_URL = BASE + "/GlobalSearchResults.aspx?QueryText={}"
WORKFLOW_URL = BASE + "/CapDetail.aspx/GetProcessingData"
WORKFLOW_BODY = {"agencyCode": "COSA", "moduleName": "Building"}

# present only on a record detail page, not on search results
_RECORD_MARKER = b'id="tab-processing_status"'


def record_native_id(permit: str) -> str:
    return f"buildsa/record/{permit}"


def workflow_native_id(permit: str) -> str:
    return f"buildsa/workflow/{permit}"


_HIDDEN = re.compile(r"<input[^>]*type=\"hidden\"[^>]*>")
_ATTR = re.compile(r'(name|value)="([^"]*)"')


def _hidden_fields(page: str) -> dict[str, str]:
    fields = {}
    for tag in _HIDDEN.findall(page):
        a = dict(_ATTR.findall(tag))
        if "name" in a:
            fields[a["name"]] = html.unescape(a.get("value", ""))
    return fields


def _result_link_target(page: str, permit: str) -> str | None:
    """On a multi-result search page, the postback target of the row for `permit`."""
    m = re.search(r"__doPostBack\(&#39;([^&]+lnkPermitNumber)&#39;,&#39;&#39;\)\">"
                  + re.escape(permit) + "</a>", page)
    return m.group(1) if m else None


def fetch_record(f: Fetcher, permit: str) -> dict:
    """Fetch one record page + its Processing Status. Returns a result row."""
    search_url = SEARCH_URL.format(quote(permit))
    page_sha = f.fetch(search_url, native_id=record_native_id(permit))
    if page_sha is None:
        return {"permit": permit, "result": "page_failed"}

    page = rawstore.open_raw(page_sha, f.root)
    if _RECORD_MARKER not in page:
        # several records matched (e.g. the application plus related permits):
        # "click" the exact one, an ASP.NET postback of the results page's form
        text = page.decode("utf-8", "replace")
        target = _result_link_target(text, permit)
        if target:
            form = _hidden_fields(text) | {"__EVENTTARGET": target, "__EVENTARGUMENT": ""}
            page_sha = f.fetch(search_url, native_id=record_native_id(permit), post_form=form,
                               note="select exact record from search results",
                               # the site's request-forgery check requires both
                               headers={"Referer": search_url, "Origin": ORIGIN})
            page = rawstore.open_raw(page_sha, f.root) if page_sha else b""

    if _RECORD_MARKER not in page or permit.encode() not in page:
        rawstore.record_failure(origin=search_url, source=SOURCE,
                                city=CITY, native_id=record_native_id(permit),
                                error="no exact record match (landed on search results)",
                                root=f.root)
        return {"permit": permit, "result": "not_found", "page_sha": page_sha}

    wf_sha = f.fetch(WORKFLOW_URL, post_json=WORKFLOW_BODY,
                     native_id=workflow_native_id(permit))
    return {"permit": permit, "result": "ok" if wf_sha else "workflow_failed",
            "page_sha": page_sha, "workflow_sha": wf_sha}


def pick_permits(con, record_type: str) -> list[str]:
    """Permits of one record type: issued first (completed cases), newest first."""
    rows = con.execute(
        "SELECT native_id FROM projects WHERE record_type = ? "
        "ORDER BY issued_date IS NULL, submitted_date DESC, native_id",
        [record_type],
    ).fetchall()
    return [r[0] for r in rows]


def run(sample: int | None, record_type: str, db_path: str | Path = "noetic.duckdb",
        root: Path = rawstore.DEFAULT_ROOT, refetch: bool = False) -> list[dict]:
    con = db.connect(db_path)
    permits = pick_permits(con, record_type)
    con.close()
    if not refetch:
        permits = [p for p in permits if rawstore.latest(workflow_native_id(p), root) is None]
    permits = permits[:sample] if sample else permits

    results = []
    with Fetcher(source=SOURCE, city=CITY, root=root) as f:
        for n, permit in enumerate(permits, 1):
            r = fetch_record(f, permit)
            results.append(r)
            print(f"[{n}/{len(permits)}] {permit}: {r['result']}", flush=True)
    return results


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--sample", type=int, help="fetch at most N records")
    ap.add_argument("--record-type", default="Commercial Project Application")
    ap.add_argument("--refetch", action="store_true", help="fetch even if already stored")
    a = ap.parse_args()
    out = run(a.sample, a.record_type, refetch=a.refetch)
    counts = {}
    for r in out:
        counts[r["result"]] = counts.get(r["result"], 0) + 1
    print("summary:", counts)
