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
# A second run checks the direct boot (eidolon_live_patch.py direct, header v3):
# the stand-in kernel starts with the fake vendor ramdisk (lz4 legacy, no
# bootconfig, as for v3) and the image's own lz4 ramdisk after it, the way Qualcomm's ABL
# joins them, plus the image's command line; stage 2 runs as /init with no
# stage 1 and no kexec and must reach the same test root.
# What QEMU cannot show: the phone's bootloader (whether it takes v3 at all),
# its kexec behaviour, the stock kernel, vendor modules and the USB gadget.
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
for need in "$SRC/Makefile" "$TOOLS/busybox/busybox" "$TOOLS/eidolon-bootconfig-host" \
            "$TOOLS/mkbootimg/mkbootimg.py" "$ARTIFACT_DIR/eidolon-live-template.img" \
            "$ARTIFACT_DIR/eidolon-direct-base.cpio"; do
    [ -e "$need" ] || { echo "[!] missing $need; run build_live_template.sh first" >&2; exit 2; }
done
command -v qemu-system-aarch64 >/dev/null || { echo "[!] qemu-system-aarch64 is not installed" >&2; exit 2; }
command -v lz4 >/dev/null || { echo "[!] lz4 is not installed" >&2; exit 2; }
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
mkdir -p "$R/bin" "$R/etc" "$R/usr/lib/eidolon-live" "$R/dev" "$R/proc" "$R/sys" "$R/run" "$R/tmp"
cp "$TOOLS/busybox/busybox" "$R/bin/busybox"
ln -sf busybox "$R/bin/sh"
echo "emulator test root" > "$R/etc/eidolon-live"
cat > "$R/usr/lib/eidolon-live/sshd-run" <<'EOF'
#!/bin/busybox sh
# Test stand-in for the real root's sshd service.
if echo test > /etc/eidolon-write-test && [ "$(/bin/busybox cat /etc/eidolon-write-test)" = test ]; then
    echo "eidolon-live: TEST ROOT REACHED, writes go to the RAM overlay" > /dev/kmsg
else
    echo "eidolon-live: TEST ROOT REACHED, but the overlay is not writable" > /dev/kmsg
fi
exec /bin/busybox sleep 100000
EOF
chmod 0755 "$R/usr/lib/eidolon-live/sshd-run"
mkdir -p "$Q/www"
mkfs.erofs --quiet --all-root "$Q/www/eidolon-live-root.erofs" "$R"
ROOT_SHA="$(sha256sum "$Q/www/eidolon-live-root.erofs" | cut -d' ' -f1)"

echo "[*] Patched live image (kernel and first-stage modules from the payload)"
rm -rf "$Q/live.img" "$Q/live-kernel.Image" "$Q/payload-modules"
mkdir -p "$Q/payload-modules"
echo "not a module" > "$Q/payload-modules/payload_first_stage.ko"
echo payload_first_stage.ko > "$Q/payload-modules/modules.load"
python3 "$PROJECT_ROOT/scripts/live/eidolon_live_patch.py" patch --template "$ARTIFACT_DIR/eidolon-live-template.img" \
    --stock-boot "$Q/fake-stock-boot.img" --root-sha256 "$ROOT_SHA" \
    --first-stage-modules "$Q/payload-modules" -o "$Q/live.img"
python3 "$PROJECT_ROOT/scripts/live/eidolon_live_patch.py" extract-kernel "$Q/live.img" -o "$Q/live-kernel.Image"

echo "[*] Fake bootloader ramdisk"
rm -rf "$Q/abl"
mkdir -p "$Q/abl/lib/modules"
echo "not a module" > "$Q/abl/lib/modules/fake_first_stage.ko"
echo fake_first_stage.ko > "$Q/abl/lib/modules/modules.load"
(cd "$Q/abl" && find . | cpio -o -H newc --quiet) > "$Q/abl-ramdisk.cpio"
# A header v3 boot gets no bootconfig: a copy without the trailer, lz4
# legacy like the phone's vendor ramdisk (a gzip ramdisk after it did not
# unpack on the phone, build 40).
lz4 -l -9 -c "$Q/abl-ramdisk.cpio" > "$Q/abl-vendor-v3.cpio"
printf 'androidboot.hardware = "qcom"\nandroidboot.eidolontest = "carried"\n' > "$Q/abl-bootconfig.txt"
"$TOOLS/eidolon-bootconfig-host" "$Q/abl-ramdisk.cpio" "$Q/abl-bootconfig.txt"

echo "[*] Direct image (header v3, stage 2 as /init)"
rm -f "$Q/direct.img" "$Q/direct-initrd.img" "$Q/direct-cmdline.txt"
python3 "$PROJECT_ROOT/scripts/live/eidolon_live_patch.py" direct --base "$ARTIFACT_DIR/eidolon-direct-base.cpio" \
    --stock-boot "$Q/fake-stock-boot.img" --root-sha256 "$ROOT_SHA" \
    --first-stage-modules "$Q/payload-modules" -o "$Q/direct.img"
# What the ABL hands the kernel for a v3 image: the vendor ramdisk, then the
# image's own; the vendor command line, then the image's.
python3 - "$Q/direct.img" "$Q/fake-stock-boot.img" "$Q/abl-vendor-v3.cpio" "$Q/direct-initrd.img" \
    "$Q/direct-cmdline.txt" <<'PY'
import struct, sys
img = open(sys.argv[1], "rb").read()
assert img[:8] == b"ANDROID!" and struct.unpack_from("<I", img, 40)[0] == 3, "not a header v3 image"
ksize, rsize = struct.unpack_from("<2I", img, 8)
page = 4096
kernel = img[page:page + ksize]
stock = open(sys.argv[2], "rb").read()
sk = struct.unpack_from("<I", stock, 8)[0]
assert kernel == stock[page:page + sk], "the direct image changed the kernel"
rstart = page + (ksize + page - 1) // page * page
ramdisk = img[rstart:rstart + rsize]
assert ramdisk[:4] == b"\x02\x21\x4c\x18", "the direct ramdisk is not lz4 legacy"
open(sys.argv[4], "wb").write(open(sys.argv[3], "rb").read() + ramdisk)
open(sys.argv[5], "w").write(img[44:44 + 1536].split(b"\0")[0].decode())
PY

python3 -m http.server --bind 127.0.0.1 --directory "$Q/www" "$HTTP_PORT" >"$Q/http.log" 2>&1 &
HTTP_PID=$!
QEMU_PID=""
cleanup() { kill $QEMU_PID "$HTTP_PID" 2>/dev/null || true; }
trap cleanup EXIT

# run_qemu KERNEL INITRD APPEND LOG: prints reached, failed, exited or timeout.
run_qemu() {
    local log="$4" result=timeout
    : > "$log"
    # romfile=: no PXE option ROM, so the ipxe package is not needed.
    # its=off: the GICv3 ITS of QEMU virt does not survive kexec here; the phone
    # is a separate question (see docs/LIVE_MODE.md).
    qemu-system-aarch64 -M virt,gic-version=3,its=off -cpu max -smp 2 -m 2048 -nographic -no-reboot \
        -kernel "$1" -initrd "$2" -append "$3" \
        -netdev user,id=n0,net=172.16.42.0/24,host=172.16.42.2 \
        -device virtio-net-pci,netdev=n0,romfile= >"$log" 2>&1 &
    QEMU_PID=$!
    for _ in $(seq "$QEMU_TIMEOUT"); do
        if grep -q "TEST ROOT REACHED" "$log"; then result=reached; break; fi
        if grep -qE "Kernel panic|eidolon-live.*STOP:" "$log"; then result=failed; break; fi
        kill -0 "$QEMU_PID" 2>/dev/null || { result=exited; break; }
        sleep 1
    done
    sleep 2
    kill "$QEMU_PID" 2>/dev/null || true
    wait "$QEMU_PID" 2>/dev/null || true
    QEMU_PID=""
    echo "$result"
}
fail() {
    echo "[!] $1" >&2
    echo "---- last lines of $2 ----" >&2
    tail -n 60 "$2" >&2 || true
    exit 1
}

echo "[*] QEMU: stage 1 -> kexec -> stage 2"
LOG="$Q/qemu.log"
result="$(run_qemu "$Q/live-kernel.Image" "$Q/abl-ramdisk.cpio" "console=ttyAMA0 bootconfig eidolon.qemu" "$LOG")"
cp "$LOG" "$ARTIFACT_DIR/qemu-smoke.log"
[ "$result" = reached ] || fail "the chain did not reach the test root ($result)" "$LOG"
grep -q "eidolon-live stage1: payload ok" "$LOG" || fail "stage 1 did not accept the payload" "$LOG"
grep -q "eidolon-live stage1: first-stage files from the payload: 2" "$LOG" || fail "the payload's modules were not used" "$LOG"
grep -q "eidolon-live stage1: bootconfig carried over" "$LOG" || fail "bootconfig was not carried over" "$LOG"
grep -q "kexec_core: Starting new kernel" "$LOG" || fail "no kexec handover" "$LOG"
grep -q "eidolon-live: stage 2 on" "$LOG" || fail "stage 2 did not start" "$LOG"
grep -q "eidolon-live: bootconfig from the bootloader: [1-9]" "$LOG" || fail "stage 2 saw no bootconfig" "$LOG"
grep -q "eidolon-live: Arch root mounted on a RAM overlay" "$LOG" || fail "root did not mount" "$LOG"
grep -q "writes go to the RAM overlay" "$LOG" || fail "the overlay was not writable" "$LOG"
grep -q 'GET /eidolon-live-root.erofs' "$Q/http.log" || fail "the root image was not fetched" "$Q/http.log"
echo "[+] QEMU smoke test: stage 1 -> kexec -> stage 2 -> root image -> RAM overlay all passed."

echo "[*] QEMU: direct boot (header v3, no stage 1, no kexec)"
DLOG="$Q/qemu-direct.log"
gets_before="$(grep -c 'GET /eidolon-live-root.erofs' "$Q/http.log" || true)"
result="$(run_qemu "$Q/standin/arch/arm64/boot/Image" "$Q/direct-initrd.img" \
    "console=ttyAMA0 eidolon.qemu $(cat "$Q/direct-cmdline.txt")" "$DLOG")"
cp "$DLOG" "$ARTIFACT_DIR/qemu-smoke-direct.log"
[ "$result" = reached ] || fail "the direct boot did not reach the test root ($result)" "$DLOG"
grep -q "eidolon-live stage1:" "$DLOG" && fail "stage 1 ran in the direct boot" "$DLOG"
grep -q "kexec_core: Starting new kernel" "$DLOG" && fail "kexec ran in the direct boot" "$DLOG"
grep -q "eidolon-live: stage 2 on .*direct boot (no stage 1, no kexec)" "$DLOG" || fail "stage 2 did not see eidolon.direct=1" "$DLOG"
grep -q "eidolon-live: command line: .*rdinit=/init" "$DLOG" || fail "the image's command line did not arrive" "$DLOG"
grep -q "eidolon-live: bootconfig from the bootloader: 0 lines" "$DLOG" || fail "a v3 boot should carry no bootconfig" "$DLOG"
grep -q "eidolon-live: Arch root mounted on a RAM overlay" "$DLOG" || fail "root did not mount (direct)" "$DLOG"
grep -q "writes go to the RAM overlay" "$DLOG" || fail "the overlay was not writable (direct)" "$DLOG"
gets_after="$(grep -c 'GET /eidolon-live-root.erofs' "$Q/http.log" || true)"
[ "$gets_after" -gt "$gets_before" ] || fail "the root image was not fetched (direct)" "$Q/http.log"
echo "[+] QEMU smoke test: direct boot -> stage 2 as /init -> root image -> RAM overlay all passed."
