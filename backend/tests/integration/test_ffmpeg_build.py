"""The ffmpeg on PATH is Open-Span-03's LGPL build (deploy/ffmpeg/build.sh) with what it needs.

The dev image carries the same binary as the API image, so these checks hold for the
binary that ships.
"""

from __future__ import annotations

import datetime
import functools
import ipaddress
import re
import ssl
import subprocess
import threading
from collections.abc import Iterator
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

GPL_FLAGS = ("--enable-gpl", "--enable-nonfree", "--enable-version3")

DECODERS = {
    "h264",
    "hevc",
    "vp8",
    "vp9",
    "libdav1d",
    "mpeg4",
    "mpeg2video",
    "mjpeg",
    "prores",
    "rawvideo",
    "png",
}
ENCODERS = {"mjpeg", "mpeg4"}
DEMUXERS = {
    "mov,mp4,m4a,3gp,3g2,mj2",
    "matroska,webm",
    "mpegts",
    "avi",
    "flv",
    "image2",
    "mjpeg",
    "rtsp",
    "rtp",
    "sdp",
    "hls",
    "mpjpeg",  # MJPEG over HTTP (multipart/x-mixed-replace)
}
MUXERS = {"image2", "image2pipe", "mov", "mp4", "rtsp", "rtp", "mpegts", "hls"}  # the last four for tests
PROTOCOLS = {"file", "pipe", "tcp", "udp", "rtp", "http", "https", "httpproxy", "tls", "crypto"}
FILTERS = {
    "buffer",
    "buffersink",
    "fps",
    "scale",
    "format",
    "null",
    "trim",
    "setpts",
    "testsrc",
    "testsrc2",
    "color",
    "movie",  # camera URL inside a filter graph read from a pipe (not on the command line)
    "realtime",  # HLS pacing
}
INDEVS = {"lavfi"}


def run(*args: str, program: str = "ffmpeg") -> str:
    done = subprocess.run(  # noqa: S603
        [program, "-hide_banner", *args],
        capture_output=True,
        text=True,
        check=True,
        timeout=30,
    )
    return done.stdout + done.stderr


def listed(option: str) -> dict[str, str]:
    """Names from `ffmpeg -decoders` and the like: name -> the line's flag column.

    Legend lines ("V..... = Video") come out as the name "=", which no check asks for.
    """
    names: dict[str, str] = {}
    for line in run(option).splitlines():
        parts = line.split()
        if len(parts) >= 2:
            names[parts[1]] = parts[0]
    return names


def configuration() -> str:
    match = re.search(r"^configuration:(.*)$", run("-version"), re.MULTILINE)
    assert match, "ffmpeg -version has no configuration line"
    return match.group(1)


@pytest.mark.parametrize("program", ["ffmpeg", "ffprobe"])
def test_configured_without_gpl_nonfree_or_version3(program: str) -> None:
    out = run("-version", program=program)
    config = re.search(r"^configuration:(.*)$", out, re.MULTILINE)
    assert config is not None
    for flag in GPL_FLAGS:
        assert flag not in config.group(1)
    assert "--disable-everything" in config.group(1)


def test_tls_is_gnutls_not_openssl() -> None:
    config = configuration()
    assert "--enable-gnutls" in config
    assert "--enable-openssl" not in config
    assert "--enable-gmp" not in config


def test_licence_is_lgpl_2_1_or_later() -> None:
    text = " ".join(run("-L").split())
    assert "GNU Lesser General Public License" in text
    assert "version 2.1 of the License, or (at your option) any later version" in text
    assert "GNU General Public License as published" not in text


def test_licence_files_are_in_the_image() -> None:
    licences = Path("/usr/share/licenses/ffmpeg")
    assert (licences / "COPYING.LGPLv2.1").is_file()
    assert (licences / "LICENSE.md").is_file()
    build = (licences / "BUILD").read_text(encoding="utf-8")
    assert "LGPL-2.1-or-later" in build
    assert configuration().strip().replace("'", "") in build.replace("'", "")


def test_required_decoders_and_encoders() -> None:
    decoders = listed("-decoders")
    assert decoders.keys() >= DECODERS
    assert all(decoders[name].startswith("V") for name in DECODERS)
    assert listed("-encoders").keys() >= ENCODERS


def test_no_gpl_codec_libraries() -> None:
    names = set(listed("-encoders")) | set(listed("-decoders"))
    assert not {n for n in names if n.startswith(("libx264", "libx265", "libxvid"))}
    config = configuration()
    for lib in ("libx264", "libx265", "libxvid", "libvidstab", "frei0r"):
        assert lib not in config


def test_required_formats() -> None:
    demuxers = listed("-demuxers")
    muxers = listed("-muxers")
    assert demuxers.keys() >= DEMUXERS
    assert muxers.keys() >= MUXERS
    assert listed("-devices").keys() >= INDEVS


def test_required_protocols() -> None:
    out = run("-protocols")
    inputs = set(out.split("Input:", 1)[1].split("Output:", 1)[0].split())
    assert inputs >= PROTOCOLS
    # rtsps:// is the rtsp demuxer over the tls protocol.
    assert "rtsp" in listed("-demuxers")


def test_required_filters() -> None:
    assert listed("-filters").keys() >= FILTERS


@pytest.mark.parametrize("source", ["testsrc", "testsrc2", "color=c=red"])
def test_test_sources_encode_to_mp4_and_probe(source: str, tmp_path: Path) -> None:
    clip = tmp_path / "clip.mp4"
    graph = f"{source}{':' if '=' in source else '='}duration=1:size=64x48:rate=5"
    run("-loglevel", "error", "-f", "lavfi", "-i", graph,
        "-c:v", "mpeg4", str(clip))  # fmt: skip
    out = run("-v", "error", "-show_entries", "stream=codec_name,width,height", "-of", "csv=p=0",
              str(clip), program="ffprobe")  # fmt: skip
    assert out.strip() == "mpeg4,64,48"


def make_clip(path: Path) -> Path:
    run("-loglevel", "error", "-f", "lavfi", "-i", "testsrc=duration=1:size=64x48:rate=5",
        "-c:v", "mpeg4", "-movflags", "+faststart", str(path))  # fmt: skip
    return path


@pytest.fixture
def https_server(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    """A local HTTPS server with a fresh self-signed certificate for 127.0.0.1.

    Yields the base URL and the certificate (PEM), which doubles as the CA file.
    """
    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=5))
        .not_valid_after(now + datetime.timedelta(hours=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address("127.0.0.1"))]), False
        )
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
        .sign(key, hashes.SHA256())
    )
    cert_file = tmp_path / "cert.pem"
    key_file = tmp_path / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
    )
    root = tmp_path / "www"
    root.mkdir()
    make_clip(root / "clip.mp4")
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert_file, key_file)
    handler = functools.partial(SimpleHTTPRequestHandler, directory=str(root))
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.socket = context.wrap_socket(server.socket, server_side=True)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"https://127.0.0.1:{server.server_address[1]}", cert_file
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)


def probe_args(url: str, *tls: str) -> list[str]:
    return ["-v", "error", *tls, "-show_entries", "stream=codec_name,width,height", "-of", "csv=p=0", url]


def test_https_through_gnutls_with_a_ca_file(https_server: tuple[str, Path]) -> None:
    base, cert = https_server
    url = f"{base}/clip.mp4"
    out = run(*probe_args(url, "-tls_verify", "1", "-ca_file", str(cert)), program="ffprobe")
    assert out.strip() == "mpeg4,64,48"
    # The product's decode path over HTTPS: frames come out as MJPEG.
    jpeg = subprocess.run(  # noqa: S603
        ["ffmpeg", "-hide_banner", "-loglevel", "error", "-tls_verify", "1", "-ca_file", str(cert),  # noqa: S607
         "-i", url, "-frames:v", "1", "-f", "image2pipe", "-c:v", "mjpeg", "pipe:1"],
        capture_output=True, check=True, timeout=30,
    ).stdout  # fmt: skip
    assert jpeg.startswith(b"\xff\xd8")
    assert jpeg.endswith(b"\xff\xd9")


def test_https_verification_rejects_an_unknown_certificate(https_server: tuple[str, Path]) -> None:
    base, _ = https_server
    url = f"{base}/clip.mp4"
    rejected = subprocess.run(  # noqa: S603
        ["ffprobe", *probe_args(url, "-tls_verify", "1")],  # noqa: S607
        capture_output=True, text=True, check=False, timeout=30,
    )  # fmt: skip
    assert rejected.returncode != 0
    # Without verification the same server is readable (the TLS session itself works).
    assert run(*probe_args(url, "-tls_verify", "0"), program="ffprobe").strip() == "mpeg4,64,48"
