import csv
import io
from datetime import date

from noetic import rawstore
from noetic.adapters.austin import projects

PR_COLS = ["permit_number", "folderrsn", "sub_type", "work_class", "project_name",
           "folder_description",
           "status_current", "status_date", "applied_date", "issued_date",
           "total_job_valuation", "total_new_add_footage", "remodel_repair_footage",
           "appraisal_id", "location"]
SP_COLS = ["permit_number", "folderrsn", "case_type", "sub_type", "work", "case_name", "status",
           "description_of_work",
           "status_date", "application_start_date", "approval_date", "proposed_bldg_sq_footage",
           "tcad_id", "existing_zoning", "street_number", "street_prefix", "street_direction",
           "street_name", "street_type", "unit_type", "unit", "city", "zip_code", "location"]


def put_page(root, dsid, offset, cols, rows):
    buf = io.StringIO()
    w = csv.DictWriter(buf, cols)
    w.writeheader()
    w.writerows([{c: r.get(c, "") for c in cols} for r in rows])
    return rawstore.store(buf.getvalue().encode(), origin="test", source="opendata_austin",
                          city="austin", native_id=f"{dsid}/rows/{offset}", root=root)


def test_plan_review_rows(tmp_path):
    put_page(tmp_path, "n8ck-xkda", 0, PR_COLS, [
        {"permit_number": "2024-096102 PR", "folderrsn": "13369080",
         "sub_type": "C- 329 Com Structures Other Than Bldg", "work_class": "New",
         "project_name": "9300 S IH 35", "status_current": "Approved",
         "folder_description": "Install teller machine",
         "status_date": "2026-07-13T16:02:39.000", "applied_date": "2024-07-31T00:00:00.000",
         "issued_date": "2024-09-11T00:00:00.000", "total_job_valuation": "13041",
         "total_new_add_footage": "4025", "remodel_repair_footage": "100",
         "appraisal_id": "0432090113", "location": "POINT (-97.78952006 30.16548757)"},
        # same case number twice (legacy): later status wins, both rows are sources
        {"permit_number": "2017-054807 PR", "folderrsn": "11718244", "status_current": "VOID",
         "status_date": "2017-05-08T00:00:00.000", "applied_date": "2017-05-08T00:00:00.000"},
        {"permit_number": "", "folderrsn": "1"},
    ])
    sha2 = put_page(tmp_path, "n8ck-xkda", 3, PR_COLS, [
        {"permit_number": "2017-054807 PR", "folderrsn": "11718295", "status_current": "Expired",
         "status_date": "2018-05-08T00:00:00.000", "applied_date": "2017-05-08T00:00:00.000",
         "location": "POINT (-80.1 25.7)"},
    ])
    out, errors, warn = projects.parse("plan_review_cases", tmp_path)
    assert errors == []
    p, dup = sorted(out, key=lambda p: p.native_id, reverse=True)

    assert p.id == "austin:2024-096102 PR"
    assert (p.record_type, p.work_type, p.native_status, p.description) == (
        "C- 329 Com Structures Other Than Bldg", "New", "Approved", "Install teller machine")
    assert (p.submitted_date, p.issued_date, p.vested_date) == (
        date(2024, 7, 31), date(2024, 9, 11), date(2024, 7, 31))
    assert (p.longitude, p.latitude, p.area_sf, p.valuation) == (
        -97.78952006, 30.16548757, 4125, 13041)

    assert dup.native_status == "Expired" and len(dup.sources) == 2
    assert dup.sources[1].sha256 == sha2 and dup.sources[1].row == 1
    assert dup.longitude is None  # Miami point dropped
    assert warn == {"skipped_no_case_number": 1, "merged_duplicate_number": 1,
                    "coords_dropped": 1}


def test_site_plan_rows(tmp_path):
    put_page(tmp_path, "mavg-96ck", 0, SP_COLS, [
        {"permit_number": "SP-99-0207CX(R1)", "folderrsn": "13412097", "case_type": "Site Plan",
         "sub_type": "", "work": "Consolidated", "case_name": "Running Track",
         "status": "Approved and Released", "status_date": "2026-05-21T11:19:23.000",
         "application_start_date": "2024-10-07T13:37:19.000",
         "approval_date": "2024-01-10T11:35:42.000",  # before the application: dropped
         "existing_zoning": "LI-NP", "street_number": "1715", "street_prefix": "W",
         "street_name": "CESAR CHAVEZ", "street_type": "ST", "tcad_id": "0107050105",
         "city": "AUSTIN", "zip_code": "78703",
         "location": "POINT (-97.76744978 30.27384662)"},
    ])
    [p], errors, warn = projects.parse("site_plan_cases", tmp_path)
    assert errors == []
    assert p.record_type == "Site Plan"  # empty sub_type falls back to case_type
    assert p.address == "1715 W CESAR CHAVEZ ST, AUSTIN, TX 78703"
    assert (p.zoning, p.parcel) == ("LI-NP", "0107050105")
    assert p.issued_date is None and warn == {"issued_before_submitted": 1}
