"""Permit CSV parser tests. Rows mirror real Open Data SA shapes."""

from datetime import date

from noetic import db, rawstore
from noetic.adapters.san_antonio import permits

HEADER = ("PERMIT TYPE,PERMIT #,PROJECT NAME,WORK TYPE,ADDRESS,LOCATION,X_COORD,Y_COORD,"
          "DATE SUBMITTED,DATE ISSUED,DECLARED VALUATION,AREA (SF),PRIMARY CONTACT,CD,NCD,HD\n")


def store(tmp_path, body, bom=False):
    data = (("﻿" if bom else "") + HEADER + body).encode("utf-8")
    return rawstore.store(data, origin="test", source="opendata_sa", city="san_antonio",
                          root=tmp_path)


def test_current_file_shape(tmp_path):
    sha = store(tmp_path,
        'Commercial Project Application,COM-PRJ-APP26-39800001,Complex Plans - Bar 717 LLC,,'
        '"717 N ALAMO ST, City of San Antonio, TX 78215",,-98.482284,29.431705,'
        '2026-01-01,2026-10-22,,,Fernando DeLeon,1,,\n'
        'Garage Sale,BLDG-GS-APP-13717736,415 ARANSAS AVE,,"415 ARANSAS AVE",,'
        '-98.469568,29.406489,2026-01-01,2026-01-01,,,Someone,2,,\n')
    projects, errors, _ = permits.parse(sha, tmp_path)
    assert errors == []
    [p] = projects  # non-commercial row dropped
    assert p.id == "san_antonio:COM-PRJ-APP26-39800001"
    assert (p.submitted_date, p.issued_date, p.vested_date) == (
        date(2026, 1, 1), date(2026, 10, 22), date(2026, 1, 1))
    assert p.sources[0].sha256 == sha and p.sources[0].row == 1


def test_2020_2024_shape_bom_null_mdy_state_plane(tmp_path):
    sha = store(tmp_path,
        'Comm Comm Equipment Permit,COM-CEQ-PMT20-40700001,Phased-Minor Structures,New,'
        '"152 E PECAN ST, City of San Antonio, TX 78205",NULL,2130346.3,13703707.5,'
        '11/30/2020,12/1/2020,20000,NULL,Michael Finkle,1,NULL,NULL\n', bom=True)
    [p], errors, _ = permits.parse(sha, tmp_path)
    assert errors == []
    assert p.submitted_date == date(2020, 11, 30)
    assert p.area_sf is None and p.valuation == 20000
    assert -98.50 < p.longitude < -98.48 and 29.42 < p.latitude < 29.44  # downtown


def test_trade_rows_grouped_into_one_project(tmp_path):
    # one permit #, main sitework row + attached trade permits
    sha = store(tmp_path,
        'Electrical General Permit,COM-SIT-PMT25-40100439,Phased-Site Work,,"6275 CAMP BULLIS RD",,'
        ',,2026-02-17,2026-01-27,,,X,8,,\n'
        'Comm Sitework Permit,COM-SIT-PMT25-40100439,Phased-Site Work,,"6275 CAMP BULLIS RD",,'
        '-98.6,29.6,2025-04-25,2026-01-27,8911500.0,,X,8,,\n'
        'Plumbing Sewer Permit,COM-SIT-PMT25-40100439,Phased-Site Work,,"6275 CAMP BULLIS RD",,'
        ',,2026-02-23,2026-01-27,,1566.0,X,8,,\n')
    [p], errors, _ = permits.parse(sha, tmp_path)
    assert errors == []
    assert p.record_type == "Comm Sitework Permit"  # main row, not the trade row
    assert p.valuation == 8911500.0
    assert p.area_sf == 1566.0                      # filled from another row
    assert p.vested_date == date(2025, 4, 25)
    assert [s.row for s in p.sources] == [1, 2, 3]


def test_duplicate_row_fills_missing_issued_date(tmp_path):
    row = ('Commercial Project Application,COM-PRJ-APP26-39800123,X,,"1 MAIN",,-98.5,29.4,'
           '2026-02-01,{},,,Y,1,,\n')
    sha = store(tmp_path, row.format("") + row.format("2026-06-30"))
    [p], _, _ = permits.parse(sha, tmp_path)
    assert p.issued_date == date(2026, 6, 30)


def test_bad_date_reported_not_dropped(tmp_path):
    sha = store(tmp_path,
        'Comm Remodel Permit,COM-RML-PMT21-1,X,,"A",,-98.5,29.4,20th July,,,,Y,1,,\n'
        'Comm Remodel Permit,COM-RML-PMT21-3,X,,"C",,-98.5,29.4,2021-03-01,2021-03-05,,,Y,1,,\n')
    projects, errors, _ = permits.parse(sha, tmp_path)
    assert [p.native_id for p in projects] == ["COM-RML-PMT21-3"]
    assert [e["native_id"] for e in errors] == ["COM-RML-PMT21-1"]


def test_main_row_chosen_by_real_date_not_text(tmp_path):
    # real case COM-ITM-PMT20-40800001: as text "1/12/2021" sorts before "12/16/2020"
    sha = store(tmp_path,
        'Comm Ice-Teller Machine Permit,COM-ITM-PMT20-40800001,X,,"A",,2141787.7,13675457,'
        '12/16/2020,12/16/2020,,,Y,1,,\n'
        'Comm Ice-Teller Machine Permit,COM-ITM-PMT20-40800001,X,,"A",,2141787.7,13675457,'
        '1/12/2021,12/16/2020,,,Y,1,,\n', bom=True)
    [p], errors, warnings = permits.parse(sha, tmp_path)
    assert errors == [] and not warnings
    assert p.submitted_date == p.issued_date == date(2020, 12, 16)


def test_issued_before_submitted_is_skipped(tmp_path):
    # real case COM-PRJ-APP26-39801039: issued dates blank, 05-19, 07-09; submitted 05-29
    row = ('Commercial Project Application,COM-PRJ-APP26-39801039,X,,"A",,-98.431009,29.595422,'
           '2026-05-29,{},,,Y,1,,\n')
    sha = store(tmp_path, row.format("") + row.format("2026-05-19") + row.format("2026-07-09"))
    [p], errors, warnings = permits.parse(sha, tmp_path)
    assert errors == [] and not warnings
    assert p.issued_date == date(2026, 7, 9)

    sha = store(tmp_path, row.format("2026-05-19"))
    [p], _, warnings = permits.parse(sha, tmp_path)
    assert p.issued_date is None and warnings == {"issued_before_submitted": 1}


def test_swapped_coords_fixed(tmp_path):
    # real case COM-BLG-PMT21-40200066: X holds latitude, Y holds longitude
    sha = store(tmp_path, 'Comm New Building Permit,COM-BLG-PMT21-40200066,X,,"A",,'
                          '29.513084,-98.539018,1/25/2021,3/10/2021,,,Y,1,,\n')
    [p], _, warnings = permits.parse(sha, tmp_path)
    assert (p.longitude, p.latitude) == (-98.539018, 29.513084)
    assert warnings == {"coords_swapped": 1}


def test_unusable_coords_dropped_project_kept(tmp_path):
    sha = store(tmp_path,
        # X lon, Y state plane (COM-FEN-PMT25-40600067); X == Y (COM-RML-PMT25-40000613); zeros
        'Comm Fence Permit,COM-FEN-PMT25-40600067,X,,"A",,-98.476526,13706326.3,2024-02-16,,,,Y,1,,\n'
        'Comm Remodel Permit,COM-RML-PMT25-40000613,X,,"B",,-98.577737,-98.577737,2025-04-15,,,,Y,1,,\n'
        'Comm Fence Permit,COM-FEN-PMT22-1,X,,"C",,0,0,2022-01-01,,,,Y,1,,\n')
    projects, errors, warnings = permits.parse(sha, tmp_path)
    assert errors == [] and len(projects) == 3
    assert all(p.longitude is None and p.latitude is None for p in projects)
    assert warnings == {"coords_dropped": 2}


def test_run_saves_and_links_clean(tmp_path):
    sha = store(tmp_path,
        'Commercial Project Application,COM-PRJ-APP26-1,X,,"A",,-98.5,29.4,2026-01-01,,,,Y,1,,\n')
    rawstore.store(rawstore.open_raw(sha, tmp_path), origin="test", source="opendata_sa",
                   city="san_antonio", native_id=permits.FILES["applications_submitted"],
                   root=tmp_path)
    permits.run(tmp_path / "t.duckdb", tmp_path)
    con = db.connect(tmp_path / "t.duckdb")
    assert [p.native_id for p in db.load(con, db.Project)] == ["COM-PRJ-APP26-1"]
    assert db.check_links(con) == {}
