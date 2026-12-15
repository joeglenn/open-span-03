"""Shared helpers for the fetch and label scripts (stdlib only).

Downloads are checksummed and skipped when the file on disk already matches,
so every fetch script can be re-run safely.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import struct
import sys
import time
import urllib.error
import urllib.request
import zlib
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

USER_AGENT = "open-span-03-bench/0.1"
CHUNK = 1 << 20
HERE = Path(__file__).resolve().parent
REPO_BENCH = HERE.parent.parent
LABELS_DIR = REPO_BENCH / "labels"
MANIFESTS_DIR = HERE / "manifests"


def log(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def _request(url: str, headers: dict[str, str] | None = None) -> urllib.request.Request:
    h = {"User-Agent": USER_AGENT}
    if headers:
        h.update(headers)
    return urllib.request.Request(url, headers=h)


def open_url(url: str, headers: dict[str, str] | None = None, tries: int = 4):
    """urlopen with retries and backoff."""
    last: Exception | None = None
    for attempt in range(tries):
        try:
            return urllib.request.urlopen(_request(url, headers), timeout=120)
        except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
            last = exc
            time.sleep(2**attempt)
    raise RuntimeError(f"failed to open {url}: {last}")


def read_url(url: str) -> bytes:
    with open_url(url) as resp:
        return resp.read()


def file_digest(path: Path, algo: str) -> str:
    h = hashlib.new(algo)
    with path.open("rb") as f:
        for block in iter(lambda: f.read(CHUNK), b""):
            h.update(block)
    return h.hexdigest()


def gcs_md5_hex(b64: str) -> str:
    """GCS JSON API reports md5Hash as base64; convert to hex."""
    return base64.b64decode(b64).hex()


def verify(
    path: Path, sha256: str | None = None, md5: str | None = None, size: int | None = None
) -> bool:
    if not path.is_file():
        return False
    if size is not None and path.stat().st_size != size:
        return False
    if sha256 and file_digest(path, "sha256") != sha256:
        return False
    return not (md5 and file_digest(path, "md5") != md5)


def download(
    url: str,
    dest: Path,
    sha256: str | None = None,
    md5: str | None = None,
    size: int | None = None,
    tries: int = 4,
) -> str:
    """Download url to dest unless it is already there with the right checksum.

    Retries on network errors and checksum mismatches (truncated transfers).
    Returns the sha256 of the file on disk.
    """
    for attempt in range(tries):
        try:
            return _download_once(url, dest, sha256, md5, size)
        except (RuntimeError, OSError) as exc:
            log(f"download {url} failed ({exc}), attempt {attempt + 1}/{tries}")
            time.sleep(2**attempt)
    raise RuntimeError(f"giving up on {url}")


def _download_once(
    url: str, dest: Path, sha256: str | None, md5: str | None, size: int | None
) -> str:
    if (sha256 or md5 or size is not None) and verify(dest, sha256, md5, size):
        return sha256 or file_digest(dest, "sha256")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(dest.name + ".part")
    h256 = hashlib.sha256()
    h5 = hashlib.md5()  # noqa: S324 - md5 only to compare with the publisher's checksum
    with open_url(url) as resp, tmp.open("wb") as out:
        for block in iter(lambda: resp.read(CHUNK), b""):
            out.write(block)
            h256.update(block)
            h5.update(block)
    got256, got5 = h256.hexdigest(), h5.hexdigest()
    if sha256 and got256 != sha256:
        tmp.unlink()
        raise RuntimeError(f"sha256 mismatch for {url}: {got256} != {sha256}")
    if md5 and got5 != md5:
        tmp.unlink()
        raise RuntimeError(f"md5 mismatch for {url}: {got5} != {md5}")
    if size is not None and tmp.stat().st_size != size:
        tmp.unlink()
        raise RuntimeError(f"size mismatch for {url}")
    os.replace(tmp, dest)
    return got256


def write_sha256sums(root: Path, rel_paths: list[str]) -> Path:
    """Write SHA256SUMS for the given files (relative to root)."""
    lines = [f"{file_digest(root / p, 'sha256')}  {p}" for p in sorted(rel_paths)]
    out = root / "SHA256SUMS"
    out.write_text("\n".join(lines) + "\n")
    return out


def load_manifest(name: str) -> dict:
    return json.loads((MANIFESTS_DIR / f"{name}.json").read_text())


def write_jsonl(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w") as f:
        for row in rows:
            f.write(json.dumps(row, sort_keys=False, separators=(", ", ": ")) + "\n")


# ---------------------------------------------------------------------------
# MP4: video track duration, frame count and size without ffprobe.
# ---------------------------------------------------------------------------

_CONTAINERS = {b"moov", b"trak", b"mdia", b"minf", b"stbl", b"edts", b"mvex", b"moof", b"traf"}


def _boxes(buf: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    pos = start
    while pos + 8 <= end:
        size, typ = struct.unpack(">I4s", buf[pos : pos + 8])
        hdr = 8
        if size == 1:
            (size,) = struct.unpack(">Q", buf[pos + 8 : pos + 16])
            hdr = 16
        elif size == 0:
            size = end - pos
        if size < hdr:
            return
        yield typ, pos + hdr, pos + size
        pos += size


def _read_moov(path: Path) -> bytes:
    return _find_moov(path)[1]


def _find_moov(path: Path) -> tuple[int, bytes]:
    """(file offset of the moov box, moov box bytes)."""
    with path.open("rb") as f:
        while True:
            pos = f.tell()
            head = f.read(8)
            if len(head) < 8:
                raise RuntimeError(f"no moov box in {path}")
            size, typ = struct.unpack(">I4s", head)
            hdr = 8
            if size == 1:
                (size,) = struct.unpack(">Q", f.read(8))
                hdr = 16
            if typ == b"moov":
                return pos, head + (b"" if hdr == 8 else struct.pack(">Q", size)) + f.read(
                    size - hdr
                )
            f.seek(size - hdr, 1)


def mp4_info(path: Path) -> dict:
    """Return {duration_ms, frames, fps, width, height} of the first video track."""
    moov = _read_moov(path)
    for typ, s, e in _boxes(moov, 0, len(moov)):
        if typ != b"moov":
            continue
        for ttyp, ts, te in _boxes(moov, s, e):
            if ttyp != b"trak":
                continue
            info: dict = {}
            for btyp, bs, be in _walk(moov, ts, te):
                if btyp == b"tkhd":
                    off = bs + (20 if moov[bs] == 1 else 12)
                    info["track_id"] = struct.unpack(">I", moov[off : off + 4])[0]
                    w, h = struct.unpack(">II", moov[be - 8 : be])
                    info["width"], info["height"] = w >> 16, h >> 16
                elif btyp == b"hdlr":
                    info["handler"] = moov[bs + 8 : bs + 12]
                elif btyp == b"mdhd":
                    ver = moov[bs]
                    if ver == 1:
                        timescale, duration = struct.unpack(">IQ", moov[bs + 20 : bs + 32])
                    else:
                        timescale, duration = struct.unpack(">II", moov[bs + 12 : bs + 20])
                    info["timescale"], info["duration"] = timescale, duration
                elif btyp == b"stts":
                    (n,) = struct.unpack(">I", moov[bs + 4 : bs + 8])
                    frames = 0
                    for i in range(n):
                        cnt, _ = struct.unpack(">II", moov[bs + 8 + 8 * i : bs + 16 + 8 * i])
                        frames += cnt
                    info["frames"] = frames
            if info.get("handler") == b"vide":
                if not info.get("frames"):  # fragmented MP4: samples live in moof boxes
                    info["frames"], info["duration"] = _fragments(path, moov, info["track_id"])
                dur_ms = round(1000 * info["duration"] / info["timescale"])
                return {
                    "duration_ms": dur_ms,
                    "frames": info["frames"],
                    "fps": round(info["frames"] * 1000 / dur_ms, 3) if dur_ms else 0.0,
                    "width": info["width"],
                    "height": info["height"],
                }
    raise RuntimeError(f"no video track in {path}")


def mp4_slow_down(src: Path, dst: Path, factor: int) -> None:
    """Copy src to dst with every timestamp multiplied by factor.

    Divides the movie (mvhd) and media (mdhd) timescales by factor, which
    stretches all durations, sample times and edit lists exactly without
    touching the encoded frames.
    """
    moov_off, moov = _find_moov(src)
    data = bytearray(src.read_bytes())
    for typ, s, _ in _walk(moov, 0, len(moov)):
        if typ not in (b"mvhd", b"mdhd"):
            continue
        at = moov_off + s + (12 if moov[s] == 0 else 20)
        (ts,) = struct.unpack(">I", data[at : at + 4])
        if ts % factor:
            raise RuntimeError(f"timescale {ts} of {src} not divisible by {factor}")
        data[at : at + 4] = struct.pack(">I", ts // factor)
    tmp = dst.with_name(dst.name + ".part")
    tmp.write_bytes(bytes(data))
    os.replace(tmp, dst)


def _fragments(path: Path, moov: bytes, track_id: int) -> tuple[int, int]:
    """(sample count, total duration in media timescale) of one track of a fragmented MP4."""
    default_dur = 0
    for typ, s, _ in _walk(moov, 0, len(moov)):
        if typ == b"trex" and struct.unpack(">I", moov[s + 4 : s + 8])[0] == track_id:
            default_dur = struct.unpack(">I", moov[s + 12 : s + 16])[0]
    frames = duration = 0
    with path.open("rb") as f:
        while True:
            head = f.read(8)
            if len(head) < 8:
                break
            size, typ = struct.unpack(">I4s", head)
            hdr = 8
            if size == 1:
                (size,) = struct.unpack(">Q", f.read(8))
                hdr = 16
            if typ != b"moof":
                f.seek(size - hdr, 1)
                continue
            moof = head + f.read(size - hdr)
            tf_dur = default_dur
            mine = False
            for btyp, bs, _ in _walk(moof, 0, len(moof)):
                if btyp == b"tfhd":
                    flags = int.from_bytes(moof[bs + 1 : bs + 4], "big")
                    mine = struct.unpack(">I", moof[bs + 4 : bs + 8])[0] == track_id
                    tf_dur = default_dur
                    pos = bs + 8 + (8 if flags & 0x1 else 0) + (4 if flags & 0x2 else 0)
                    if flags & 0x8:
                        tf_dur = struct.unpack(">I", moof[pos : pos + 4])[0]
                elif btyp == b"trun" and mine:
                    flags = int.from_bytes(moof[bs + 1 : bs + 4], "big")
                    (count,) = struct.unpack(">I", moof[bs + 4 : bs + 8])
                    pos = bs + 8 + (4 if flags & 0x1 else 0) + (4 if flags & 0x4 else 0)
                    per = sum(4 for bit in (0x100, 0x200, 0x400, 0x800) if flags & bit)
                    frames += count
                    if flags & 0x100:
                        for i in range(count):
                            duration += struct.unpack(
                                ">I", moof[pos + i * per : pos + i * per + 4]
                            )[0]
                    else:
                        duration += count * tf_dur
    return frames, duration


def _walk(buf: bytes, start: int, end: int) -> Iterator[tuple[bytes, int, int]]:
    for typ, s, e in _boxes(buf, start, end):
        yield typ, s, e
        if typ in _CONTAINERS:
            yield from _walk(buf, s, e)


# ---------------------------------------------------------------------------
# Remote ZIP: read single members of a large zip over HTTP range requests.
# ---------------------------------------------------------------------------


@dataclass
class ZipMember:
    name: str
    method: int
    crc32: int
    csize: int
    usize: int
    header_offset: int


class RemoteZip:
    """Minimal ZIP/ZIP64 reader over HTTP range requests (server must send 206)."""

    def __init__(self, url: str) -> None:
        self.url = url
        self.size = self._total_size()
        self.members = {m.name: m for m in self._central_directory()}

    def _range(self, start: int, end: int) -> bytes:
        with open_url(self.url, {"Range": f"bytes={start}-{end}"}) as resp:
            if resp.status != 206:
                raise RuntimeError(f"server ignored range request for {self.url}")
            return resp.read()

    def _total_size(self) -> int:
        with open_url(self.url, {"Range": "bytes=0-0"}) as resp:
            cr = resp.headers.get("Content-Range", "")
            if resp.status != 206 or "/" not in cr:
                raise RuntimeError(f"no range support at {self.url}")
            return int(cr.rsplit("/", 1)[1])

    def _central_directory(self) -> list[ZipMember]:
        tail_len = min(self.size, 1 << 17)
        tail = self._range(self.size - tail_len, self.size - 1)
        eocd = tail.rfind(b"PK\x05\x06")
        if eocd < 0:
            raise RuntimeError("EOCD not found")
        (_, _, _, _, n_entries, cd_size, cd_off, _) = struct.unpack(
            "<4sHHHHIIH", tail[eocd : eocd + 22]
        )
        loc = tail.rfind(b"PK\x06\x07", 0, eocd)
        if loc >= 0:  # ZIP64
            (z64_off,) = struct.unpack("<Q", tail[loc + 8 : loc + 16])
            rec = self._range(z64_off, z64_off + 55)
            (n_entries, cd_size, cd_off) = struct.unpack("<QQQ", rec[32:56])
        cd = self._range(cd_off, cd_off + cd_size - 1)
        out: list[ZipMember] = []
        pos = 0
        for _ in range(n_entries):
            fields = struct.unpack("<4sHHHHHHIIIHHHHHII", cd[pos : pos + 46])
            method, crc, csize, usize = fields[4], fields[7], fields[8], fields[9]
            nlen, xlen, clen, hoff = fields[10], fields[11], fields[12], fields[16]
            name = cd[pos + 46 : pos + 46 + nlen].decode("utf-8", "replace")
            extra = cd[pos + 46 + nlen : pos + 46 + nlen + xlen]
            if 0xFFFFFFFF in (csize, usize, hoff):
                csize, usize, hoff = self._zip64_extra(extra, csize, usize, hoff)
            out.append(ZipMember(name, method, crc, csize, usize, hoff))
            pos += 46 + nlen + xlen + clen
        return out

    @staticmethod
    def _zip64_extra(extra: bytes, csize: int, usize: int, hoff: int) -> tuple[int, int, int]:
        i = 0
        while i + 4 <= len(extra):
            hid, hlen = struct.unpack("<HH", extra[i : i + 4])
            if hid == 0x0001:
                data = extra[i + 4 : i + 4 + hlen]
                vals = list(struct.unpack(f"<{len(data) // 8}Q", data[: len(data) // 8 * 8]))
                if usize == 0xFFFFFFFF:
                    usize = vals.pop(0)
                if csize == 0xFFFFFFFF:
                    csize = vals.pop(0)
                if hoff == 0xFFFFFFFF:
                    hoff = vals.pop(0)
                break
            i += 4 + hlen
        return csize, usize, hoff

    def _stream(self, m: ZipMember) -> Iterator[bytes]:
        head = self._range(m.header_offset, m.header_offset + 29)
        nlen, xlen = struct.unpack("<HH", head[26:30])
        start = m.header_offset + 30 + nlen + xlen
        end = start + m.csize - 1
        with open_url(self.url, {"Range": f"bytes={start}-{end}"}) as resp:
            yield from iter(lambda: resp.read(CHUNK), b"")

    def extract(self, name: str, dest: Path, tries: int = 4) -> str:
        """Extract one member to dest, verifying the zip's CRC32 (with retries). Returns sha256."""
        for attempt in range(tries):
            try:
                return self._extract_once(name, dest)
            except (RuntimeError, OSError, zlib.error) as exc:
                log(f"extract {name} failed ({exc}), attempt {attempt + 1}/{tries}")
                time.sleep(2**attempt)
        raise RuntimeError(f"giving up on {name}")

    def _extract_once(self, name: str, dest: Path) -> str:
        m = self.members[name]
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_name(dest.name + ".part")
        crc = 0
        h = hashlib.sha256()
        dec = zlib.decompressobj(-15) if m.method == 8 else None
        if m.method not in (0, 8):
            raise RuntimeError(f"unsupported zip method {m.method} for {name}")
        with tmp.open("wb") as out:
            for block in self._stream(m):
                data = dec.decompress(block) if dec else block
                crc = zlib.crc32(data, crc)
                h.update(data)
                out.write(data)
            if dec:
                data = dec.flush()
                crc = zlib.crc32(data, crc)
                h.update(data)
                out.write(data)
        if crc != m.crc32 or tmp.stat().st_size != m.usize:
            tmp.unlink()
            raise RuntimeError(f"CRC/size mismatch extracting {name}")
        os.replace(tmp, dest)
        return h.hexdigest()
