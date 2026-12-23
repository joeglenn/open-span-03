"""Hostile archives for the backup proof: copies of a good archive with one thing changed.

    hostile.py <good archive> <out archive> <what> [extra]

what: copy-program (a table's COPY statement in db.dump becomes COPY ... FROM PROGRAM),
comment-sql (a COMMENT entry's SQL becomes COPY ... TO PROGRAM: not row data, so it must be
ignored), symlink (data.tar holds a link to /etc), traversal (data.tar holds ../x), sparse (a
100 GiB sparse member; `extra` = a directory for the scratch file), many (7 GiB sparse members,
together more than the free space of the disk that holds the directory `extra`), part-name (the
manifest names a part ../evil). Every part's size and sha256 in the manifest are made to match, as
whoever made such an archive would.
"""

from __future__ import annotations

import hashlib
import io
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path

PROGRAM = b"touch /tmp/openspan03-pwned"


def read(path: str) -> dict[str, bytes]:
    with tarfile.open(path) as tar:
        return {m.name: tar.extractfile(m).read() for m in tar.getmembers() if m.isfile()}  # type: ignore[union-attr]


def write(path: str, parts: dict[str, bytes], names: dict[str, bytes] | None = None) -> None:
    manifest = parts["manifest.json"].decode()
    for name, data in parts.items():
        if name == "manifest.json":
            continue
        manifest = re.sub(
            r'\{"name": "%s", "bytes": \d+, "sha256": "[0-9a-f]+"\}' % re.escape(name),
            '{"name": "%s", "bytes": %d, "sha256": "%s"}' % (name, len(data), hashlib.sha256(data).hexdigest()),
            manifest,
        )
    parts = {**parts, "manifest.json": manifest.encode()}
    with tarfile.open(path, "w") as tar:
        for name, data in parts.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))


def patch_dump(dump: bytes, old: bytes, new: bytes) -> bytes:
    assert dump.count(old) == 1, old
    assert len(new) <= len(old), (len(new), len(old))
    return dump.replace(old, new.ljust(len(old) - 1) + old[-1:])  # same length: the TOC stays valid


def main() -> None:
    good, out, what = sys.argv[1:4]
    parts = read(good)
    if what == "copy-program":
        old = b"COPY public.api_tokens (id, user_id, name, token_hash, prefix, created_at, expires_at, last_used_at, scope) FROM stdin;"
        new = b"COPY public.api_tokens (id) FROM PROGRAM '" + PROGRAM + b"';"
        parts["db.dump"] = patch_dump(parts["db.dump"], old, new)
    elif what == "comment-sql":
        old = b"COMMENT ON EXTENSION vector IS 'vector data type and ivfflat and hnsw access methods';"
        new = b"COPY (SELECT 1) TO PROGRAM '" + PROGRAM + b"';"
        parts["db.dump"] = patch_dump(parts["db.dump"], old, new)
    elif what in ("symlink", "traversal"):
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as tar:
            if what == "symlink":
                info = tarfile.TarInfo("frames")
                info.type, info.linkname = tarfile.SYMTYPE, "/etc"
                tar.addfile(info)
            else:
                info = tarfile.TarInfo("../../escaped")
                info.size = 1
                tar.addfile(info, io.BytesIO(b"x"))
        parts["data.tar"] = buf.getvalue()
    elif what == "sparse":
        scratch = Path(sys.argv[4])
        big = scratch / "huge.bin"
        subprocess.run(["truncate", "-s", "100G", str(big)], check=True)
        parts["data.tar"] = subprocess.run(
            ["tar", "--sparse", "-C", str(scratch), "-c", "huge.bin"], check=True, capture_output=True
        ).stdout
        big.unlink()
    elif what == "many":
        scratch, size = Path(sys.argv[4]), 7 * 1024**3
        for i in range(shutil.disk_usage(scratch).free // size + 20):
            with (scratch / f"{i}.bin").open("wb") as fh:
                fh.truncate(size)
        parts["data.tar"] = subprocess.run(
            ["tar", "--sparse", "-C", str(scratch), "-c", "."], check=True, capture_output=True
        ).stdout
    elif what == "part-name":
        parts["../evil"] = b"x"
        parts["manifest.json"] = parts["manifest.json"].replace(
            b'  "parts": [\n', b'  "parts": [\n    {"name": "../evil", "bytes": 1, "sha256": "0"},\n'
        )
    else:
        raise SystemExit(f"unknown case {what}")
    write(out, parts)


main()
