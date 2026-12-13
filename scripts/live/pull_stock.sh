#!/usr/bin/env bash
# Copy what the live boot needs from your phone, on your PC.
#
#   adb root            # LineageOS: Developer options > Rooted debugging first
#   bash scripts/live/pull_stock.sh ./op13-stock
#
# Read-only on the phone: it reads block devices and files over adb and
# writes only on the PC. It never runs fastboot, never remounts, never sets a
# property. What it copies:
#   boot, vendor_boot, init_boot, dtbo of the active slot (images, with
#     SHA-256 checked on both ends; boot.img is the input for
#     op13_live_patch.py),
#   uname -r and /proc/config.gz of the running kernel,
#   the vendor_dlkm and system_dlkm kernel modules,
#   /vendor/firmware and /vendor/firmware_mnt/image (set FIRMWARE=0 to skip).
# These files are your phone's own and not redistributable: keep them on your
# PC and never commit them.
set -Eeuo pipefail

OUT="${1:-}"
FIRMWARE="${FIRMWARE:-1}"
die() {
    echo "[!] $*" >&2
    exit 1
}
[ -n "$OUT" ] || die "Usage: pull_stock.sh <output folder>"
command -v adb >/dev/null || die "Missing adb (Android platform tools)."
command -v sha256sum >/dev/null || die "Missing sha256sum."
[ "$(adb devices | awk 'NR > 1 && $2 == "device"' | wc -l)" -eq 1 ] ||
    die "Connect exactly one phone with Android booted and USB debugging on."
if [ -e "$OUT" ] && [ -n "$(find "$OUT" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ]; then
    die "$OUT is not empty; pick a new folder."
fi

ash() { adb shell "$@" | tr -d '\r'; }
device="$(ash getprop ro.product.device)"
[ "$device" = dodge ] || [ "$(ash getprop ro.lineage.device)" = dodge ] ||
    die "This is '$device', not a OnePlus 13 (dodge)."
[ "$(ash id -u)" = 0 ] ||
    die "adb is not root. On LineageOS enable Developer options > Rooted debugging, then run: adb root"
slot="$(ash getprop ro.boot.slot_suffix)"
case "$slot" in _a|_b) ;; *) die "Could not read the active slot (got '$slot')." ;; esac
echo "[*] OnePlus 13, active slot $slot"

mkdir -p "$OUT/images" "$OUT/modules" "$OUT/firmware"
MANIFEST="$OUT/MANIFEST.txt"
{
    echo "device=$device"
    echo "slot=$slot"
    echo "build=$(ash getprop ro.build.fingerprint)"
    echo "kernel_release=$(ash uname -r)"
    echo "pulled_utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
} > "$MANIFEST"

for part in boot vendor_boot init_boot dtbo; do
    node="/dev/block/by-name/$part$slot"
    ash "test -e $node && echo y" | grep -q y || { echo "    (no $part$slot, skipped)"; continue; }
    want="$(ash "sha256sum $node" | cut -d' ' -f1)"
    adb exec-out "cat $node" > "$OUT/images/$part.img"
    got="$(sha256sum "$OUT/images/$part.img" | cut -d' ' -f1)"
    [ -n "$want" ] && [ "$want" = "$got" ] || die "$part$slot copy does not match the phone (sha256 $got vs $want)."
    echo "[+] $part$slot: $(stat -c %s "$OUT/images/$part.img") bytes"
    echo "image_$part=$got" >> "$MANIFEST"
done
[ -s "$OUT/images/boot.img" ] || die "boot$slot was not copied."

adb exec-out "cat /proc/config.gz" > "$OUT/kernel-config.gz" || true
ash uname -r > "$OUT/kernel-release"

pull_modules() {
    # $1: partition mount (/vendor_dlkm or /system_dlkm), $2: name under modules/
    local dir
    dir="$(ash "find $1/lib/modules -name modules.load 2>/dev/null | head -n 1")"
    if [ -z "$dir" ]; then
        echo "    (no modules.load under $1/lib/modules)"
        return 0
    fi
    dir="${dir%/modules.load}"
    adb pull "$dir" "$OUT/modules/$2.tmp" >/dev/null
    mv "$OUT/modules/$2.tmp" "$OUT/modules/$2"
    echo "[+] $1 modules: $(find "$OUT/modules/$2" -name '*.ko' | wc -l) files"
}
pull_modules /vendor_dlkm vendor_dlkm
pull_modules /system_dlkm system_dlkm

if [ "$FIRMWARE" = 1 ]; then
    for src in /vendor/firmware /vendor/firmware_mnt/image; do
        name="$(echo "${src#/}" | tr / _)"
        if ash "test -d $src && echo y" | grep -q y; then
            adb pull "$src" "$OUT/firmware/$name" >/dev/null && echo "[+] $src"
        fi
    done
fi

(cd "$OUT" && find images modules firmware kernel-release kernel-config.gz -type f -print0 2>/dev/null |
    sort -z | xargs -0 sha256sum > SHA256SUMS)
echo "[+] Done. Nothing on the phone was changed. Next:"
echo "    scripts/live/make_live_rootfs.sh with STOCK_DIR=$OUT, then op13_live_patch.py with $OUT/images/boot.img"
