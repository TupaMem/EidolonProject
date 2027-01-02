#!/usr/bin/env bash
# Builds the small Android's own binaries (eidolon-composer, -binder-stub,
# -aaudio-sink, -audio-init, -keymint) from the inputs pinned in
# packages/eidolon-android/android-tools.lock, twice, in two folders, and
# stops unless both builds are the same, byte for byte, and are the ones the
# lock file names.
#
#   bash ci/android/build_tools.sh OUT WORK [--no-lock]
#
# OUT gets the binaries and eidolon-android-tools.sha256. --no-lock: print
# the sums for the lock file instead of failing on a difference from it.
# Needs git, and an Android SDK ($ANDROID_HOME) that has, or whose
# sdkmanager can fetch, the NDK and build-tools of the lock file.
set -Eeuo pipefail
export LC_ALL=C TZ=UTC SOURCE_DATE_EPOCH=1700000000
umask 022
OUT="${1:?usage: $0 OUT WORK [--no-lock]}"; WORK="${2:?usage: $0 OUT WORK [--no-lock]}"; NOLOCK="${3:-}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SRC="$REPO/packages/eidolon-android"
LOCK="$SRC/android-tools.lock"
pin() { sed -n "s/^$1=//p" "$LOCK"; }
NDK_VER="$(pin NDK)"; BT_VER="$(pin BUILD_TOOLS)"; TAG="$(pin AOSP_TAG)"
mkdir -p "$OUT" "$WORK"
OUT="$(cd "$OUT" && pwd)"; WORK="$(cd "$WORK" && pwd)"

sdk() {  # PATH-IN-SDK PACKAGE: this exact version, installed if it is not there
    [ -d "$ANDROID_HOME/$1" ] || "$ANDROID_HOME/cmdline-tools/latest/bin/sdkmanager" --install "$2" >/dev/null
    [ -d "$ANDROID_HOME/$1" ] || { echo "[!] no $2" >&2; exit 1; }
    echo "$ANDROID_HOME/$1"
}
NDK="$(sdk "ndk/$NDK_VER" "ndk;$NDK_VER")/toolchains/llvm/prebuilt/linux-x86_64/bin"
AIDL="$(sdk "build-tools/$BT_VER" "build-tools;$BT_VER")/aidl"

rc=0
aosp() {  # PROJECT PIN DIR FOLDER...: these folders at the pinned tag and commit
    local url="https://android.googlesource.com/platform/$1" want got dir="$3"
    want="$(pin "$2")"; shift 3
    [ -d "$dir" ] || {
        git clone -q --depth 1 --filter=blob:none --sparse --branch "$TAG" "$url" "$dir"
        git -C "$dir" sparse-checkout set "$@"
    }
    got="$(git -C "$dir" rev-parse HEAD)"
    [ "$want" = "$got" ] && return 0
    echo "[!] $url $TAG is commit $got, the lock file says '$want'" >&2
    [ "$NOLOCK" = --no-lock ] || rc=1   # go on: the end prints all that the lock file needs
}
aosp hardware/interfaces INTERFACES_COMMIT "$WORK/hi" \
    graphics/composer/aidl graphics/common/aidl common/aidl drm/common/aidl
# The NDK has libbinder_ndk's C headers but not its C++ helpers
# (binder_interface_utils.h, binder_enums.h, ...) the generated code uses.
aosp frameworks/native NATIVE_COMMIT "$WORK/fn" libs/binder/ndk/include_cpp
# The key everybody has, for eidolon-input.apk (build_input.sh says why).
aosp build BUILD_COMMIT "$WORK/build" target/product/security

api() { find "$WORK/hi/$1" -mindepth 1 -maxdepth 1 -name '[0-9]*' | sort -V | tail -n 1; }  # newest frozen version
C3="$(api graphics/composer/aidl/aidl_api/android.hardware.graphics.composer3)"
GC="$(api graphics/common/aidl/aidl_api/android.hardware.graphics.common)"
CM="$(api common/aidl/aidl_api/android.hardware.common)"
DR="$(api drm/common/aidl/aidl_api/android.hardware.drm.common)"
echo "[*] NDK $NDK_VER, aidl $BT_VER, $TAG: composer3 ${C3##*/}, graphics.common ${GC##*/}, common ${CM##*/}, drm ${DR##*/}"

build() {  # DIR: everything from the pinned sources, with no path of this machine in it
    local d="$1" cc cxx v h f
    rm -rf "$d"; mkdir -p "$d/bin" "$d/obj"
    for f in "$CM" "$GC" "$DR" "$C3"; do
        v="${f##*/}"; h="$(tail -n 1 "$f/.hash" 2>/dev/null || true)"
        find "$f" -name '*.aidl' | sort | xargs "$AIDL" --lang=ndk --structured --stability=vintf -v "$v" ${h:+--hash "$h"} \
            -I "$C3" -I "$GC" -I "$CM" -I "$DR" -o "$d/src" -h "$d/include"
    done
    cc="$NDK/aarch64-linux-android31-clang"; cxx="$NDK/aarch64-linux-android34-clang++"
    local same=(-O2 -Wall "-ffile-prefix-map=$REPO=." "-ffile-prefix-map=$WORK=." "-ffile-prefix-map=$d=." -Wl,--build-id=none -s)
    "$cc" "${same[@]}" -Wextra -o "$d/bin/eidolon-aaudio-sink" "$SRC/aaudio-sink/eidolon-aaudio-sink.c" -laaudio -lm
    "$cc" "${same[@]}" -Wextra -o "$d/bin/eidolon-binder-stub" "$SRC/aaudio-sink/eidolon-binder-stub.c" -lbinder_ndk -ldl
    "$cc" "${same[@]}" -Wextra -o "$d/bin/eidolon-audio-init" "$SRC/aaudio-sink/eidolon-audio-init.c" -ldl
    # The order of the files is the order of the code in the binary: sorted,
    # not as the file system lists them (two builds of the same sources
    # differed by that on 2026-12-20 and 21).
    find "$d/src" -name '*.cpp' | sort > "$d/files"
    # shellcheck disable=SC2046
    "$cxx" "${same[@]}" -std=c++17 -Wno-unused-parameter -DBINDER_STABILITY_SUPPORT \
        -I "$SRC/composer/include" -I "$WORK/fn/libs/binder/ndk/include_cpp" -I "$d/include" \
        -o "$d/bin/eidolon-composer" "$SRC/composer/eidolon-composer.cpp" $(cat "$d/files") \
        -static-libstdc++ -lbinder_ndk -llog -ldl -Wl,--unresolved-symbols=ignore-in-object-files
}
build "$WORK/one"
build "$WORK/another-folder/two"
same=1
cd "$WORK/one/bin"
for f in eidolon-*; do
    file -b "$f" | grep -q 'ELF 64-bit.*ARM aarch64' || { echo "[!] $f is not an aarch64 ELF" >&2; exit 1; }
    cmp "$f" "$WORK/another-folder/two/bin/$f" || { echo "[!] two builds of $f differ" >&2; same=0; }
done
[ "$same" = 1 ] || exit 1
# The software KeyMint, which is Rust and has its own way to be built twice.
bash "$REPO/ci/android/build_keymint.sh" "$WORK/keymint" "$NOLOCK"
cp "$WORK/keymint/bin/eidolon-keymint" .
# eidolon-apps.jar (the menu's icons), built twice too.
jar="$(sdk platforms/android-36 "platforms;android-36")/android.jar"
d8="$(sdk "build-tools/$BT_VER" "build-tools;$BT_VER")/lib/d8.jar"
for f in eidolon-apps.jar ../apps-again.jar; do
    ANDROID_JAR="$jar" D8_JAR="$d8" bash "$REPO/ci/android/build_apps.sh" "$PWD/$f"
done
cmp eidolon-apps.jar ../apps-again.jar || { echo "[!] two builds of eidolon-apps.jar differ" >&2; exit 1; }
# eidolon-input.apk (Android's keyboard), the same way.
for f in eidolon-input.apk ../input-again.apk; do
    ANDROID_JAR="$jar" BUILD_TOOLS="${d8%/lib/d8.jar}" KEYS="$WORK/build/target/product/security" \
        bash "$REPO/ci/android/build_input.sh" "$PWD/$f"
done
cmp eidolon-input.apk ../input-again.apk || { echo "[!] two builds of eidolon-input.apk differ" >&2; exit 1; }
echo "[+] two builds, the same bytes; for the lock file:"
echo "INTERFACES_COMMIT=$(git -C "$WORK/hi" rev-parse HEAD)"
echo "NATIVE_COMMIT=$(git -C "$WORK/fn" rev-parse HEAD)"
echo "BUILD_COMMIT=$(git -C "$WORK/build" rev-parse HEAD)"
sha256sum eidolon-* | sed 's/^\([0-9a-f]*\)  /sha256 \1 /' | tee "$WORK/sums"
if ! grep '^sha256 ' "$LOCK" | diff - "$WORK/sums"; then
    echo "[!] this is not what android-tools.lock names" >&2
    [ "$NOLOCK" = --no-lock ] || rc=1
fi
install -m 0755 eidolon-* "$OUT/"
install -m 0644 "$WORK/keymint/eidolon-keymint-LICENSES.txt" "$OUT/"
(cd "$OUT" && sha256sum eidolon-aaudio-sink eidolon-audio-init eidolon-binder-stub eidolon-composer eidolon-keymint > eidolon-android-tools.sha256)
exit "$rc"
