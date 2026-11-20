import json

import httpx

from noetic import rawstore
from noetic.adapters.austin import opendata
from noetic.fetch import Fetcher


def test_acquire_pages_until_short_page(tmp_path, monkeypatch):
    monkeypatch.setenv("SOCRATA_APP_TOKEN", "tok123")
    rows = [f'"2026-{i} PR","C-1000 Commercial Remodel"' for i in range(5)]
    def handler(r: httpx.Request):
        assert r.headers["x-app-token"] == "tok123"
        if r.url.path == "/api/views/abcd-1234.json":
            return httpx.Response(200, json={"id": "abcd-1234", "rowsUpdatedAt": 1794594153})
        if r.url.path == "/resource/abcd-1234.csv":
            assert r.url.params["$order"] == ":id"
            assert r.url.params["$where"] == "starts_with(sub_type, 'C-')"
            off, lim = int(r.url.params["$offset"]), int(r.url.params["$limit"])
            body = "\n".join(['"permit_number","sub_type"', *rows[off:off + lim]]) + "\n"
            return httpx.Response(200, content=body.encode())
        return httpx.Response(404)

    f = Fetcher(source="opendata_austin", city="austin", root=tmp_path, sleep=lambda s: None,
                client=httpx.Client(transport=httpx.MockTransport(handler)))
    out = opendata.acquire({"prc": ("abcd-1234", "starts_with(sub_type, 'C-')")},
                           fetcher=f, page=2)

    assert [(r["file"], r["rows"]) for r in out] == [
        ("(metadata)", None), ("rows 0+", 2), ("rows 2+", 2), ("rows 4+", 1)]
    [e] = rawstore.provenance(out[3]["sha256"], tmp_path)
    assert e["native_id"] == "abcd-1234/rows/4"
    assert "rowsUpdatedAt=1794594153" in e["note"]
    assert "tok123" not in (tmp_path / "manifest.jsonl").read_text()  # token never stored
    assert json.loads(rawstore.open_raw(out[0]["sha256"], tmp_path))["id"] == "abcd-1234"
    assert rawstore.verify(tmp_path).ok


def test_failed_page_stops_dataset(tmp_path):
    def handler(r):
        if r.url.path.endswith(".json"):
            return httpx.Response(200, json={})
        return httpx.Response(404)
    f = Fetcher(source="opendata_austin", city="austin", root=tmp_path, sleep=lambda s: None,
                client=httpx.Client(transport=httpx.MockTransport(handler)))
    out = opendata.acquire({"prc": ("abcd-1234", None)}, fetcher=f)
    assert [r["sha256"] is None for r in out] == [False, True]
