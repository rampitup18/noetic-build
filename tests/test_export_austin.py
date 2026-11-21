import csv
import json

from noetic import db, rawstore
from noetic.exports import austin
from noetic.schema import Finding, Project, ReviewCycle

PR_HEADER = ["permit_type", "folder_type", "sub_type", "work_class", "permit_number",
             "project_name", "folder_description", "folderrsn", "status_current",
             "applied_date", "issued_date", "total_job_valuation", "remodel_repair_footage",
             "total_new_add_footage", "applicant_full_name", "appraisal_id", "status_date",
             "location"]
SP_HEADER = ["folderrsn", "case_type", "case_name", "permit_number", "sub_type", "work",
             "status", "status_date", "description_of_work", "application_start_date",
             "approval_date", "proposed_bldg_sq_footage", "tcad_id", "existing_zoning",
             "street_number", "street_prefix", "street_direction", "street_name",
             "street_type", "unit_type", "unit", "city", "zip_code", "latitude", "longitude",
             "location"]
SRC = [{"sha256": "a" * 64}]


def sa(native, **kw):
    return Project(id=f"san_antonio:{native}", city="san_antonio", native_id=native,
                   record_type="Commercial Project Application", submitted_date="2026-01-05",
                   sources=SRC, **kw)


def setup(tmp_path):
    for dsid, header in (("n8ck-xkda", PR_HEADER), ("mavg-96ck", SP_HEADER)):
        rawstore.store((",".join(header) + "\n").encode(), origin="t", source="opendata_austin",
                       city="austin", native_id=f"{dsid}/rows/0", root=tmp_path)
    con = db.connect(tmp_path / "t.duckdb")
    db.save(con, [
        sa("COM-1", name="Complex Plans - Bar", work_type="Remodel", description="Remodel bar",
           native_status="Issued", issued_date="2026-02-10", valuation=6300000.0,
           area_sf=900.0, longitude=-98.48, latitude=29.43, vested_date="2025-12-01"),
        sa("COM-2", name="Site Work - Lot", work_type="Commercial Fence; Sitework (standalone)",
           native_status="Fees Due", address="717 N ALAMO ST, City of San Antonio, TX 78215"),
        sa("COM-3", name="x", work_type=None),  # no mapping: skipped and counted
    ])
    r = "san_antonio:COM-1#Technical Review - Fire#"
    db.save(con, [ReviewCycle(id=r + "1", project_id="san_antonio:COM-1", discipline="Fire",
                              cycle_number=1, outcome="changes_required", sources=SRC),
                  ReviewCycle(id=r + "2", project_id="san_antonio:COM-1", discipline="Fire",
                              cycle_number=2, outcome="approved", sources=SRC)])
    db.save(con, [Finding(id=r + "1#note1", project_id="san_antonio:COM-1", cycle_id=r + "1",
                          kind="note", text="Show fire lane.", sources=SRC),
                  Finding(id=r + "2#note1", project_id="san_antonio:COM-1", cycle_id=r + "2",
                          kind="note", text="Approved.", sources=SRC)])
    return con


def read(path):
    with path.open(newline="") as f:
        return list(csv.DictReader(f))


def test_export_writes_austin_layout(tmp_path):
    con = setup(tmp_path)
    out = tmp_path / "out"
    summary = austin.export(con, out, tmp_path)

    # exactly Austin's columns, in Austin's order
    assert (out / "plan_review_cases.csv").read_text().splitlines()[0] == ",".join(PR_HEADER)
    [pr] = read(out / "plan_review_cases.csv")
    assert pr["sub_type"] == "C-1000 Commercial Remodel" and pr["status_current"] == "Approved"
    assert (pr["applied_date"], pr["issued_date"]) == (
        "2026-01-05T00:00:00.000", "2026-02-10T00:00:00.000")
    assert (pr["total_job_valuation"], pr["remodel_repair_footage"]) == ("6300000", "900")
    assert pr["location"] == "POINT (-98.48 29.43)"
    assert pr["folderrsn"] == pr["applicant_full_name"] == ""  # nothing invented

    [sp] = read(out / "site_plan_cases.csv")
    assert (sp["permit_number"], sp["sub_type"], sp["status"]) == (
        "COM-2", "Site Plan Administrative", "Pending")
    assert (sp["street_number"], sp["street_name"], sp["zip_code"]) == (
        "717", "N ALAMO ST", "78215")

    xw = {r["permit_number"]: r for r in read(out / "crosswalk.csv")}
    assert xw["COM-2"]["status_confidence"] == "low"
    assert xw["COM-1"]["vested_date"] == "2025-12-01"

    tiers = {r["comment_id"].rsplit("#", 2)[1]: r["eval_tier"]
             for r in read(out / "review_comments.csv")}
    assert tiers == {"1": "secondary", "2": "context"}  # reason on a send-back vs not
    assert len(read(out / "review_rounds.csv")) == 2

    assert summary["cases"] == {"plan_review_cases": 1, "site_plan_cases": 1}
    assert summary["skipped"] == {"no case mapping": 1}
    assert json.loads((out / "manifest.json").read_text())["provisional"] == austin.PROVISIONAL


def test_split_address():
    assert austin._split_address("717 N ALAMO ST, City of San Antonio, TX 78215") == (
        "717", "N ALAMO ST", "78215")
    assert austin._split_address("2913-1/2 S 1ST ST, AUSTIN, TX 78704-1234") == (
        "2913-1/2", "S 1ST ST", "78704")
    assert austin._split_address("1703, AUSTIN") == ("1703", "", "")
    assert austin._split_address("PO BOX 5") == ("", "PO BOX 5", "")
    assert austin._split_address(None) == ("", "", "")


def test_sa_export_reads_back_through_austin_adapter(tmp_path):
    from noetic.exports import roundtrip

    con = setup(tmp_path)
    austin.export(con, tmp_path / "out", tmp_path)
    result, examples, warnings = roundtrip.sa_readback(con, tmp_path / "out")
    unexpected = {k: {c: n for c, n in v.items() if c != "same"
                      and (("sa",) + k + (c,)) not in roundtrip.EXPECTED}
                  for k, v in result.items()}
    assert {k: v for k, v in unexpected.items() if v} == {}
    assert result[("plan_review_cases", "native_status")] == {"same": 1}  # crosswalk value
    assert result[("site_plan_cases", "address")] == {"different": 1}  # expected, city style
