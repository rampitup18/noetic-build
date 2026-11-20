from noetic import db
from noetic.exports import austin_crosswalk as xw
from noetic.schema import Project

PR, SP = xw.PLAN_REVIEW, xw.SITE_PLAN


def case(work_type, name="Complex Plans - Test"):
    c = xw.austin_case(work_type, name)
    return c and (c["dataset"], c["sub_type"], c["work_class"], c["confidence"],
                  c["also_site_plan"])


def test_single_answers():
    assert case("Remodel") == (PR, "C-1000 Commercial Remodel", "Remodel", "high", False)
    assert case("Sitework (standalone)", "Site Work - Lot") == (
        SP, "Site Plan Administrative", "Bldg/Prkg,Clring,Cut/Fill,Spoil Disposal",
        "medium", False)
    assert case("Commercial Fence")[:2] == (PR, "C- 329 Com Structures Other Than Bldg")


def test_building_outranks_site_and_flags_the_separate_site_plan():
    assert case("Commercial Fence; Complete New Building; Sitework (standalone)") == (
        PR, "C- 328 Commercial Other Nonresident Bldg", "New", "low", True)
    assert case("Commercial Fence; Sitework (standalone)")[0] == SP  # site over a fence


def test_new_building_use_from_track():
    assert case("Complete New Building", "SCH - School Ren-NISD")[1:4] == (
        "C- 326 Schools & Other Educational Bldgs", "New", "medium")
    assert case("Building Shell", "EXPRESS - AFF - Complex Plans - Tezel")[1:4] == (
        "C- 105 Five or More Family Bldgs", "Shell", "medium")
    assert case("Building Foundation", "SCH - x")[3] == "low"


def test_combinations():
    assert case("Remodel; First Time Interior Finish Out")[1] == (
        "C-1002 Commercial Remodel & Finish Out")
    assert case("Addition; Remodel; First Time Interior Finish Out")[1:3] == (
        "C- 437 Addn, Alter, Convn-NonRes", "Addition and Remodel")


def test_unmapped_is_none_not_a_guess():
    assert xw.austin_case(None, "x") is None
    assert xw.austin_case("Something New", "x") is None
    assert xw.austin_status("Issued", SP) == ("Approved and Released", "high")
    assert xw.austin_status("Closed", PR) == ("Approved", "medium")
    assert xw.austin_status("Hold", PR) is None


def test_check_targets_finds_values_austin_never_uses(tmp_path):
    con = db.connect(tmp_path / "t.duckdb")
    db.save(con, [Project(id="austin:1 PR", city="austin", native_id="1 PR",
                          record_type="C-1000 Commercial Remodel", work_type="Remodel",
                          native_status="Approved", sources=[{"sha256": "a" * 64}])])
    missing = xw.check_targets(con)
    assert "plan_review_cases sub_type 'C-1000 Commercial Remodel'" not in missing
    assert "plan_review_cases status 'Approved'" not in missing
    assert "site_plan_cases status 'Approved and Released'" in missing
