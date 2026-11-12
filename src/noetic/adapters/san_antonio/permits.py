"""San Antonio permit CSVs (Open Data SA) -> Projects.

All three files share one column layout, so one parser handles them; the
differences (hidden UTF-8 marker, "NULL" text, M/D/YYYY vs YYYY-MM-DD) are
handled by the schema's cleaned types, and coordinates are checked per row.

A permit number appears once per attached trade permit (electrical, plumbing,
...), so rows are grouped by PERMIT # into one Project. The main row is the
earliest commercial-type row; empty fields fall back to the other rows.

Run:  uv run python -m noetic.adapters.san_antonio.permits
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter, defaultdict
from datetime import date
from pathlib import Path

from pydantic import ValidationError

from noetic import db, rawstore
from noetic.schema import Project, SourceRef, clean_date, make_id, to_lonlat

CITY = "san_antonio"
STATE_PLANE_EPSG = 2278  # NAD83 Texas South Central, US feet

# Open Data SA resource ids (dataset building-permits)
FILES = {
    "permits_issued_2020_2024": "building-permits/c22b1ef2-dcf8-4d77-be1a-ee3638092aab",
    "permits_issued": "building-permits/c21106f9-3ef5-4f3a-8604-f992b4db7512",
    "applications_submitted": "building-permits/fbb7202e-c6c1-475b-849e-c5c2cfb65833",
}

_COMMERCIAL_TYPE = re.compile(r"^(Comm |Commercial |Minor Commercial )")
_NULLS = {"", "NULL"}


# Plausible area around San Antonio / Bexar County; anything outside is a data error.
_LON_RANGE, _LAT_RANGE = (-99.5, -97.5), (28.5, 30.2)


def _in_area(lon: float, lat: float) -> bool:
    return _LON_RANGE[0] <= lon <= _LON_RANGE[1] and _LAT_RANGE[0] <= lat <= _LAT_RANGE[1]


def _lonlat(x: str, y: str) -> tuple[float | None, float | None, str | None]:
    """Row coordinates -> (lon, lat, warning). Handles state plane (2020-2024 file),
    swapped X/Y, and drops values that can't be placed near San Antonio."""
    if x.strip() in _NULLS or y.strip() in _NULLS:
        return None, None, None
    fx, fy = float(x), float(y)
    if fx == 0 or fy == 0:
        return None, None, None
    if abs(fx) > 180 and abs(fy) > 180:
        fx, fy = to_lonlat(fx, fy, STATE_PLANE_EPSG)
    if _in_area(fx, fy):
        return fx, fy, None
    if _in_area(fy, fx):
        return fy, fx, "coords_swapped"
    return None, None, "coords_dropped"


def _first(rows: list[dict], col: str) -> str | None:
    for r in rows:
        v = r[col].strip()
        if v not in _NULLS:
            return v
    return None


def _to_project(native_id: str, group: list[tuple[int, dict]], sha: str,
                warn: list[str]) -> Project:
    dated = [(i, r, clean_date(r["DATE SUBMITTED"]), clean_date(r["DATE ISSUED"]))
             for i, r in group]
    # main row: earliest commercial-type row (by real date, not text), then file order
    commercial = [g for g in dated if _COMMERCIAL_TYPE.match(g[1]["PERMIT TYPE"])]
    main = min(commercial or dated, key=lambda g: (g[2] or date.max, g[0]))
    ordered = [main] + [g for g in dated if g is not main]
    rows = [g[1] for g in ordered]

    lon = lat = None
    for r in rows:
        lon, lat, w = _lonlat(r["X_COORD"], r["Y_COORD"])
        if w:
            warn.append(w)
        if lon is not None:
            break

    submitted = next((g[2] for g in ordered if g[2]), None)
    # an issued date before the submission is a source error: skip it, take the next one
    issued_all = [g[3] for g in ordered if g[3]]
    issued = next((d for d in issued_all if not submitted or d >= submitted), None)
    if issued_all and issued is None:
        warn.append("issued_before_submitted")

    # vested under the rules in effect at the first application (TX LGC Ch. 245);
    # default to the earliest submission in the group, refined later from Related Records
    earliest = min((g[2] for g in ordered if g[2]), default=None)

    return Project(
        id=make_id(CITY, native_id),
        city=CITY,
        native_id=native_id,
        record_type=main[1]["PERMIT TYPE"],
        name=_first(rows, "PROJECT NAME"),
        work_type=_first(rows, "WORK TYPE"),
        address=_first(rows, "ADDRESS"),
        longitude=lon,
        latitude=lat,
        submitted_date=submitted,
        issued_date=issued,
        valuation=_first(rows, "DECLARED VALUATION"),
        area_sf=_first(rows, "AREA (SF)"),
        vested_date=earliest,
        sources=[SourceRef(sha256=sha, row=i) for i, _ in group],
    )


def parse(sha: str, root: Path = rawstore.DEFAULT_ROOT
          ) -> tuple[list[Project], list[dict], Counter]:
    """Parse one permits CSV from the raw store. Returns (projects, errors, warnings).
    Only commercial records (PERMIT # starting COM-) are kept. Projects that fail
    validation are reported in errors, never silently dropped; values corrected
    or dropped (swapped coords, bad issued dates) are counted in warnings."""
    text = rawstore.open_raw(sha, root).decode("utf-8-sig")
    groups: dict[str, list[tuple[int, dict]]] = defaultdict(list)
    for i, row in enumerate(csv.DictReader(io.StringIO(text, newline="")), start=1):
        pid = row["PERMIT #"].strip()
        if pid.startswith("COM-"):
            groups[pid].append((i, row))

    projects, errors, warnings = [], [], Counter()
    for pid, group in groups.items():
        warn: list[str] = []
        try:
            projects.append(_to_project(pid, group, sha, warn))
            warnings.update(set(warn))  # count projects, not rows
        except (ValidationError, ValueError) as e:
            errors.append({"native_id": pid, "rows": [i for i, _ in group][:5],
                           "error": str(e).splitlines()[0:3]})
    return projects, errors, warnings


def run(db_path: str | Path = "noetic.duckdb", root: Path = rawstore.DEFAULT_ROOT) -> None:
    con = db.connect(db_path)
    for name, native_id in FILES.items():
        sha = rawstore.latest(native_id, root)
        if sha is None:
            print(f"{name}: not in raw store; run the opendata adapter first")
            continue
        projects, errors, warnings = parse(sha, root)
        db.save(con, projects)
        with_coords = sum(p.longitude is not None for p in projects)
        print(f"{name}: {len(projects)} projects saved, {with_coords} with coordinates, "
              f"{len(errors)} errors, warnings {dict(warnings)}")
        for e in errors[:5]:
            print("   ", e)
    con.close()


if __name__ == "__main__":
    run()
