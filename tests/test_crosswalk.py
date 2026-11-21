from datetime import date

from noetic.crosswalk import citations, inventory, rules
from noetic.crosswalk.citations import Citation

SHA = "b" * 64


def keys(text):
    return [c.key for c in citations.extract(text)]


def test_extract_forms():
    assert citations.extract("sample well per 2024 IPC COSA Amendments section 1004.2.") == [
        Citation("IPC", "2024", "1004.2")]
    assert keys("Provide exits per Section 1006.2.1 of the 2024 IBC.") == ["IBC 1006.2.1"]
    assert keys("Per Sec. 35-514(e) Multi-Family; see also 35-511 (6) Irrigation") == [
        "UDC 35-514", "UDC 35-511"]
    assert citations.extract("UDC 35-523(d)")[0].full == "35-523(d)"
    assert keys("Condensate Collection – City Code 34-274.1. See IB163.pdf and "
                "INFORMATION BULLETIN 124") == [
        "SA City Code 34-274.1", "SA Information Bulletin 163", "SA Information Bulletin 124"]
    assert keys("buffer of 10-15 feet, AP# 26-39800901, call 210-207-0173") == []
    assert keys("2023 NEC applies") == ["NEC"]  # code mentioned, no section


def test_rank_counts_projects_not_mentions():
    reasons = [("p1", "Landscaping", "35-511 and 35-511 again", SHA),
               ("p2", "Landscaping", "Per 35-511", SHA),
               ("p2", "Irrigation", "Per 35-511", SHA)]
    projects, by_disc, _ = citations.rank(reasons)
    assert len(projects["UDC 35-511"]) == 2
    assert len(by_disc["Landscaping"]["UDC 35-511"]) == 2


PAGE = ("<p>International Building Code (IBC) 2024</p><p>Uniform Plumbing Code (UPC) 2024</p>"
        "<p>National Electrical Code (NEC) 2023 * 2026 Effective September 1, 2026</p>"
        "<p>Land Development Code (Title 25 of the City Code)</p>")


def test_parse_austin_upcoming_edition_counts_once_effective():
    before = inventory.adopted(inventory.parse_austin(PAGE, SHA, date(2026, 8, 31)), "austin")
    after = inventory.adopted(inventory.parse_austin(PAGE, SHA, date(2026, 9, 1)), "austin")
    assert before == {"IBC": "2024", "UPC": "2024", "NEC": "2023", "LDC": None}
    assert after["NEC"] == "2026"


def test_parse_sa_adopted_list():
    reason = ("City of San Antonio currently adopted codes. • 2024 International Building Code "
              "(IBC) • 2021 International Energy Conservation Code (IECC) • 2023 National "
              "Electrical Code (NEC) • 2024 City of San Antonio Chapter 10 Amendments")
    regs = inventory.parse_sa(reason, SHA, {"2024": 10, "2021": 1})
    assert inventory.adopted(regs, "san_antonio") == {
        "IBC": "2024", "IECC": "2021", "NEC": "2023", "SA Chapter 10 amendments": "2024"}
    notes = {r.code: r.note for r in regs}
    assert notes["IBC"].startswith("application scopes stamped") and notes["IECC"] is None


SA = {"IBC": "2024", "IECC": "2021", "IPC": "2024", "IFGC": "2024", "UDC": None,
      "SA Information Bulletin": None}
AUSTIN = {"IBC": "2024", "IECC": "2024", "UPC": "2024", "LDC": None}


def rel(code, section=None, discipline="Technical Review - Plumbing"):
    r = rules.map_citation(code, section, SA, AUSTIN, discipline)
    return r["relation"], r["confidence"], r["austin_code"], r["austin_section"]


def test_relations():
    assert rel("IBC", "1006.2.1") == ("same_section", "high", "IBC", "1006.2.1")
    assert rel("IECC", "C402.1") == ("edition_differs", "medium", "IECC", "C402.1")
    assert rel("IPC", "1004.2") == ("different_code_family", "low", "UPC", None)
    assert rel("IFGC", "406") == ("unmapped", "none", None, None)
    assert rel("TAS", "208.2") == ("statewide_standard", "high", "TAS", "208.2")
    assert rel("UDC", "35-523", "Technical Review - Tree Commercial") == (
        "local_topic", "low", "LDC", None)
    assert rel("SA Information Bulletin", "124") == ("unmapped", "none", None, None)


def test_check_flags_mappings_missing_from_inventory():
    regs = inventory.parse_austin(PAGE, SHA, date(2026, 1, 1)) + inventory.parse_sa(
        "• 2024 International Building Code (IBC)", SHA, {})
    ok = rules.map_citation("IBC", "1006", {"IBC": "2024"}, {"IBC": "2024"}, "x")
    bad = rules.map_citation("IECC", "C402", {"IECC": "2021"}, {"IECC": "2024"}, "x")
    assert rules.check([ok], regs) == []
    assert rules.check([bad], regs) == ["Austin IECC 2024 not in inventory",
                                        "SA IECC not in inventory"]
