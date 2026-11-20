"""BuildSA Processing Status (stored by buildsa.py) -> ReviewCycles + Notes.

Each workflow task is a header row followed by its history entries:
  "Due on D, assigned to A  Marked as STATUS on DATE by B"  [+ optional Comment]
Entries are listed oldest first (checked on every multi-entry task fetched).

Review tasks only (Completeness / Technical / Partial Permit / Post Permit
Review). The full task name is kept as the discipline, so the phases stay
separate ("Technical Review - Fire" vs "Post Permit Review - Fire").

Rounds: an entry after a closing status (Additional Information Required, or
an approval) opens the next round. Public reviewer comments are kept as
Findings of kind "note": informational context, never evaluation labels.

The record page gives the Record Status (Project.native_status), the permit
types ticked on the application (Project.work_type) and the Scope of Work
(Project.description).

Run:  uv run python -m noetic.adapters.san_antonio.processing_status
"""

from __future__ import annotations

import html
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path

from noetic import db, rawstore
from noetic.adapters.san_antonio.buildsa import record_native_id, workflow_native_id
from noetic.schema import (Finding, FindingKind, Project, ReviewCycle, ReviewOutcome,
                           SourceRef)

_S = r"<span[^>]*>(.*?)</span>"
_TASK = re.compile(r"<td class='ACA_ALeft' width='770px' >(.*?)</td>")
_ENTRY = re.compile(r"Due on " + _S + r", assigned to " + _S + r"<br>Marked as " + _S
                    + r" on " + _S + r" by " + _S)
_COMMENT = re.compile(r"class='ACA_Comments'>Comment:</span>.*?<td><span>(.*?)</span></td>")
_REVIEW_TASK = re.compile(r"^(Completeness Review|Technical Review|Partial Permit Review|"
                          r"Post Permit Review|Post Permit Completeness Review)")
_RECORD_STATUS = re.compile(r"Record Status:</span>.*?>([^<]+)<", re.S)
# system-generated text, not reviewer comments (the first also carries applicant account ids)
_SYSTEM_COMMENT = re.compile(r"^(Review package submitted by:|Payment Received$)")

CHANGES_REQUIRED = {"Additional Information Required"}
# "Reviewed No Action" = reviewed, nothing required: counted as approved (confirmed Nov 2026)
APPROVED = {"Approved", "Approved with Conditions", "Reviewed No Action"}
IN_PROGRESS = {"Under Review", "Additional Information Received", "Reviews in Process"}
NOT_ACTED = {"TBD", "Not Applicable"}  # assigned but untouched, or task skipped


@dataclass
class Entry:
    due: str
    assigned: str
    status: str
    date: str
    by: str
    comment: str | None


def _text(s: str) -> str:
    return html.unescape(re.sub(r"<[^>]+>", " ", s)).strip()


def parse_tasks(workflow_html: str) -> list[tuple[str, list[Entry]]]:
    """Split the Processing Status HTML into (task name, entries)."""
    d = re.sub(r"\s+", " ", workflow_html)
    heads = list(_TASK.finditer(d))
    tasks = []
    for i, h in enumerate(heads):
        seg = d[h.end(): heads[i + 1].start() if i + 1 < len(heads) else len(d)]
        matches = list(_ENTRY.finditer(seg))
        entries = []
        for j, m in enumerate(matches):
            tail = seg[m.end(): matches[j + 1].start() if j + 1 < len(matches) else len(seg)]
            c = _COMMENT.search(tail)
            entries.append(Entry(*(_text(g) for g in m.groups()),
                                 comment=_text(c.group(1)) if c else None))
        tasks.append((_text(h.group(1)), entries))
    return tasks


def _rounds(entries: list[Entry]) -> list[list[Entry]]:
    """Group a task's entries into review rounds."""
    rounds: list[list[Entry]] = []
    closed = True
    for e in entries:
        if e.status in NOT_ACTED:
            continue
        if closed:
            rounds.append([])
        rounds[-1].append(e)
        closed = e.status in CHANGES_REQUIRED or e.status in APPROVED
    return rounds


def _outcome(rnd: list[Entry]) -> ReviewOutcome:
    last = rnd[-1].status
    if last in CHANGES_REQUIRED:
        return ReviewOutcome.CHANGES_REQUIRED
    if last in APPROVED:
        return ReviewOutcome.APPROVED
    if last in IN_PROGRESS:
        return ReviewOutcome.IN_REVIEW
    return ReviewOutcome.UNKNOWN


def _na(v: str) -> str | None:
    """BuildSA writes "TBD" for values not set yet."""
    return None if v == "TBD" else v


def _person(*names: str) -> str | None:
    return next((n for n in names if n and n not in {"TBD", "EPermit User", "COSA Admin"}), None)


def to_records(project_id: str, workflow_sha: str, workflow_html: str
               ) -> tuple[list[ReviewCycle], list[Finding], Counter]:
    src = [SourceRef(sha256=workflow_sha)]
    cycles, notes, unmapped = [], [], Counter()
    for task, entries in parse_tasks(workflow_html):
        if not _REVIEW_TASK.match(task):
            continue
        for n, rnd in enumerate(_rounds(entries)):
            outcome = _outcome(rnd)
            if outcome is ReviewOutcome.UNKNOWN:
                unmapped[rnd[-1].status] += 1
            closing = rnd[-1] if outcome in (ReviewOutcome.CHANGES_REQUIRED,
                                             ReviewOutcome.APPROVED) else None
            cid = f"{project_id}#{task}#{n}"
            cycles.append(ReviewCycle(
                id=cid, project_id=project_id, discipline=task, cycle_number=n,
                reviewer=_person(closing.by if closing else "", rnd[-1].assigned),
                started_date=_na(rnd[0].date),
                due_date=_na(rnd[-1].due),
                completed_date=_na(closing.date) if closing else None,
                outcome=outcome, sources=src,
            ))
            comments = [x for x in rnd if x.comment and not _SYSTEM_COMMENT.match(x.comment)]
            for k, e in enumerate(comments):
                notes.append(Finding(
                    id=f"{cid}#note{k}", project_id=project_id, cycle_id=cid,
                    kind=FindingKind.NOTE, text=e.comment,
                    native_number=f"{e.status} {e.date}", sources=src,
                ))
    return cycles, notes, unmapped


# application form fields on the record page: a bold label, then its value
_FIELD = re.compile(r"ACA_SmLabelBolder font11px'>([^<]*?):\s*</span>\s*</div>\s*"
                    r"<div class='MoreDetail_ItemColASI MoreDetail_ItemCol2'>\s*"
                    r"<span class='ACA_SmLabel ACA_SmLabel_FontSize'>(.*?)</span>", re.S)
_PERMIT_TYPES = re.compile(r">COMMERCIAL PERMIT TYPE</div>(.*?)<div class=\"MoreDetail_ItemTitle",
                           re.S)


def record_details(page_html: str) -> dict:
    """Record Status, the permit types ticked "Yes" on the application (in page
    order, SA's own words, "; "-joined) and the Scope of Work."""
    m = _RECORD_STATUS.search(page_html)
    fields = {_text(k): _text(v) for k, v in _FIELD.findall(page_html)}
    section = _PERMIT_TYPES.search(page_html)
    ticked = [_text(k) for k, v in _FIELD.findall(section.group(1) if section else "")
              if _text(v) == "Yes" and "phased" not in k]
    return {"native_status": (_text(m.group(1)) or None) if m else None,
            "work_type": "; ".join(ticked) or None,
            "description": fields.get("Scope of Work") or None}


def run(db_path: str | Path = "noetic.duckdb", root: Path = rawstore.DEFAULT_ROOT) -> None:
    con = db.connect(db_path)
    projects = db.load(con, Project, "city = 'san_antonio'")
    totals, unmapped, errors = Counter(), Counter(), []
    for p in projects:
        wf_sha = rawstore.latest(workflow_native_id(p.native_id), root)
        if wf_sha is None:
            continue
        workflow_html = json.loads(rawstore.open_raw(wf_sha, root))["d"]
        try:
            cycles, notes, um = to_records(p.id, wf_sha, workflow_html)
        except ValueError as e:  # pydantic ValidationError is a ValueError
            errors.append((p.native_id, str(e).splitlines()[:3]))
            continue
        unmapped.update(um)
        # a re-parse replaces this parser's earlier output for the project
        con.execute("DELETE FROM findings WHERE project_id = ? AND kind = 'note' "
                    "AND id LIKE '%#note%'", [p.id])
        con.execute("DELETE FROM review_cycles WHERE project_id = ?", [p.id])
        db.save(con, cycles)
        db.save(con, notes)

        page_sha = rawstore.latest(record_native_id(p.native_id), root)
        details = record_details(rawstore.open_raw(page_sha, root).decode("utf-8", "replace"))
        if any(details.values()):
            db.save(con, [Project(**p.model_dump() | details | {
                "sources": p.sources + [SourceRef(sha256=page_sha)]
                           if all(s.sha256 != page_sha for s in p.sources) else p.sources,
            })])
        totals.update(projects=1, cycles=len(cycles), notes=len(notes),
                      changes_required=sum(c.outcome is ReviewOutcome.CHANGES_REQUIRED
                                           for c in cycles))
    print("parsed:", dict(totals), f"errors: {len(errors)}")
    for e in errors[:5]:
        print("   ", e)
    print("rounds ending in an unmapped status:", dict(unmapped))
    print("link problems:", db.check_links(con) or "none")
    con.close()


if __name__ == "__main__":
    run()
