#!/usr/bin/env bash
# Builds op13-aaudio-sink (packages/op13-android/aaudio-sink) with the
# Android NDK on this PC and copies it to the phone's small Android:
#   bash scripts/host/op13-build-aaudio-sink.sh [--no-copy]
#   bash scripts/host/op13-build-aaudio-sink.sh --from-ci [RUN_ID]
#     takes the binary from an android-tools.yml run (the newest by
#     default; needs gh) instead of building here.
# The NDK comes from $ANDROID_NDK_HOME, or is downloaded once (about
# 700 MB) to ~/.cache/op13/ndk. The binary lands in ~/.cache/op13/pkgs and,
# unless --no-copy, in /usr/lib/op13/android/ on the phone over SSH.
set -euo pipefail
here="$(cd "$(dirname "$0")/../.." && pwd)"
NDK_VER="${OP13_NDK_VER:-r27c}"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/op13"
API=31   # AAudio is in every API from 26; 31 matches Android 12+ vendors
out="$CACHE/pkgs/op13-aaudio-sink"
mkdir -p "$CACHE/pkgs"
copy_to_phone() {
    bash "$here/scripts/live/op13-ssh.sh" 'mkdir -p /usr/lib/op13/android && cat > /usr/lib/op13/android/op13-aaudio-sink && chmod 0755 /usr/lib/op13/android/op13-aaudio-sink' < "$out"
    echo "[*] on the phone: /usr/lib/op13/android/op13-aaudio-sink"
}
if [ "${1:-}" = --from-ci ]; then
    repo="${OP13_GH_REPO:-TupaMem/oneplus13-headless-linux-sm8750}"
    run="${2:-$(gh run list -R "$repo" -w android-tools.yml -s success -L 1 --json databaseId --jq '.[0].databaseId')}"
    [ -n "$run" ] && [ "$run" != null ] || { echo "no successful android-tools.yml run" >&2; exit 1; }
    tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
    gh run download "$run" -R "$repo" -n op13-aaudio-sink -D "$tmp"
    # The .sha256 names the file by its path in the CI job (out/...).
    want="$(cut -d' ' -f1 "$tmp/op13-aaudio-sink.sha256")"
    got="$(sha256sum "$tmp/op13-aaudio-sink" | cut -d' ' -f1)"
    [ "$want" = "$got" ] || { echo "sha256 mismatch: $got, run says $want" >&2; exit 1; }
    echo "[*] sha256 $got"
    install -m 0755 "$tmp/op13-aaudio-sink" "$out"
    echo "[*] from run $run: $out"
    copy_to_phone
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
"$cc" -O2 -Wall -Wextra -o "$out" "$here/packages/op13-android/aaudio-sink/op13-aaudio-sink.c" -laaudio -lm
echo "[*] built $out"
[ "${1:-}" = --no-copy ] || copy_to_phone
