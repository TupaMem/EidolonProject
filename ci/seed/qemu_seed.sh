#!/usr/bin/env bash
# Emulator check of eidolon_seed: unpack into an empty userdata, then boot
# systemd from it, then boot again from the unpacked root. Nothing here
# touches a phone.
#
# QEMU (virt) with a small mainline kernel plays the phone's kernel; a
# busybox initramfs plays our initramfs and uses installer/eidolon-restore.sh.
# Boot 1 expects: seed checksum ok, unpack, systemd reaches multi-user.
# Boot 2 expects: Arch root present (no unpack), systemd reaches multi-user.
# What QEMU cannot show: the phone's kernel and vendor modules, super and
# its logical partitions, the real userdata.
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HERE="$PROJECT_ROOT/ci/seed"
source "$PROJECT_ROOT/ci/pins.env"
WORKSPACE="${QEMU_WORKSPACE:?Set QEMU_WORKSPACE to an empty directory outside the project}"
SEED_DIR="${SEED_DIR:?Set SEED_DIR to the build_seed.sh artifact folder}"
LOG_DIR="${LOG_DIR:-$SEED_DIR}"
LLVM_SUFFIX="${LLVM_SUFFIX:--18}"
CROSS_COMPILE="${CROSS_COMPILE:-aarch64-linux-gnu-}"
JOBS="${JOBS:-$(nproc)}"
QEMU_TIMEOUT="${QEMU_TIMEOUT:-1500}"
USERDATA_SIZE="${USERDATA_SIZE:-6G}"

die() { echo "[!] $*" >&2; exit 1; }
case "$WORKSPACE" in
    "$PROJECT_ROOT"|"$PROJECT_ROOT"/*) die "QEMU_WORKSPACE must be outside the checked-out project." ;;
esac
if [ -d "$WORKSPACE" ] && [ -n "$(find "$WORKSPACE" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
    echo "[!] Refusing to use a non-empty workspace: $WORKSPACE" >&2
    exit 2
fi
for need in "$SEED_DIR/eidolon-seed.erofs" "$SEED_DIR/eidolon-seed.sha256"; do
    [ -f "$need" ] || die "missing $need; run build_seed.sh first"
done
for tool in qemu-system-aarch64 mkfs.ext4 cpio "${CROSS_COMPILE}gcc"; do
    command -v "$tool" >/dev/null || die "Missing $tool."
done
mkdir -p "$WORKSPACE" "$LOG_DIR"

fetch_pinned() {
    local url="$1" commit="$2" dir="$3"
    echo "[*] $url @ $commit"
    mkdir -p "$dir"
    git -C "$dir" init -q
    git -C "$dir" remote add origin "$url"
    git -C "$dir" fetch -q --depth=1 origin "$commit"
    git -C "$dir" checkout -q --detach FETCH_HEAD
    [ "$(git -C "$dir" rev-parse HEAD)" = "$commit" ] || die "Revision mismatch in $dir"
}
SRC="$WORKSPACE/src"
fetch_pinned "$MAINLINE_KERNEL_URL" "$MAINLINE_KERNEL_COMMIT" "$SRC"
fetch_pinned "$BUSYBOX_URL" "$BUSYBOX_COMMIT" "$WORKSPACE/busybox"

echo "[*] Kernel"
KOUT="$WORKSPACE/kernel"
KMAKE=(make -C "$SRC" O="$KOUT" ARCH=arm64 LLVM="$LLVM_SUFFIX" LLVM_IAS=1)
"${KMAKE[@]}" allnoconfig >/dev/null
"$SRC/scripts/kconfig/merge_config.sh" -m -O "$KOUT" "$KOUT/.config" "$HERE/qemu/kernel.config" >/dev/null
"${KMAKE[@]}" olddefconfig >/dev/null
python3 "$PROJECT_ROOT/ci/linux/check_kconfig.py" --fragment "$HERE/qemu/kernel.config" --config "$KOUT/.config"
"${KMAKE[@]}" -j"$JOBS" Image >/dev/null

echo "[*] busybox"
(
    cd "$WORKSPACE/busybox"
    make -s ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE" defconfig
    sed -i -e 's/^# CONFIG_STATIC is not set$/CONFIG_STATIC=y/' \
        -e 's/^CONFIG_TC=y$/# CONFIG_TC is not set/' \
        -e 's/^CONFIG_FEATURE_TC_INGRESS=y$/# CONFIG_FEATURE_TC_INGRESS is not set/' .config
    make -s ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE" oldconfig </dev/null >/dev/null
    make -s ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE" -j"$JOBS" busybox 2>/dev/null
)

echo "[*] initramfs"
IR="$WORKSPACE/initramfs"
mkdir -p "$IR/bin" "$IR/eidolon" "$IR/proc" "$IR/sys" "$IR/dev" "$IR/mnt"
install -m 0755 "$WORKSPACE/busybox/busybox" "$IR/bin/busybox"
install -m 0755 "$HERE/qemu/init" "$IR/init"
install -m 0755 "$PROJECT_ROOT/installer/eidolon-restore.sh" "$IR/eidolon/eidolon-restore.sh"
install -m 0644 "$SEED_DIR/eidolon-seed.sha256" "$IR/eidolon/seed.sha256"
(cd "$IR" && find . | cpio -o -H newc --quiet) > "$WORKSPACE/initramfs.cpio"

USERDATA="$WORKSPACE/userdata.img"
truncate -s "$USERDATA_SIZE" "$USERDATA"
mkfs.ext4 -q -F -L userdata "$USERDATA"

boot() {
    local name="$1" log="$LOG_DIR/qemu-$1.log"
    shift
    echo "[*] QEMU boot: $name"
    timeout "$QEMU_TIMEOUT" qemu-system-aarch64 -M virt -cpu cortex-a57 -smp 2 -m 2048 \
        -nographic -no-reboot -nic none \
        -kernel "$KOUT/arch/arm64/boot/Image" -initrd "$WORKSPACE/initramfs.cpio" \
        -append "console=ttyAMA0 panic=-1" \
        -drive "if=none,id=ud,format=raw,file=$USERDATA" -device virtio-blk-pci,drive=ud \
        -drive "if=none,id=sd,format=raw,readonly=on,file=$SEED_DIR/eidolon-seed.erofs" -device virtio-blk-pci,drive=sd \
        >"$log" 2>&1 &
    local qemu=$! ok=0
    while kill -0 "$qemu" 2>/dev/null; do
        if grep -q "Multi-User System" "$log"; then ok=1; break; fi
        if grep -q "eidolon-init: holding" "$log"; then break; fi
        sleep 5
    done
    sleep 3
    kill "$qemu" 2>/dev/null || true
    wait "$qemu" 2>/dev/null || true
    grep -a "eidolon-\|Multi-User\|Failed\|FAILED" "$log" | head -n 60 || true
    if [ "$ok" != 1 ]; then
        echo "--- last 80 lines of the QEMU console ($name) ---"
        tail -n 80 "$log" | tr -d '\r' || true
        echo "--- end ---"
    fi
    for want in "$@"; do
        grep -aq "$want" "$log" || die "boot $name: '$want' not seen (log: $log)"
    done
    [ "$ok" = 1 ] || die "boot $name: systemd did not reach multi-user"
    if grep -aq "Failed to start.*Restore file capab" "$log"; then
        grep -a "apply-caps" "$log" || true
        die "boot $name: eidolon-seed-caps.service failed"
    fi
    # The project's own units must never fail; eidolon-load-modules is skipped
    # here because the VM runs another kernel.
    if grep -aq "Failed to start Load the LineageOS kernel modules" "$log"; then
        die "boot $name: eidolon-load-modules.service failed"
    fi
    echo "[+] boot $name passed"
}
boot first "eidolon-restore: seed checksum ok" "eidolon-restore: Arch root unpacked" \
    "eidolon-init: switching to systemd"
boot second "eidolon-init: Arch root present" "eidolon-init: switching to systemd"
echo "[+] eidolon_seed unpacks and boots systemd twice in QEMU"
