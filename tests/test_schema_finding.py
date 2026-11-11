import pytest
from pydantic import ValidationError

from noetic.schema import Finding, FindingKind, FindingStatus, SheetRevision

PID = "san_antonio:COM-PRJ-APP26-39800001"
CID = f"{PID}#Fire#0"
SRC = [{"sha256": "a" * 64, "page": 4}]


def finding(**kw):
    base = dict(id=f"{CID}#1", project_id=PID, cycle_id=CID, kind="issue",
                text="Provide fire lane striping per Sec. 503.3.", sources=SRC)
    return Finding(**(base | kw))


def sheet(**kw):
    base = dict(id=f"{PID}#C3.0#0", project_id=PID, sheet_number="C3.0",
                revision=0, sources=SRC)
    return SheetRevision(**(base | kw))


def test_finding_defaults():
    f = finding()
    assert f.kind is FindingKind.ISSUE
    assert f.status is FindingStatus.UNKNOWN
    assert f.is_synthetic is False


def test_only_real_issues_are_eval_labels():
    assert finding().is_eval_label
    assert not finding(kind="condition").is_eval_label
    assert not finding(kind="note").is_eval_label
    assert not finding(is_synthetic=True).is_eval_label


def test_finding_rejects_bad_values():
    for bad in [dict(kind="comment"), dict(status="resolved"), dict(text=""),
                dict(cycle_id="Fire#0"), dict(plan_revision_id="C3.0")]:
        with pytest.raises(ValidationError):
            finding(**bad)


def test_response_cannot_be_open():
    assert finding(applicant_response="Striping added on C3.0",
                   status="answered").status is FindingStatus.ANSWERED
    with pytest.raises(ValidationError):
        finding(applicant_response="Striping added", status="open")


def test_finding_links_to_revision():
    s = sheet()
    f = finding(sheet_number="C3.0", plan_revision_id=s.id)
    assert f.plan_revision_id == s.id


def test_sheet_revision():
    s = sheet(revision="2", document_type="Site Plan", submitted_date="1/15/2026")
    assert s.revision == 2 and s.submitted_date.month == 1
    with pytest.raises(ValidationError):
        sheet(revision=-1)


def test_sheet_revision_needs_a_page():
    with pytest.raises(ValidationError):
        sheet(sources=[{"sha256": "a" * 64}])
