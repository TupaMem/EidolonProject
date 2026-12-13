#!/usr/bin/env bash
# Build the slot-B Linux kernel from the pinned LineageOS 23.2 kernel source.
#
# Same config base as the ROM (gki_defconfig + vendor/sun_perf.config +
# vendor/oplus/sun_perf.config), plus ci/linux/op13-linux.config.
# gki_defconfig is not edited. Because core options change, the ROM's
# vendor_dlkm modules will not load into this kernel; slot B ships the
# modules built here instead. Output is not flashable and is not boot-tested.
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$PROJECT_ROOT/ci/kleaf/pins.env"
WORKSPACE="${KERNEL_WORKSPACE:?Set KERNEL_WORKSPACE to an empty directory outside the project}"
ARTIFACT_DIR="${ARTIFACT_DIR:?Set ARTIFACT_DIR}"
LLVM_SUFFIX="${LLVM_SUFFIX:--18}"
JOBS="${JOBS:-$(nproc)}"
LINEAGE="https://github.com/LineageOS"
KERNEL_URL="$LINEAGE/android_kernel_oneplus_sm8750.git"
FRAGMENT="$PROJECT_ROOT/ci/linux/op13-linux.config"
# Same layout as LineageOS (kernel/oneplus/sm8750 next to -modules and
# -devicetrees): the kernel tree has relative symlinks into both.
SRC="$WORKSPACE/sm8750"
OUT="$WORKSPACE/out"
STAGING="$WORKSPACE/modules-staging"

case "$WORKSPACE" in
    "$PROJECT_ROOT"|"$PROJECT_ROOT"/*)
        echo "[!] KERNEL_WORKSPACE must be outside the checked-out project." >&2
        exit 2
        ;;
esac
if [ -d "$WORKSPACE" ] && [ -n "$(find "$WORKSPACE" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
    echo "[!] Refusing to use a non-empty workspace: $WORKSPACE" >&2
    exit 2
fi
mkdir -p "$OUT" "$STAGING" "$ARTIFACT_DIR"

fetch_pinned() {
    local url="$1" commit="$2" dir="$3"
    echo "[*] $url @ $commit"
    mkdir -p "$dir"
    git -C "$dir" init -q
    git -C "$dir" remote add origin "$url"
    git -C "$dir" fetch -q --depth=1 origin "$commit"
    git -C "$dir" checkout -q --detach FETCH_HEAD
    if [ "$(git -C "$dir" rev-parse HEAD)" != "$commit" ]; then
        echo "[!] Revision mismatch in $dir" >&2
        exit 1
    fi
}
fetch_pinned "$KERNEL_URL" "$KERNEL_COMMIT" "$SRC"
fetch_pinned "$LINEAGE/android_kernel_oneplus_sm8750-modules.git" "$KERNEL_MODULES_COMMIT" "$WORKSPACE/sm8750-modules"
fetch_pinned "$LINEAGE/android_kernel_oneplus_sm8750-devicetrees.git" "$DEVICE_TREE_COMMIT" "$WORKSPACE/sm8750-devicetrees"

cp -- "$FRAGMENT" "$SRC/arch/arm64/configs/vendor/op13_linux.config"

MAKE_ARGS=(
    -C "$SRC"
    O="$OUT"
    ARCH=arm64
    LLVM="$LLVM_SUFFIX"
    LLVM_IAS=1
    KCFLAGS=-D__ANDROID_COMMON_KERNEL__
)

make "${MAKE_ARGS[@]}" \
    gki_defconfig vendor/sun_perf.config vendor/oplus/sun_perf.config vendor/op13_linux.config
python3 "$PROJECT_ROOT/ci/linux/check_kconfig.py" --fragment "$FRAGMENT" --config "$OUT/.config"

make "${MAKE_ARGS[@]}" -j"$JOBS" Image modules
make "${MAKE_ARGS[@]}" INSTALL_MOD_PATH="$STAGING" INSTALL_MOD_STRIP=1 modules_install

KERNEL_RELEASE="$(cat "$OUT/include/config/kernel.release")"
cp -- "$OUT/arch/arm64/boot/Image" "$ARTIFACT_DIR/Image"
cp -- "$OUT/.config" "$ARTIFACT_DIR/kernel.config"
cp -- "$OUT/System.map" "$ARTIFACT_DIR/System.map"
cp -- "$FRAGMENT" "$ARTIFACT_DIR/op13-linux.config"
# Drop build/source symlinks; they point into the runner workspace.
rm -f -- "$STAGING/lib/modules/$KERNEL_RELEASE/build" "$STAGING/lib/modules/$KERNEL_RELEASE/source"
tar -C "$STAGING" --owner=0 --group=0 --numeric-owner -czf "$ARTIFACT_DIR/modules.tar.gz" lib/modules
MODULE_COUNT="$(find "$STAGING/lib/modules/$KERNEL_RELEASE" -name '*.ko' | wc -l)"

cat > "$ARTIFACT_DIR/BUILD_INFO.txt" <<INFO
artifact_type=slot-B Linux kernel Image and in-tree modules
kernel_source=$KERNEL_URL
kernel_commit=$KERNEL_COMMIT
kernel_modules_commit=$KERNEL_MODULES_COMMIT
device_tree_commit=$DEVICE_TREE_COMMIT
kernel_release=$KERNEL_RELEASE
configs=gki_defconfig vendor/sun_perf.config vendor/oplus/sun_perf.config vendor/op13_linux.config
fragment_verified=yes
toolchain=clang$LLVM_SUFFIX (distribution package, not the AOSP prebuilt)
in_tree_modules=$MODULE_COUNT
external_vendor_modules_built=no
rom_vendor_dlkm_compatible=no
boot_image_generated=no
device_tested=no
flashable=no
INFO

(
    cd "$ARTIFACT_DIR"
    find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
)
echo "[+] Built $KERNEL_RELEASE with $MODULE_COUNT in-tree modules."
echo "    The module signing key stays in the runner workspace and is not collected."
