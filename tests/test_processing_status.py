"""Processing Status parser tests. HTML mirrors the real BuildSA markup."""

from datetime import date

from noetic.adapters.san_antonio import processing_status as ps
from noetic.schema import FindingKind, ReviewOutcome

PID = "san_antonio:COM-PRJ-APP26-39800001"
SHA = "b" * 64
SPAN = '<span style="font-size:1.1em;font-weight:bold;color:#333;">{}</span>'


def entry(status, on, due="01/25/2026", assigned="David Mendoza", by="David Mendoza",
          comment=None):
    s = (f"<td class='ACA_ALeft' width='30%'>Due on {SPAN.format(due)}, assigned to "
         f"{SPAN.format(assigned)}<br>Marked as {SPAN.format(status)} on {SPAN.format(on)} "
         f"by {SPAN.format(by)}</td></tr></table>")
    if comment:
        s += ("<table><tr><td><span style='font-size:1.2em;' class='ACA_Comments'>Comment:</span>"
              f"</td><td>&nbsp;&nbsp;</td><td><span>{comment}</span></td></tr></table>")
    return s


def task(name, *entries):
    return (f"<tr><td><img title='complete' src='/COSA/app_themes/Default/assets/complete.png' "
            f"alt='Complete' /></td><td class='ACA_ALeft' width='770px' >{name}</td></tr>"
            + "".join(entries))


WORKFLOW = "".join([
    task("Application Intake", entry("Received Online", "01/01/2026", by="COSA Admin")),
    task("Completeness Review Zoning",
         entry("Under Review", "01/01/2026", by="COSA Admin"),
         entry("Approved", "01/05/2026", by="Marcos Rivera", assigned="Marcos Rivera",
               comment="Bar use permitted by right in the FBZ T4-2 &amp; AHOD base zone.")),
    task("Technical Review - Addressing"),  # task never started: no entries
    task("Technical Review - Commercial Building",
         entry("Under Review", "01/07/2026", assigned="Jasmine Cigarroa", by="Charles Koehl"),
         entry("Additional Information Required", "01/16/2026"),
         entry("Additional Information Received", "06/10/2026", by="EPermit User"),
         entry("Under Review", "06/12/2026"),
         entry("Approved", "06/20/2026")),
    task("Technical Review - Fire", entry("TBD", "TBD", due="TBD", assigned="TBD", by="TBD")),
    task("Technical Review - Sign", entry("Not Applicable", "01/05/2026")),
    task("Fees Due", entry("Paid", "01/07/2026", by="COSA Admin")),
    task("Post Permit Review - Fire", entry("Under Review", "07/01/2026")),
])


def records():
    return ps.to_records(PID, SHA, WORKFLOW)


def test_parse_tasks_reads_every_entry_and_comment():
    tasks = dict(ps.parse_tasks(WORKFLOW))
    assert len(tasks["Technical Review - Commercial Building"]) == 5
    assert tasks["Technical Review - Addressing"] == []
    [_, approved] = tasks["Completeness Review Zoning"]
    assert approved.comment == "Bar use permitted by right in the FBZ T4-2 & AHOD base zone."


def test_only_review_tasks_become_cycles():
    cycles, _, _ = records()
    assert {c.discipline for c in cycles} == {
        "Completeness Review Zoning", "Technical Review - Commercial Building",
        "Post Permit Review - Fire"}  # no intake/fees; TBD / N/A / empty tasks skipped


def test_rounds_split_on_additional_information_required():
    cycles, _, _ = records()
    cb = sorted((c for c in cycles if c.discipline.endswith("Commercial Building")),
                key=lambda c: c.cycle_number)
    assert [(c.cycle_number, c.outcome) for c in cb] == [
        (0, ReviewOutcome.CHANGES_REQUIRED), (1, ReviewOutcome.APPROVED)]
    assert (cb[0].started_date, cb[0].completed_date) == (date(2026, 1, 7), date(2026, 1, 16))
    assert (cb[1].started_date, cb[1].completed_date) == (date(2026, 6, 10), date(2026, 6, 20))
    assert cb[0].reviewer == "David Mendoza"  # who marked it, not the system user
    assert cb[0].id == f"{PID}#Technical Review - Commercial Building#0"


def test_open_round_is_in_review_with_no_completion():
    cycles, _, _ = records()
    [pp] = [c for c in cycles if c.discipline == "Post Permit Review - Fire"]
    assert pp.outcome is ReviewOutcome.IN_REVIEW and pp.completed_date is None


def test_comments_become_notes_not_eval_labels():
    _, notes, _ = records()
    [n] = notes
    assert n.kind is FindingKind.NOTE and not n.is_eval_label
    assert n.cycle_id == f"{PID}#Completeness Review Zoning#0"
    assert n.native_number == "Approved 01/05/2026"


def test_system_comments_dropped():
    wf = task("Technical Review - Fire",
              entry("Additional Information Required", "02/01/2026",
                    comment="Provide fire lane striping."),
              entry("Additional Information Received", "02/10/2026",
                    comment="Review package submitted by: PUBLICUSER52619"))
    _, notes, _ = ps.to_records(PID, SHA, wf)
    assert [n.text for n in notes] == ["Provide fire lane striping."]


def test_tbd_due_date_is_empty():
    wf = task("Technical Review - Drainage", entry("Under Review", "03/01/2026", due="TBD"))
    [c], _, _ = ps.to_records(PID, SHA, wf)
    assert c.due_date is None and c.started_date == date(2026, 3, 1)


def test_unmapped_status_reported():
    wf = task("Technical Review - Zoning", entry("Post Permit Review Required", "02/01/2026"))
    [c], _, unmapped = ps.to_records(PID, SHA, wf)
    assert c.outcome is ReviewOutcome.UNKNOWN
    assert unmapped == {"Post Permit Review Required": 1}


def field(label, value):
    return (f"<div class='MoreDetail_ItemColASI MoreDetail_ItemCol1' style='width:385px'>\n"
            f"  <span class='ACA_SmLabelBolder font11px'>{label}: </span>\n</div>\n"
            f"<div class='MoreDetail_ItemColASI MoreDetail_ItemCol2'>\n"
            f"  <span class='ACA_SmLabel ACA_SmLabel_FontSize'>{value}</span>\n</div>")


def test_record_details_from_page():
    title = '<div class="MoreDetail_ItemTitle MoreDetail_ItemCol1 font12px">{}</div>'
    page = ('<span class="ACA_SmLabel">Record Status:</span>&nbsp;'
            '<span id="ctl00_lblRecordStatus" class="ACA_SmLabel">Issued</span>'
            + title.format("COMMERCIAL PERMIT TYPE")
            + field("Is this project going to be phased?", "Yes")
            + field("Complete New Building", "Yes") + field("Remodel", "No")
            + field("Sitework (standalone)", "Yes")
            + title.format("GENERAL PROJECT INFORMATION")
            + field("Scope of Work", "New retail &amp; parking\n\n***2024 I-Codes***")
            + field("Swimming Pool", "Yes"))  # outside the permit type section
    assert ps.record_details(page) == {
        "native_status": "Issued",
        "work_type": "Complete New Building; Sitework (standalone)",
        "description": "New retail & parking\n\n***2024 I-Codes***"}
    assert ps.record_details("<html>nothing</html>") == {
        "native_status": None, "work_type": None, "description": None}
