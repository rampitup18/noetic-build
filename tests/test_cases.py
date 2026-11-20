import pytest

from noetic import db
from noetic.adapters.san_antonio import cases
from noetic.schema import Finding, Project, ReviewCycle

SRC = [{"sha256": "c" * 64}]


def proj(n, name, area=None, val=None, lon=-98.49, lat=29.42, issued="2026-05-01", status="Issued"):
    return Project(id=f"san_antonio:P{n}", city="san_antonio", native_id=f"P{n}", name=name,
                   area_sf=area, valuation=val, longitude=lon, latitude=lat,
                   submitted_date="2026-01-01", issued_date=issued, native_status=status,
                   sources=SRC)


def rounds(n, disc, *outcomes):
    return [ReviewCycle(id=f"san_antonio:P{n}#{disc}#{i}", project_id=f"san_antonio:P{n}",
                        discipline=disc, cycle_number=i, outcome=o, sources=SRC)
            for i, o in enumerate(outcomes)]


@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "t.duckdb")
    db.save(c, [
        proj(1, "SP-Site Work-Parking Garage", area=40000, val=2e6),
        proj(2, "Complex Plans - Coffee Shop", area=40000, val=2e6),
        proj(3, "Phased-Site Work Birdsong", area=400, val=2e4, lon=-98.7, lat=29.6),
        proj(4, "Site Work - Not done", area=40000, issued=None, status="In Review"),
        proj(5, "Site Work - One round", area=40000),
    ])
    TR = "Technical Review - "
    db.save(c,
        rounds(1, TR + "Drainage", "changes_required", "changes_required", "approved")
        + rounds(1, TR + "Fire", "changes_required", "approved")
        + rounds(2, TR + "Zoning", "changes_required", "changes_required", "approved")
        + rounds(3, TR + "Tree Commercial", "changes_required", "changes_required", "approved")
        + rounds(4, TR + "Drainage", "changes_required", "changes_required")
        + rounds(5, TR + "Drainage", "changes_required", "approved")
        + rounds(5, "Completeness Review", "changes_required", "changes_required"))
    db.save(c, [Finding(id="san_antonio:P1#Technical Review - Drainage#0#note0",
                        project_id="san_antonio:P1",
                        cycle_id="san_antonio:P1#Technical Review - Drainage#0",
                        kind="note", text="Provide detention calculations.", sources=SRC)])
    yield c
    c.close()


def test_track_from_name():
    assert cases.track("Phased-Complex Plans - Presa") == "Complex Plans"
    assert cases.track("SP-Site Work-Terminal C Parking Garage") == "Site Work"
    assert cases.track("EXPRESS Minor Plans - X") == "Minor Plans"
    assert cases.track("SCH - School New-SAISD") == "SCH"
    assert cases.track("9503 IH 35") is None


def test_only_completed_multi_round_cases(con):
    ids = [r["native_id"] for r in cases.similar_cases(con, cases.Target(track="Site Work"))]
    assert "P4" not in ids  # not completed
    assert "P5" not in ids  # only 1 technical sent-back round (completeness doesn't count)
    assert sorted(ids) == ["P1", "P2", "P3"]


def test_ranking_prefers_same_track_size_and_place(con):
    t = cases.Target(track="Site Work", area_sf=40000, valuation=2e6, longitude=-98.49, latitude=29.42)
    rows = cases.similar_cases(con, t)
    assert [r["native_id"] for r in rows] == ["P1", "P3", "P2"]
    p1 = rows[0]
    assert p1["score"] == 0 and p1["sent_back_rounds"] == 3
    assert p1["sent_back_disciplines"] == 2 and p1["public_reasons"] == 1


def test_missing_values_are_penalised_not_matched(con):
    rows = cases.similar_cases(con, cases.Target(track="Site Work"))
    assert rows[0]["d_area"] == cases.MISSING and rows[0]["d_distance"] == cases.MISSING


def test_target_from_project_excludes_itself(con):
    [p1] = db.load(con, Project, "id = ?", ["san_antonio:P1"])
    rows = cases.similar_cases(con, cases.Target.from_project(p1))
    assert "P1" not in [r["native_id"] for r in rows]
    assert rows[0]["native_id"] == "P3"  # same track beats same size


def test_cli_writes_csv(con, tmp_path):
    con.close()
    out = tmp_path / "out" / "cases.csv"
    cases.main(["--track", "Site Work", "--db", str(tmp_path / "t.duckdb"), "--csv", str(out)])
    lines = out.read_text().splitlines()
    assert lines[0].startswith("native_id,name,track") and len(lines) == 4
