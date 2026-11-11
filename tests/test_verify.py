import json

from noetic import rawstore

KW = dict(origin="https://x.gov/a", source="s", city="c")


def test_clean_store_is_ok(tmp_path):
    rawstore.store(b"one", root=tmp_path, **KW)
    rawstore.store(b"two", root=tmp_path, **KW)
    rawstore.record_failure(origin="https://x.gov/404", source="s", city="c",
                            status=404, error="nf", root=tmp_path)
    r = rawstore.verify(tmp_path)
    assert r.ok, r.summary()
    assert (r.files_checked, r.manifest_lines) == (2, 3)


def test_empty_store_is_ok(tmp_path):
    assert rawstore.verify(tmp_path / "nothing").ok


def test_detects_tampered_file(tmp_path):
    sha = rawstore.store(b"original", root=tmp_path, **KW)
    p = rawstore.path_for(sha, tmp_path)
    p.chmod(0o644)
    p.write_bytes(b"edited")
    p.chmod(0o444)
    r = rawstore.verify(tmp_path)
    assert not r.ok and len(r.corrupt) == 1


def test_detects_missing_file(tmp_path):
    sha = rawstore.store(b"gone", root=tmp_path, **KW)
    rawstore.path_for(sha, tmp_path).unlink()
    r = rawstore.verify(tmp_path)
    assert r.missing == [sha]


def test_detects_orphan(tmp_path):
    sha = rawstore.put_bytes(b"no manifest line", root=tmp_path)
    r = rawstore.verify(tmp_path)
    assert r.orphans == [sha]


def test_detects_writable(tmp_path):
    sha = rawstore.store(b"x", root=tmp_path, **KW)
    rawstore.path_for(sha, tmp_path).chmod(0o644)
    assert len(rawstore.verify(tmp_path).writable) == 1


def test_detects_stray_files(tmp_path):
    rawstore.store(b"x", root=tmp_path, **KW)
    (tmp_path / "ab").mkdir(exist_ok=True)
    (tmp_path / "ab" / "leftover.tmp").write_bytes(b"half")
    (tmp_path / "notes.txt").write_text("hi")
    r = rawstore.verify(tmp_path)
    assert sorted(r.stray) == ["ab/leftover.tmp", "notes.txt"]


def test_detects_bad_manifest_line(tmp_path):
    rawstore.store(b"x", root=tmp_path, **KW)
    with (tmp_path / "manifest.jsonl").open("a") as f:
        f.write("{not json\n")
        f.write(json.dumps([1, 2]) + "\n")
    r = rawstore.verify(tmp_path)
    assert r.bad_manifest_lines == [2, 3]


def test_cli_exit_codes(tmp_path, capsys):
    rawstore.store(b"x", root=tmp_path, **KW)
    assert rawstore.main(["verify", "--root", str(tmp_path)]) == 0
    assert "OK" in capsys.readouterr().out
    rawstore.put_bytes(b"orphan", root=tmp_path)
    assert rawstore.main(["verify", "--root", str(tmp_path)]) == 1
    assert "PROBLEMS FOUND" in capsys.readouterr().out
