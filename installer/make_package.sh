#!/usr/bin/env bash
# Put the full-OS installer package together on the PC (no phone needed).
#
#   bash installer/make_package.sh --lineage DIR --gsi system.img --seed op13-seed.erofs \
#        --boot DIR --out DIR
#
#   --lineage  output of: scripts/lineage/lineage_extract.py --os-images <zip> DIR
#              (dtbo, vbmeta, vendor, odm, vendor_dlkm, system_dlkm,
#              firmware-reference.txt)
#   --gsi      the Halium system image (Decision 2), written to system_<slot>
#   --seed     the op13_seed image from the seed-image workflow
#   --boot     boot.img, init_boot.img and vendor_boot.img with the rebuilt
#              kernel and our early-boot init (not built yet)
#
# The package holds vendor files and a GSI, which may not be redistributed:
# keep it on your own PC, never upload or commit it.
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
die() { echo "[!] $*" >&2; exit 1; }

LINEAGE="" GSI="" SEED="" BOOT="" OUT=""
while [ $# -gt 0 ]; do
    case "$1" in
        --lineage) LINEAGE="${2:-}"; shift 2 ;;
        --gsi) GSI="${2:-}"; shift 2 ;;
        --seed) SEED="${2:-}"; shift 2 ;;
        --boot) BOOT="${2:-}"; shift 2 ;;
        --out) OUT="${2:-}"; shift 2 ;;
        *) die "unknown argument $1" ;;
    esac
done
for v in LINEAGE GSI SEED BOOT OUT; do [ -n "${!v}" ] || die "--${v,,} is required"; done
[ -r "$LINEAGE/firmware-reference.txt" ] || die "$LINEAGE has no firmware-reference.txt"
[ -r "$LINEAGE/MANIFEST.txt" ] || die "$LINEAGE has no MANIFEST.txt"
[ ! -e "$OUT" ] || [ -z "$(ls -A "$OUT")" ] || die "$OUT is not empty"

mkdir -p "$OUT/images"
copy() { [ -r "$2" ] || die "missing $2"; cp --reflink=auto "$2" "$OUT/images/$1.img"; }
for name in dtbo vbmeta vendor odm vendor_dlkm system_dlkm; do
    copy "$name" "$LINEAGE/images/$name.img"
done
for name in boot init_boot vendor_boot; do
    copy "$name" "$BOOT/$name.img"
done
copy system "$GSI"
copy op13_seed "$SEED"
cp "$LINEAGE/firmware-reference.txt" "$OUT/"
cp "$HERE/firmware_check.sh" "$HERE/install.sh" "$OUT/"
{
    echo "format=1"
    sed -n 's/^\(zip\|build\|kernel_release\)=/lineage_\1=/p' "$LINEAGE/MANIFEST.txt"
    echo "gsi=$(basename "$GSI")"
    echo "flashable=untested"
} > "$OUT/PACKAGE.txt"
(cd "$OUT" && find . -type f ! -name SHA256SUMS -printf '%P\n' | sort | xargs -d '\n' sha256sum > SHA256SUMS)
echo "[+] $OUT ready. Install with: bash $OUT/install.sh $OUT --backup <backup>/MANIFEST.txt --dry-run"
