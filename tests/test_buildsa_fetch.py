"""BuildSA fetch tests against a fake Accela server (no network)."""

import json

import httpx

from noetic import rawstore
from noetic.adapters.san_antonio import buildsa
from noetic.fetch import Fetcher

PERMIT = "COM-PRJ-APP26-39800001"
DETAIL = (f'<div id="tab-processing_status"></div>Record {PERMIT}: '
          'Commercial Project Application Record Status: Issued').encode()


def fake_accela(calls):
    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path))
        if req.url.path.endswith("GlobalSearchResults.aspx"):
            q = req.url.params["QueryText"]
            if q == PERMIT:
                return httpx.Response(302, headers={
                    "location": "/COSA/Cap/CapDetail.aspx?capID1=REC26",
                    "set-cookie": "ASP.NET_SessionId=abc; path=/"})
            return httpx.Response(200, content=b"<html>No records found.</html>")
        if req.url.path.endswith("CapDetail.aspx"):
            return httpx.Response(200, content=DETAIL)
        if req.url.path.endswith("GetProcessingData"):
            assert req.headers.get("cookie") == "ASP.NET_SessionId=abc"  # same session
            assert json.loads(req.content) == buildsa.WORKFLOW_BODY
            return httpx.Response(200, json={"d": "<div>Completeness Review</div>"})
        return httpx.Response(404)
    return handler


def fetcher(tmp_path, calls):
    return Fetcher(source="buildsa", city="san_antonio", root=tmp_path, sleep=lambda s: None,
                   client=httpx.Client(transport=httpx.MockTransport(fake_accela(calls)),
                                       follow_redirects=True,
                                       base_url="https://aca-prod.accela.com"))


def test_record_and_workflow_stored(tmp_path):
    calls = []
    r = buildsa.fetch_record(fetcher(tmp_path, calls), PERMIT)
    assert r["result"] == "ok"
    assert [c[0] for c in calls] == ["GET", "GET", "POST"]
    assert rawstore.open_raw(r["page_sha"], tmp_path) == DETAIL
    wf = json.loads(rawstore.open_raw(r["workflow_sha"], tmp_path))
    assert "Completeness Review" in wf["d"]

    assert rawstore.latest(buildsa.workflow_native_id(PERMIT), tmp_path) == r["workflow_sha"]
    [e] = rawstore.provenance(r["workflow_sha"], tmp_path)
    assert e["note"].startswith("POST {")
    [e] = rawstore.provenance(r["page_sha"], tmp_path)
    assert "CapDetail.aspx" in e["final_url"]
    assert rawstore.verify(tmp_path).ok


def test_missing_record_never_calls_workflow(tmp_path):
    # the page method answers for the LAST record in the session, so calling it
    # after a failed lookup would store another record's history under this permit
    calls = []
    r = buildsa.fetch_record(fetcher(tmp_path, calls), "COM-PRJ-APP26-00000000")
    assert r["result"] == "not_found"
    assert [c[0] for c in calls] == ["GET"]
    failures = [e for e in rawstore.iter_manifest(tmp_path) if e["sha256"] is None]
    assert failures[0]["native_id"] == "buildsa/record/COM-PRJ-APP26-00000000"
