"""Raw store: every original file, untouched, named by the SHA-256 of its bytes.

Layout:  <root>/<first 2 hex chars>/<full 64-char sha256>

Same bytes -> same path, so storing twice keeps one copy.
Changed bytes -> new hash -> new file; nothing is ever overwritten.
Files are made read-only after writing.

Provenance lives in <root>/manifest.jsonl: one JSON line per acquisition
attempt, append-only. The hash says WHAT a file is; the manifest says WHERE
and WHEN it came from. One file can have many manifest lines (re-downloads).
Failed attempts are logged too, with sha256 = null.
"""

from __future__ import annotations

import hashlib
import json
import os
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

DEFAULT_ROOT = Path(os.environ.get("NOETIC_RAW_ROOT", "raw"))
MANIFEST_NAME = "manifest.jsonl"


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def path_for(sha: str, root: Path = DEFAULT_ROOT) -> Path:
    if len(sha) != 64 or any(c not in "0123456789abcdef" for c in sha):
        raise ValueError(f"not a sha256 hex digest: {sha!r}")
    return root / sha[:2] / sha


def put_bytes(data: bytes, root: Path = DEFAULT_ROOT) -> str:
    """Store bytes exactly as given. Returns their sha256. Idempotent."""
    sha = sha256_bytes(data)
    path = path_for(sha, root)
    if path.exists():
        return sha
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{sha}.{os.getpid()}.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, path)  # atomic: readers never see a half-written file
    path.chmod(0o444)
    return sha


def open_raw(sha: str, root: Path = DEFAULT_ROOT) -> bytes:
    """Read a stored file back by its hash."""
    return path_for(sha, root).read_bytes()


# ---------------------------------------------------------------- manifest


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _append_manifest(entry: dict, root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    line = (json.dumps(entry, sort_keys=True) + "\n").encode("utf-8")
    # O_APPEND + a single write: concurrent writers can't interleave a line.
    fd = os.open(root / MANIFEST_NAME, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def store(
    data: bytes,
    *,
    origin: str,
    source: str,
    city: str,
    native_id: str | None = None,
    content_type: str | None = None,
    status: int | None = None,
    final_url: str | None = None,
    note: str | None = None,
    root: Path = DEFAULT_ROOT,
) -> str:
    """Save bytes AND log where they came from. Returns the sha256.

    origin: the URL, or a non-URL origin such as "records_request:SA-2026-0412"
            or "partner:acme_engineering/2026-11-08".
    source: which adapter/dataset, e.g. "opendata_sa", "buildsa_status".
    """
    sha = put_bytes(data, root)
    _append_manifest(
        {
            "sha256": sha,
            "origin": origin,
            "source": source,
            "city": city,
            "native_id": native_id,
            "content_type": content_type,
            "status": status,
            "final_url": final_url,
            "bytes": len(data),
            "fetched_at": _now(),
            "note": note,
        },
        root,
    )
    return sha


def record_failure(
    *,
    origin: str,
    source: str,
    city: str,
    native_id: str | None = None,
    status: int | None = None,
    error: str,
    root: Path = DEFAULT_ROOT,
) -> None:
    """Log an attempt that produced no file (404, timeout, login wall...)."""
    _append_manifest(
        {
            "sha256": None,
            "origin": origin,
            "source": source,
            "city": city,
            "native_id": native_id,
            "status": status,
            "fetched_at": _now(),
            "error": error,
        },
        root,
    )


def iter_manifest(root: Path = DEFAULT_ROOT) -> Iterator[dict]:
    path = root / MANIFEST_NAME
    if not path.exists():
        return
    with path.open(encoding="utf-8") as f:
        for line in f:
            if line.strip():
                yield json.loads(line)


def provenance(sha: str, root: Path = DEFAULT_ROOT) -> list[dict]:
    """Every manifest entry for a file: where and when it was acquired."""
    return [e for e in iter_manifest(root) if e["sha256"] == sha]


def latest(native_id: str, root: Path = DEFAULT_ROOT) -> str | None:
    """sha256 of the most recent successful acquisition of native_id."""
    shas = [e["sha256"] for e in iter_manifest(root)
            if e.get("native_id") == native_id and e["sha256"]]
    return shas[-1] if shas else None


# ------------------------------------------------------------------ verify


@dataclass
class VerifyReport:
    files_checked: int = 0
    manifest_lines: int = 0
    corrupt: list[str] = field(default_factory=list)       # bytes != name
    missing: list[str] = field(default_factory=list)       # in manifest, no file
    orphans: list[str] = field(default_factory=list)       # file, no manifest line
    writable: list[str] = field(default_factory=list)      # lost read-only bit
    stray: list[str] = field(default_factory=list)         # .tmp or misplaced files
    bad_manifest_lines: list[int] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not (self.corrupt or self.missing or self.orphans or self.writable
                    or self.stray or self.bad_manifest_lines)

    def summary(self) -> str:
        lines = [f"files checked:   {self.files_checked}",
                 f"manifest lines:  {self.manifest_lines}"]
        for name in ("corrupt", "missing", "orphans", "writable", "stray",
                     "bad_manifest_lines"):
            items = getattr(self, name)
            if items:
                lines.append(f"{name}: {len(items)}")
                lines += [f"  {x}" for x in items[:20]]
                if len(items) > 20:
                    lines.append(f"  ... and {len(items) - 20} more")
        lines.append("OK" if self.ok else "PROBLEMS FOUND")
        return "\n".join(lines)


def _hash_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def verify(root: Path = DEFAULT_ROOT) -> VerifyReport:
    """Check the store is intact. Read-only: reports problems, fixes nothing."""
    r = VerifyReport()

    referenced: set[str] = set()
    mpath = root / MANIFEST_NAME
    if mpath.exists():
        with mpath.open(encoding="utf-8") as f:
            for n, line in enumerate(f, start=1):
                if not line.strip():
                    continue
                r.manifest_lines += 1
                try:
                    sha = json.loads(line).get("sha256")
                except (json.JSONDecodeError, AttributeError):
                    r.bad_manifest_lines.append(n)
                    continue
                if sha:
                    referenced.add(sha)

    stored: set[str] = set()
    if root.exists():
        for p in root.rglob("*"):
            if not p.is_file() or p == mpath:
                continue
            rel = str(p.relative_to(root))
            name = p.name
            valid_name = (len(name) == 64 and all(c in "0123456789abcdef" for c in name)
                          and p.parent.parent == root and p.parent.name == name[:2])
            if not valid_name:
                r.stray.append(rel)
                continue
            r.files_checked += 1
            stored.add(name)
            if _hash_file(p) != name:
                r.corrupt.append(rel)
            if os.access(p, os.W_OK):
                r.writable.append(rel)

    r.missing = sorted(referenced - stored)
    r.orphans = sorted(stored - referenced)
    r.corrupt.sort()
    r.writable.sort()
    r.stray.sort()
    return r


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="noetic-raw", description="Raw store tools")
    sub = ap.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("verify", help="check every stored file against its hash")
    v.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = ap.parse_args(argv)

    report = verify(args.root)
    print(report.summary())
    return 0 if report.ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
