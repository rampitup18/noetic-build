import os

import pytest

from noetic import rawstore


def test_roundtrip(tmp_path):
    sha = rawstore.put_bytes(b"PERMIT #,PROJECT NAME\n", root=tmp_path)
    assert rawstore.open_raw(sha, root=tmp_path) == b"PERMIT #,PROJECT NAME\n"


def test_same_bytes_stored_once(tmp_path):
    a = rawstore.put_bytes(b"same", root=tmp_path)
    b = rawstore.put_bytes(b"same", root=tmp_path)
    assert a == b
    files = [p for p in tmp_path.rglob("*") if p.is_file()]
    assert len(files) == 1


def test_changed_bytes_get_new_file(tmp_path):
    a = rawstore.put_bytes(b"version 1", root=tmp_path)
    b = rawstore.put_bytes(b"version 2", root=tmp_path)
    assert a != b
    assert rawstore.open_raw(a, root=tmp_path) == b"version 1"
    assert rawstore.open_raw(b, root=tmp_path) == b"version 2"


def test_path_layout(tmp_path):
    sha = rawstore.put_bytes(b"x", root=tmp_path)
    assert rawstore.path_for(sha, tmp_path) == tmp_path / sha[:2] / sha


def test_stored_file_is_read_only(tmp_path):
    sha = rawstore.put_bytes(b"original", root=tmp_path)
    path = rawstore.path_for(sha, tmp_path)
    assert not os.access(path, os.W_OK)


def test_no_tmp_files_left(tmp_path):
    rawstore.put_bytes(b"data", root=tmp_path)
    assert not list(tmp_path.rglob("*.tmp"))


def test_rejects_bad_hash(tmp_path):
    with pytest.raises(ValueError):
        rawstore.path_for("../../etc/passwd", tmp_path)
