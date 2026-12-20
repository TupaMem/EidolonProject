#!/usr/bin/env bash
# Builds eidolon-aaudio-sink (packages/eidolon-android/aaudio-sink) with the
# Android NDK on this PC and copies it to the phone's small Android:
#   bash scripts/host/eidolon-build-aaudio-sink.sh [--no-copy]
#   bash scripts/host/eidolon-build-aaudio-sink.sh --from-ci [RUN_ID]
#     takes the binaries (bridge, stub, composer) from an android-tools.yml run (the newest by
#     default; needs gh) instead of building here.
# The NDK comes from $ANDROID_NDK_HOME, or is downloaded once (about
# 700 MB) to ~/.cache/eidolon/ndk. The binary lands in ~/.cache/eidolon/pkgs and,
# unless --no-copy, in /usr/lib/eidolon/android/ on the phone over SSH.
set -euo pipefail
# Settings and folders under the old names still work for now (scripts/lib/old-names.sh).
source "$(dirname "${BASH_SOURCE[0]}")/../lib/old-names.sh"
here="$(cd "$(dirname "$0")/../.." && pwd)"
NDK_VER="${EIDOLON_NDK_VER:-r27c}"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/eidolon"
API=31   # AAudio is in every API from 26; 31 matches Android 12+ vendors
out="$CACHE/pkgs/eidolon-aaudio-sink"
mkdir -p "$CACHE/pkgs"
copy_to_phone() {
    bash "$here/scripts/live/eidolon-ssh.sh" 'mkdir -p /usr/lib/eidolon/android && cat > /usr/lib/eidolon/android/eidolon-aaudio-sink && chmod 0755 /usr/lib/eidolon/android/eidolon-aaudio-sink' < "$out"
    echo "[*] on the phone: /usr/lib/eidolon/android/eidolon-aaudio-sink"
}
if [ "${1:-}" = --from-ci ]; then
    repo="${EIDOLON_GH_REPO:-TupaMem/oneplus13-headless-linux-sm8750}"
    run="${2:-$(gh run list -R "$repo" -w android-tools.yml -s success -L 1 --json databaseId --jq '.[0].databaseId')}"
    [ -n "$run" ] && [ "$run" != null ] || { echo "no successful android-tools.yml run" >&2; exit 1; }
    tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
    # Every binary artifact of the run (not the AIDL sources), each with a
    # .sha256 of its files; the oldest run's has out/ paths in it.
    gh api "repos/$repo/actions/runs/$run/artifacts" --jq '.artifacts[].name' | grep -v '^aosp-' |
    while IFS= read -r art; do
        d="$tmp/a/$art"; mkdir -p "$d"
        gh run download "$run" -R "$repo" -n "$art" -D "$d"
        for sum in "$d"/*.sha256; do
            while read -r want file; do
                f="$d/${file##*/}"
                [ "$want" = "$(sha256sum "$f" | cut -d' ' -f1)" ] || { echo "sha256 mismatch: $f" >&2; exit 1; }
                cp "$f" "$tmp/"
            done < "$sum"
        done
    done
    for f in "$tmp"/eidolon-*; do
        case "$f" in *.sha256) continue ;; esac
        n="${f##*/}"
        install -m 0755 "$f" "$CACHE/pkgs/$n"
        bash "$here/scripts/live/eidolon-ssh.sh" "mkdir -p /usr/lib/eidolon/android && cat > /usr/lib/eidolon/android/$n && chmod 0755 /usr/lib/eidolon/android/$n" < "$f"
        echo "[*] from run $run: $n -> phone /usr/lib/eidolon/android/$n"
    done
    exit 0
fi
ndk="${ANDROID_NDK_HOME:-$CACHE/ndk/android-ndk-$NDK_VER}"
if [ ! -x "$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin/clang" ]; then
    mkdir -p "$CACHE/ndk"
    zip="$CACHE/ndk/android-ndk-$NDK_VER-linux.zip"
    [ -s "$zip" ] || curl -fL -o "$zip.part" "https://dl.google.com/android/repository/android-ndk-$NDK_VER-linux.zip"
    [ -s "$zip" ] || mv "$zip.part" "$zip"
    (cd "$CACHE/ndk" && unzip -q -o "$zip")
fi
cc="$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android$API-clang"
"$cc" -O2 -Wall -Wextra -o "$out" "$here/packages/eidolon-android/aaudio-sink/eidolon-aaudio-sink.c" -laaudio -lm
echo "[*] built $out"
[ "${1:-}" = --no-copy ] || copy_to_phone
