from noetic import rawstore

KW = dict(source="opendata_sa", city="san_antonio")
URL = "https://data.sanantonio.gov/permits.csv"


def test_store_writes_file_and_manifest_line(tmp_path):
    sha = rawstore.store(b"csv bytes", origin=URL, content_type="text/csv",
                         status=200, root=tmp_path, **KW)
    assert rawstore.open_raw(sha, tmp_path) == b"csv bytes"
    [entry] = list(rawstore.iter_manifest(tmp_path))
    assert entry["sha256"] == sha
    assert entry["origin"] == URL
    assert entry["city"] == "san_antonio"
    assert entry["bytes"] == 9
    assert entry["fetched_at"].endswith("Z")


def test_redownload_one_file_two_lines(tmp_path):
    a = rawstore.store(b"same", origin=URL, root=tmp_path, **KW)
    b = rawstore.store(b"same", origin=URL, root=tmp_path, **KW)
    assert a == b
    assert len(rawstore.provenance(a, tmp_path)) == 2
    assert len([p for p in tmp_path.rglob("*") if p.is_file()]) == 2  # file + manifest


def test_non_url_origin(tmp_path):
    sha = rawstore.store(b"%PDF-1.7", origin="records_request:SA-2026-0412",
                         native_id="COM-PRJ-APP26-39800001", root=tmp_path, **KW)
    [entry] = rawstore.provenance(sha, tmp_path)
    assert entry["origin"] == "records_request:SA-2026-0412"
    assert entry["native_id"] == "COM-PRJ-APP26-39800001"


def test_failure_logged_without_file(tmp_path):
    rawstore.record_failure(origin=URL, status=404, error="not found",
                            root=tmp_path, **KW)
    [entry] = list(rawstore.iter_manifest(tmp_path))
    assert entry["sha256"] is None
    assert entry["status"] == 404
    assert not [p for p in tmp_path.rglob("*") if p.is_file() and p.name != "manifest.jsonl"]


def test_manifest_is_append_only(tmp_path):
    rawstore.store(b"one", origin=URL, root=tmp_path, **KW)
    first = (tmp_path / "manifest.jsonl").read_text()
    rawstore.store(b"two", origin=URL, root=tmp_path, **KW)
    assert (tmp_path / "manifest.jsonl").read_text().startswith(first)


def test_empty_store_has_no_entries(tmp_path):
    assert list(rawstore.iter_manifest(tmp_path)) == []
