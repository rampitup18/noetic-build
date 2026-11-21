"""Code citations in reviewer reasons: extract, normalize, rank.

Forms seen in San Antonio reasons:
  model codes     "2024 IPC COSA Amendments section 1004.2", "IBC 1006.2.1",
                  "Section 1006.2.1 of the IBC", "NEC 210.8", "TAS 208.2"
  UDC (Ch. 35)    "35-511 (6)", "Sec. 35-514(e)", "UDC 35-523(d)": always counted,
                  the 35-NNN form is distinctive
  other City Code "City Code 34-274.1", "Sec. 6-14": only with a Sec./Section/
                  City Code/Chapter prefix, so ranges like "10-15 feet" aren't counted
  bulletins       "IB 163", "Information Bulletin 163", ".../DSD/IB163.pdf"
A citation is (code, edition or None, section or None). Ranking is by the number
of distinct projects citing a base section (subsections folded: 35-523(d) -> 35-523).

Run:  uv run python -m noetic.crosswalk.citations
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass

MODEL_CODES = ["IBC", "IFC", "IPC", "IMC", "IECC", "IEBC", "IFGC", "IRC", "IPMC", "ISPSC",
               "IWUIC", "UPC", "UMC", "NEC", "TAS", "ADA"]
_CODE = "|".join(MODEL_CODES) + r"|NFPA\s*\d+"
_SEC = r"\d{1,4}(?:\.\d+)*[A-Za-z]?"
_MODEL = re.compile(
    rf"(?:\b(?P<ed>(?:19|20)\d\d)\s+)?\b(?P<code>{_CODE})\b"
    rf"(?:\s+(?:COSA\s+|Local\s+)?Amendments?)?"
    rf"(?:[ \t,]*(?:section|sec\.?|§|table|chapter)?[ \t]*(?P<sec>{_SEC}))?", re.I)
_MODEL_REVERSED = re.compile(
    rf"\b(?:section|sec\.?|§)\s*(?P<sec>{_SEC})\s+of\s+the\s+(?:(?P<ed>(?:19|20)\d\d)\s+)?"
    rf"(?P<code>{_CODE})\b", re.I)
_SUB = r"(?P<sub>(?:\s?\([A-Za-z0-9]{1,4}\))*)"
_UDC = re.compile(r"\b35-(?P<sec>\d{3}(?:\.\d+)?)" + _SUB)
_CITY = re.compile(r"\b(?:Sec(?:tion)?\.?|§|City\s+Code|Chapter)\s*(?P<ch>\d{1,2})-"
                   r"(?P<sec>\d{1,4}(?:\.\d+)?)" + _SUB, re.I)
_BULLETIN = re.compile(r"\b(?:IB|Information\s+Bulletin)\s*#?\s*(?P<n>\d{2,3})\b", re.I)


@dataclass(frozen=True)
class Citation:
    code: str             # "IBC", "UDC", "SA City Code", "SA Information Bulletin"
    edition: str | None   # "2024" when the reason states it
    section: str | None   # base section: "1006.2.1", "35-523", "163"
    full: str | None = None  # with subsections: "35-523(d)"

    @property
    def key(self) -> str:
        return " ".join(x for x in (self.code, self.section) if x)


def _norm_code(c: str) -> str:
    c = re.sub(r"\s+", " ", c.upper())
    return re.sub(r"^NFPA ?", "NFPA ", c)


def extract(text: str) -> list[Citation]:
    """All citations in one reason, de-duplicated, in order of first appearance."""
    found: list[tuple[int, Citation]] = []
    for m in _MODEL_REVERSED.finditer(text):
        found.append((m.start(), Citation(_norm_code(m["code"]), m["ed"], m["sec"])))
    reversed_spans = [m.span() for m in _MODEL_REVERSED.finditer(text)]
    for m in _MODEL.finditer(text):
        if any(a <= m.start() < b for a, b in reversed_spans):
            continue
        code = _norm_code(m["code"])
        sec = m["sec"] if m["sec"] and not re.fullmatch(r"(19|20)\d\d", m["sec"]) else None
        found.append((m.start(), Citation(code, m["ed"], sec)))
    for m in _UDC.finditer(text):
        base = f"35-{m['sec']}"
        found.append((m.start(), Citation("UDC", None, base, base + re.sub(r"\s", "", m["sub"]))))
    for m in _CITY.finditer(text):
        if m["ch"] == "35":
            continue  # counted as UDC above
        base = f"{m['ch']}-{m['sec']}"
        found.append((m.start(), Citation("SA City Code", None, base,
                                          base + re.sub(r"\s", "", m["sub"]))))
    for m in _BULLETIN.finditer(text):
        found.append((m.start(), Citation("SA Information Bulletin", None, m["n"])))
    seen, out = set(), []
    for _, c in sorted(found, key=lambda x: x[0]):
        if c.key not in seen:
            seen.add(c.key)
            out.append(c)
    return out


def send_back_reasons(con) -> list[tuple[str, str, str, str]]:
    """(project_id, discipline, reason text, source sha) for every reason on a send-back."""
    return con.execute(
        "SELECT f.project_id, c.discipline, f.text, json_extract_string(f.sources, '$[0].sha256') "
        "FROM findings f JOIN review_cycles c ON c.id = f.cycle_id "
        "WHERE f.kind = 'note' AND c.outcome = 'changes_required' ORDER BY f.id").fetchall()


def rank(reasons) -> tuple[dict, dict, dict]:
    """-> ({key: projects}, {discipline: {key: projects}}, {key: Citation})."""
    projects, by_discipline, cites = defaultdict(set), defaultdict(lambda: defaultdict(set)), {}
    for pid, discipline, text, _ in reasons:
        for c in extract(text):
            projects[c.key].add(pid)
            by_discipline[discipline][c.key].add(pid)
            prev = cites.get(c.key)
            cites[c.key] = c if prev is None or (c.edition and not prev.edition) else prev
    return projects, by_discipline, cites


if __name__ == "__main__":
    from noetic import db

    con = db.connect()
    reasons = send_back_reasons(con)
    with_cite = sum(bool(extract(t)) for _, _, t, _ in reasons)
    projects, by_disc, _ = rank(reasons)
    print(f"{len(reasons)} send-back reasons, {with_cite} cite a code "
          f"({with_cite / len(reasons):.1%}); {len(projects)} distinct sections")
    for k, ps in sorted(projects.items(), key=lambda kv: -len(kv[1]))[:25]:
        print(f"  {len(ps):4}  {k}")
    for d, keys in sorted(by_disc.items(), key=lambda kv: -sum(map(len, kv[1].values())))[:10]:
        top = sorted(keys.items(), key=lambda kv: -len(kv[1]))[:4]
        print(f"  {d}: " + ", ".join(f"{k} ({len(v)})" for k, v in top))
