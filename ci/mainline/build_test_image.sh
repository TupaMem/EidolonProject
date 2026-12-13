#!/usr/bin/env bash
# Build the RAM-only test boot image for the OnePlus 13 on mainline 7.x.
#
# Kernel: the community OnePlus 13 port (pins.env), arm64 defconfig plus the
# port's sm8750.config plus op13-platforms.config and op13-mainline.config.
# UFS is off in that kernel, so it cannot touch the phone's internal storage.
#
# The bootloader starts a header-v4 boot.img under `fastboot boot` but pairs
# it with the flashed vendor_boot (stock DTB) and ignores its ramdisk. So the
# image is a two-stage chain, the same shape as the Omamobile dodge
# chain-loader: stage 1 is our kernel with a built-in initramfs and a forced
# command line; its init (chain/init) kexecs stage 2, which is our kernel,
# our DTB and initramfs/init. Nothing is written to the phone.
#
# Output (ARTIFACT_DIR): op13-ramboot.img for `fastboot boot`, the stage-2
# parts, the modules for the root image, configs, BUILD_INFO.txt and
# SHA256SUMS. Not boot-tested, not flashable.
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HERE="$PROJECT_ROOT/ci/mainline"
source "$HERE/pins.env"
WORKSPACE="${KERNEL_WORKSPACE:?Set KERNEL_WORKSPACE to an empty directory outside the project}"
ARTIFACT_DIR="${ARTIFACT_DIR:?Set ARTIFACT_DIR}"
LLVM_SUFFIX="${LLVM_SUFFIX:--18}"
CROSS_COMPILE="${CROSS_COMPILE:-aarch64-linux-gnu-}"
JOBS="${JOBS:-$(nproc)}"
DTB_NAME=qcom/sm8750-oneplus-dodge.dtb
STAGE1_CMDLINE="rdinit=/op13/init panic=10 irqchip.gicv3_nolpi=1"
STAGE2_CMDLINE="rdinit=/init clk_ignore_unused pd_ignore_unused panic=10 console=tty0"
# The bootloader's buffer for an uploaded image is finite; the Omamobile
# chain that booted was about 66 MiB.
MAX_BOOT_IMG_BYTES=$((120 * 1024 * 1024))

SRC="$WORKSPACE/linux"
OUT="$WORKSPACE/out"
OMA="$WORKSPACE/omamobile"
TOOLS="$WORKSPACE/tools"
STAGE2="$WORKSPACE/stage2"
STAGE1="$WORKSPACE/stage1"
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
mkdir -p "$OUT" "$TOOLS" "$STAGE2" "$STAGE1" "$STAGING" "$ARTIFACT_DIR"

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
fetch_pinned "$OMAMOBILE_URL" "$OMAMOBILE_COMMIT" "$OMA"
fetch_pinned "$BUSYBOX_URL" "$BUSYBOX_COMMIT" "$TOOLS/busybox"
fetch_pinned "$KEXEC_TOOLS_URL" "$KEXEC_TOOLS_COMMIT" "$TOOLS/kexec-tools"
fetch_pinned "$MKBOOTIMG_URL" "$MKBOOTIMG_COMMIT" "$TOOLS/mkbootimg"

KMAKE=(make -C "$SRC" O="$OUT" ARCH=arm64 LLVM="$LLVM_SUFFIX" LLVM_IAS=1)
check_fragments() {
    local f
    for f in op13-platforms.config op13-mainline.config; do
        python3 "$PROJECT_ROOT/ci/linux/check_kconfig.py" --fragment "$HERE/$f" --config "$OUT/.config"
    done
}

echo "[*] Stage 2 kernel config"
"${KMAKE[@]}" defconfig
"$SRC/scripts/kconfig/merge_config.sh" -m -O "$OUT" "$OUT/.config" \
    "$SRC/arch/arm64/configs/sm8750.config" "$HERE/op13-platforms.config" "$HERE/op13-mainline.config"
"${KMAKE[@]}" olddefconfig
check_fragments

echo "[*] Stage 2 kernel, modules and DTB"
"${KMAKE[@]}" -j"$JOBS" Image modules "$DTB_NAME"
"${KMAKE[@]}" INSTALL_MOD_PATH="$STAGING/usr" INSTALL_MOD_STRIP=1 modules_install
KERNEL_RELEASE="$(cat "$OUT/include/config/kernel.release")"
cp -- "$OUT/arch/arm64/boot/Image" "$STAGE2/Image"
cp -- "$OUT/.config" "$STAGE2/kernel.config"

echo "[*] Static aarch64 tools"
(
    cd "$TOOLS/busybox"
    make -s ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE" defconfig
    sed -i -e 's/^# CONFIG_STATIC is not set$/CONFIG_STATIC=y/' \
        -e 's/^CONFIG_TC=y$/# CONFIG_TC is not set/' \
        -e 's/^CONFIG_FEATURE_TC_INGRESS=y$/# CONFIG_FEATURE_TC_INGRESS is not set/' .config
    # Only defaults are left to answer; </dev/null avoids a `yes` pipe, which
    # pipefail would turn into a failure when make closes it.
    make -s ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE" oldconfig </dev/null >/dev/null
    for opt in STATIC NBDCLIENT SWITCH_ROOT UDHCPD SETSID; do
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
LIBFDT="$SRC/scripts/dtc/libfdt"
LIBFDT_SRCS=("$LIBFDT"/fdt.c "$LIBFDT"/fdt_ro.c "$LIBFDT"/fdt_rw.c "$LIBFDT"/fdt_wip.c
    "$LIBFDT"/fdt_strerror.c "$LIBFDT"/fdt_sw.c "$LIBFDT"/fdt_addresses.c)
"${CROSS_COMPILE}gcc" -static -Os -Wall -I"$LIBFDT" -o "$TOOLS/fdt-setmem" "$HERE/chain/fdt-setmem.c" "${LIBFDT_SRCS[@]}"
"${CROSS_COMPILE}strip" "$TOOLS/fdt-setmem"
cc -O2 -Wall -I"$LIBFDT" -o "$TOOLS/fdt-setmem-host" "$HERE/chain/fdt-setmem.c" "${LIBFDT_SRCS[@]}"
cc -O2 -o "$TOOLS/gen_init_cpio" "$SRC/usr/gen_init_cpio.c"
for bin in "$TOOLS/busybox/busybox" "$TOOLS/kexec-tools/build/sbin/kexec" "$TOOLS/fdt-setmem"; do
    case "$(file -b "$bin")" in
        *"ARM aarch64"*"statically linked"*) ;;
        *) echo "[!] not a static aarch64 binary: $bin" >&2; exit 1 ;;
    esac
done

echo "[*] Stage 2 DTB (Omamobile stage2-dtb.py: splash buffer and simple-framebuffer)"
# The memory node is filled at boot by stage 1 from the bootloader's map, so
# the built DTB stands in for the live one here (its map is copied onto itself).
python3 -I "$OMA/device/dodge/chainload/stage2-dtb.py" \
    "$OUT/arch/arm64/boot/dts/$DTB_NAME" "$OUT/arch/arm64/boot/dts/$DTB_NAME" "$STAGE2/stage2.dtb" splash fb
printf '\0\0\0\0\240\0\0\0\0\0\0\0\020\0\0\0' > "$WORKSPACE/test-memory.reg"
"$TOOLS/fdt-setmem-host" "$STAGE2/stage2.dtb" "$WORKSPACE/test-memory.reg" "$WORKSPACE/test-stage2.dtb"

echo "[*] Stage 2 initramfs"
cat > "$STAGE2/initramfs.list" <<LIST
dir /bin 0755 0 0
dir /dev 0755 0 0
nod /dev/console 0600 0 0 c 5 1
dir /proc 0755 0 0
dir /sys 0755 0 0
dir /run 0755 0 0
dir /tmp 1777 0 0
dir /newroot 0755 0 0
file /bin/busybox $TOOLS/busybox/busybox 0755 0 0
file /init $HERE/initramfs/init 0755 0 0
LIST
"$TOOLS/gen_init_cpio" "$STAGE2/initramfs.list" | gzip -9n > "$STAGE2/initramfs.cpio.gz"
printf '%s\n' "$STAGE2_CMDLINE" > "$STAGE2/cmdline"

echo "[*] Stage 1 kernel (stage 2 built in, forced command line)"
cat > "$STAGE1/initramfs.list" <<LIST
dir /dev 0755 0 0
nod /dev/console 0600 0 0 c 5 1
dir /proc 0755 0 0
dir /sys 0755 0 0
dir /tmp 0700 0 0
dir /op13 0755 0 0
file /op13/busybox $TOOLS/busybox/busybox 0755 0 0
file /op13/init $HERE/chain/init 0755 0 0
file /op13/kexec $TOOLS/kexec-tools/build/sbin/kexec 0755 0 0
file /op13/fdt-setmem $TOOLS/fdt-setmem 0755 0 0
file /op13/Image $STAGE2/Image 0644 0 0
file /op13/stage2.dtb $STAGE2/stage2.dtb 0644 0 0
file /op13/initrd $STAGE2/initramfs.cpio.gz 0644 0 0
file /op13/cmdline $STAGE2/cmdline 0644 0 0
LIST
"$SRC/scripts/config" --file "$OUT/.config" \
    --set-str INITRAMFS_SOURCE "$STAGE1/initramfs.list" \
    --disable INITRAMFS_COMPRESSION_GZIP --enable INITRAMFS_COMPRESSION_ZSTD \
    --set-str CMDLINE "$STAGE1_CMDLINE" --enable CMDLINE_FORCE
"${KMAKE[@]}" olddefconfig
check_fragments
grep -q '^CONFIG_CMDLINE_FORCE=y$' "$OUT/.config" || { echo "[!] stage 1 lost CMDLINE_FORCE" >&2; exit 1; }
grep -q '^CONFIG_INITRAMFS_COMPRESSION_ZSTD=y$' "$OUT/.config" || { echo "[!] stage 1 initramfs is not zstd" >&2; exit 1; }
"${KMAKE[@]}" -j"$JOBS" Image
cp -- "$OUT/.config" "$STAGE1/kernel.config"

# Stage 2 must be a plain kernel: a stage-1 Image nested in stage 1 hung a
# boot of the Omamobile chain.
STAGE2_IKCONFIG="$("$SRC/scripts/extract-ikconfig" "$STAGE2/Image")"
if grep -q '^CONFIG_CMDLINE_FORCE=y' <<<"$STAGE2_IKCONFIG" ||
   ! grep -q '^CONFIG_INITRAMFS_SOURCE=""$' <<<"$STAGE2_IKCONFIG"; then
    echo "[!] stage 2 Image looks like a stage 1 Image" >&2
    exit 1
fi
if grep -q '^CONFIG_SCSI_UFSHCD=' <<<"$STAGE2_IKCONFIG"; then
    echo "[!] stage 2 Image has UFS support" >&2
    exit 1
fi

echo "[*] boot.img (header v4, kernel only)"
python3 "$TOOLS/mkbootimg/mkbootimg.py" --header_version 4 \
    --kernel "$OUT/arch/arm64/boot/Image" -o "$ARTIFACT_DIR/op13-ramboot.img"
BOOT_IMG_BYTES="$(stat -c %s "$ARTIFACT_DIR/op13-ramboot.img")"
if [ "$BOOT_IMG_BYTES" -gt "$MAX_BOOT_IMG_BYTES" ]; then
    echo "[!] op13-ramboot.img is $BOOT_IMG_BYTES bytes, over $MAX_BOOT_IMG_BYTES" >&2
    exit 1
fi

echo "[*] Collect"
rm -f -- "$STAGING/usr/lib/modules/$KERNEL_RELEASE/build" "$STAGING/usr/lib/modules/$KERNEL_RELEASE/source"
tar -C "$STAGING" --owner=0 --group=0 --numeric-owner -czf "$ARTIFACT_DIR/modules.tar.gz" usr/lib/modules
MODULE_COUNT="$(find "$STAGING/usr/lib/modules/$KERNEL_RELEASE" -name '*.ko' | wc -l)"
mkdir -p "$ARTIFACT_DIR/stage2"
cp -- "$STAGE2/Image" "$STAGE2/stage2.dtb" "$STAGE2/initramfs.cpio.gz" "$STAGE2/cmdline" "$ARTIFACT_DIR/stage2/"
cp -- "$STAGE2/kernel.config" "$ARTIFACT_DIR/kernel.config"
cp -- "$STAGE1/kernel.config" "$ARTIFACT_DIR/stage1-kernel.config"
cp -- "$OUT/arch/arm64/boot/dts/$DTB_NAME" "$ARTIFACT_DIR/sm8750-oneplus-dodge.dtb"

cat > "$ARTIFACT_DIR/BUILD_INFO.txt" <<INFO
artifact_type=RAM-only test boot image (fastboot boot), mainline kernel
kernel_source=$MAINLINE_KERNEL_URL
kernel_commit=$MAINLINE_KERNEL_COMMIT
kernel_release=$KERNEL_RELEASE
configs=defconfig sm8750.config op13-platforms.config op13-mainline.config
fragments_verified=yes
ufs_driver=no
omamobile_commit=$OMAMOBILE_COMMIT
busybox_commit=$BUSYBOX_COMMIT
kexec_tools_commit=$KEXEC_TOOLS_COMMIT
mkbootimg_commit=$MKBOOTIMG_COMMIT
toolchain=clang$LLVM_SUFFIX (distribution package)
stage1_cmdline=$STAGE1_CMDLINE
stage2_cmdline=$STAGE2_CMDLINE
root=NBD over USB from the PC (default 172.16.42.2:10809, export op13root)
boot_img_bytes=$BOOT_IMG_BYTES
in_tree_modules=$MODULE_COUNT
device_tested=no
flashable=no
INFO

(
    cd "$ARTIFACT_DIR"
    find . -type f ! -name SHA256SUMS -print0 | sort -z | xargs -0 sha256sum > SHA256SUMS
)
echo "[+] Built op13-ramboot.img ($BOOT_IMG_BYTES bytes) for $KERNEL_RELEASE with $MODULE_COUNT modules."
echo "    Use it only with 'fastboot boot'. Never flash it."
