#!/usr/bin/env bash
# Rebuild the LineageOS 24.0 dodge kernel with the options Arch (systemd)
# and Halium need, plus every vendor module LineageOS builds with it.
#
# Same sources and commits as the official LineageOS build
# (ci/linux/pins-lineage-24.0.env), same steps as LineageOS's
# vendor/lineage/build/tasks/kernel.mk:
#   1. configs from the device BoardConfig (TARGET_KERNEL_CONFIG), plus
#      ci/linux/eidolon-linux.config; gki_defconfig is not edited
#   2. Image, in-tree modules, modules_install
#   3. each TARGET_KERNEL_EXT_MODULES entry from android_kernel_oneplus_sm8750-modules,
#      in LineageOS's order, built and installed the way kernel.mk does it
#   4. dtbs (device trees from android_kernel_oneplus_sm8750-devicetrees)
# Core options change struct layouts and symbol CRCs, so the modules in the
# LineageOS build do not load into this kernel; these rebuilt ones replace them.
# Output is not flashable and is not boot-tested.
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
source "$PROJECT_ROOT/ci/linux/pins-lineage-24.0.env"
WORKSPACE="${KERNEL_WORKSPACE:?Set KERNEL_WORKSPACE to an empty directory outside the project}"
ARTIFACT_DIR="${ARTIFACT_DIR:?Set ARTIFACT_DIR}"
LLVM_SUFFIX="${LLVM_SUFFIX:--18}"
JOBS="${JOBS:-$(nproc)}"
LINEAGE="https://github.com/LineageOS"
KERNEL_URL="$LINEAGE/android_kernel_oneplus_sm8750.git"
FRAGMENT="$PROJECT_ROOT/ci/linux/eidolon-linux.config"
VARS="$PROJECT_ROOT/ci/linux/board_kernel_vars.py"
# Same layout as LineageOS (kernel/oneplus/sm8750 next to -modules and
# -devicetrees): the kernel tree has relative symlinks into both, and the
# external modules are addressed as ../sm8750-modules/<path>.
SRC="$WORKSPACE/sm8750"
EXT_ROOT="$WORKSPACE/sm8750-modules"
OUT="$WORKSPACE/out"
STAGING="$WORKSPACE/modules-staging"
DEVICE="$WORKSPACE/device"

case "$WORKSPACE" in
    "$PROJECT_ROOT"|"$PROJECT_ROOT"/*)
        echo "[!] KERNEL_WORKSPACE must be outside the checked-out project." >&2
        exit 2
        ;;
esac
# GNU C predefines the macros `linux` and `unix` as 1. Several vendor modules
# pass their own folder unquoted as TRACE_INCLUDE_PATH, so a path with either
# word in it (eidolon-linux-kernel) turns into eidolon-1-kernel and the trace
# headers are not found.
if [[ "$WORKSPACE" =~ (^|[^A-Za-z0-9_])(linux|unix)([^A-Za-z0-9_]|$) ]]; then
    echo "[!] KERNEL_WORKSPACE must not contain the word linux or unix: $WORKSPACE" >&2
    exit 2
fi
if [ -d "$WORKSPACE" ] && [ -n "$(find "$WORKSPACE" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
    echo "[!] Refusing to use a non-empty workspace: $WORKSPACE" >&2
    exit 2
fi
mkdir -p "$OUT" "$STAGING" "$ARTIFACT_DIR" "$DEVICE"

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
fetch_pinned "$LINEAGE/android_kernel_oneplus_sm8750-modules.git" "$KERNEL_MODULES_COMMIT" "$EXT_ROOT"
fetch_pinned "$LINEAGE/android_kernel_oneplus_sm8750-devicetrees.git" "$DEVICE_TREE_COMMIT" "$WORKSPACE/sm8750-devicetrees"
fetch_pinned "$LINEAGE/android_device_oneplus_sm8750-common.git" "$DEVICE_COMMON_COMMIT" "$DEVICE/sm8750-common"
fetch_pinned "$LINEAGE/android_device_oneplus_dodge.git" "$DEVICE_DODGE_COMMIT" "$DEVICE/dodge"

# The in-kernel PD mapper (the service locator the DSPs ask for their
# protection domains) knows sm8550 and sm8650 but not this SoC, so it logs
# "PDM: no support for the platform" and serves nothing; the battery, audio
# and sensor domains of the ADSP then never come up. The phone's root node
# is compatible with "qcom,sun" (sm8750-devicetrees qcom/sun.dtsi), and
# upstream Linux maps sm8750 to the sm8550 domain table, so this adds that
# line for sun, sunp and sm8750. Checked below, so a moved file fails the build.
PDM="$SRC/drivers/soc/qcom/qcom_pd_mapper.c"
grep -q '{ .compatible = "qcom,sm8650", .data = sm8550_domains, },' "$PDM" ||
    { echo "[!] qcom_pd_mapper.c has no sm8650 line to add sun after" >&2; exit 1; }
sed -i '/{ .compatible = "qcom,sm8650", .data = sm8550_domains, },/a\
\t{ .compatible = "qcom,sm8750", .data = sm8550_domains, },\
\t{ .compatible = "qcom,sun", .data = sm8550_domains, },\
\t{ .compatible = "qcom,sunp", .data = sm8550_domains, },' "$PDM"
[ "$(grep -c 'compatible = "qcom,\(sm8750\|sun\|sunp\)", .data = sm8550_domains' "$PDM")" = 3 ] ||
    { echo "[!] qcom_pd_mapper.c patch did not apply" >&2; exit 1; }
echo "[*] qcom_pd_mapper: sm8750/sun/sunp use the sm8550 domain table"

# The battery's current_now is the gauge's own number: mA, charging negative.
# The kernel's ABI (and UPower, which called a charging phone "discharging") is
# uA, charging positive. Fixed in the driver, for every reader.
GKI="$EXT_ROOT/oplus/kernel/charger/v2/oplus_chg_gki.c"
sed -i '/^static int battery_psy_get_prop(/,/^}/{/case POWER_SUPPLY_PROP_CURRENT_NOW:/,/break;/s/pval->intval = data\.intval;/pval->intval = -data.intval * 1000;/}' "$GKI"
[ "$(grep -c 'pval->intval = -data\.intval \* 1000;' "$GKI")" = 1 ] ||
    { echo "[!] oplus_chg_gki.c patch did not apply" >&2; exit 1; }
echo "[*] oplus_chg_gki: battery current_now in uA, charging positive"

BOARD=("$DEVICE/sm8750-common/BoardConfigCommon.mk" "$DEVICE/dodge/BoardConfig.mk")
mapfile -t CONFIGS < <(python3 "$VARS" TARGET_KERNEL_CONFIG "${BOARD[@]}")
mapfile -t EXT_MODULES < <(python3 "$VARS" TARGET_KERNEL_EXT_MODULES "${BOARD[@]}")
mapfile -t ADDITIONAL < <(python3 "$VARS" TARGET_KERNEL_ADDITIONAL_FLAGS "${BOARD[@]}")
PLATFORM="$(sed -n 's/^TARGET_BOARD_PLATFORM[[:space:]]*:=[[:space:]]*//p' "$DEVICE/sm8750-common/BoardConfigCommon.mk")"
[ "${CONFIGS[0]:-}" = gki_defconfig ] || { echo "[!] Unexpected TARGET_KERNEL_CONFIG: ${CONFIGS[*]}" >&2; exit 1; }
[ "${#EXT_MODULES[@]}" -gt 0 ] && [ -n "$PLATFORM" ] || { echo "[!] Could not read the BoardConfig" >&2; exit 1; }
echo "[*] configs: ${CONFIGS[*]} + vendor/eidolon_linux.config"
echo "[*] flags: ${ADDITIONAL[*]} TARGET_BOARD_PLATFORM=$PLATFORM"
echo "[*] ${#EXT_MODULES[@]} external module directories"

cp -- "$FRAGMENT" "$SRC/arch/arm64/configs/vendor/eidolon_linux.config"

# What LineageOS passes (BoardConfigKernel.mk): LLVM=1 LLVM_IAS=1, the
# device's TARGET_KERNEL_ADDITIONAL_FLAGS and TARGET_BOARD_PLATFORM, and
# CLANG_TRIPLE, CC=clang LD=ld.lld. Distribution clang instead of the AOSP prebuilt.
FLAGS=(
    ARCH=arm64
    LLVM="$LLVM_SUFFIX"
    LLVM_IAS=1
    CLANG_TRIPLE=aarch64-linux-gnu-
    CC="clang$LLVM_SUFFIX"
    LD="ld.lld$LLVM_SUFFIX"
    "${ADDITIONAL[@]}"
    TARGET_BOARD_PLATFORM="$PLATFORM"
)
kmake() { make -j"$JOBS" "${FLAGS[@]}" -C "$SRC" O="$OUT" "$@"; }

kmake "${CONFIGS[@]}" vendor/eidolon_linux.config
python3 "$PROJECT_ROOT/ci/linux/check_kconfig.py" --fragment "$FRAGMENT" --config "$OUT/.config"

echo "::group::Image and in-tree modules"
kmake Image
kmake modules
kmake INSTALL_MOD_PATH="$STAGING" INSTALL_MOD_STRIP=1 modules_install
echo "::endgroup::"
KERNEL_RELEASE="$(cat "$OUT/include/config/kernel.release")"
IN_TREE_COUNT="$(find "$STAGING/lib/modules/$KERNEL_RELEASE" -name '*.ko' | wc -l)"

# External modules, exactly as kernel.mk's make-external-module-target and
# make-kbuild-module-target. A failure is recorded and the rest still build,
# so one run shows every module that needs work.
RPATH="$(python3 -c 'import os,sys;print(os.path.relpath(*sys.argv[1:]))' "$EXT_ROOT" "$SRC")"
FAILED=()
LOGS="$ARTIFACT_DIR/ext-module-logs"
mkdir -p "$LOGS"
build_ext() {
    local jobs="$1" path="$2" kind="$3" log="$4" target cmd
    for target in "" "INSTALL_MOD_PATH=$STAGING INSTALL_MOD_STRIP=1 KERNEL_UAPI_HEADERS_DIR=$OUT modules_install"; do
        # shellcheck disable=SC2086 # target is a list of make arguments
        if [ "$kind" = kbuild ]; then
            cmd=(make -j"$jobs" "${FLAGS[@]}" -C "$SRC" M="$RPATH/$path" O="$OUT" $target)
        else
            cmd=(make -j"$jobs" "${FLAGS[@]}" -C "$EXT_ROOT/$path" M="$RPATH/$path"
                 KERNEL_SRC="$SRC" OUT_DIR="$OUT" O="$OUT" $target)
        fi
        "${cmd[@]}" >>"$log" 2>&1 || return 1
    done
}
for entry in "${EXT_MODULES[@]}"; do
    path="${entry%%:*}"
    kind=""
    [ "$entry" != "$path" ] && kind="${entry#*:}"
    log="$LOGS/$(printf '%s' "$path" | tr '/.' '__').log"
    echo "::group::external module $entry"
    if ! build_ext "$JOBS" "$path" "$kind" "$log"; then
        # Some directories build the same sources twice through symlinks
        # (video-driver: msm_video/driver and video/driver both point at
        # driver/), which races under -j. Retry once, one job at a time.
        echo "[*] $entry failed with -j$JOBS; retrying with -j1" | tee -a "$log"
        if ! build_ext 1 "$path" "$kind" "$log"; then
            FAILED+=("$entry")
            grep -E "error:|Error [0-9]|No such file|No rule" "$log" | head -n 20
            tail -n 20 "$log"
        fi
    fi
    echo "::endgroup::"
done

DTBS=built
echo "::group::dtbs"
if ! kmake dtbs >"$ARTIFACT_DIR/dtbs.log" 2>&1; then
    DTBS=failed
    tail -n 40 "$ARTIFACT_DIR/dtbs.log"
fi
echo "::endgroup::"
if [ "$DTBS" = built ]; then
    (cd "$OUT/arch/arm64/boot/dts" && find . -name '*.dtb' -o -name '*.dtbo') | sort > "$ARTIFACT_DIR/dtbs.txt"
    tar -C "$OUT/arch/arm64/boot/dts" -czf "$ARTIFACT_DIR/dtbs.tar.gz" --files-from "$ARTIFACT_DIR/dtbs.txt"
fi

cp -- "$OUT/arch/arm64/boot/Image" "$ARTIFACT_DIR/Image"
cp -- "$OUT/.config" "$ARTIFACT_DIR/kernel.config"
cp -- "$OUT/System.map" "$ARTIFACT_DIR/System.map"
cp -- "$OUT/Module.symvers" "$ARTIFACT_DIR/Module.symvers"
cp -- "$FRAGMENT" "$ARTIFACT_DIR/eidolon-linux.config"
printf '%s\n' "$KERNEL_RELEASE" > "$ARTIFACT_DIR/kernel-release"
printf '%s\n' "${FAILED[@]}" > "$ARTIFACT_DIR/ext-modules-failed.txt"
# Drop build/source symlinks; they point into the runner workspace.
rm -f -- "$STAGING/lib/modules/$KERNEL_RELEASE/build" "$STAGING/lib/modules/$KERNEL_RELEASE/source"
tar -C "$STAGING" --owner=0 --group=0 --numeric-owner -czf "$ARTIFACT_DIR/modules.tar.gz" lib/modules
MODULE_COUNT="$(find "$STAGING/lib/modules/$KERNEL_RELEASE" -name '*.ko' | wc -l)"
printf '%s\n' "$STAGING/lib/modules/$KERNEL_RELEASE" > "$WORKSPACE/modules-dir"

cat > "$ARTIFACT_DIR/BUILD_INFO.txt" <<INFO
artifact_type=LineageOS 24.0 dodge kernel rebuilt for Arch (systemd) and Halium, with vendor modules
lineage_build=$LINEAGE_BUILD_FILE
kernel_source=$KERNEL_URL
kernel_commit=$KERNEL_COMMIT
kernel_patches=qcom_pd_mapper sun/sm8750 match; oplus battery current_now sign and unit (build_kernel.sh)
kernel_modules_commit=$KERNEL_MODULES_COMMIT
device_tree_commit=$DEVICE_TREE_COMMIT
device_common_commit=$DEVICE_COMMON_COMMIT
device_dodge_commit=$DEVICE_DODGE_COMMIT
kernel_release=$KERNEL_RELEASE
configs=${CONFIGS[*]} vendor/eidolon_linux.config
fragment_verified=yes
toolchain=clang$LLVM_SUFFIX (distribution package, not the AOSP prebuilt)
in_tree_modules=$IN_TREE_COUNT
modules_total=$MODULE_COUNT
external_module_dirs=${#EXT_MODULES[@]}
external_module_dirs_failed=${#FAILED[@]}
dtbs=$DTBS
lineage_modules_compatible=no (rebuilt modules replace them)
boot_image_generated=no
device_tested=no
flashable=no
INFO

(
    cd "$ARTIFACT_DIR"
    find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
)
echo "[+] Built $KERNEL_RELEASE: $IN_TREE_COUNT in-tree and $((MODULE_COUNT - IN_TREE_COUNT)) external modules; dtbs $DTBS."
echo "    The module signing key stays in the runner workspace and is not collected."
if [ "${#FAILED[@]}" -gt 0 ]; then
    echo "[!] ${#FAILED[@]} external module directories failed:" >&2
    printf '    %s\n' "${FAILED[@]}" >&2
    exit 1
fi
