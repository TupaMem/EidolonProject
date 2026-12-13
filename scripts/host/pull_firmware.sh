#!/usr/bin/env bash
# Copy the Adreno 830 zap shader from the phone running Android, on your PC.
#
#   bash scripts/host/pull_firmware.sh ./op13-firmware
#
# Read-only on the phone: it lists and pulls files over adb, nothing else.
# The file is signed for this phone model and is not redistributable, so it
# is never part of a build or of this repository. Pass the folder to
# make_rootfs_image.sh as FIRMWARE_DIR.
set -Eeuo pipefail

OUT_DIR="${1:-}"
die() {
    echo "[!] $*" >&2
    exit 1
}
[ -n "$OUT_DIR" ] || die "Usage: pull_firmware.sh <output folder>"
command -v adb >/dev/null || die "Missing adb (Android platform tools)."
[ "$(adb get-state 2>/dev/null)" = "device" ] || die "No phone in adb (one phone, Android booted, USB debugging on)."
mkdir -p "$OUT_DIR"

found="$(adb shell 'for d in /vendor/firmware /vendor/firmware_mnt/image /vendor/lib/firmware /odm/firmware; do ls "$d"/gen80000_zap* 2>/dev/null; done' | tr -d '\r')"
if [ -z "$found" ]; then
    die "No gen80000_zap file readable without root. The file may need a root shell to read."
fi
echo "$found" | while read -r path; do
    case "$path" in
        /vendor/*|/odm/*) ;;
        *) continue ;;
    esac
    adb pull "$path" "$OUT_DIR/" >/dev/null && echo "[+] $path"
done
if [ ! -f "$OUT_DIR/gen80000_zap.mbn" ]; then
    echo "[!] No single gen80000_zap.mbn; the phone has it split (.mdt/.bNN)." >&2
    echo "    The test kernel looks for gen80000_zap.mbn. Join the parts on the PC first." >&2
    exit 1
fi
echo "[+] $OUT_DIR/gen80000_zap.mbn is ready for FIRMWARE_DIR."
