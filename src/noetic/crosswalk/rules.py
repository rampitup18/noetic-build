"""San Antonio -> Austin rule crosswalk for the code sections SA reviewers cite.

Relations, from strongest to weakest (confidence in brackets):
  same_section           same model code, same edition in both cities: same section [high]
  statewide_standard     TAS / ADA apply in both cities regardless of city adoption [high]
  edition_differs        same model code, different editions: same number, check the
                         Austin edition's wording [medium]
  different_code_family  SA uses the ICC code, Austin the IAPMO one (IPC->UPC, IMC->UMC):
                         same subject, different numbering; no section given [low]
  local_topic            SA local rule (UDC, City Code, Chapter 10 amendments) -> Austin's
                         local code on the same review topic; section not yet sourced [low]
  unmapped               no Austin counterpart in a stored source (e.g. SA Information
                         Bulletins, a code Austin doesn't adopt) [none]
Austin LDC section numbers aren't assigned here: the code library that hosts the LDC
reserves AI use, so they should come from Noetic's own cited-section list.

Run (after noetic.crosswalk.inventory):
  uv run python -m noetic.crosswalk.rules --out out/crosswalk
"""

from __future__ import annotations

import argparse
import csv
from collections import Counter
from pathlib import Path

from noetic import db
from noetic.crosswalk.citations import MODEL_CODES, rank, send_back_reasons
from noetic.crosswalk.inventory import adopted
from noetic.schema import Regulation

FAMILY = {"IPC": "UPC", "IMC": "UMC"}  # Austin adopts the Uniform codes (its codes page)
STATEWIDE = {"TAS", "ADA"}
LOCAL_TO_AUSTIN = {"UDC": "LDC", "SA City Code": "LDC", "SA Chapter 10 amendments": "LDC"}
CONFIDENCE = {"same_section": "high", "statewide_standard": "high", "edition_differs": "medium",
              "different_code_family": "low", "local_topic": "low", "unmapped": "none"}
COLUMNS = ["sa_code", "sa_edition", "sa_section", "projects_citing", "top_discipline",
           "relation", "confidence", "austin_code", "austin_edition", "austin_section", "basis"]


def _topic(discipline: str) -> str:
    return discipline.split(" - ", 1)[-1]


def map_citation(code: str, section: str | None, sa: dict, austin: dict,
                 discipline: str) -> dict:
    """One SA code (+ section) -> its Austin counterpart and why."""
    sa_ed = sa.get(code)
    row = {"sa_code": code, "sa_edition": sa_ed, "sa_section": section,
           "austin_code": None, "austin_edition": None, "austin_section": None}
    if code in STATEWIDE:
        rel, basis = "statewide_standard", "state/federal accessibility standard"
        row |= {"austin_code": code, "austin_section": section}
    elif code in FAMILY:
        alt = FAMILY[code]
        rel = "different_code_family" if alt in austin else "unmapped"
        basis = f"Austin adopts {alt}, not {code}: same subject, different numbering"
        row |= {"austin_code": alt, "austin_edition": austin.get(alt)} if alt in austin else {}
    elif code in MODEL_CODES:
        if code in austin:
            same = sa_ed is not None and sa_ed == austin[code]
            rel = "same_section" if same else "edition_differs"
            basis = (f"same code and edition ({sa_ed})" if same
                     else f"SA {sa_ed or 'edition unknown'}, Austin {austin[code]}")
            row |= {"austin_code": code, "austin_edition": austin[code],
                    "austin_section": section}
        else:
            rel, basis = "unmapped", f"Austin adopts no {code}"
    elif code in LOCAL_TO_AUSTIN and LOCAL_TO_AUSTIN[code] in austin:
        rel = "local_topic"
        basis = f"same review topic ({_topic(discipline)}); Austin section not yet sourced"
        row |= {"austin_code": LOCAL_TO_AUSTIN[code]}
    else:
        rel, basis = "unmapped", "SA-only document; no Austin counterpart in stored sources"
    return row | {"relation": rel, "confidence": CONFIDENCE[rel], "basis": basis,
                  "top_discipline": discipline}


def crosswalk(con) -> list[dict]:
    regs = db.load(con, Regulation)
    sa, austin = adopted(regs, "san_antonio"), adopted(regs, "austin")
    projects, by_disc, cites = rank(send_back_reasons(con))
    rows = []
    for key, ps in sorted(projects.items(), key=lambda kv: (-len(kv[1]), kv[0])):
        c = cites[key]
        top = max(by_disc, key=lambda d: (len(by_disc[d].get(key, ())), d))
        rows.append(map_citation(c.code, c.section, sa, austin, top)
                    | {"projects_citing": len(ps)})
    return rows


def check(rows: list[dict], regs: list[Regulation]) -> list[str]:
    """Every mapped Austin code+edition and every SA code must be in the stored inventory."""
    sa, austin = adopted(regs, "san_antonio"), adopted(regs, "austin")
    problems = []
    for r in rows:
        if r["sa_code"] not in sa and r["sa_code"] not in STATEWIDE:
            problems.append(f"SA {r['sa_code']} not in inventory")
        a = r["austin_code"]
        if a and a not in STATEWIDE and (a not in austin or austin[a] != r["austin_edition"]):
            problems.append(f"Austin {a} {r['austin_edition']} not in inventory")
    return sorted(set(problems))


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="SA -> Austin rule crosswalk")
    ap.add_argument("--out", type=Path, default=Path("out/crosswalk"))
    a = ap.parse_args()
    con = db.connect()
    rows = crosswalk(con)
    problems = check(rows, db.load(con, Regulation))
    con.close()
    a.out.mkdir(parents=True, exist_ok=True)
    with (a.out / "crosswalk.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, COLUMNS)
        w.writeheader()
        w.writerows(rows)
    by_conf, cited = Counter(), Counter()
    for r in rows:
        by_conf[r["confidence"]] += 1
        cited[r["confidence"]] += r["projects_citing"]
    print(f"{len(rows)} cited SA codes/sections -> {a.out / 'crosswalk.csv'}")
    print("sections by confidence:", dict(by_conf))
    print("project-citations by confidence:", dict(cited))
    for r in rows[:15]:
        print(f"  {r['projects_citing']:3}  {r['sa_code']} {r['sa_section'] or ''}"
              f"  -> {r['relation']} ({r['confidence']})  {r['austin_code'] or ''} "
              f"{r['austin_edition'] or ''} {r['austin_section'] or ''}  [{r['basis']}]")
    print("inventory check:", problems or "every mapping is in the stored inventory")
    raise SystemExit(1 if problems else 0)
