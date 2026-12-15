#!/bin/sh
# Build Open-Span-03's FFmpeg: a minimal, LGPL-2.1-or-later build from the release tarball.
#
#   deploy/ffmpeg/build.sh            (as root, in a Debian container; see the Dockerfiles)
#
# Inputs (all in this directory): VERSION, SHA256 (of the tarball), ffmpeg-devel.asc
# (FFmpeg's release signing key). Output in /opt/ffmpeg:
#   bin/ffmpeg, bin/ffprobe     FFmpeg's own libraries linked in statically; dynamic
#                               only against libc, zlib, GnuTLS and libdav1d
#   licenses/                   COPYING.LGPLv2.1, LICENSE.md, BUILD (version, source,
#                               sha256, configure line)
#
# Never add --enable-gpl, --enable-version3 or --enable-nonfree: the build fails if the
# resulting binary was configured with any of them or is not LGPL v2.1 or later.
set -eu

HERE="$(cd "$(dirname "$0")" && pwd)"
VERSION="$(cat "$HERE/VERSION")"
TARBALL="ffmpeg-$VERSION.tar.xz"
URL="https://ffmpeg.org/releases/$TARBALL"
PREFIX=/opt/ffmpeg
WORK=/tmp/ffmpeg-build

# Build tools and the -dev packages of the external libraries (the runtime images
# install libgnutls30t64 and libdav1d7 next to ffmpeg).
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends \
    ca-certificates curl xz-utils gcc libc6-dev make pkgconf nasm \
    libgnutls28-dev libdav1d-dev zlib1g-dev
rm -rf /var/lib/apt/lists/*

mkdir -p "$WORK"
cd "$WORK"
curl -fsSL --retry 3 -o "$TARBALL" "$URL"
curl -fsSL --retry 3 -o "$TARBALL.asc" "$URL.asc"
# The pinned hash decides; the signature (sqv ships with Debian's apt) checks the pin.
# FFmpeg's signing key dates from 2011 and binds its user ID with a SHA-1 self-signature,
# which sqv's default policy rejects; the policy below accepts SHA-1 only where second
# pre-image resistance is enough (such bindings), not for the release signature itself.
echo "$(cat "$HERE/SHA256")  $TARBALL" | sha256sum -c -
printf '[hash_algorithms]\nsha1.second_preimage_resistance = "always"\n' > sqv-policy.toml
SEQUOIA_CRYPTO_POLICY="$WORK/sqv-policy.toml" \
  sqv --keyring "$HERE/ffmpeg-devel.asc" --signature-file "$TARBALL.asc" "$TARBALL" >/dev/null
tar xf "$TARBALL"
cd "ffmpeg-$VERSION"

# --disable-autodetect: nothing is picked up from the build machine (threads, zlib and
# the libraries are named below). Exactly the components Open-Span-03 uses (product
# command, tests) and the inputs it accepts. buffer/buffersink are always built; ffmpeg itself adds the filters it inserts
# on its own (format, null, trim, crop, rotate, transpose, hflip, vflip, ...).
set -- \
    --prefix="$PREFIX" \
    --disable-everything \
    --disable-autodetect \
    --disable-shared --enable-static \
    --disable-doc --disable-debug --disable-ffplay \
    --enable-pthreads --enable-zlib --enable-gnutls --enable-libdav1d \
    --enable-protocol=file,pipe,tcp,udp,rtp,http,httpproxy,https,tls,crypto \
    --enable-demuxer=mov,matroska,mpegts,avi,flv,image2,image2pipe,image_png_pipe,image_jpeg_pipe,mjpeg,rtsp,rtp,sdp,hls,mpjpeg \
    --enable-muxer=image2,image2pipe,mov,mp4,null,rtsp,rtp,mpegts,hls \
    --enable-decoder=h264,hevc,vp8,vp9,libdav1d,mpeg4,mpeg2video,mjpeg,prores,rawvideo,png,wrapped_avframe \
    --enable-encoder=mjpeg,mpeg4,wrapped_avframe \
    --enable-parser=h264,hevc,vp8,vp9,av1,mpeg4video,mpegvideo,mjpeg,png \
    --enable-bsf=h264_mp4toannexb,hevc_mp4toannexb,extract_extradata,vp9_superframe_split,av1_frame_split \
    --enable-filter=fps,scale,format,null,setpts,trim,crop,transpose,hflip,vflip,movie,realtime,testsrc,testsrc2,color \
    --enable-indev=lavfi \
    --enable-swscale
./configure "$@"
make -j"$(nproc)"
make install-progs

# The licence of the result, from the binary itself.
bin="$PREFIX/bin/ffmpeg"
config="$("$bin" -hide_banner -buildconf | tr -s ' \n' ' ')"
case "$config" in
  *--enable-gpl* | *--enable-version3* | *--enable-nonfree* | *--enable-openssl* | *--enable-gmp*)
    echo "build.sh: GPL, version3, nonfree, openssl or gmp flag in the configuration: $config" >&2
    exit 1 ;;
esac
case "$config" in *--enable-gnutls*) ;; *) echo "build.sh: TLS is not GnuTLS" >&2; exit 1 ;; esac
# GnuTLS may pull in libgmp at run time (through nettle's hogweed); FFmpeg itself must not.
if readelf -d "$bin" | grep -q 'libgmp\|libssl\|libcrypto'; then
  echo "build.sh: ffmpeg links libgmp or OpenSSL directly" >&2; exit 1
fi
licence="$("$bin" -hide_banner -L | tr -s ' \n' ' ')"
case "$licence" in
  *"GNU Lesser General Public License"*"version 2.1 of the License, or (at your option) any later version"*) ;;
  *) echo "build.sh: ffmpeg -L does not report LGPL v2.1 or later: $licence" >&2; exit 1 ;;
esac
"$PREFIX/bin/ffprobe" -hide_banner -version >/dev/null

mkdir -p "$PREFIX/licenses"
cp COPYING.LGPLv2.1 LICENSE.md "$PREFIX/licenses/"
{
  echo "FFmpeg $VERSION, built by Open-Span-03's deploy/ffmpeg/build.sh"
  echo "Licence: LGPL-2.1-or-later (see COPYING.LGPLv2.1 and LICENSE.md)"
  echo "Source: $URL"
  echo "SHA-256: $(cat "$HERE/SHA256")"
  echo "Configure: ./configure $*"
} > "$PREFIX/licenses/BUILD"

cd /
rm -rf "$WORK" "$PREFIX/include" "$PREFIX/lib" "$PREFIX/share"
