#!/usr/bin/env bash
# Emulator check of the whole live chain, run after build_live_template.sh in
# the same workspace. Nothing here touches a phone.
#
# QEMU (virt) plays the phone: the -initrd it passes stands in for the
# bootloader's vendor_boot ramdisk (a fake first-stage module and a
# bootconfig; stage 1 must prefer the payload's own module list over it), and a small mainline kernel (qemu/stock-standin.config) stands
# in for the stock kernel inside a fake stock boot.img. The test then expects:
#   stage 1 checks the payload, carries the bootconfig over, kexecs;
#   stage 2 starts on the stand-in, downloads the root image over the
#   emulated link (172.16.42.2 is the host), checks its SHA-256, mounts it
#   read-only under a RAM overlay, and busybox init starts the root's service.
# What QEMU cannot show: the phone's bootloader, its kexec behaviour, the
# stock kernel, vendor modules and the USB gadget.
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HERE="$PROJECT_ROOT/ci/live"
WORKSPACE="${KERNEL_WORKSPACE:?Set KERNEL_WORKSPACE to the build_live_template.sh workspace}"
ARTIFACT_DIR="${ARTIFACT_DIR:?Set ARTIFACT_DIR}"
LLVM_SUFFIX="${LLVM_SUFFIX:--18}"
JOBS="${JOBS:-$(nproc)}"
QEMU_TIMEOUT="${QEMU_TIMEOUT:-420}"
HTTP_PORT=8000

SRC="$WORKSPACE/linux"
TOOLS="$WORKSPACE/tools"
Q="$WORKSPACE/qemu"
mkdir -p "$Q"
for need in "$SRC/Makefile" "$TOOLS/busybox/busybox" "$TOOLS/op13-bootconfig-host" \
            "$TOOLS/mkbootimg/mkbootimg.py" "$ARTIFACT_DIR/op13-live-template.img"; do
    [ -e "$need" ] || { echo "[!] missing $need; run build_live_template.sh first" >&2; exit 2; }
done
command -v qemu-system-aarch64 >/dev/null || { echo "[!] qemu-system-aarch64 is not installed" >&2; exit 2; }
command -v mkfs.erofs >/dev/null || { echo "[!] mkfs.erofs (erofs-utils) is not installed" >&2; exit 2; }

echo "[*] Stand-in stock kernel"
KMAKE=(make -C "$SRC" O="$Q/standin" ARCH=arm64 LLVM="$LLVM_SUFFIX" LLVM_IAS=1)
"${KMAKE[@]}" allnoconfig
"$SRC/scripts/kconfig/merge_config.sh" -m -O "$Q/standin" "$Q/standin/.config" "$HERE/qemu/stock-standin.config"
"${KMAKE[@]}" olddefconfig
python3 "$PROJECT_ROOT/ci/linux/check_kconfig.py" --fragment "$HERE/qemu/stock-standin.config" --config "$Q/standin/.config"
"${KMAKE[@]}" -j"$JOBS" Image
python3 "$TOOLS/mkbootimg/mkbootimg.py" --header_version 4 \
    --kernel "$Q/standin/arch/arm64/boot/Image" -o "$Q/fake-stock-boot.img"

echo "[*] Test root image"
R="$Q/root"
mkdir -p "$R/bin" "$R/etc" "$R/usr/lib/op13-live" "$R/dev" "$R/proc" "$R/sys" "$R/run" "$R/tmp"
cp "$TOOLS/busybox/busybox" "$R/bin/busybox"
ln -sf busybox "$R/bin/sh"
echo "emulator test root" > "$R/etc/op13-live"
cat > "$R/usr/lib/op13-live/sshd-run" <<'EOF'
#!/bin/busybox sh
# Test stand-in for the real root's sshd service.
if echo test > /etc/op13-write-test && [ "$(/bin/busybox cat /etc/op13-write-test)" = test ]; then
    echo "op13-live: TEST ROOT REACHED, writes go to the RAM overlay" > /dev/kmsg
else
    echo "op13-live: TEST ROOT REACHED, but the overlay is not writable" > /dev/kmsg
fi
exec /bin/busybox sleep 100000
EOF
chmod 0755 "$R/usr/lib/op13-live/sshd-run"
mkdir -p "$Q/www"
mkfs.erofs --quiet --all-root "$Q/www/op13-live-root.erofs" "$R"
ROOT_SHA="$(sha256sum "$Q/www/op13-live-root.erofs" | cut -d' ' -f1)"

echo "[*] Patched live image (kernel and first-stage modules from the payload)"
rm -rf "$Q/live.img" "$Q/live-kernel.Image" "$Q/payload-modules"
mkdir -p "$Q/payload-modules"
echo "not a module" > "$Q/payload-modules/payload_first_stage.ko"
echo payload_first_stage.ko > "$Q/payload-modules/modules.load"
python3 "$PROJECT_ROOT/scripts/live/op13_live_patch.py" patch --template "$ARTIFACT_DIR/op13-live-template.img" \
    --stock-boot "$Q/fake-stock-boot.img" --root-sha256 "$ROOT_SHA" \
    --first-stage-modules "$Q/payload-modules" -o "$Q/live.img"
python3 "$PROJECT_ROOT/scripts/live/op13_live_patch.py" extract-kernel "$Q/live.img" -o "$Q/live-kernel.Image"

echo "[*] Fake bootloader ramdisk"
rm -rf "$Q/abl"
mkdir -p "$Q/abl/lib/modules"
echo "not a module" > "$Q/abl/lib/modules/fake_first_stage.ko"
echo fake_first_stage.ko > "$Q/abl/lib/modules/modules.load"
(cd "$Q/abl" && find . | cpio -o -H newc --quiet) > "$Q/abl-ramdisk.cpio"
printf 'androidboot.hardware = "qcom"\nandroidboot.op13test = "carried"\n' > "$Q/abl-bootconfig.txt"
"$TOOLS/op13-bootconfig-host" "$Q/abl-ramdisk.cpio" "$Q/abl-bootconfig.txt"

echo "[*] QEMU"
python3 -m http.server --bind 127.0.0.1 --directory "$Q/www" "$HTTP_PORT" >"$Q/http.log" 2>&1 &
HTTP_PID=$!
LOG="$Q/qemu.log"
: > "$LOG"
# romfile=: no PXE option ROM, so the ipxe package is not needed.
# its=off: the GICv3 ITS of QEMU virt does not survive kexec here; the phone
# is a separate question (see docs/LIVE_MODE.md).
qemu-system-aarch64 -M virt,gic-version=3,its=off -cpu max -smp 2 -m 2048 -nographic -no-reboot \
    -kernel "$Q/live-kernel.Image" -initrd "$Q/abl-ramdisk.cpio" \
    -append "console=ttyAMA0 bootconfig op13.qemu" \
    -netdev user,id=n0,net=172.16.42.0/24,host=172.16.42.2 \
    -device virtio-net-pci,netdev=n0,romfile= >"$LOG" 2>&1 &
QEMU_PID=$!
cleanup() { kill "$QEMU_PID" "$HTTP_PID" 2>/dev/null || true; }
trap cleanup EXIT

result=timeout
for _ in $(seq "$QEMU_TIMEOUT"); do
    if grep -q "TEST ROOT REACHED" "$LOG"; then result=reached; break; fi
    if grep -qE "Kernel panic|op13-live.*STOP:" "$LOG"; then result=failed; break; fi
    kill -0 "$QEMU_PID" 2>/dev/null || { result=exited; break; }
    sleep 1
done
sleep 2
cleanup
cp "$LOG" "$ARTIFACT_DIR/qemu-smoke.log"

fail() {
    echo "[!] $*" >&2
    echo "---- last lines of the QEMU log ----" >&2
    tail -n 60 "$LOG" >&2 || true
    exit 1
}
[ "$result" = reached ] || fail "the chain did not reach the test root ($result)"
grep -q "op13-live stage1: payload ok" "$LOG" || fail "stage 1 did not accept the payload"
grep -q "op13-live stage1: first-stage files from the payload: 2" "$LOG" || fail "the payload's modules were not used"
grep -q "op13-live stage1: bootconfig carried over" "$LOG" || fail "bootconfig was not carried over"
grep -q "kexec_core: Starting new kernel" "$LOG" || fail "no kexec handover"
grep -q "op13-live: stage 2 on" "$LOG" || fail "stage 2 did not start"
grep -q "op13-live: bootconfig from the bootloader: [1-9]" "$LOG" || fail "stage 2 saw no bootconfig"
grep -q "op13-live: Arch root mounted on a RAM overlay" "$LOG" || fail "root did not mount"
grep -q "writes go to the RAM overlay" "$LOG" || fail "the overlay was not writable"
grep -q 'GET /op13-live-root.erofs' "$Q/http.log" || fail "the root image was not fetched"
echo "[+] QEMU smoke test: stage 1 -> kexec -> stage 2 -> root image -> RAM overlay all passed."
