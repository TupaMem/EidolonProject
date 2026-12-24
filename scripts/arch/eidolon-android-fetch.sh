#!/usr/bin/env bash
# eidolon-android-fetch: the small Android's own binaries (eidolon-composer,
# eidolon-binder-stub, eidolon-aaudio-sink, eidolon-audio-init,
# eidolon-keymint) from this
# project's GitHub release "android-tools-VERSION", which android-tools.yml
# publishes. They are built with the Android NDK and AOSP's AIDL tools, which
# do not run on the phone, so the phone downloads them instead of building them.
#
#   eidolon-android-fetch            download, check, put in /usr/lib/eidolon/android
#   eidolon-android-fetch setup SET  the same (the installer's set setup)
#
# Version and checksums come from android-tools.lock, which the package
# eidolon-android brings along, not from the download: the scripts and the
# binaries always fit each other, and the same package gets the same bytes
# on any day. EIDOLON_ANDROID_RELEASE: another folder (a URL) with the same
# files. Generic: nothing here is about one phone.
export PATH="${PATH:+$PATH:}/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin"
set -Eeuo pipefail

GH_REPO="${EIDOLON_GH_REPO:-TupaMem/EidolonProject}"
DEST="${EIDOLON_ANDROID_BIN:-/usr/lib/eidolon/android}"
LOCK="${EIDOLON_ANDROID_LOCK:-/usr/lib/eidolon/android/android-tools.lock}"

say() { echo "eidolon-android-fetch: $*" >&2; }
die() { say "$*"; exit 1; }

case "${1:-}" in
    ""|setup) ;;
    -h|--help) sed -n '2,18p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) die "usage: eidolon-android-fetch [setup SET]" ;;
esac
[ -f "$LOCK" ] || die "no $LOCK (the package eidolon-android brings it)"
VERSION="$(sed -n 's/^VERSION=//p' "$LOCK")"
case "$VERSION" in ''|*[!0-9]*) die "no VERSION in $LOCK" ;; esac
URL="${EIDOLON_ANDROID_RELEASE:-https://github.com/$GH_REPO/releases/download/android-tools-$VERSION}"
case "$URL" in https://*) ;; *) die "EIDOLON_ANDROID_RELEASE must be an https URL" ;; esac

get() { curl -fsSL --retry 3 --retry-delay 2 --connect-timeout 20 -o "$2" "$URL/$1"; }

tmp="$(mktemp -d)"
trap 'rm -rf -- "$tmp"' EXIT
# All of them, or none: every file is checked before the first is put in place.
names=""
while read -r kind sum name; do
    [ "$kind" = sha256 ] || continue
    case "$name" in eidolon-*) ;; *) die "odd file name in $LOCK: $name" ;; esac
    case "$name" in *[!a-z0-9.-]*) die "odd file name in $LOCK: $name" ;; esac
    case "$sum" in *[!0-9a-f]*|"") die "odd checksum for $name" ;; esac
    [ "${#sum}" = 64 ] || die "odd checksum for $name"
    get "$name" "$tmp/$name" || die "could not download $name from $URL (no internet, or the release is missing)"
    [ "$(sha256sum "$tmp/$name" | cut -d' ' -f1)" = "$sum" ] || die "$name from $URL is not the one $LOCK names"
    names="$names $name"
done < "$LOCK"
[ -n "$names" ] || die "$LOCK names no binary"
# scrcpy-server, under its release name; a mirror folder holds it under the same.
scrcpy="$(sed -n 's/^SCRCPY=//p' "$LOCK")"
sum="$(sed -n 's/^SCRCPY_SHA256=//p' "$LOCK")"
case "$scrcpy" in ''|*[!0-9.]*) die "no SCRCPY in $LOCK" ;; esac
from="${EIDOLON_ANDROID_RELEASE:-https://github.com/Genymobile/scrcpy/releases/download/v$scrcpy}"
curl -fsSL --retry 3 --retry-delay 2 --connect-timeout 20 -o "$tmp/scrcpy-server" "$from/scrcpy-server-v$scrcpy" ||
    die "could not download scrcpy-server from $from"
[ "$(sha256sum "$tmp/scrcpy-server" | cut -d' ' -f1)" = "$sum" ] || die "scrcpy-server from $from is not the one $LOCK names"
for name in $names; do
    install -D -m 0755 "$tmp/$name" "$DEST/$name"
    say "$name -> $DEST/$name"
done
install -D -m 0644 "$tmp/scrcpy-server" "$DEST/scrcpy-server"
say "android-tools $VERSION from $URL"
