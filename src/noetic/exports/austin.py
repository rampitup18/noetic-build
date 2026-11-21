"""Export A: San Antonio plan-review applications in Austin's format.

Writes to <out>/:
  plan_review_cases.csv  Austin Plan Review Cases layout (columns + order copied from
                         the stored Austin CSV header)
  site_plan_cases.csv    Austin Site Plan Cases layout, same way
  crosswalk.csv          per case: the SA values behind each mapped value, confidence,
                         and SA fields Austin has no column for (e.g. vested date)
  review_rounds.csv      PROVISIONAL layout until Austin's comment format is known
  review_comments.csv    PROVISIONAL layout; eval_tier per the Nov 2026 decision
  manifest.json          what was exported, from which inputs, with counts

Case files follow Austin's value formats (ISO timestamps, "POINT (lon lat)") and
fill a column only when SA has the value; Austin-only columns stay empty. The
case number is SA's own: no Austin-style numbers or folder ids are invented.
One Austin case per SA application; ones Austin would split into a building
review plus a site plan are flagged in crosswalk.csv (also_site_plan).

Run:  uv run python -m noetic.exports.austin --out out/export_a/san_antonio
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import re
from collections import Counter
from datetime import UTC, date, datetime
from pathlib import Path

from noetic import db, rawstore
from noetic.adapters.austin.opendata import DATASETS
from noetic.adapters.san_antonio.buildsa import SEARCH_URL
from noetic.exports.austin_crosswalk import PLAN_REVIEW, SITE_PLAN, austin_case, austin_status
from noetic.exports.training import redact
from noetic.schema import Finding, Project, ReviewCycle

CITY = "san_antonio"
PROVISIONAL = ["review_rounds.csv", "review_comments.csv"]
ROUND_COLS = ["permit_number", "round_id", "discipline", "cycle_number", "reviewer",
              "started_date", "due_date", "completed_date", "outcome"]
COMMENT_COLS = ["permit_number", "round_id", "comment_id", "kind", "text", "native_number",
                "status", "eval_tier"]
CROSSWALK_COLS = ["permit_number", "dataset", "sa_project_id", "sa_record_type",
                  "sa_permit_types", "decided_by", "case_confidence", "sa_status",
                  "status_confidence", "also_site_plan", "sa_address", "sa_valuation",
                  "vested_date"]


def austin_header(dataset: str, root: Path = rawstore.DEFAULT_ROOT) -> tuple[list[str], str]:
    """Austin's own column names, in order, from the stored first page; and its sha."""
    dsid, _ = DATASETS[dataset]
    sha = rawstore.latest(f"{dsid}/rows/0", root)
    if sha is None:
        raise SystemExit(f"Austin {dataset} not in raw store; run noetic.adapters.austin.opendata")
    data = rawstore.open_raw(sha, root).decode("utf-8")
    return next(csv.reader(io.StringIO(data))), sha


def _ts(d: date | None) -> str:
    return f"{d.isoformat()}T00:00:00.000" if d else ""


def _num(x: float | None) -> str:
    if x is None:
        return ""
    return str(int(x)) if float(x).is_integer() else str(x)


def _point(p: Project) -> str:
    return f"POINT ({p.longitude} {p.latitude})" if p.longitude is not None else ""


_HOUSE = re.compile(r"^(\d\S*)?\s*(.*)$")  # "2913-1/2 S 1ST ST" -> "2913-1/2", "S 1ST ST"
_ZIP = re.compile(r"\b(\d{5})(?:-\d{4})?\b")


def _split_address(address: str | None) -> tuple[str, str, str]:
    """"717 N ALAMO ST, City of San Antonio, TX 78215" -> ("717", "N ALAMO ST", "78215").
    Street line = text before the first comma; zip = last 5-digit zip after it."""
    if not address:
        return "", "", ""
    line, _, rest = address.partition(",")
    number, street = _HOUSE.match(line.strip()).groups()
    zips = _ZIP.findall(rest)
    return number or "", street, zips[-1] if zips else ""


def _plan_review_row(p: Project, case: dict, status: str) -> dict:
    footage = "remodel_repair_footage" if case["work_class"] == "Remodel" else \
        "total_new_add_footage"
    return {"permit_type": "Plan Review", "folder_type": "PR", "sub_type": case["sub_type"],
            "work_class": case["work_class"], "permit_number": p.native_id,
            "project_name": p.name, "folder_description": p.description,
            "web_link": SEARCH_URL.format(p.native_id), "status_current": status,
            "applied_date": _ts(p.submitted_date), "issued_date": _ts(p.issued_date),
            "total_job_valuation": _num(p.valuation), footage: _num(p.area_sf),
            "location": _point(p)}


def _site_plan_row(p: Project, case: dict, status: str) -> dict:
    # "717 N ALAMO ST, City of San Antonio, TX 78215": number, rest of street line, zip.
    # Austin splits prefix/name/type too; that split isn't attempted, the line stays whole.
    number, street, zip_code = _split_address(p.address)
    return {"case_type": "Site Plan", "case_name": p.name, "permit_number": p.native_id,
            "sub_type": case["sub_type"], "work": case["work_class"], "status": status,
            "description_of_work": p.description, "link": SEARCH_URL.format(p.native_id),
            "application_start_date": _ts(p.submitted_date),
            "approval_date": _ts(p.issued_date),
            "street_number": number, "street_name": street, "zip_code": zip_code,
            "city": "SAN ANTONIO", "latitude": _num(p.latitude), "longitude": _num(p.longitude),
            "proposed_bldg_sq_footage": _num(p.area_sf), "location": _point(p)}


def _write(path: Path, cols: list[str], rows: list[dict]) -> None:
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, cols)
        w.writeheader()
        for r in sorted(rows, key=lambda r: (r["permit_number"], r.get("round_id", ""),
                                             r.get("comment_id", ""))):
            w.writerow({c: "" if r.get(c) is None else r.get(c) for c in cols})


def export(con, out: Path, root: Path = rawstore.DEFAULT_ROOT) -> dict:
    headers = {d: austin_header(d, root) for d in (PLAN_REVIEW, SITE_PLAN)}
    projects = db.load(con, Project, "city = ? AND record_type = ?",
                       [CITY, "Commercial Project Application"])
    rows = {PLAN_REVIEW: [], SITE_PLAN: []}
    xwalk, skipped, conf = [], Counter(), Counter()
    number = {}
    for p in projects:
        case = austin_case(p.work_type, p.name)
        if case is None:
            skipped["no case mapping"] += 1
            continue
        st = austin_status(p.native_status, case["dataset"])
        status, st_conf = st if st else ("", "unmapped")
        row = (_plan_review_row if case["dataset"] == PLAN_REVIEW else _site_plan_row)(
            p, case, status)
        rows[case["dataset"]].append(row)
        number[p.id] = p.native_id
        conf[case["confidence"]] += 1
        xwalk.append({"permit_number": p.native_id, "dataset": case["dataset"],
                      "sa_project_id": p.id, "sa_record_type": p.record_type,
                      "sa_permit_types": p.work_type, "decided_by": case["decided_by"],
                      "case_confidence": case["confidence"], "sa_status": p.native_status,
                      "status_confidence": st_conf, "also_site_plan": case["also_site_plan"],
                      "sa_address": p.address, "sa_valuation": _num(p.valuation),
                      "vested_date": p.vested_date})

    ids = list(number)
    cycles = db.load(con, ReviewCycle, "project_id IN (SELECT unnest(?))", [ids])
    outcome = {c.id: c.outcome.value for c in cycles}
    rounds = [{"permit_number": number[c.project_id], "round_id": c.id,
               **c.model_dump(include=set(ROUND_COLS[2:])), "outcome": c.outcome.value}
              for c in cycles]
    findings = db.load(con, Finding, "project_id IN (SELECT unnest(?))", [ids])
    comments = []
    for f in findings:
        tier = ("primary" if f.is_eval_label else
                "secondary" if f.kind.value == "note"
                and outcome.get(f.cycle_id) == "changes_required" else "context")
        comments.append({"permit_number": number[f.project_id], "round_id": f.cycle_id,
                         "comment_id": f.id, "kind": f.kind.value, "text": redact(f.text),
                         "native_number": f.native_number, "status": f.status.value,
                         "eval_tier": tier})

    out.mkdir(parents=True, exist_ok=True)
    for d, (cols, _) in headers.items():
        _write(out / f"{d}.csv", cols, rows[d])
    _write(out / "crosswalk.csv", CROSSWALK_COLS, xwalk)
    _write(out / "review_rounds.csv", ROUND_COLS, rounds)
    _write(out / "review_comments.csv", COMMENT_COLS, comments)

    summary = {
        "export": "A (Austin format)", "city": CITY,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "austin_header_sha256": {d: sha for d, (_, sha) in headers.items()},
        "cases": {d: len(r) for d, r in rows.items()}, "skipped": dict(skipped),
        "case_confidence": dict(conf),
        "also_site_plan": sum(x["also_site_plan"] for x in xwalk),
        "review_rounds": len(rounds),
        "review_comments": dict(Counter(c["eval_tier"] for c in comments)),
        "provisional": PROVISIONAL,
    }
    (out / "manifest.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Export A: SA applications in Austin's format")
    ap.add_argument("--out", type=Path, default=Path("out/export_a/san_antonio"))
    ap.add_argument("--db", default="noetic.duckdb")
    a = ap.parse_args()
    c = db.connect(a.db)
    print(json.dumps(export(c, a.out), indent=2))
    c.close()
