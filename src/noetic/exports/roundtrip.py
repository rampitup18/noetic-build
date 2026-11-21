"""Round-trip checks for Export A (step 4.5).

1. austin_roundtrip: Austin raw row -> Austin adapter -> Project -> Export A
   writer -> compared with the raw row, on the columns the model carries.
   Shows what the model + writer lose on real Austin data.
2. sa_readback: SA Projects -> Export A files -> Austin adapter -> Projects,
   compared with the SA originals. Type and status are compared with what the
   crosswalk says they should be.

Each compared value is classified:
  same          identical
  format        same value, different text (number format, line endings)
  time_dropped  same day; the time of day isn't kept (the model stores days)
  lost          the source had a value, the round trip has none
  added         the round trip has a value the source didn't
  different     anything else
Known, explained outcomes are listed in EXPECTED; anything else is unexpected.

Run:  uv run python -m noetic.exports.roundtrip
"""

from __future__ import annotations

import argparse
import csv
import io
import re
import tempfile
from collections import Counter, defaultdict
from pathlib import Path

from noetic import db, rawstore
from noetic.adapters.austin import projects as austin_adapter
from noetic.adapters.austin.opendata import DATASETS
from noetic.exports.austin import _plan_review_row, _site_plan_row
from noetic.exports.austin_crosswalk import PLAN_REVIEW, SITE_PLAN, austin_case, austin_status
from noetic.schema import Project

_STREET = ["street_number", "street_prefix", "street_direction", "street_name", "street_type",
           "unit_type", "unit"]
COLUMNS = {
    PLAN_REVIEW: ["sub_type", "work_class", "permit_number", "project_name",
                  "folder_description", "status_current", "applied_date", "issued_date",
                  "total_job_valuation", "footage", "location"],
    SITE_PLAN: ["sub_type", "work", "permit_number", "case_name", "description_of_work",
                "status", "application_start_date", "approval_date", "street", "zip_code",
                "latitude", "longitude", "proposed_bldg_sq_footage", "location"],
}
SA_FIELDS = ["name", "description", "submitted_date", "issued_date", "vested_date",
             "valuation", "area_sf", "longitude", "latitude", "address",
             "record_type", "work_type", "native_status"]

# (check, dataset, column, category) -> why it is acceptable
EXPECTED: dict[tuple[str, str, str, str], str] = {
    ("austin", PLAN_REVIEW, "total_job_valuation", "format"): "trailing .00 not kept",
    ("austin", SITE_PLAN, "latitude", "format"): "trailing zeros not kept",
    ("austin", SITE_PLAN, "longitude", "format"): "trailing zeros not kept",
    ("austin", SITE_PLAN, "application_start_date", "time_dropped"): "model stores days",
    ("austin", SITE_PLAN, "approval_date", "time_dropped"): "model stores days",
    ("austin", SITE_PLAN, "approval_date", "lost"):
        "approval before application, dropped by the adapter as a source error",
    ("austin", SITE_PLAN, "sub_type", "added"):
        "legacy rows with no sub-type take the case type ('Site Plan')",
    ("sa", PLAN_REVIEW, "address", "lost"):
        "Austin plan reviews have no address column; SA address is in crosswalk.csv",
    ("sa", SITE_PLAN, "address", "different"):
        "same street and zip; city written in Austin's style ('SAN ANTONIO')",
    ("sa", SITE_PLAN, "valuation", "lost"):
        "Austin site plans have no valuation column; SA value is in crosswalk.csv",
    **{("sa", d, f, "lost"): "exported in location; the Austin adapter drops points "
                             "outside the Austin area"
       for d in (PLAN_REVIEW, SITE_PLAN) for f in ("longitude", "latitude")},
    **{("sa", d, "vested_date", c): "Austin has no vesting column, so it reads back as the "
                                    "application date; SA value is in crosswalk.csv"
       for d in (PLAN_REVIEW, SITE_PLAN) for c in ("different", "added")},
}

_TS = re.compile(r"\d{4}-\d\d-\d\dT")
_NUMS = re.compile(r"-?\d+(?:\.\d+)?")


def _virtual(row: dict, col: str) -> str:
    """Columns compared as one value: footage (new + remodel) and the street line."""
    if col == "footage":
        sf = sum(float(row.get(c) or 0) for c in ("total_new_add_footage",
                                                   "remodel_repair_footage"))
        return str(sf) if sf else ""
    if col == "street":
        return " ".join(row[c] for c in _STREET if row.get(c))
    return row.get(col) or ""


def classify(src, back) -> str:
    a = "" if src is None else str(src)
    b = "" if back is None else str(back)
    if a == b:
        return "same"
    if not b:
        return "lost"
    if not a:
        return "added"
    if _TS.match(a) and _TS.match(b) and a[:10] == b[:10]:
        return "time_dropped"
    if [float(x) for x in _NUMS.findall(a)] == [float(x) for x in _NUMS.findall(b)] and \
            _NUMS.sub("", a) == _NUMS.sub("", b):
        return "format"
    if a.replace("\r\n", "\n").strip() == b.replace("\r\n", "\n").strip():
        return "format"
    return "different"


def austin_roundtrip(con, root: Path = rawstore.DEFAULT_ROOT
                     ) -> tuple[dict, dict, Counter]:
    """-> ({(dataset, column): Counter(category)}, {key: examples}, skipped)."""
    projs = {p.native_id: p for p in db.load(con, Project, "city = 'austin'")}
    result, examples, skipped = defaultdict(Counter), defaultdict(list), Counter()
    writer = {PLAN_REVIEW: _plan_review_row, SITE_PLAN: _site_plan_row}
    for name, (dsid, _) in DATASETS.items():
        groups = defaultdict(list)
        for _, sha in austin_adapter.pages(dsid, root):
            text = rawstore.open_raw(sha, root).decode("utf-8")
            for row in csv.DictReader(io.StringIO(text, newline="")):
                groups[row["permit_number"].strip()].append(row)
        for number, rows in groups.items():
            if not number or len(rows) > 1:
                skipped[f"{name}: merged or no case number"] += 1
                continue
            p = projs.get(number)
            if p is None:
                skipped[f"{name}: no project"] += 1
                continue
            back = writer[name](p, {"sub_type": p.record_type, "work_class": p.work_type},
                                p.native_status)
            for col in COLUMNS[name]:
                cat = classify(_virtual(rows[0], col), _virtual(back, col))
                result[(name, col)][cat] += 1
                if cat != "same" and len(examples[(name, col, cat)]) < 3:
                    examples[(name, col, cat)].append(
                        (number, _virtual(rows[0], col)[:60], _virtual(back, col)[:60]))
    return result, examples, skipped


def sa_readback(con, export_dir: Path) -> tuple[dict, dict, Counter]:
    """-> ({(dataset, field): Counter(category)}, {key: examples}, adapter warnings)."""
    sa = {p.native_id: p for p in db.load(con, Project, "city = 'san_antonio' AND "
                                       "record_type = 'Commercial Project Application'")}
    result, examples, warnings = defaultdict(Counter), defaultdict(list), Counter()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        for name, (dsid, _) in DATASETS.items():
            rawstore.store((export_dir / f"{name}.csv").read_bytes(), origin="export_a",
                           source="export_a", city="san_antonio",
                           native_id=f"{dsid}/rows/0", root=root)
            back, errors, warn = austin_adapter.parse(name, root)
            warnings.update({f"{name}: {k}": v for k, v in warn.items()})
            warnings.update({f"{name}: error": len(errors)} if errors else {})
            for b in back:
                s = sa[b.native_id]
                case = austin_case(s.work_type, s.name)
                want = s.model_copy(update={
                    "record_type": case["sub_type"], "work_type": case["work_class"],
                    "native_status": (austin_status(s.native_status, name) or [None])[0]})
                for f in SA_FIELDS:
                    cat = classify(getattr(want, f), getattr(b, f))
                    result[(name, f)][cat] += 1
                    if cat != "same" and len(examples[(name, f, cat)]) < 3:
                        examples[(name, f, cat)].append(
                            (b.native_id, str(getattr(want, f))[:60], str(getattr(b, f))[:60]))
    return result, examples, warnings


def report(check: str, result: dict, examples: dict) -> int:
    """Print per-column outcomes; return the number of unexpected non-same values."""
    unexpected = 0
    print(f"== {check}")
    for (dataset, col), counts in sorted(result.items()):
        line = ", ".join(f"{k} {v}" for k, v in counts.most_common())
        print(f"  {dataset:18} {col:24} {line}")
        for cat, n in counts.items():
            if cat == "same":
                continue
            why = EXPECTED.get((check, dataset, col, cat))
            if why:
                print(f"      {cat}: expected, {why}")
            else:
                unexpected += n
                print(f"      {cat}: UNEXPECTED, e.g. {examples[(dataset, col, cat)]}")
    return unexpected


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Export A round-trip checks")
    ap.add_argument("--export", type=Path, default=Path("out/export_a/san_antonio"))
    ap.add_argument("--db", default="noetic.duckdb")
    a = ap.parse_args(argv)
    con = db.connect(a.db)
    r1, ex1, skipped = austin_roundtrip(con)
    r2, ex2, warnings = sa_readback(con, a.export)
    con.close()
    bad = report("austin", r1, ex1) + report("sa", r2, ex2)
    print("austin rows not compared:", dict(skipped))
    print("Austin adapter warnings reading the SA export:", dict(warnings) or "none")
    print("unexpected values:", bad)
    return 1 if bad else 0


if __name__ == "__main__":
    raise SystemExit(main())
