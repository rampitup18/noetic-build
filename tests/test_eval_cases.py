import csv

from noetic import db, rawstore
from noetic import eval_cases as ec
from noetic.exports import training as tr
from noetic.schema import Project


def row(permit, track, group, complete=True, disc=1, specific=0):
    return {"permit_number": permit, "name": f"{track} - x", "track": track,
            "record_status": "Issued" if complete else "Under Review", "complete": complete,
            "disciplines_sent_back": "; ".join(f"D{i}" for i in range(disc)),
            "specific_reasons": specific, "tech_send_back_rounds": disc, "group": group}


def test_select_meets_track_minimums_one_per_group_then_alternates():
    rows = ([row(f"CP{i}", "Complex Plans", f"g{i}", disc=9) for i in range(6)]
            + [row("SW1", "Site Work", "gs1", disc=1), row("SW2", "Site Work", "gs1", disc=1)]
            + [row("MP1", "Minor Plans", "gm1", complete=False, disc=5)])
    rows.sort(key=lambda r: (not r["complete"], -r["tech_send_back_rounds"]))
    picked = ec.select(rows, main=4, alternates=2, min_per_track=1)
    main = [p["permit_number"] for p in picked if p["role"] == "main"]
    assert {"SW1", "MP1"} <= set(main)  # track minimums beat higher-ranked Complex Plans
    assert "SW2" not in [p["permit_number"] for p in picked]  # same site group as SW1
    assert [p["priority"] for p in picked] == [1, 2, 3, 4, 5, 6]
    assert [p["role"] for p in picked].count("alternate") == 2


def test_candidates_eval_only_with_technical_send_back(tmp_path):
    con = db.connect(tmp_path / "t.duckdb")
    db.save(con, [Project(id=f"san_antonio:{n}", city="san_antonio", native_id=n,
                          native_status=s, work_type="Remodel", sources=[{"sha256": "a" * 64}])
                  for n, s in (("A", "Issued"), ("B", "Under Review"), ("C", "Issued"))])

    def ex(permit, split, phase, sent_back, tier="outcome"):
        return {"permit_number": permit, "split": split, "group": permit,
                "input": {"name": "Complex Plans - x", "submitted_date": "2026-10-01",
                          "round": 0, "review_phase": phase, "discipline": "Fire"},
                "label": {"sent_back": sent_back, "tier": tier}}

    rows = ec.candidates([ex("A", "eval", "Technical Review", True, "secondary"),
                          ex("B", "eval", "Completeness Review", True),  # not technical
                          ex("C", "train", "Technical Review", True)], con)  # not eval
    assert [(r["permit_number"], r["complete"], r["austin_case"], r["specific_reasons"])
            for r in rows] == [("A", True, "C-1000 Commercial Remodel", 1)]


def test_ingest_matches_files_to_cases_and_is_idempotent(tmp_path):
    cases = tmp_path / "cases.csv"
    with cases.open("w", newline="") as f:
        w = csv.DictWriter(f, ["permit_number", "role"])
        w.writeheader()
        w.writerows([{"permit_number": "COM-PRJ-APP26-39800001", "role": "main"},
                     {"permit_number": "COM-PRJ-APP26-39800002", "role": "main"},
                     {"permit_number": "COM-PRJ-APP26-39800003", "role": "alternate"}])
    d = tmp_path / "delivery"
    (d / "COM-PRJ-APP26-39800001").mkdir(parents=True)
    (d / "COM-PRJ-APP26-39800001" / "plans_sub1.pdf").write_bytes(b"%PDF-1.7 a")
    (d / "COM-PRJ-APP26-39800001" / "issues.xlsx").write_bytes(b"PK x")
    (d / "cover_letter.pdf").write_bytes(b"%PDF-1.7 letter")
    (d / ".DS_Store").write_bytes(b"x")
    root = tmp_path / "raw"

    r = ec.ingest(d, "SA-2026-0412", cases, root)
    assert r["files_per_case"] == {"COM-PRJ-APP26-39800001": {".pdf": 1, ".xlsx": 1}}
    assert r["main_cases_missing"] == ["COM-PRJ-APP26-39800002"]
    assert r["unmatched_files"] == ["cover_letter.pdf"]
    assert (r["new_files"], r["already_stored"]) == (3, 0)
    [e] = [e for e in rawstore.iter_manifest(root) if e["native_id"].endswith("issues.xlsx")]
    assert e["origin"] == "records_request:SA-2026-0412/COM-PRJ-APP26-39800001/issues.xlsx"
    assert ec.ingest(d, "SA-2026-0412", cases, root)["already_stored"] == 3
    assert rawstore.verify(root).ok


def test_requested_case_in_train_is_a_leak():
    e = {"example_id": "x", "permit_number": "COM-1", "split": "train", "group": "COM-1",
         "input": {"address": None, "longitude": None, "latitude": None,
                   "submitted_date": "2026-01-01", "scope_of_work": None},
         "label": {}}
    from datetime import date
    assert tr.leak_checks([e], date(2026, 9, 1), {"COM-1"})["requested_case_in_train"] == \
        ["COM-1"]
