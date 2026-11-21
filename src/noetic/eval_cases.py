"""Eval cases for the records requests (Step 7): pick them, then take in what arrives.

select: the cases to request, from Export B's eval split only, so the primary
  labels they bring can never have been trained on. Cases with 2+ technical
  send-back rounds first (more reviewer comments to bring back), complete ones
  (issued, closed, pending issuance) ahead of in-progress ones; then the
  most-reviewed (more disciplines sent back, more specific reasons, more rounds).
  At least MIN_PER_TRACK from each main review track, one case per site group.
  Writes data/eval_cases.csv: a fixed record once requests are sent, and Export B
  checks that no listed case ever lands in train.

ingest: stores a delivered folder in the raw store. Each file is matched to a
  requested case by the permit number in its path; files that match none are
  stored as unmatched. Reports what arrived per case and which cases are missing.
  Re-running on the same folder stores nothing twice.

What to request per case: the plan set for every submission, the Plan Room
issue / comment report for every review round (with applicant responses), and
the approved set.

Run:
  uv run python -m noetic.eval_cases select
  uv run python -m noetic.eval_cases ingest path/to/delivery --request SA-2026-0412
"""

from __future__ import annotations

import argparse
import csv
import json
import mimetypes
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from noetic import db, rawstore
from noetic.adapters.san_antonio.buildsa import SEARCH_URL
from noetic.adapters.san_antonio.cases import track
from noetic.exports.austin_crosswalk import austin_case

CITY = "san_antonio"
CASES_CSV = Path("data/eval_cases.csv")
EXAMPLES = Path("out/export_b/san_antonio/examples.jsonl")
MAIN, ALTERNATES, MIN_PER_TRACK = 40, 10, 3
MAIN_TRACKS = ["Complex Plans", "Minor Plans", "Site Work", "Minor Structures"]
COMPLETE = {"Issued", "Closed", "Pending Issuance"}
_PERMIT = re.compile(r"COM-PRJ-APP\d{2}-\d{8}")
COLUMNS = ["priority", "role", "permit_number", "name", "track", "record_status", "complete",
           "austin_case", "case_confidence", "tech_send_back_rounds", "disciplines_sent_back",
           "specific_reasons", "max_round", "submitted_date", "group", "buildsa_link",
           "selected_on"]


def candidates(examples: list[dict], con) -> list[dict]:
    """Eval-split projects with at least one technical send-back, best first."""
    agg = defaultdict(lambda: {"tech": 0, "disc": set(), "specific": 0, "max_round": 0})
    for e in examples:
        if e["split"] != "eval":
            continue
        a, i = agg[e["permit_number"]], e["input"]
        a.update(name=i["name"], group=e["group"], submitted_date=i["submitted_date"])
        a["max_round"] = max(a["max_round"], i["round"])
        a["specific"] += e["label"]["tier"] == "secondary"
        if e["label"]["sent_back"] and i["review_phase"] == "Technical Review":
            a["tech"] += 1
            a["disc"].add(i["discipline"])
    info = {n: (s, w) for n, s, w in con.execute(
        "SELECT native_id, native_status, work_type FROM projects WHERE city = ?", [CITY]
    ).fetchall()}
    rows = []
    for permit, a in agg.items():
        if not a["tech"]:
            continue
        status, work_type = info[permit]
        case = austin_case(work_type, a["name"]) or {}
        rows.append({
            "permit_number": permit, "name": a["name"], "track": track(a["name"]),
            "record_status": status, "complete": status in COMPLETE,
            "austin_case": case.get("sub_type"), "case_confidence": case.get("confidence"),
            "tech_send_back_rounds": a["tech"],
            "disciplines_sent_back": "; ".join(sorted(a["disc"])),
            "specific_reasons": a["specific"], "max_round": a["max_round"],
            "submitted_date": a["submitted_date"], "group": a["group"],
            "buildsa_link": SEARCH_URL.format(permit)})
    rows.sort(key=lambda r: (_tier(r), -len(r["disciplines_sent_back"].split("; ")),
                             -r["specific_reasons"], -r["tech_send_back_rounds"],
                             r["permit_number"]))
    return rows


def _tier(r: dict) -> int:
    """0 complete and multi-round, 1 in progress but multi-round (its finished rounds
    already have final comment reports), 2 a single send-back round (few comments)."""
    if r["tech_send_back_rounds"] < 2:
        return 2
    return 0 if r["complete"] else 1


def select(rows: list[dict], main: int = MAIN, alternates: int = ALTERNATES,
           min_per_track: int = MIN_PER_TRACK) -> list[dict]:
    """Track minimums first, then best overall; one case per site group."""
    picked, groups = [], set()

    def take(r):
        if r["group"] not in groups and len(picked) < main + alternates:
            picked.append(r)
            groups.add(r["group"])

    for t in MAIN_TRACKS:
        for r in [r for r in rows if r["track"] == t][:min_per_track]:
            take(r)
    for r in rows:
        take(r)
    picked[:main] = sorted(picked[:main], key=rows.index)  # main list in rank order
    today = str(date.today())
    return [r | {"priority": n, "role": "main" if n <= main else "alternate",
                 "selected_on": today} for n, r in enumerate(picked, 1)]


def write_cases(cases: list[dict], path: Path = CASES_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", newline="") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        w.writerows(cases)


def requested(path: Path = CASES_CSV) -> set[str]:
    if not path.exists():
        return set()
    with path.open(newline="") as f:
        return {r["permit_number"] for r in csv.DictReader(f)}


def ingest(folder: Path, request_id: str, cases_path: Path = CASES_CSV,
           root: Path = rawstore.DEFAULT_ROOT) -> dict:
    """Store every file under folder; report files per case, missing cases, unmatched."""
    with cases_path.open(newline="") as f:
        cases = {r["permit_number"]: r["role"] for r in csv.DictReader(f)}
    per_case, unmatched, new, already = defaultdict(Counter), [], 0, 0
    for path in sorted(p for p in folder.rglob("*") if p.is_file()
                       and not p.name.startswith(".")):
        rel = path.relative_to(folder).as_posix()
        matches = set(_PERMIT.findall(rel)) & set(cases)
        permit = matches.pop() if len(matches) == 1 else None
        native_id = f"records_request/{permit or 'unmatched'}/{rel}"
        data = path.read_bytes()
        if rawstore.latest(native_id, root) == rawstore.sha256_bytes(data):
            already += 1
        else:
            rawstore.store(data, origin=f"records_request:{request_id}/{rel}",
                           source="records_request", city=CITY, native_id=native_id,
                           content_type=mimetypes.guess_type(path.name)[0], root=root)
            new += 1
        if permit:
            per_case[permit][path.suffix.lower() or "(none)"] += 1
        else:
            unmatched.append(rel)
    return {"request": request_id, "new_files": new, "already_stored": already,
            "files_per_case": {p: dict(c) for p, c in sorted(per_case.items())},
            "main_cases_missing": sorted(p for p, role in cases.items()
                                         if role == "main" and p not in per_case),
            "unmatched_files": unmatched}


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Eval cases for the records requests")
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("select")
    s.add_argument("--examples", type=Path, default=EXAMPLES)
    s.add_argument("--out", type=Path, default=CASES_CSV)
    s.add_argument("--db", default="noetic.duckdb")
    s.add_argument("--force", action="store_true",
                   help="replace an existing list (only before any request is sent)")
    i = sub.add_parser("ingest")
    i.add_argument("folder", type=Path)
    i.add_argument("--request", required=True, help="records request id, e.g. SA-2026-0412")
    a = ap.parse_args(argv)
    if a.cmd == "select":
        if a.out.exists() and not a.force:
            raise SystemExit(f"{a.out} exists: it is the record of what was requested. "
                             "Use --force only if no request has been sent yet.")
        examples = [json.loads(line) for line in a.examples.open()]
        con = db.connect(a.db)
        cases = select(candidates(examples, con))
        con.close()
        write_cases(cases, a.out)
        main_cases = [c for c in cases if c["role"] == "main"]
        print(f"{len(main_cases)} main + {len(cases) - len(main_cases)} alternates -> {a.out}")
        print("complete (main):", sum(c["complete"] for c in main_cases))
        print("tracks (main):", dict(Counter(c["track"] for c in main_cases)))
        print("austin case (main):", dict(Counter(c["austin_case"] for c in main_cases)))
    else:
        print(json.dumps(ingest(a.folder, a.request), indent=2))


if __name__ == "__main__":
    main()
