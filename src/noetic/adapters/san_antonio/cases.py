"""Case selection: completed San Antonio projects that went through multiple
review rounds, ranked by similarity to a client's project.

Output is the candidate list for records requests / a partner firm (the 30-50
evaluation projects), and a set of comparable cases for a client.

Similarity uses what the public data has: the review track in the project name
("Site Work", "Complex Plans", ...), area, valuation, and distance. Each term is
a penalty; lower total = more similar. The track dominates: any same-track case
ranks above any other-track case. Ties go to cases with more sent-back
technical rounds (richer evaluation material).

Run:
  uv run python -m noetic.adapters.san_antonio.cases --permit COM-PRJ-APP26-39800001
  uv run python -m noetic.adapters.san_antonio.cases --track "Site Work" --area 40000 \
      --lon -98.49 --lat 29.42 --csv out/cases.csv
"""

from __future__ import annotations

import argparse
import csv
import math
import re
from dataclasses import asdict, dataclass
from pathlib import Path

from noetic import db
from noetic.schema import Project, make_id

CITY = "san_antonio"
TRACKS = ["Complex Plans", "Minor Plans", "Minor Structures", "Site Work", "SCH", "AFF"]
_TRACK = re.compile(r"(?:^|-|\s)(" + "|".join(map(re.escape, TRACKS)) + r")\b")


def track(name: str | None) -> str | None:
    """Review track from a BuildSA project name, e.g.
    "Phased-Complex Plans - Presa" -> "Complex Plans"; "SP-Site Work-..." -> "Site Work"."""
    m = _TRACK.search(name or "")
    return m.group(1) if m else None


@dataclass
class Target:
    track: str | None = None
    area_sf: float | None = None
    valuation: float | None = None
    longitude: float | None = None
    latitude: float | None = None
    exclude_id: str | None = None

    @classmethod
    def from_project(cls, p: Project) -> Target:
        return cls(track(p.name), p.area_sf, p.valuation, p.longitude, p.latitude, p.id)


def _km(lon1, lat1, lon2, lat2) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2)
    return 6371 * 2 * math.asin(math.sqrt(a))


MISSING = 0.5  # penalty when either side lacks a value: unknown, not a match
CAP = 2.0  # max penalty per numeric term (size/valuation ~7x apart, or 20+ km)
OTHER_TRACK = 10.0  # > 3 * CAP: a different track ranks below every same-track case


def _log_gap(a, b) -> float:
    if a and b and a > 0 and b > 0:
        return min(abs(math.log(a) - math.log(b)), CAP)
    return MISSING


def score(t: Target, c: dict) -> dict:
    parts = {
        "track": 0.0 if t.track and t.track == track(c["name"]) else OTHER_TRACK,
        "area": _log_gap(t.area_sf, c["area_sf"]),
        "valuation": _log_gap(t.valuation, c["valuation"]),
        "distance": (min(_km(t.longitude, t.latitude, c["longitude"], c["latitude"]) / 10, CAP)
                     if None not in (t.longitude, t.latitude, c["longitude"], c["latitude"])
                     else MISSING),
    }
    return {"score": round(sum(parts.values()), 3), **{f"d_{k}": round(v, 3) for k, v in parts.items()}}


_CANDIDATES = """
SELECT p.id, p.native_id, p.name, p.native_status, p.submitted_date, p.issued_date,
       p.area_sf, p.valuation, p.longitude, p.latitude,
       count(*) FILTER (WHERE c.discipline LIKE 'Technical Review%'
                        AND c.outcome = 'changes_required') AS sent_back_rounds,
       count(DISTINCT c.discipline) FILTER (WHERE c.discipline LIKE 'Technical Review%'
                        AND c.outcome = 'changes_required') AS sent_back_disciplines,
       (SELECT count(*) FROM findings f JOIN review_cycles fc ON fc.id = f.cycle_id
         WHERE f.project_id = p.id AND f.kind = 'note'
           AND fc.outcome = 'changes_required') AS public_reasons
FROM projects p JOIN review_cycles c ON c.project_id = p.id
WHERE p.city = ? AND (p.issued_date IS NOT NULL OR p.native_status IN ('Issued', 'Closed'))
GROUP BY ALL
HAVING sent_back_rounds >= ?
"""


def similar_cases(con, target: Target, *, min_rounds: int = 2, limit: int = 50) -> list[dict]:
    """Completed cases with >= min_rounds sent-back technical rounds, most similar first."""
    cur = con.execute(_CANDIDATES, [CITY, min_rounds])
    cols = [d[0] for d in cur.description]
    rows = [dict(zip(cols, r)) for r in cur.fetchall()]
    ranked = []
    for c in rows:
        if c["id"] == target.exclude_id:
            continue
        ranked.append({**c, "track": track(c["name"]), **score(target, c)})
    ranked.sort(key=lambda r: (r["score"], -r["sent_back_rounds"], r["native_id"]))
    return ranked[:limit]


COLUMNS = ["native_id", "name", "track", "native_status", "issued_date", "area_sf",
           "valuation", "sent_back_rounds", "sent_back_disciplines", "public_reasons",
           "score", "d_track", "d_area", "d_valuation", "d_distance"]


def main(argv: list[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Rank completed multi-round SA cases by similarity")
    ap.add_argument("--permit", help="client project already in the database")
    ap.add_argument("--track", choices=TRACKS)
    ap.add_argument("--area", type=float)
    ap.add_argument("--valuation", type=float)
    ap.add_argument("--lon", type=float)
    ap.add_argument("--lat", type=float)
    ap.add_argument("--min-rounds", type=int, default=2)
    ap.add_argument("--limit", type=int, default=50)
    ap.add_argument("--csv", type=Path, help="also write the list to this CSV")
    ap.add_argument("--db", default="noetic.duckdb")
    a = ap.parse_args(argv)

    con = db.connect(a.db)
    if a.permit:
        [p] = db.load(con, Project, "id = ?", [make_id(CITY, a.permit)]) or [None]
        if p is None:
            raise SystemExit(f"{a.permit} is not in the database")
        target = Target.from_project(p)
    else:
        target = Target(a.track, a.area, a.valuation, a.lon, a.lat)
    print("target:", asdict(target))

    rows = similar_cases(con, target, min_rounds=a.min_rounds, limit=a.limit)
    for r in rows[:15]:
        print(f"{r['score']:6.2f}  {r['native_id']}  {str(r['track']):16} "
              f"rounds={r['sent_back_rounds']:<3} disciplines={r['sent_back_disciplines']:<3} "
              f"reasons={r['public_reasons']:<3} {(r['name'] or '')[:50]}")
    print(f"{len(rows)} candidates")
    if a.csv:
        a.csv.parent.mkdir(parents=True, exist_ok=True)
        with a.csv.open("w", newline="") as f:
            w = csv.DictWriter(f, COLUMNS, extrasaction="ignore")
            w.writeheader()
            w.writerows(rows)
        print("wrote", a.csv)


if __name__ == "__main__":
    main()
