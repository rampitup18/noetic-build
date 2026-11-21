"""Code inventory: which codes and editions each city enforces, from stored sources.

Austin: the Development Services "Building Technical Codes" page (stored in the
raw store), which lists each adopted code, its edition and upcoming editions
with effective dates; the page also names the Land Development Code (Title 25).
San Antonio: www.sanantonio.gov disallows crawlers (robots.txt), and the City
Code library (Municode) reserves AI use, so neither is fetched. SA's adopted
list comes from the city itself, already stored: a plan reviewer's reason that
lists "City of San Antonio currently adopted codes", corroborated by the
"2024 I-Codes" stamp on application scopes.

Section-level records are the SA sections reviewers cite, each sourced to a
citing reason. Numbers and editions only: no code text is stored.

Run:  uv run python -m noetic.crosswalk.inventory
"""

from __future__ import annotations

import html
import re
from datetime import date, datetime
from pathlib import Path

from noetic import db, rawstore
from noetic.crosswalk.citations import MODEL_CODES, extract, rank, send_back_reasons
from noetic.fetch import Fetcher
from noetic.schema import Regulation, SourceRef, regulation_id

AUSTIN_CODES_URL = "https://www.austintexas.gov/page/building-technical-codes"
AUSTIN_CODES_ID = "austintexas_gov/building-technical-codes"

_ADOPTED = re.compile(
    r"(?P<title>(?:International|National|Uniform) [A-Za-z ,-]+? Code) \((?P<code>[A-Z]+)\) "
    r"(?P<ed>20\d\d)(?: \* (?P<new>20\d\d) Effective (?P<eff>[A-Z][a-z]+ \d{1,2}, \d{4}))?")
_SA_LIST = re.compile(r"•\s*(?P<ed>20\d\d) (?P<title>[A-Za-z ,-]+?) \((?P<code>[A-Z]+)\)")
_SA_AMEND = re.compile(r"•\s*(?P<ed>20\d\d) City of San Antonio Chapter 10 Amendments")
_STAMP = re.compile(r"\*{2,3}\s*(20\d\d)\s*(?:ICC Codes|I-Codes)\s*\*{2,3}")


def _text(page: str) -> str:
    page = re.sub(r"<script.*?</script>|<style.*?</style>", "", page, flags=re.S)
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", page)))


def _reg(city, code, edition, sha, section=None, **kw) -> Regulation:
    return Regulation(id=regulation_id(city, code, edition, section), city=city, code=code,
                      edition=edition, section=section, sources=[SourceRef(sha256=sha)], **kw)


def parse_austin(page: str, sha: str, today: date | None = None) -> list[Regulation]:
    """Adopted codes on Austin's page; an upcoming edition counts once effective."""
    today = today or date.today()
    text, out = _text(page), []
    for m in _ADOPTED.finditer(text):
        ed, note = m["ed"], None
        if m["new"]:
            eff = datetime.strptime(m["eff"], "%B %d, %Y").date()
            if eff <= today:
                ed, note = m["new"], f"{m['ed']} until {m['eff']}"
            else:
                note = f"{m['new']} effective {m['eff']}"
        out.append(_reg("austin", m["code"], ed, sha, title=m["title"], note=note))
    if "Land Development Code (Title 25" in text:
        out.append(_reg("austin", "LDC", None, sha, title="Land Development Code (Title 25)",
                        note="Building Technical Codes and local amendments: Chapter 25-12"))
    return out


def parse_sa(reason: str, sha: str, stamps: dict[str, int]) -> list[Regulation]:
    """SA's adopted list as stated by a reviewer; stamp counts noted for corroboration."""
    note = "application scopes stamped: " + ", ".join(
        f"{ed} I-Codes {n}" for ed, n in sorted(stamps.items(), reverse=True)) if stamps else None
    current = max(stamps, key=stamps.get) if stamps else None  # the stamp corroborates only this
    out = [_reg("san_antonio", m["code"], m["ed"], sha, title=m["title"].strip(),
                note=note if m["code"].startswith("I") and m["ed"] == current else None)
           for m in _SA_LIST.finditer(reason)]
    out += [_reg("san_antonio", "SA Chapter 10 amendments", m["ed"], sha,
                 title="City of San Antonio Chapter 10 Amendments")
            for m in _SA_AMEND.finditer(reason)]
    return out


def adopted(regs: list[Regulation], city: str) -> dict[str, str | None]:
    """code -> edition for a city's code-level records."""
    return {r.code: r.edition for r in regs if r.city == city and r.section is None}


def build(con, root: Path = rawstore.DEFAULT_ROOT, fetcher: Fetcher | None = None,
          today: date | None = None) -> tuple[list[Regulation], list[str]]:
    """-> (regulations, problems). Fetches Austin's page if not stored yet."""
    problems = []
    sha = rawstore.latest(AUSTIN_CODES_ID, root)
    if sha is None:
        f = fetcher or Fetcher(source="austintexas_gov", city="austin", root=root)
        sha = f.fetch(AUSTIN_CODES_URL, native_id=AUSTIN_CODES_ID, note="adopted building codes")
        if fetcher is None:
            f.close()
    regs = parse_austin(rawstore.open_raw(sha, root).decode("utf-8", "replace"), sha, today) \
        if sha else []
    if not regs:
        problems.append("Austin adopted codes: page not stored or not parsed")

    reasons = send_back_reasons(con)
    listing = next(((t, s) for _, _, t, s in reasons if "currently adopted codes" in t), None)
    stamps: dict[str, int] = {}
    for (d,) in con.execute("SELECT description FROM projects WHERE city = 'san_antonio' "
                            "AND description IS NOT NULL").fetchall():
        for ed in set(_STAMP.findall(d)):
            stamps[ed] = stamps.get(ed, 0) + 1
    if listing:
        regs += parse_sa(listing[0], listing[1], stamps)
    else:
        problems.append("SA adopted codes: no stored statement found")
    sa = adopted(regs, "san_antonio")

    # cited SA sections, each sourced to the first reason that cites it
    _, _, cites = rank(reasons)
    first_sha = {}
    for _, _, t, s in reasons:
        for c in extract(t):
            first_sha.setdefault(c.key, s)
    local_codes = set()
    for key, c in cites.items():
        edition = sa.get(c.code) if c.code in MODEL_CODES else None
        note = (f"reason states {c.edition}" if c.edition and edition and c.edition != edition
                else None)
        if c.code not in MODEL_CODES:
            local_codes.add(c.code)
        if c.section:
            regs.append(_reg("san_antonio", c.code, edition, first_sha[key], c.section,
                             note=note))
    for code in sorted(local_codes - set(sa)):  # local codes: code-level record, no edition
        key = next(k for k, c in cites.items() if c.code == code)
        regs.append(_reg("san_antonio", code, None, first_sha[key]))
    return regs, problems


if __name__ == "__main__":
    con = db.connect()
    regs, problems = build(con)
    con.execute("DELETE FROM regulations")  # rebuilt from stored sources each run
    db.save(con, regs)
    for city in ("san_antonio", "austin"):
        print(city, adopted(regs, city))
    print("sections:", sum(r.section is not None for r in regs), "| problems:", problems or "none")
    con.close()
