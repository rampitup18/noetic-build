import json
from collections import Counter
from datetime import date

from noetic import db
from noetic.exports import training as tr
from noetic.schema import Finding, Project, ReviewCycle

SRC = [{"sha256": "a" * 64}]


def proj(n, submitted, **kw):
    return Project(id=f"san_antonio:{n}", city="san_antonio", native_id=n,
                   record_type="Commercial Project Application", submitted_date=submitted,
                   sources=SRC, **kw)


def test_clean_scope_strips_staff_notes_only():
    assert tr.clean_scope("**2024 ICC Codes**\r\nparking lot\r\n"
                          "**07/13/2026 - Separate Fence permit required**dmendoza") == \
        "**2024 ICC Codes**\r\nparking lot"
    assert tr.clean_scope("**2024 ICC Codes**\r\n9/29/2026 - permit issued. **lzavala**"
                          "\r\nbuild wall").endswith("build wall")
    assert tr.clean_scope("New 2-story office, 12,000 sf") == "New 2-story office, 12,000 sf"


def test_groups_by_street_location_and_permit_reference():
    ps = [proj("COM-PRJ-APP26-00000001", "2026-01-01", address="1 MAIN ST, City of SA"),
          proj("COM-PRJ-APP26-00000002", "2026-02-01", address="1  main st, x"),  # street
          proj("COM-PRJ-APP26-00000003", "2026-03-01", longitude=-98.48001, latitude=29.4),
          proj("COM-PRJ-APP26-00000004", "2026-04-01", longitude=-98.48003, latitude=29.4),
          proj("COM-PRJ-APP26-00000005", "2026-05-01",
               description="building portion of COM-PRJ-APP26-00000001"),  # permit ref
          proj("COM-PRJ-APP26-00000006", "2026-06-01", address="9 ELM ST")]
    g = tr.group_projects(ps)
    assert len({g[p.id] for p in ps[:2]} | {g[ps[4].id]}) == 1
    assert g[ps[2].id] == g[ps[3].id] != g[ps[0].id]
    assert g[ps[5].id] == "COM-PRJ-APP26-00000006"


def test_group_spanning_cutoff_goes_to_train():
    ps = [proj(f"COM-PRJ-APP26-0000000{i}", f"2026-0{i}-01") for i in range(1, 6)]
    ps.append(proj("COM-PRJ-APP26-00000009", "2026-09-01", address="1 MAIN ST"))
    ps[0] = ps[0].model_copy(update={"address": "1 MAIN ST"})  # same site, months earlier
    split, cutoff = tr.assign_splits(ps, holdout=0.2)
    assert cutoff == date(2026, 5, 1)
    assert split["san_antonio:COM-PRJ-APP26-00000009"][0] == "train"  # its site started in Jan
    assert split["san_antonio:COM-PRJ-APP26-00000005"][0] == "eval"


def ex(split, group, submitted, sent_back, scope=None, address=None, reasons=()):
    return {"example_id": f"{group}#{submitted}", "project_id": group, "permit_number": group,
            "split": split, "group": group,
            "input": {"scope_of_work": scope, "address": address, "longitude": None,
                      "latitude": None, "submitted_date": submitted, "review_phase": "T",
                      "discipline": "Fire", "round": 0},
            "label": {"sent_back": sent_back, "reasons": list(reasons), "tier": "outcome"}}


def test_leak_checks_find_planted_leaks():
    cutoff = date(2026, 9, 1)
    clean = [ex("train", "A", "2026-01-01", True, address="1 MAIN ST"),
             ex("eval", "B", "2026-10-01", False, address="9 ELM ST")]
    assert not any(tr.leak_checks(clean, cutoff).values())
    leaky = clean + [ex("eval", "A", "2026-10-02", True),                    # group in both
                     ex("eval", "C", "2026-08-01", True, address="1 MAIN ST"),  # early + site
                     ex("train", "D", "2026-02-01", True,
                        scope="x **3/1/2026 - note**bob")]                  # staff note
    leaks = tr.leak_checks(leaky, cutoff)
    assert leaks["group_in_both_splits"] == ["A"]
    assert leaks["eval_site_seen_in_train"] == ["street:1 MAIN ST"]
    assert len(leaks["eval_submitted_before_cutoff"]) == 1
    assert len(leaks["staff_note_in_input"]) == 1


def test_auc():
    assert tr._auc([0.1, 0.9], [False, True]) == 1.0
    assert tr._auc([0.5, 0.5], [False, True]) == 0.5
    assert tr._auc([0.2, 0.2], [True, True]) is None


def test_export_end_to_end(tmp_path):
    con = db.connect(tmp_path / "t.duckdb")
    ps = [proj(f"COM-PRJ-APP26-0000000{i}", f"2026-0{i}-01", address=f"{i} MAIN ST",
               description="Remodel **3/3/2026 - added scope**amy" if i == 1 else "Remodel")
          for i in range(1, 6)]
    db.save(con, ps)
    cycles, notes = [], []
    for p in ps:
        for n, outcome in enumerate(["changes_required", "approved", "in_review"]):
            cid = f"{p.id}#Technical Review - Fire#{n}"
            cycles.append(ReviewCycle(id=cid, project_id=p.id, discipline=
                                      "Technical Review - Fire", cycle_number=n,
                                      outcome=outcome, sources=SRC))
            notes.append(Finding(id=f"{cid}#note0", project_id=p.id, cycle_id=cid,
                                 kind="note", text="Show fire lane.", sources=SRC))
    db.save(con, cycles)
    db.save(con, notes)

    s = tr.export(con, tmp_path / "out")
    rows = [json.loads(line) for line in (tmp_path / "out/examples.jsonl").open()]
    assert len(rows) == 10 and s["excluded_rounds"] == {"in_review": 5}
    first = next(r for r in rows if r["permit_number"].endswith("1") and r["input"]["round"] == 0)
    assert first["input"]["scope_of_work"] == "Remodel"  # staff note stripped
    assert (first["input"]["review_phase"], first["input"]["discipline"]) == (
        "Technical Review", "Fire")
    assert first["label"] == {"sent_back": True, "reasons": ["Show fire lane."],
                              "tier": "secondary"}
    approved = next(r for r in rows if r["input"]["round"] == 1)
    assert approved["label"]["reasons"] == []  # notes on approvals aren't labels
    assert s["cutoff_submitted_date"] == "2026-05-01"
    assert s["labels"]["eval"]["examples"] == 2
    assert not any(s["leak_checks"].values())
    assert s["baseline"]["eval_sent_back_rate"] == 0.5
    assert "permit_number,project_id,split" in (tmp_path / "out/splits.csv").read_text()


def test_redact_contacts():
    assert tr.redact("Call Rosa (210) 207-1111 or rosa.garcia@sanantonio.gov.") == \
        "Call Rosa [phone] or [email]."
    assert tr.redact("Provide 2 exits per IBC 1006.2.1") == "Provide 2 exits per IBC 1006.2.1"


def test_boilerplate_reasons_do_not_make_secondary_labels(tmp_path):
    con = db.connect(tmp_path / "t.duckdb")
    n = tr.BOILERPLATE_PROJECTS
    ps = [proj(f"COM-PRJ-APP26-{i:08d}", f"2026-01-{i + 1:02d}") for i in range(n)]
    db.save(con, ps)
    cycles, notes = [], []
    for i, p in enumerate(ps):
        cid = f"{p.id}#Technical Review - Plumbing#0"
        cycles.append(ReviewCycle(id=cid, project_id=p.id, discipline=
                                  "Technical Review - Plumbing", cycle_number=0,
                                  outcome="changes_required", sources=SRC))
        notes.append(Finding(id=f"{cid}#note0", project_id=p.id, cycle_id=cid, kind="note",
                             text="Please see comments in Plan Room.", sources=SRC))
        if i == 0:
            notes.append(Finding(id=f"{cid}#note1", project_id=p.id, cycle_id=cid, kind="note",
                                 text="Run sanitary independently of the interceptor.",
                                 sources=SRC))
    db.save(con, cycles)
    db.save(con, notes)
    examples, _, _, meta = tr.build_examples(con)
    tiers = Counter(e["label"]["tier"] for e in examples)
    assert tiers == {"outcome": n - 1, "secondary": 1}
    assert meta["send_backs_with_only_boilerplate"] == n - 1
