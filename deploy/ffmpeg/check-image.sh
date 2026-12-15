#!/bin/sh
# Check the FFmpeg inside a built image: LGPL-2.1-or-later, TLS through GnuTLS, no
# GPL/version3/nonfree/openssl/gmp configure flag, no Debian FFmpeg packages, licence
# files present.
#
#   deploy/ffmpeg/check-image.sh <image> [<image>...]
#
# Used by CI on the dev and the API image. Needs only Docker on the host.
set -eu

[ $# -ge 1 ] || { echo "usage: $0 <image>..." >&2; exit 2; }

# shellcheck disable=SC2016  # runs inside the image
check='set -eu
fail() { echo "  FAIL: $*" >&2; exit 1; }
config="$(ffmpeg -hide_banner -buildconf | tr -s " \n" " ")"
for flag in --enable-gpl --enable-version3 --enable-nonfree --enable-openssl --enable-gmp; do
  case "$config" in *"$flag"*) fail "ffmpeg configured with $flag" ;; esac
done
case "$config" in *--enable-gnutls*) ;; *) fail "ffmpeg TLS is not GnuTLS" ;; esac
case "$(ffprobe -hide_banner -version)" in
  *--enable-gpl* | *--enable-version3* | *--enable-nonfree*) fail "ffprobe configured with a GPL flag" ;;
esac
licence="$(ffmpeg -hide_banner -L | tr -s " \n" " ")"
case "$licence" in
  *"GNU Lesser General Public License"*"version 2.1 of the License, or (at your option) any later version"*) ;;
  *) fail "ffmpeg -L does not report LGPL v2.1 or later" ;;
esac
packages="$(dpkg -l | grep -E "ffmpeg|libav" || true)"
[ -z "$packages" ] || fail "Debian FFmpeg packages installed: $packages"
for f in COPYING.LGPLv2.1 LICENSE.md BUILD; do
  [ -s "/usr/share/licenses/ffmpeg/$f" ] || fail "missing /usr/share/licenses/ffmpeg/$f"
done
ffmpeg -hide_banner -version | head -n 1
echo "  ok: LGPL-2.1-or-later, GnuTLS, no GPL/version3/nonfree/openssl/gmp flag, no Debian ffmpeg/libav* package"'

for image in "$@"; do
  echo "--> FFmpeg licence check: $image"
  docker run --rm --entrypoint sh "$image" -c "$check"
done
