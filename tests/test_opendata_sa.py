import json

import httpx

from noetic import rawstore
from noetic.adapters.san_antonio import opendata
from noetic.fetch import Fetcher


def catalog(resources):
    return json.dumps({"success": True, "result": {"resources": resources}}).encode()


def test_acquire_stores_catalog_and_resources(tmp_path):
    files = {
        "/api/3/action/package_show": catalog([
            {"id": "r1", "name": "PERMITS ISSUED", "format": "CSV",
             "url": "https://data.example.gov/d/permits.csv", "last_modified": "2026-11-08"},
            {"id": "r2", "name": "DATA DICTIONARY", "format": "XLSX",
             "url": "https://data.example.gov/d/dict.xlsx"},
            {"id": "r3", "name": "BROKEN", "format": "CSV",
             "url": "https://data.example.gov/d/missing.csv"},
        ]),
        "/d/permits.csv": b"PERMIT #,PROJECT NAME\n",
        "/d/dict.xlsx": b"PK\x03\x04fake",
    }
    def handler(r):
        body = files.get(r.url.path)
        return httpx.Response(200, content=body) if body else httpx.Response(404)

    f = Fetcher(source="opendata_sa", city="san_antonio", root=tmp_path,
                client=httpx.Client(transport=httpx.MockTransport(handler)),
                sleep=lambda s: None)
    results = opendata.acquire(["building-permits"], fetcher=f)

    assert [r["file"] for r in results] == [
        "(catalog)", "PERMITS ISSUED", "DATA DICTIONARY", "BROKEN"]
    assert results[-1]["sha256"] is None
    assert rawstore.open_raw(results[1]["sha256"], tmp_path) == b"PERMIT #,PROJECT NAME\n"

    [e] = rawstore.provenance(results[1]["sha256"], tmp_path)
    assert e["native_id"] == "building-permits/r1"
    assert "last_modified=2026-11-08" in e["note"]

    r = rawstore.verify(tmp_path)
    assert r.ok, r.summary()
