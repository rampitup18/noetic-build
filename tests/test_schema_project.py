"""Project / ReviewCycle tests. Sample values are copied from real Open Data SA rows."""

from datetime import date

import pytest
from pydantic import ValidationError

from noetic.schema import (Project, ReviewCycle, ReviewOutcome, make_id, to_lonlat)

SRC = [{"sha256": "a" * 64, "row": 1}]


def project(**kw):
    base = dict(id="san_antonio:X1", city="san_antonio", native_id="X1", sources=SRC)
    return Project(**(base | kw))


def test_current_file_row():
    # applications submitted file, YYYY-MM-DD dates, lon/lat coords, blanks
    p = project(
        id="san_antonio:COM-PRJ-APP26-39800001", native_id="COM-PRJ-APP26-39800001",
        record_type="Commercial Project Application",
        name="Complex Plans - Bar 717 LLC-717 ALAMO ST", work_type="",
        address="717 N ALAMO ST, City of San Antonio, TX 78215",
        longitude="-98.482284", latitude="29.431705",
        submitted_date="2026-01-01", issued_date="2026-10-22",
        valuation="", area_sf="",
    )
    assert p.submitted_date == date(2026, 1, 1)
    assert p.work_type is None and p.valuation is None
    assert p.native_status is None  # SA CSVs carry no status


def test_2020_2024_file_row():
    # older file: M/D/YYYY dates, "NULL" strings
    p = project(
        id="san_antonio:COM-BLG-PMT20-40200002", native_id="COM-BLG-PMT20-40200002",
        record_type="Comm New Building Permit",
        name="Building No: 2; Unit No: 1 Quik Trip #4065", work_type="New",
        longitude="-98.62459", latitude="29.337807",
        submitted_date="12/8/2020", issued_date="12/11/2020",
        valuation="475000", area_sf="17159", parcel="NULL",
    )
    assert p.issued_date == date(2020, 12, 11)
    assert p.valuation == 475000.0 and p.area_sf == 17159.0
    assert p.parcel is None


def test_state_plane_conversion():
    # 152 E PECAN ST (downtown San Antonio), stored in EPSG:2278 in the 2020-2024 file
    lon, lat = to_lonlat(2130346.3, 13703707.5, 2278)
    assert -98.50 < lon < -98.48 and 29.42 < lat < 29.44
    assert project(longitude=lon, latitude=lat).longitude == lon


def test_unconverted_state_plane_rejected():
    with pytest.raises(ValidationError):
        project(longitude=2130346.3, latitude=13703707.5)


def test_project_consistency_checks():
    with pytest.raises(ValidationError):
        project(id="austin:X1")  # id doesn't match city + native_id
    with pytest.raises(ValidationError):
        project(longitude=-98.5)  # latitude missing
    with pytest.raises(ValidationError):
        project(submitted_date="2026-02-01", issued_date="2026-01-01")


def test_review_cycle():
    pid = make_id("san_antonio", "COM-PRJ-APP26-39800001")
    c = ReviewCycle(id=f"{pid}#Fire#0", project_id=pid, discipline="Fire",
                    cycle_number=0, started_date="2026-01-05",
                    completed_date="2026-01-20", outcome="changes_required",
                    sources=SRC)
    assert c.outcome is ReviewOutcome.CHANGES_REQUIRED
    assert c.reviewer is None

    for bad in [dict(cycle_number=-1), dict(outcome="rejected"),
                dict(started_date="2026-02-01", completed_date="2026-01-01")]:
        with pytest.raises(ValidationError):
            ReviewCycle(**(dict(id=f"{pid}#Fire#0", project_id=pid, discipline="Fire",
                                cycle_number=0, sources=SRC) | bad))
