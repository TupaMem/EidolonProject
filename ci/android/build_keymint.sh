#!/usr/bin/env bash
# Builds eidolon-keymint: AOSP's own software KeyMint (the "nonsecure" Rust
# reference service of hardware/interfaces/security/keymint/aidl/default)
# with cargo and the NDK, without an AOSP tree. The manifests in
# packages/eidolon-android/keymint say how its parts fit together; the
# sources come from the commits in android-tools.lock.
#
#   bash ci/android/build_keymint.sh WORK [--no-lock]   # as build_tools.sh
#
# The binary: WORK/bin/eidolon-keymint, with eidolon-keymint-LICENSES.txt
# beside bin. It is built twice from nothing, and
# both builds must be the same, byte for byte. Needs git, perl, make, rustup
# and an Android SDK ($ANDROID_HOME).
set -Eeuo pipefail
export LC_ALL=C TZ=UTC SOURCE_DATE_EPOCH=1700000000
umask 022
WORK="${1:?usage: $0 WORK [--no-lock]}"; NOLOCK="${2:-}"
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
LOCK="$REPO/packages/eidolon-android/android-tools.lock"
pin() { sed -n "s/^$1=//p" "$LOCK"; }
mkdir -p "$WORK/bin"; WORK="$(cd "$WORK" && pwd)"
LLVM="$ANDROID_HOME/ndk/$(pin NDK)/toolchains/llvm/prebuilt/linux-x86_64"
AIDL="$ANDROID_HOME/build-tools/$(pin BUILD_TOOLS)/aidl"
TARGET=aarch64-linux-android

commit() {  # URL PIN DIR [FOLDER...]: the pinned commit, or only these folders of it
    local url="$1" want dir="$3"; want="$(pin "$2")"; shift 3
    [ -d "$dir" ] && return 0
    git init -q "$dir"
    git -C "$dir" remote add origin "$url"
    [ $# = 0 ] || git -C "$dir" sparse-checkout set "$@"
    git -C "$dir" fetch -q --depth 1 ${1:+--filter=blob:none} origin "$want"
    git -C "$dir" -c advice.detachedHead=false checkout -q FETCH_HEAD
    [ "$(git -C "$dir" rev-parse HEAD)" = "$want" ]
}
AOSP=https://android.googlesource.com/platform LINEAGE=https://github.com/LineageOS
S="$WORK/src"; mkdir -p "$S"
commit "$AOSP/system/keymint" KEYMINT_COMMIT "$S/keymint"
commit "$AOSP/system/tools/aidl" AIDL_COMMIT "$S/aidl" build
# The interfaces and libbinder_ndk as the phone's image has them.
commit "$LINEAGE/android_hardware_interfaces" LINEAGE_INTERFACES_COMMIT "$S/interfaces" security
commit "$LINEAGE/android_frameworks_native" LINEAGE_NATIVE_COMMIT "$S/native" libs/binder

# The Rust that aidl makes of the four security interfaces.
api() { echo "$S/interfaces/security/$1/aidl/aidl_api/android.hardware.security.$1/$2"; }
HALS="keymint:5 secureclock:1 rkp:3 sharedsecret:1"
gen() {
    local h name dir inc=() import
    for h in $HALS; do inc+=(-I "$(api "${h%:*}" "${h#*:}")"); done
    for h in $HALS; do
        name="${h%:*}"; dir="$(api "$name" "${h#*:}")"
        find "$dir" -name '*.aidl' | sort | xargs "$AIDL" --lang=rust --structured --stability=vintf \
            -v "${h#*:}" --hash "$(tail -n 1 "$dir/.hash")" "${inc[@]}" -o "$S/gen/$name"
        import=(); [ "$name" != keymint ] || import=(-I android_hardware_security_secureclock)
        find "$S/gen/$name" -name '*.rs' ! -name lib.rs | sort > "$S/gen/$name.list"
        # shellcheck disable=SC2046
        python3 -I "$S/aidl/build/aidl_rust_glue.py" "${import[@]}" "$S/gen/$name/lib.rs" "$S/gen/$name" $(cat "$S/gen/$name.list")
    done
}
gen

# What the linker takes for the phone's libbinder_ndk: every function that
# LineageOS's own exports, also the platform's (AServiceManager_addService
# and the thread pool), which the NDK's copy leaves out. A function that is
# not there stops the link.
sed -n 's/^ *\(A[A-Za-z0-9_]*\);.*/void \1(void) {}/p' "$S/native/libs/binder/ndk/libbinder_ndk.map.txt" | sort -u > "$S/binder_ndk.c"

RUST="$(pin RUST)"
rustup toolchain install "$RUST" --profile minimal --target "$TARGET" >/dev/null
export RUSTUP_TOOLCHAIN="$RUST"
# bindgen reads the NDK's headers: with the NDK's own libclang if it has one.
LIBCLANG="$(find "$LLVM" -name 'libclang.so*' | sort | head -n 1)"
[ -z "$LIBCLANG" ] || export LIBCLANG_PATH="${LIBCLANG%/*}"
echo "[*] KeyMint: rust $RUST, NDK $(pin NDK), libclang ${LIBCLANG:-of this machine}"

# Always in this folder, the NDK too: OpenSSL writes its own path and its
# compiler's into the library.
B=/tmp/eidolon-keymint-build
[ ! -e "$B" ] || { echo "[!] $B is there already: another build, or a rest of one; remove it" >&2; exit 1; }
trap 'rm -rf /tmp/eidolon-keymint-build' EXIT
sources() {
    rm -rf /tmp/eidolon-keymint-build
    mkdir -p "$B/aosp"
    cp -r "$REPO/packages/eidolon-android/keymint/." "$B/"
    cp -r "$S/keymint" "$S/interfaces" "$S/native" "$S/gen" "$B/aosp/"
    ln -s "$LLVM" "$B/ndk"
    "$B/ndk/bin/${TARGET}35-clang" -shared -Wl,-soname,libbinder_ndk.so -o "$B/libbinder_ndk.so" "$S/binder_ndk.c"
}
build() {  # NAME
    sources
    (
        cd "$B"
        export CARGO_HOME="$B/cargo" EIDOLON_SYSROOT="$B/ndk/sysroot"
        export "BINDGEN_EXTRA_CLANG_ARGS_${TARGET//-/_}=--target=${TARGET}10000"
        export "CC_${TARGET//-/_}=$B/ndk/bin/${TARGET}35-clang" "AR_${TARGET//-/_}=$B/ndk/bin/llvm-ar" "RANLIB_${TARGET//-/_}=$B/ndk/bin/llvm-ranlib"
        export CARGO_TARGET_AARCH64_LINUX_ANDROID_LINKER="$B/ndk/bin/${TARGET}35-clang"
        export CARGO_TARGET_AARCH64_LINUX_ANDROID_RUSTFLAGS="-L native=$B -C link-arg=-Wl,--build-id=none"
        cargo build --release --locked --target "$TARGET" -p eidolon-keymint
    )
    cp "$B/target/$TARGET/release/eidolon-keymint" "$WORK/$1"
}
build one
build two
cmp "$WORK/one" "$WORK/two" || { echo "[!] two builds of eidolon-keymint differ" >&2; exit 1; }
# Only libraries that every Android has.
"$LLVM/bin/llvm-readelf" -d "$WORK/one" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p' | sort > "$WORK/needed"
if grep -vxE 'lib(binder_ndk|c|dl|log|m)\.so' "$WORK/needed"; then
    echo "[!] eidolon-keymint needs a library that is not in the image's own namespace" >&2; exit 1
fi
# The TA, on this machine: AOSP's crypto checks, and what keystore2 asks of
# it from its start to an app's first key.
(cd "$B" && CARGO_HOME="$B/cargo" cargo test -q --locked -p eidolon-kmr-crypto -p aosp-kmr-ta-nonsecure)
install -m 0755 "$WORK/one" "$WORK/bin/eidolon-keymint"
# The licenses of what is linked in: the crates, OpenSSL and AOSP.
(
    cd "$B"
    export CARGO_HOME="$B/cargo"
    echo "eidolon-keymint is built from AOSP's sources (Apache License 2.0) and these crates:"
    cargo tree --locked --target "$TARGET" -p eidolon-keymint -e normal --prefix none -f '{p} {l}' |
        sed 's/ (\*)$//; s| (/tmp[^)]*)||; s/ (proc-macro)//' | sort -u
    cargo tree --locked --target "$TARGET" -p eidolon-keymint -e normal,build --prefix none -f '{p}' |
        awk '$2 ~ /^v/ && !/\(\/tmp\// { print $1 "-" substr($2, 2) }' | sort -u | while read -r crate; do
        find "$B"/cargo/registry/src/*/"$crate" -maxdepth 2 \( -iname 'LICENSE*' -o -iname 'COPYING*' -o -iname 'NOTICE*' \) -type f | sort |
            while read -r f; do printf '\n==== %s: %s\n\n' "$crate" "${f##*/}"; cat "$f"; done
    done
) > "$WORK/eidolon-keymint-LICENSES.txt"
