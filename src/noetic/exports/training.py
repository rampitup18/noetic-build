"""Export B: San Antonio review history as labeled examples with train/eval splits.

One example = one finished review round of one discipline on one project:
  input  what the applicant submitted (case fields, permit types, scope of work)
         plus which review it is (phase, discipline, round number)
  label  sent back or approved; the public reviewer reasons on a send-back
  tier   "secondary" when a send-back carries at least one specific reason, else
         "outcome" (a reason used on BOILERPLATE_PROJECTS+ projects is boilerplate);
         "primary" is reserved for sheet-level comments from the eval cases
Reviewer emails and phone numbers in reasons are replaced with placeholders.
Rounds still in review, or with an unmapped outcome, are excluded and counted.

Leakage rules:
- Inputs hold nothing written by the city: no status, issued date, reviewer,
  and dated staff notes are stripped from the scope of work.
- Splits are by time: eval = the latest HOLDOUT share of submissions.
- Related projects (same address, same location, or one names the other's
  permit number) form a group, and a group goes wholly to the split of its
  earliest submission, so no eval site has history in train.

Writes to <out>/: examples.jsonl, splits.csv, manifest.json (counts, cutoff,
leak checks and baseline, both run on the files as written).

Run:  uv run python -m noetic.exports.training --out out/export_b/san_antonio
"""

from __future__ import annotations

import argparse
import csv
import json
import re
from collections import Counter, defaultdict
from datetime import UTC, date, datetime
from pathlib import Path

from noetic import db
from noetic.adapters.san_antonio.cases import track
from noetic.eval_cases import requested
from noetic.schema import Finding, Project, ReviewCycle

CITY = "san_antonio"
HOLDOUT = 0.2  # latest 20% of submissions -> eval
FINISHED = {"approved", "changes_required"}

_PHASE = re.compile(r"^(Post Permit Completeness Review|Post Permit Review|"
                    r"Partial Permit Review|Completeness Review|Technical Review)\W*(.*)$")
# "**07/13/2026 - Separate Fence permit application required**dmendoza",
# "9/29/2026 - remodel permit ... issued for this suite. **lzavala**"
_STAFF_NOTE = re.compile(r"\*{0,2}[ \t]*\d{1,2}/\d{1,2}/\d{4}\s*-.*?(?:\*\*\w*\*{0,2}|$)",
                         re.S | re.M)
_PERMIT_REF = re.compile(r"\b[A-Z]{3}-[A-Z]{3}-[A-Z]{3}\d{2}-\d{8}\b")
# reviewer contact details in reason text: noise for a label, and personal data
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)*")  # also cut-off ones: "x@sanantonio."
_PHONE = re.compile(r"\(?\b\d{3}\)?[-.\s]\d{3}[-.\s]\d{4}\b")
# a reason given on this many projects is boilerplate ("see issues in Plan Room"):
# it says a send-back happened, not what was wrong
BOILERPLATE_PROJECTS = 10


def redact(text: str) -> str:
    return _PHONE.sub("[phone]", _EMAIL.sub("[email]", text))


def clean_scope(text: str | None) -> str | None:
    """Scope of work without staff notes the city added during review."""
    if not text:
        return text
    return _STAFF_NOTE.sub("", text).strip() or None


def _street(address: str | None) -> str | None:
    line = (address or "").partition(",")[0]
    return re.sub(r"\s+", " ", line).strip().upper() or None


def site_keys(p: Project) -> set[str]:
    """Keys that tie projects to one site: street line, ~10 m location, permit refs."""
    keys = {f"permit:{p.native_id}"}
    if _street(p.address):
        keys.add(f"street:{_street(p.address)}")
    if p.longitude is not None:
        keys.add(f"loc:{p.longitude:.4f},{p.latitude:.4f}")
    keys |= {f"permit:{n}" for n in _PERMIT_REF.findall(p.description or "")}
    return keys


def group_projects(projects: list[Project]) -> dict[str, str]:
    """project id -> group id (smallest permit number in the group), joined by shared keys."""
    parent = {p.id: p.id for p in projects}

    def find(x):
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    first_with_key: dict[str, str] = {}
    for p in projects:
        for k in site_keys(p):
            if k in first_with_key:
                parent[find(p.id)] = find(first_with_key[k])
            else:
                first_with_key[k] = p.id
    members = defaultdict(list)
    for p in projects:
        members[find(p.id)].append(p.native_id)
    name = {root: min(m) for root, m in members.items()}
    return {p.id: name[find(p.id)] for p in projects}


def assign_splits(projects: list[Project], holdout: float = HOLDOUT
                  ) -> tuple[dict[str, tuple[str, str]], date]:
    """project id -> (split, group). Cutoff = the (1 - holdout) quantile of submission
    dates; a group is eval only if its earliest submission is on/after the cutoff."""
    days = sorted(p.submitted_date for p in projects if p.submitted_date)
    cutoff = days[min(int(len(days) * (1 - holdout)), len(days) - 1)]
    group = group_projects(projects)
    earliest: dict[str, date] = {}
    for p in projects:
        d = p.submitted_date or date.min
        earliest[group[p.id]] = min(earliest.get(group[p.id], date.max), d)
    return {p.id: ("eval" if earliest[group[p.id]] >= cutoff else "train", group[p.id])
            for p in projects}, cutoff


def build_examples(con, holdout: float = HOLDOUT) -> tuple[list[dict], Counter, date, dict]:
    projects = db.load(con, Project, "city = ? AND record_type = ?",
                       [CITY, "Commercial Project Application"])
    split, cutoff = assign_splits(projects, holdout)
    by_id = {p.id: p for p in projects}
    ids = list(by_id)
    cycles = db.load(con, ReviewCycle, "project_id IN (SELECT unnest(?))", [ids])
    reasons = defaultdict(list)
    for f in db.load(con, Finding, "project_id IN (SELECT unnest(?)) AND kind = 'note'", [ids]):
        reasons[f.cycle_id].append(redact(f.text))
    sent_back_cycles = {c.id for c in cycles if c.outcome.value == "changes_required"}
    used_on = defaultdict(set)
    for cid, texts in reasons.items():
        if cid in sent_back_cycles:
            for t in texts:
                used_on[t.strip().lower()].add(cid.split("#", 1)[0])
    boilerplate = {t for t, ps in used_on.items() if len(ps) >= BOILERPLATE_PROJECTS}

    examples, excluded = [], Counter()
    for c in cycles:
        if c.outcome.value not in FINISHED:
            excluded[c.outcome.value] += 1
            continue
        p = by_id[c.project_id]
        m = _PHASE.match(c.discipline)
        sent_back = c.outcome.value == "changes_required"
        texts = sorted(reasons[c.id]) if sent_back else []
        examples.append({
            "example_id": c.id, "project_id": p.id, "permit_number": p.native_id,
            "split": split[p.id][0], "group": split[p.id][1],
            "input": {
                "name": p.name, "track": track(p.name), "permit_types": p.work_type,
                "scope_of_work": clean_scope(p.description), "address": p.address,
                "longitude": p.longitude, "latitude": p.latitude, "valuation": p.valuation,
                "area_sf": p.area_sf, "submitted_date": str(p.submitted_date),
                "vested_date": str(p.vested_date) if p.vested_date else None,
                "review_phase": m[1] if m else None,
                "discipline": (m[2] if m else c.discipline) or None,
                "round": c.cycle_number,
            },
            "label": {"sent_back": sent_back, "reasons": texts,
                      "tier": "secondary" if any(t.strip().lower() not in boilerplate
                                                 for t in texts) else "outcome"},
        })
    examples.sort(key=lambda e: e["example_id"])
    meta = {"projects": len(projects),
            "groups": len(set(g for _, g in split.values())),
            "largest_group": max(Counter(g for _, g in split.values()).values()),
            "scopes_with_staff_notes_stripped": sum(
                bool(p.description and _STAFF_NOTE.search(p.description)) for p in projects),
            "boilerplate_reason_texts": len(boilerplate),
            "send_backs_with_only_boilerplate": sum(
                bool(e["label"]["reasons"]) and e["label"]["tier"] == "outcome"
                for e in examples)}
    return examples, excluded, cutoff, meta


def leak_checks(examples: list[dict], cutoff: date,
                requested: set[str] = frozenset()) -> dict[str, list]:
    """Problems that would let eval answers leak into training (want: all empty).
    requested: permit numbers asked for in records requests; they must stay eval."""
    split_of_group = defaultdict(set)
    keys_by_split = defaultdict(set)
    out = defaultdict(list)
    for e in examples:
        i = e["input"]
        split_of_group[e["group"]].add(e["split"])
        street = _street(i["address"])
        loc = f"{i['longitude']:.4f},{i['latitude']:.4f}" if i["longitude"] is not None else None
        keys_by_split[e["split"]] |= {k for k in (street and f"street:{street}",
                                                   loc and f"loc:{loc}") if k}
        if e["split"] == "eval" and i["submitted_date"] < str(cutoff):
            out["eval_submitted_before_cutoff"].append(e["example_id"])
        if i["scope_of_work"] and _STAFF_NOTE.search(i["scope_of_work"]):
            out["staff_note_in_input"].append(e["example_id"])
    out["group_in_both_splits"] = sorted(g for g, s in split_of_group.items() if len(s) > 1)
    out["eval_site_seen_in_train"] = sorted(keys_by_split["eval"] & keys_by_split["train"])
    eval_permits = {e["permit_number"] for e in examples if e["split"] == "eval"}
    out["train_scope_names_eval_permit"] = sorted({
        e["permit_number"] for e in examples if e["split"] == "train"
        and set(_PERMIT_REF.findall(e["input"]["scope_of_work"] or "")) & eval_permits})
    for k in ("eval_submitted_before_cutoff", "staff_note_in_input"):
        out[k] = sorted(set(out[k]))
    out["requested_case_in_train"] = sorted(
        {e["permit_number"] for e in examples if e["split"] == "train"} & requested)
    return dict(out)


def shared_reasons(examples: list[dict], top: int = 5) -> dict:
    """Reason texts appearing in both splits. Expected for boilerplate; reported, not fatal."""
    seen = defaultdict(lambda: defaultdict(set))
    for e in examples:
        for t in e["label"]["reasons"]:
            seen[t.strip().lower()][e["split"]].add(e["project_id"])
    both = {t: s for t, s in seen.items() if len(s) == 2}
    return {"texts_in_both_splits": len(both), "distinct_texts": len(seen),
            "most_shared": sorted(((len(s["train"]) + len(s["eval"]), t[:80])
                                   for t, s in both.items()), reverse=True)[:top]}


def _auc(scores: list[float], labels: list[bool]) -> float | None:
    """ROC AUC by average ranks (ties share a rank)."""
    pos = sum(labels)
    neg = len(labels) - pos
    if not pos or not neg:
        return None
    order = sorted(range(len(scores)), key=lambda i: scores[i])
    ranks = [0.0] * len(scores)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and scores[order[j + 1]] == scores[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2 + 1
        i = j + 1
    rank_sum = sum(r for r, y in zip(ranks, labels) if y)
    return (rank_sum - pos * (pos + 1) / 2) / (pos * neg)


def baseline(examples: list[dict]) -> dict:
    """Floor to beat: predict each review's train send-back rate, by (phase, discipline,
    first round or later), falling back to (phase, discipline), then the overall rate."""
    def keys(e):
        i = e["input"]
        return [(i["review_phase"], i["discipline"], i["round"] > 0),
                (i["review_phase"], i["discipline"]), ()]

    counts = defaultdict(lambda: [0, 0])
    for e in examples:
        if e["split"] == "train":
            for k in keys(e):
                counts[k][0] += e["label"]["sent_back"]
                counts[k][1] += 1
    ev = [e for e in examples if e["split"] == "eval"]
    pred = [next(counts[k][0] / counts[k][1] for k in keys(e) if counts[k][1] >= 20
                 or k == ()) for e in ev]
    y = [e["label"]["sent_back"] for e in ev]
    n = len(ev)
    return {
        "eval_examples": n,
        "eval_sent_back_rate": round(sum(y) / n, 3) if n else None,
        "brier": round(sum((p - t) ** 2 for p, t in zip(pred, y)) / n, 4) if n else None,
        "auc": round(_auc(pred, y), 4) if n and _auc(pred, y) is not None else None,
        "accuracy_at_0.5": round(sum((p >= 0.5) == t for p, t in zip(pred, y)) / n, 3)
        if n else None,
        "accuracy_always_approved": round(1 - sum(y) / n, 3) if n else None,
    }


def label_counts(examples: list[dict]) -> dict:
    c = defaultdict(Counter)
    for e in examples:
        c[e["split"]][e["label"]["tier"]] += 1
        c[e["split"]]["sent_back"] += e["label"]["sent_back"]
        c[e["split"]]["examples"] += 1
    return {s: dict(v) for s, v in sorted(c.items())}


def by_discipline(examples: list[dict], top: int = 12) -> list[tuple]:
    """(phase - discipline, train n, train sent back, eval n, eval sent back), most common."""
    c = defaultdict(lambda: [0, 0, 0, 0])
    for e in examples:
        k = " - ".join(x for x in (e["input"]["review_phase"], e["input"]["discipline"]) if x)
        j = 0 if e["split"] == "train" else 2
        c[k][j] += 1
        c[k][j + 1] += e["label"]["sent_back"]
    return sorted(((k, *v) for k, v in c.items()), key=lambda r: -(r[1] + r[3]))[:top]


def export(con, out: Path, holdout: float = HOLDOUT) -> dict:
    examples, excluded, cutoff, meta = build_examples(con, holdout)
    out.mkdir(parents=True, exist_ok=True)
    with (out / "examples.jsonl").open("w") as f:
        for e in examples:
            f.write(json.dumps(e, ensure_ascii=False) + "\n")
    projects = {e["project_id"]: e for e in examples}
    with (out / "splits.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["permit_number", "project_id", "split", "group", "submitted_date"])
        for e in sorted(projects.values(), key=lambda e: e["permit_number"]):
            w.writerow([e["permit_number"], e["project_id"], e["split"], e["group"],
                        e["input"]["submitted_date"]])

    # checks and baseline run on the files as written, not the in-memory list
    written = [json.loads(line) for line in (out / "examples.jsonl").open()]
    leaks = leak_checks(written, cutoff, requested())  # requested cases must stay eval
    summary = {
        "export": "B (training / eval)", "city": CITY,
        "exported_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "holdout": holdout, "cutoff_submitted_date": str(cutoff),
        **meta,
        "projects_with_examples": len(projects),
        "excluded_rounds": dict(excluded),
        "labels": label_counts(written),
        "leak_checks": {k: len(v) for k, v in leaks.items()},
        "shared_reason_texts": shared_reasons(written),
        "baseline": baseline(written),
        "by_discipline": by_discipline(written),
    }
    (out / "manifest.json").write_text(json.dumps(summary, indent=2) + "\n")
    return summary


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="Export B: labeled examples with splits")
    ap.add_argument("--out", type=Path, default=Path("out/export_b/san_antonio"))
    ap.add_argument("--holdout", type=float, default=HOLDOUT)
    ap.add_argument("--db", default="noetic.duckdb")
    a = ap.parse_args()
    c = db.connect(a.db)
    s = export(c, a.out, a.holdout)
    c.close()
    print(json.dumps(s, indent=2))
    raise SystemExit(1 if any(s["leak_checks"].values()) else 0)
