#!/usr/bin/env bash
# Build the live (RAM-only) boot template for the OnePlus 13.
#
# The template is a header-v4 boot.img for `fastboot boot` whose kernel is a
# tiny mainline kernel (stage1.config) with a built-in initramfs: stage1/init,
# static busybox, kexec and eidolon-bootconfig, the stage 2 init for the phone's
# Android-side kernel, and an empty payload slot (SLOT_MIB, 32 MiB by default).
# scripts/live/eidolon_live_patch.py then writes the LineageOS kernel Image, its
# first-stage modules and the root image checksum into that slot.
#
# This bootloader ignores the ramdisk of an uploaded boot.img and uses the
# flashed vendor_boot/init_boot ramdisks, so the stock kernel cannot be given
# our init directly; stage 1 hands over with kexec instead.
#
# Output (ARTIFACT_DIR): eidolon-live-template.img, stage1-kernel.config,
# BUILD_INFO.txt, SHA256SUMS. Not boot-tested, not flashable.
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HERE="$PROJECT_ROOT/ci/live"
source "$PROJECT_ROOT/ci/pins.env"
WORKSPACE="${KERNEL_WORKSPACE:?Set KERNEL_WORKSPACE to an empty directory outside the project}"
ARTIFACT_DIR="${ARTIFACT_DIR:?Set ARTIFACT_DIR}"
LLVM_SUFFIX="${LLVM_SUFFIX:--18}"
CROSS_COMPILE="${CROSS_COMPILE:-aarch64-linux-gnu-}"
JOBS="${JOBS:-$(nproc)}"
# The kernel Image goes in gzip-packed (about 37 MB raw, well under 32 MiB
# packed). Carrying LineageOS's first-stage modules as well needs more room:
# SLOT_MIB=64 is the size the LineageOS workflow uses.
SLOT_MIB="${SLOT_MIB:-32}"
case "$SLOT_MIB" in ''|*[!0-9]*) echo "[!] SLOT_MIB must be a number" >&2; exit 1 ;; esac
if [ "$SLOT_MIB" -lt 8 ] || [ "$SLOT_MIB" -gt 96 ]; then
    echo "[!] SLOT_MIB must be between 8 and 96" >&2; exit 1
fi
SLOT_BYTES=$((SLOT_MIB * 1024 * 1024))
SLOT_MAGIC="OP13LIVE-SLOT-01"
MAX_BOOT_IMG_BYTES=$(((SLOT_MIB + 32) * 1024 * 1024))

SRC="$WORKSPACE/linux"
OUT="$WORKSPACE/out"
TOOLS="$WORKSPACE/tools"
STAGE1="$WORKSPACE/stage1"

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
mkdir -p "$OUT" "$TOOLS" "$STAGE1" "$ARTIFACT_DIR"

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

fetch_pinned "$MAINLINE_KERNEL_URL" "$MAINLINE_KERNEL_COMMIT" "$SRC"
fetch_pinned "$BUSYBOX_URL" "$BUSYBOX_COMMIT" "$TOOLS/busybox"
fetch_pinned "$KEXEC_TOOLS_URL" "$KEXEC_TOOLS_COMMIT" "$TOOLS/kexec-tools"
fetch_pinned "$MKBOOTIMG_URL" "$MKBOOTIMG_COMMIT" "$TOOLS/mkbootimg"

echo "[*] Static aarch64 tools"
(
    cd "$TOOLS/busybox"
    make -s ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE" defconfig
    sed -i -e 's/^# CONFIG_STATIC is not set$/CONFIG_STATIC=y/' \
        -e 's/^CONFIG_TC=y$/# CONFIG_TC is not set/' \
        -e 's/^CONFIG_FEATURE_TC_INGRESS=y$/# CONFIG_FEATURE_TC_INGRESS is not set/' .config
    make -s ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE" oldconfig </dev/null >/dev/null
    for opt in STATIC INIT FEATURE_USE_INITTAB MDEV FEATURE_MDEV_DAEMON CPIO FEATURE_CPIO_O \
               INSMOD LOSETUP WGET SHA256SUM UDHCPD BLOCKDEV CHROOT IP TIMEOUT OD DD MKNOD SYSLOGD MKE2FS DF AWK; do
        grep -q "^CONFIG_$opt=y$" .config || { echo "[!] busybox lacks CONFIG_$opt" >&2; exit 1; }
    done
    make -s ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE" -j"$JOBS" busybox 2>/dev/null
)
(
    cd "$TOOLS/kexec-tools"
    ./bootstrap
    ./configure -q --host="${CROSS_COMPILE%-}" --without-zlib --without-lzma --without-xen LDFLAGS=-static
    make -s -j"$JOBS"
    "${CROSS_COMPILE}strip" build/sbin/kexec
)
"${CROSS_COMPILE}gcc" -static -Os -Wall -Wextra -o "$TOOLS/eidolon-bootconfig" "$HERE/tools/eidolon-bootconfig.c"
"${CROSS_COMPILE}strip" "$TOOLS/eidolon-bootconfig"
cc -O2 -Wall -Wextra -o "$TOOLS/eidolon-bootconfig-host" "$HERE/tools/eidolon-bootconfig.c"
"${CROSS_COMPILE}gcc" -static -Os -Wall -Wextra -o "$TOOLS/eidolon-reboot" "$HERE/tools/eidolon-reboot.c"
"${CROSS_COMPILE}strip" "$TOOLS/eidolon-reboot"
"${CROSS_COMPILE}gcc" -static -Os -Wall -Wextra -o "$TOOLS/eidolon-drm-test" "$HERE/tools/eidolon-drm-test.c"
"${CROSS_COMPILE}strip" "$TOOLS/eidolon-drm-test"
# The on-screen installer (LVGL, Roboto, Material Icons, pinned in its build.sh).
CROSS_COMPILE="$CROSS_COMPILE" bash "$HERE/tools/eidolon-ui/build.sh" "$TOOLS/eidolon-ui" "$TOOLS/eidolon-ui-work"
"${CROSS_COMPILE}strip" "$TOOLS/eidolon-ui"
cp "$TOOLS/eidolon-ui.licenses" "$ARTIFACT_DIR/eidolon-ui.licenses"
for bin in "$TOOLS/busybox/busybox" "$TOOLS/kexec-tools/build/sbin/kexec" "$TOOLS/eidolon-bootconfig" "$TOOLS/eidolon-reboot" "$TOOLS/eidolon-drm-test" "$TOOLS/eidolon-ui"; do
    case "$(file -b "$bin")" in
        *"ARM aarch64"*"statically linked"*) ;;
        *) echo "[!] not a static aarch64 binary: $bin" >&2; exit 1 ;;
    esac
done

echo "[*] eidolon-bootconfig self-check"
printf 'TRAILER' > "$WORKSPACE/bc-test.bin"
printf 'androidboot.test = "1"\n' > "$WORKSPACE/bc-test.txt"
"$TOOLS/eidolon-bootconfig-host" "$WORKSPACE/bc-test.bin" "$WORKSPACE/bc-test.txt"
[ "$(tail -c 12 "$WORKSPACE/bc-test.bin")" = "#BOOTCONFIG" ] || { echo "[!] bootconfig footer missing" >&2; exit 1; }
[ $(( $(stat -c %s "$WORKSPACE/bc-test.bin") % 4 )) -eq 0 ] || { echo "[!] bootconfig not aligned" >&2; exit 1; }

echo "[*] Payload slot ($SLOT_BYTES bytes)"
python3 - "$STAGE1/payload" "$SLOT_BYTES" "$SLOT_MAGIC" <<'PY'
import sys
path, size, magic = sys.argv[1], int(sys.argv[2]), sys.argv[3].encode()
head = magic + str(size).rjust(20).encode()
with open(path, "wb") as f:
    f.write(head)
    f.truncate(size)
PY

echo "[*] Stage 1 initramfs"
: > "$STAGE1/modules.block"
# Which build this is, for the USB serial number that the PC script reads
# (the Actions run id; "local" for a build on a PC).
printf '%s\n' "${GITHUB_RUN_ID:-local}" | tr -cd '0-9a-z\n' > "$STAGE1/build.id"
cat > "$STAGE1/initramfs.list" <<LIST
dir /dev 0755 0 0
nod /dev/console 0600 0 0 c 5 1
dir /proc 0755 0 0
dir /sys 0755 0 0
dir /tmp 0700 0 0
dir /eidolon 0755 0 0
file /eidolon/init $HERE/stage1/init 0755 0 0
file /eidolon/busybox $TOOLS/busybox/busybox 0755 0 0
file /eidolon/kexec $TOOLS/kexec-tools/build/sbin/kexec 0755 0 0
file /eidolon/eidolon-bootconfig $TOOLS/eidolon-bootconfig 0755 0 0
file /eidolon/eidolon-reboot $TOOLS/eidolon-reboot 0755 0 0
file /eidolon/payload $STAGE1/payload 0600 0 0
dir /eidolon/stage2 0755 0 0
dir /eidolon/stage2/bin 0755 0 0
dir /eidolon/stage2/eidolon 0755 0 0
file /eidolon/stage2/init $HERE/stage2/init 0755 0 0
file /eidolon/stage2/bin/busybox $TOOLS/busybox/busybox 0755 0 0
file /eidolon/stage2/bin/eidolon-reboot $TOOLS/eidolon-reboot 0755 0 0
file /eidolon/stage2/bin/eidolon-drm-test $TOOLS/eidolon-drm-test 0755 0 0
file /eidolon/stage2/bin/eidolon-ui $TOOLS/eidolon-ui 0755 0 0
file /eidolon/stage2/bin/eidolon-ui.licenses $TOOLS/eidolon-ui.licenses 0644 0 0
file /eidolon/stage2/bin/eidolon-load-dlkm $HERE/stage2/eidolon-load-dlkm 0755 0 0
file /eidolon/stage2/eidolon/modules.block $STAGE1/modules.block 0644 0 0
file /eidolon/stage2/eidolon/build.id $STAGE1/build.id 0644 0 0
LIST

echo "[*] Stage 1 kernel"
KMAKE=(make -C "$SRC" O="$OUT" ARCH=arm64 LLVM="$LLVM_SUFFIX" LLVM_IAS=1)
"${KMAKE[@]}" allnoconfig
"$SRC/scripts/kconfig/merge_config.sh" -m -O "$OUT" "$OUT/.config" "$HERE/stage1.config"
"$SRC/scripts/config" --file "$OUT/.config" \
    --set-str INITRAMFS_SOURCE "$STAGE1/initramfs.list" --enable INITRAMFS_COMPRESSION_NONE
"${KMAKE[@]}" olddefconfig
python3 "$PROJECT_ROOT/ci/linux/check_kconfig.py" --fragment "$HERE/stage1.config" --config "$OUT/.config"
grep -q '^CONFIG_INITRAMFS_COMPRESSION_NONE=y$' "$OUT/.config" || { echo "[!] initramfs is compressed; the payload slot must be raw" >&2; exit 1; }
for opt in SCSI_UFSHCD MMC USB DRM ARM_SMMU QCOM_IOMMU; do
    if grep -q "^CONFIG_$opt=" "$OUT/.config"; then
        echo "[!] stage 1 has CONFIG_$opt; it must not drive phone hardware" >&2
        exit 1
    fi
done
"${KMAKE[@]}" -j"$JOBS" Image
cp -- "$OUT/.config" "$ARTIFACT_DIR/stage1-kernel.config"

# The ramdisk of a direct boot (no stage 1, scripts/live/eidolon_live_patch.py
# direct): the same stage 2 tree as stage 1 hands to kexec, init at /init
# (switch_root needs it there). Uncompressed newc; the patch tool adds the
# modules and meta.env.
cat > "$STAGE1/direct-base.list" <<LIST
dir /dev 0755 0 0
nod /dev/console 0600 0 0 c 5 1
dir /proc 0755 0 0
dir /sys 0755 0 0
dir /tmp 0755 0 0
dir /run 0755 0 0
dir /bin 0755 0 0
dir /eidolon 0755 0 0
file /init $HERE/stage2/init 0755 0 0
file /bin/busybox $TOOLS/busybox/busybox 0755 0 0
file /bin/eidolon-reboot $TOOLS/eidolon-reboot 0755 0 0
file /bin/eidolon-drm-test $TOOLS/eidolon-drm-test 0755 0 0
file /bin/eidolon-ui $TOOLS/eidolon-ui 0755 0 0
file /bin/eidolon-ui.licenses $TOOLS/eidolon-ui.licenses 0644 0 0
file /bin/eidolon-load-dlkm $HERE/stage2/eidolon-load-dlkm 0755 0 0
file /eidolon/modules.block $STAGE1/modules.block 0644 0 0
file /eidolon/build.id $STAGE1/build.id 0644 0 0
LIST
"$OUT/usr/gen_init_cpio" "$STAGE1/direct-base.list" > "$ARTIFACT_DIR/eidolon-direct-base.cpio"
[ "$(head -c 6 "$ARTIFACT_DIR/eidolon-direct-base.cpio")" = 070701 ] || { echo "[!] eidolon-direct-base.cpio is not a newc cpio" >&2; exit 1; }

echo "[*] boot.img (header v4, kernel only)"
python3 "$TOOLS/mkbootimg/mkbootimg.py" --header_version 4 \
    --kernel "$OUT/arch/arm64/boot/Image" -o "$ARTIFACT_DIR/eidolon-live-template.img"
python3 "$PROJECT_ROOT/scripts/live/eidolon_live_patch.py" check-template "$ARTIFACT_DIR/eidolon-live-template.img"
BOOT_IMG_BYTES="$(stat -c %s "$ARTIFACT_DIR/eidolon-live-template.img")"
if [ "$BOOT_IMG_BYTES" -gt "$MAX_BOOT_IMG_BYTES" ]; then
    echo "[!] eidolon-live-template.img is $BOOT_IMG_BYTES bytes, over $MAX_BOOT_IMG_BYTES" >&2
    exit 1
fi

cat > "$ARTIFACT_DIR/BUILD_INFO.txt" <<INFO
artifact_type=live boot template (fastboot boot only), needs eidolon_live_patch.py
stage1_kernel_source=$MAINLINE_KERNEL_URL
stage1_kernel_commit=$MAINLINE_KERNEL_COMMIT
stage1_kernel_release=$(cat "$OUT/include/config/kernel.release")
stage1_config=allnoconfig + ci/live/stage1.config
busybox_commit=$BUSYBOX_COMMIT
kexec_tools_commit=$KEXEC_TOOLS_COMMIT
mkbootimg_commit=$MKBOOTIMG_COMMIT
payload_slot_bytes=$SLOT_BYTES
boot_img_bytes=$BOOT_IMG_BYTES
storage_drivers=none
device_tested=no
flashable=no
INFO
(cd "$ARTIFACT_DIR" && sha256sum eidolon-live-template.img eidolon-direct-base.cpio stage1-kernel.config BUILD_INFO.txt > SHA256SUMS)
echo "[+] Built eidolon-live-template.img ($BOOT_IMG_BYTES bytes)."
