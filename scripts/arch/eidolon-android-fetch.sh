#!/usr/bin/env bash
# eidolon-android-fetch: the small Android's own binaries (eidolon-composer,
# eidolon-binder-stub, eidolon-aaudio-sink) from this project's GitHub release
# "android-tools", which android-tools.yml publishes. They are built with the
# Android NDK and AOSP's AIDL tools, which do not run on the phone, so the
# phone downloads them instead of building them.
#
#   eidolon-android-fetch            download, check against SHA256SUMS, put in
#                                    /usr/lib/eidolon/android
#   eidolon-android-fetch setup SET  the same (the installer's set setup)
#
# EIDOLON_ANDROID_RELEASE: another release folder (a URL). Nothing but
# eidolon-* files named in SHA256SUMS is taken. Generic: nothing here is
# about one phone.
export PATH="${PATH:+$PATH:}/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin"
set -Eeuo pipefail

GH_REPO="${EIDOLON_GH_REPO:-TupaMem/EidolonProject}"
URL="${EIDOLON_ANDROID_RELEASE:-https://github.com/$GH_REPO/releases/download/android-tools}"
DEST="${EIDOLON_ANDROID_BIN:-/usr/lib/eidolon/android}"

say() { echo "eidolon-android-fetch: $*" >&2; }
die() { say "$*"; exit 1; }

case "${1:-}" in
    ""|setup) ;;
    -h|--help) sed -n '2,15p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "usage: eidolon-android-fetch [setup SET]" ;;
esac
case "$URL" in https://*) ;; *) die "EIDOLON_ANDROID_RELEASE must be an https URL" ;; esac

get() { curl -fsSL --retry 3 --retry-delay 2 --connect-timeout 20 -o "$2" "$URL/$1"; }

tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
get SHA256SUMS "$tmp/SHA256SUMS" || die "no SHA256SUMS at $URL (no internet, or the release is missing)"
n=0
while read -r sum name; do
    name="${name#\*}"
    case "$name" in eidolon-*) ;; *) continue ;; esac
    case "$name" in *[!a-z0-9-]*) die "odd file name in SHA256SUMS: $name" ;; esac
    case "$sum" in *[!0-9a-f]*|"") die "odd checksum for $name" ;; esac
    [ "${#sum}" = 64 ] || die "odd checksum for $name"
    get "$name" "$tmp/$name" || die "could not download $name"
    [ "$(sha256sum "$tmp/$name" | cut -d' ' -f1)" = "$sum" ] || die "$name does not match SHA256SUMS"
    install -D -m 0755 "$tmp/$name" "$DEST/$name"
    say "$name -> $DEST/$name"
    n=$((n + 1))
done < "$tmp/SHA256SUMS"
[ "$n" -gt 0 ] || die "SHA256SUMS at $URL names no eidolon-* binary"
get BUILD_INFO "$tmp/BUILD_INFO" 2>/dev/null && install -m 0644 "$tmp/BUILD_INFO" "$DEST/BUILD_INFO" || true
say "$n binaries from $URL"
