#!/usr/bin/env bash
# Builds op13-aaudio-sink (packages/op13-android/aaudio-sink) with the
# Android NDK on this PC and copies it to the phone's small Android:
#   bash scripts/host/op13-build-aaudio-sink.sh [--no-copy]
# The NDK comes from $ANDROID_NDK_HOME, or is downloaded once (about
# 700 MB) to ~/.cache/op13/ndk. The binary lands in ~/.cache/op13/pkgs and,
# unless --no-copy, in /usr/lib/op13/android/ on the phone over SSH.
set -euo pipefail
here="$(cd "$(dirname "$0")/../.." && pwd)"
NDK_VER="${OP13_NDK_VER:-r27c}"
CACHE="${XDG_CACHE_HOME:-$HOME/.cache}/op13"
API=31   # AAudio is in every API from 26; 31 matches Android 12+ vendors
ndk="${ANDROID_NDK_HOME:-$CACHE/ndk/android-ndk-$NDK_VER}"
if [ ! -x "$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin/clang" ]; then
    mkdir -p "$CACHE/ndk"
    zip="$CACHE/ndk/android-ndk-$NDK_VER-linux.zip"
    [ -s "$zip" ] || curl -fL -o "$zip.part" "https://dl.google.com/android/repository/android-ndk-$NDK_VER-linux.zip"
    [ -s "$zip" ] || mv "$zip.part" "$zip"
    (cd "$CACHE/ndk" && unzip -q -o "$zip")
fi
cc="$ndk/toolchains/llvm/prebuilt/linux-x86_64/bin/aarch64-linux-android$API-clang"
out="$CACHE/pkgs/op13-aaudio-sink"
mkdir -p "$CACHE/pkgs"
"$cc" -O2 -Wall -Wextra -o "$out" "$here/packages/op13-android/aaudio-sink/op13-aaudio-sink.c" -laaudio -lm
echo "[*] built $out"
if [ "${1:-}" != --no-copy ]; then
    ssh_() { bash "$here/scripts/live/op13-ssh.sh" "$@"; }
    ssh_ 'mkdir -p /usr/lib/op13/android && cat > /usr/lib/op13/android/op13-aaudio-sink && chmod 0755 /usr/lib/op13/android/op13-aaudio-sink' < "$out"
    echo "[*] on the phone: /usr/lib/op13/android/op13-aaudio-sink"
fi
