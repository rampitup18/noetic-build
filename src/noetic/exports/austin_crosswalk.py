"""San Antonio -> Austin crosswalk for Export A (the case layer).

Maps what an SA Commercial Project Application says about itself (the permit
types ticked on the application, its review track, its Record Status) to the
Austin case it corresponds to: the Austin dataset (building Plan Review or
Site Plan), Austin's sub-type and work class, and Austin's status.

Every rule carries a confidence:
  high    same meaning in both cities
  medium  same kind of work or stage; Austin splits or names it differently
  low     closest Austin value, a stand-in (e.g. a new building of unknown use)
Inputs with no rule come back as None and are reported, never guessed.
Targets are Austin's own values; check_targets() confirms each one occurs in
Austin's published data.

Run (report over all SA applications):
  uv run python -m noetic.exports.austin_crosswalk
"""

from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass

from noetic import db
from noetic.adapters.san_antonio.cases import track

PLAN_REVIEW, SITE_PLAN = "plan_review_cases", "site_plan_cases"


@dataclass(frozen=True)
class Rule:
    dataset: str
    sub_type: str
    work_class: str | None
    confidence: str


# A new building's Austin sub-type depends on its use, which the SA form doesn't
# ask; the review track is the only hint.
NEW_BUILDING = {
    "SCH": ("C- 326 Schools & Other Educational Bldgs", "medium"),
    "AFF": ("C- 105 Five or More Family Bldgs", "medium"),  # affordable housing
    None: ("C- 328 Commercial Other Nonresident Bldg", "low"),  # Austin's catch-all
}

_STRUCTURE = Rule(PLAN_REVIEW, "C- 329 Com Structures Other Than Bldg", "New", "high")
_SITE = Rule(SITE_PLAN, "Site Plan Administrative",
             "Bldg/Prkg,Clring,Cut/Fill,Spoil Disposal", "medium")

# SA "COMMERCIAL PERMIT TYPE" answers in priority order: the first one ticked
# decides the Austin case. Building work, then site work, then minor structures.
WORK: dict[str, Rule | str] = {
    "Complete New Building": "new building",
    "Building Shell": "new building",
    "Building Foundation": "new building",
    "Addition": Rule(PLAN_REVIEW, "C- 437 Addn, Alter, Convn-NonRes", "Addition", "high"),
    "Remodel": Rule(PLAN_REVIEW, "C-1000 Commercial Remodel", "Remodel", "high"),
    "First Time Interior Finish Out": Rule(PLAN_REVIEW, "C-1001 Commercial Finish Out",
                                           "Remodel", "high"),
    "Sitework (standalone)": _SITE,
    "Pad Site": _SITE,
    "Street Improvement (widening turn lanes median cuts signalization etc.)":
        Rule(SITE_PLAN, "Site Plan Administrative", "Street/Drainage", "high"),
    "Alteration to Drive-Thru/Drive Aisles/Parking Lots":
        Rule(SITE_PLAN, "Site Plan Administrative Small Project", "Building/Parking", "medium"),
    "Swimming Pool": _STRUCTURE,
    "Shade Structures": _STRUCTURE,
    "Commercial Fence": _STRUCTURE,
    "Retaining Walls": _STRUCTURE,
    "Miscellaneous Non-Occupancy Structure": _STRUCTURE,
    "Monuments for Signage": _STRUCTURE,
    "Communication Equipment Antennas Towers including small cell": _STRUCTURE,
}
_SHELL_WORK = {"Building Shell": "Shell"}

# SA Record Status -> (Austin Plan Review status, Austin Site Plan status, confidence)
STATUS = {
    "Issued": ("Approved", "Approved and Released", "high"),
    "Approved": ("Approved", "Approved", "high"),
    "Under Review": ("In Review", "In Review", "high"),
    "Additional Info Required": ("Awaiting Update", "Awaiting Update", "high"),
    "Expired": ("Expired", "Expired", "high"),
    "Withdrawn": ("Withdrawn", "Withdrawn", "high"),
    "Pending Issuance": ("Approved", "Approved", "medium"),  # reviews passed, not issued
    "About to Expire": ("Approved", "Approved and Released", "medium"),  # issued, still live
    "Closed": ("Approved", "Closed", "medium"),  # Austin plan reviews don't close
    "Partial": ("Approved", "Approved", "low"),  # one phase permitted
    "Fees Due": ("Pending", "Pending", "low"),
}


def austin_case(work_type: str | None, name: str | None) -> dict | None:
    """SA ticked permit types ("; "-joined) + project name -> Austin case, or None."""
    ticked = set((work_type or "").split("; ")) & set(WORK)
    if not ticked:
        return None
    first = next(w for w in WORK if w in ticked)
    rule = WORK[first]
    if rule == "new building":
        sub_type, conf = NEW_BUILDING.get(track(name), NEW_BUILDING[None])
        conf = "low" if first == "Building Foundation" else conf
        rule = Rule(PLAN_REVIEW, sub_type, _SHELL_WORK.get(first, "New"), conf)
    elif first == "Remodel" and "First Time Interior Finish Out" in ticked:
        rule = Rule(PLAN_REVIEW, "C-1002 Commercial Remodel & Finish Out", "Remodel", "high")
    elif first == "Addition" and "Remodel" in ticked:
        rule = Rule(PLAN_REVIEW, rule.sub_type, "Addition and Remodel", "high")
    return asdict(rule) | {
        "decided_by": first,
        # Austin reviews a building and its site work as two cases
        "also_site_plan": rule.dataset == PLAN_REVIEW and "Sitework (standalone)" in ticked,
    }


def austin_status(sa_status: str | None, dataset: str) -> tuple[str, str] | None:
    """SA Record Status -> (Austin status for that dataset, confidence), or None."""
    if sa_status not in STATUS:
        return None
    pr, sp, conf = STATUS[sa_status]
    return (pr if dataset == PLAN_REVIEW else sp), conf


def check_targets(con) -> list[str]:
    """Crosswalk targets that never occur in Austin's published data (want: none)."""
    where = {PLAN_REVIEW: "record_type LIKE 'C-%'", SITE_PLAN: "record_type NOT LIKE 'C-%'"}

    def seen(dataset, col):
        return {r[0] for r in con.execute(
            f"SELECT DISTINCT {col} FROM projects WHERE city = 'austin' AND {where[dataset]}"
        ).fetchall()}

    rules = [r for r in WORK.values() if isinstance(r, Rule)]
    rules += [Rule(PLAN_REVIEW, s, w, "") for s, _ in NEW_BUILDING.values()
              for w in ("New", "Shell")]
    rules += [Rule(PLAN_REVIEW, "C-1002 Commercial Remodel & Finish Out", "Remodel", ""),
              Rule(PLAN_REVIEW, "C- 437 Addn, Alter, Convn-NonRes", "Addition and Remodel", "")]
    missing = []
    for r in rules:
        if r.sub_type not in seen(r.dataset, "record_type"):
            missing.append(f"{r.dataset} sub_type {r.sub_type!r}")
        if r.work_class not in seen(r.dataset, "work_type"):
            missing.append(f"{r.dataset} work_class {r.work_class!r}")
    for pr, sp, _ in STATUS.values():
        missing += [f"{d} status {s!r}" for d, s in ((PLAN_REVIEW, pr), (SITE_PLAN, sp))
                    if s not in seen(d, "native_status")]
    return sorted(set(missing))


def report(con) -> None:
    rows = con.execute("SELECT native_id, name, work_type, native_status FROM projects "
                       "WHERE city = 'san_antonio' AND record_type = "
                       "'Commercial Project Application'").fetchall()
    cases, conf, statuses, unmapped = Counter(), Counter(), Counter(), Counter()
    also_sp = 0
    for _, name, work_type, status in rows:
        c = austin_case(work_type, name)
        if c is None:
            unmapped[f"work: {work_type}"] += 1
            continue
        cases[(c["dataset"], c["sub_type"], c["work_class"])] += 1
        conf[c["confidence"]] += 1
        also_sp += c["also_site_plan"]
        s = austin_status(status, c["dataset"])
        if s is None:
            unmapped[f"status: {status}"] += 1
        else:
            statuses[(status, s[0], s[1])] += 1
    print(f"{len(rows)} SA applications")
    print("Austin cases:")
    for k, v in cases.most_common():
        print(f"  {v:5}  {k[0]:18} {k[1]:42} {k[2]}")
    print("case confidence:", dict(conf), f"| also need an Austin site plan: {also_sp}")
    print("statuses:")
    for k, v in statuses.most_common():
        print(f"  {v:5}  {k[0]!s:26} -> {k[1]:22} {k[2]}")
    print("unmapped:", dict(unmapped) or "none")
    print("targets missing from Austin data:", check_targets(con) or "none")


if __name__ == "__main__":
    c = db.connect()
    report(c)
    c.close()
