"""Austin open data case rows (Socrata CSV pages) -> Projects.

One Project per case number, from two datasets:
  plan_review_cases (n8ck-xkda): commercial building plan review, e.g. "2024-096102 PR"
  site_plan_cases   (mavg-96ck): site plans, e.g. "SP-2024-0123C"

Legacy rows (mostly 1999-2006) repeat a case number or have none. Repeats are
grouped like San Antonio's trade rows: the row with the latest status date is
the main row and every row is kept as a source. Rows with no case number are
skipped and counted. Values dropped as source errors are counted in warnings.

Run:  uv run python -m noetic.adapters.austin.projects
"""

from __future__ import annotations

import csv
import io
import re
from collections import Counter, defaultdict
from pathlib import Path

from pydantic import ValidationError

from noetic import db, rawstore
from noetic.adapters.austin.opendata import DATASETS
from noetic.schema import Project, SourceRef, make_id

CITY = "austin"

# Austin, Travis County and the ETJ; anything outside is a data error
_LON_RANGE, _LAT_RANGE = (-98.5, -97.0), (29.8, 30.9)
_POINT = re.compile(r"POINT \((\S+) (\S+)\)")


def _day(v: str) -> str | None:
    return v[:10] or None  # "2024-09-11T00:00:00.000" -> "2024-09-11"


def _lonlat(location: str) -> tuple[float | None, float | None, str | None]:
    m = _POINT.fullmatch(location.strip())
    if not m:
        return None, None, None
    lon, lat = float(m[1]), float(m[2])
    if _LON_RANGE[0] <= lon <= _LON_RANGE[1] and _LAT_RANGE[0] <= lat <= _LAT_RANGE[1]:
        return lon, lat, None
    return None, None, "coords_dropped"


def _area(r: dict) -> float | None:
    sf = sum(float(r[c] or 0) for c in ("total_new_add_footage", "remodel_repair_footage"))
    return sf or None


def _plan_review(r: dict) -> dict:
    return dict(record_type=r["sub_type"], name=r["project_name"], work_type=r["work_class"],
                description=r["folder_description"], submitted=r["applied_date"], issued=r["issued_date"],
                native_status=r["status_current"], valuation=r["total_job_valuation"],
                area_sf=_area(r), parcel=r["appraisal_id"])


def _site_plan(r: dict) -> dict:
    street = " ".join(r[c] for c in ("street_number", "street_prefix", "street_direction",
                                      "street_name", "street_type", "unit_type", "unit") if r[c])
    zip_code = f"TX {r['zip_code']}" if r["zip_code"] else ""
    address = ", ".join(x for x in (street, r["city"], zip_code) if x) if street else None
    return dict(record_type=r["sub_type"] or r["case_type"], name=r["case_name"],
                work_type=r["work"], description=r["description_of_work"], address=address, submitted=r["application_start_date"],
                issued=r["approval_date"], native_status=r["status"],
                area_sf=r["proposed_bldg_sq_footage"], parcel=r["tcad_id"],
                zoning=r["existing_zoning"])


MAPPERS = {"plan_review_cases": _plan_review, "site_plan_cases": _site_plan}


def pages(dataset_id: str, root: Path = rawstore.DEFAULT_ROOT) -> list[tuple[str, str]]:
    """(native_id, sha) of the latest download of each row page, in page order."""
    latest = {}
    for e in rawstore.iter_manifest(root):
        if e["sha256"] and (e["native_id"] or "").startswith(f"{dataset_id}/rows/"):
            latest[e["native_id"]] = e["sha256"]
    return sorted(latest.items(), key=lambda kv: int(kv[0].rsplit("/", 1)[1]))


def _to_project(number: str, group: list[tuple[str, int, dict]], mapper,
                warn: list[str]) -> Project:
    if len(group) > 1:
        warn.append("merged_duplicate_number")
    _, _, main = max(group, key=lambda g: (g[2]["status_date"], int(g[2]["folderrsn"] or 0)))
    f = mapper(main)
    lon, lat, w = _lonlat(main["location"])
    if w:
        warn.append(w)
    submitted, issued = _day(f.pop("submitted")), _day(f.pop("issued"))
    if submitted and issued and issued < submitted:
        warn.append("issued_before_submitted")
        issued = None
    return Project(
        id=make_id(CITY, number), city=CITY, native_id=number, **f,
        longitude=lon, latitude=lat, submitted_date=submitted, issued_date=issued,
        vested_date=submitted,  # TX LGC Ch. 245: first application; refine with related cases
        sources=[SourceRef(sha256=sha, row=i) for sha, i, _ in group],
    )


def parse(name: str, root: Path = rawstore.DEFAULT_ROOT
          ) -> tuple[list[Project], list[dict], Counter]:
    """All stored pages of one dataset -> (projects, errors, warnings)."""
    dsid, _ = DATASETS[name]
    groups: dict[str, list[tuple[str, int, dict]]] = defaultdict(list)
    warnings: Counter = Counter()
    for _, sha in pages(dsid, root):
        text = rawstore.open_raw(sha, root).decode("utf-8")
        for i, row in enumerate(csv.DictReader(io.StringIO(text, newline="")), start=1):
            number = row["permit_number"].strip()
            if number:
                groups[number].append((sha, i, row))
            else:
                warnings["skipped_no_case_number"] += 1

    projects, errors = [], []
    for number, group in groups.items():
        warn: list[str] = []
        try:
            projects.append(_to_project(number, group, MAPPERS[name], warn))
            warnings.update(set(warn))  # count projects, not rows
        except (ValidationError, ValueError) as e:
            errors.append({"native_id": number, "error": str(e).splitlines()[0:3]})
    return projects, errors, warnings


def run(db_path: str | Path = "noetic.duckdb", root: Path = rawstore.DEFAULT_ROOT) -> None:
    con = db.connect(db_path)
    for name in DATASETS:
        projects, errors, warnings = parse(name, root)
        if not projects and not errors:
            print(f"{name}: not in raw store; run noetic.adapters.austin.opendata first")
            continue
        db.save(con, projects)
        print(f"{name}: {len(projects)} projects saved, {len(errors)} errors, "
              f"warnings {dict(warnings)}")
        for e in errors[:5]:
            print("   ", e)
    con.close()


if __name__ == "__main__":
    run()
