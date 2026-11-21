import pytest

from noetic import db
from noetic.schema import Finding, Project, ReviewCycle, SheetRevision

SRC = [{"sha256": "a" * 64, "page": 2, "row": 5}]
PID = "san_antonio:COM-PRJ-APP26-39800001"


@pytest.fixture
def con(tmp_path):
    c = db.connect(tmp_path / "t.duckdb")
    yield c
    c.close()


def proj(native="COM-PRJ-APP26-39800001", **kw):
    return Project(id=f"san_antonio:{native}", city="san_antonio", native_id=native,
                   name="Bar 717", longitude=-98.482284, latitude=29.431705,
                   submitted_date="2026-01-01", valuation=1200.5, sources=SRC, **kw)


def test_new_model_field_added_to_existing_table(tmp_path):
    c = db.connect(tmp_path / "t.duckdb")
    c.execute("ALTER TABLE projects DROP COLUMN description")  # a db made before the field
    c.execute("INSERT INTO projects (id, city, native_id, sources) VALUES "
              f"('{PID}', 'san_antonio', 'COM-PRJ-APP26-39800001', '[]')")
    c.close()
    c = db.connect(tmp_path / "t.duckdb")
    assert c.execute("SELECT id, description FROM projects").fetchall() == [(PID, None)]
    db.save(c, [proj(description="Remodel")])
    assert c.execute("SELECT description FROM projects").fetchall() == [("Remodel",)]


def cycle(n, **kw):
    base = dict(id=f"{PID}#Fire#{n}", project_id=PID, discipline="Fire", cycle_number=n,
                started_date=f"2026-0{n + 2}-01", completed_date=f"2026-0{n + 2}-10",
                outcome="changes_required", sources=SRC)
    return ReviewCycle(**(base | kw))


def sheet(rev, cycle_n, **kw):
    base = dict(id=f"{PID}#C3.0#{rev}", project_id=PID, sheet_number="C3.0", revision=rev,
                cycle_id=f"{PID}#Fire#{cycle_n}", submitted_date=f"2026-0{cycle_n + 1}-20",
                sources=SRC)
    return SheetRevision(**(base | kw))


def finding(n, rev, **kw):
    base = dict(id=f"{PID}#Fire#{n}#1", project_id=PID, cycle_id=f"{PID}#Fire#{n}",
                kind="issue", text="Add fire lane striping.", plan_revision_id=f"{PID}#C3.0#{rev}",
                status="answered", applicant_response="Added.", sources=SRC)
    return Finding(**(base | kw))


def full_project(con):
    db.save(con, [proj()])
    db.save(con, [cycle(0), cycle(1)])
    db.save(con, [sheet(0, 0), sheet(1, 1)])
    db.save(con, [finding(0, 0), finding(1, 1)])


def test_tables_created(con):
    tables = {r[0] for r in con.execute("SHOW TABLES").fetchall()}
    assert tables == {"projects", "review_cycles", "sheet_revisions", "findings",
                      "regulations"}
    types = dict(con.execute("SELECT column_name, data_type FROM information_schema.columns "
                             "WHERE table_name = 'projects'").fetchall())
    assert types["submitted_date"] == "DATE" and types["valuation"] == "DOUBLE"


def test_roundtrip_every_model(con):
    full_project(con)
    for model, originals in [(Project, [proj()]), (ReviewCycle, [cycle(0), cycle(1)]),
                             (SheetRevision, [sheet(0, 0), sheet(1, 1)]),
                             (Finding, [finding(0, 0), finding(1, 1)])]:
        assert db.load(con, model) == sorted(originals, key=lambda r: r.id)


def test_save_is_upsert(con):
    db.save(con, [proj()])
    db.save(con, [proj(native_status="Issued")])
    [p] = db.load(con, Project)
    assert p.native_status == "Issued"


def test_load_with_filter(con):
    db.save(con, [proj("A1"), proj("B2")])
    [p] = db.load(con, Project, "native_id = ?", ["B2"])
    assert p.native_id == "B2"


def test_save_rejects_mixed_types(con):
    with pytest.raises(TypeError):
        db.save(con, [proj(), cycle(0)])


def test_clean_project_has_no_link_problems(con):
    full_project(con)
    assert db.check_links(con) == {}


def test_detects_dangling_references(con):
    db.save(con, [cycle(0)])  # no project saved
    db.save(con, [finding(0, 9)])  # revision 9 doesn't exist
    problems = db.check_links(con)
    assert "cycle_without_project" in problems
    assert "finding_without_project" in problems
    assert "finding_revision_wrong_or_missing" in problems


def test_detects_leak_from_later_cycle(con):
    full_project(con)
    # cycle-0 comment paired with the sheet uploaded for cycle 1 (i.e. the fix)
    db.save(con, [finding(0, 1)])
    assert db.check_links(con) == {
        "finding_revision_from_later_cycle": [f"{PID}#Fire#0#1"],
        "finding_revision_submitted_after_review": [f"{PID}#Fire#0#1"],
    }


def test_detects_revision_submitted_after_review_by_date(con):
    full_project(con)
    db.save(con, [sheet(0, 0, submitted_date="2026-06-01")])  # after cycle 0 closed
    assert "finding_revision_submitted_after_review" in db.check_links(con)


def test_detects_duplicate_sheet_revision(con):
    full_project(con)
    db.save(con, [sheet(0, 0, id=f"{PID}#C3.0#0-dup")])
    assert "duplicate_sheet_revision" in db.check_links(con)
