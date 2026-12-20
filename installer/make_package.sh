#!/usr/bin/env bash
# Put the full-OS installer package together on the PC (no phone needed).
#
#   bash installer/make_package.sh --lineage DIR --gsi system.img --seed eidolon-seed.erofs \
#        --boot DIR --out DIR [--ssh-key ~/.ssh/id_ed25519.pub]
#
#   --lineage  output of: scripts/lineage/lineage_extract.py --os-images \
#                  --system-apex com.android.tethering <zip> DIR
#              (dtbo, vbmeta, vendor, odm, vendor_dlkm, system_dlkm,
#              firmware-reference.txt, system-apex/)
#   --gsi      the Halium system image (Decision 2), written to system_<slot>
#   --seed     the eidolon_seed image from the seed-image workflow
#   --boot     boot.img, init_boot.img and vendor_boot.img with the rebuilt
#              kernel and our early-boot init (boot-images workflow; vendor_boot
#              is built on the PC from the same LineageOS build)
#
#   --ssh-key  a public SSH key for root on trial runs: it goes into
#              eidolon_extra as ssh/authorized_keys, and the eidolon-debug package
#              installs it at boot (ssh root@172.16.42.1 over the USB cable)
#
# eidolon_extra.img is made here (ext4, needs mke2fs from e2fsprogs): apex/ holds
# the APEXes from LineageOS's system image that the GSI lacks; the Android
# container adds them to the GSI's /system/apex.
#
# The package holds vendor files and a GSI, which may not be redistributed:
# keep it on your own PC, never upload or commit it.
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
die() { echo "[!] $*" >&2; exit 1; }

LINEAGE="" GSI="" SEED="" BOOT="" OUT="" SSH_KEY=""
while [ $# -gt 0 ]; do
    case "$1" in
        --lineage) LINEAGE="${2:-}"; shift 2 ;;
        --gsi) GSI="${2:-}"; shift 2 ;;
        --seed) SEED="${2:-}"; shift 2 ;;
        --boot) BOOT="${2:-}"; shift 2 ;;
        --out) OUT="${2:-}"; shift 2 ;;
        --ssh-key) SSH_KEY="${2:-}"; shift 2 ;;
        *) die "unknown argument $1" ;;
    esac
done
for v in LINEAGE GSI SEED BOOT OUT; do [ -n "${!v}" ] || die "--${v,,} is required"; done
[ -r "$LINEAGE/firmware-reference.txt" ] || die "$LINEAGE has no firmware-reference.txt"
[ -r "$LINEAGE/MANIFEST.txt" ] || die "$LINEAGE has no MANIFEST.txt"
[ ! -e "$OUT" ] || [ -z "$(ls -A "$OUT")" ] || die "$OUT is not empty"
if [ -n "$SSH_KEY" ]; then
    [ -r "$SSH_KEY" ] || die "--ssh-key: cannot read $SSH_KEY"
    grep -q "PRIVATE KEY" "$SSH_KEY" && die "--ssh-key: $SSH_KEY is a private key; give the .pub file"
    grep -Eq '^(ssh-(ed25519|rsa)|ecdsa-sha2-[a-z0-9]+|sk-[a-z0-9@.-]+) ' "$SSH_KEY" \
        || die "--ssh-key: $SSH_KEY does not look like an SSH public key"
fi

mkdir -p "$OUT/images"
copy() { [ -r "$2" ] || die "missing $2"; cp --reflink=auto "$2" "$OUT/images/$1.img"; }
for name in dtbo vbmeta vendor odm vendor_dlkm system_dlkm; do
    copy "$name" "$LINEAGE/images/$name.img"
done
for name in boot init_boot vendor_boot; do
    copy "$name" "$BOOT/$name.img"
done
copy system "$GSI"
copy eidolon_seed "$SEED"

command -v mke2fs >/dev/null || die "mke2fs is missing (install e2fsprogs)"
[ -n "$(ls "$LINEAGE"/system-apex/*.*apex 2>/dev/null)" ] \
    || die "$LINEAGE has no system-apex/; run lineage_extract.py with --system-apex com.android.tethering"
extra="$OUT/.eidolon_extra"
mkdir -p "$extra/apex"
cp "$LINEAGE"/system-apex/*.*apex "$extra/apex/"
(cd "$extra/apex" && ls) > "$extra/EXTRA.txt"
if [ -n "$SSH_KEY" ]; then
    mkdir -p "$extra/ssh"
    grep -E '^(ssh-|ecdsa-|sk-)' "$SSH_KEY" > "$extra/ssh/authorized_keys"
    chmod 700 "$extra/ssh"
    chmod 600 "$extra/ssh/authorized_keys"
fi
kib=$(( $(du -sk "$extra" | cut -f1) + 8192 ))
mke2fs -q -t ext4 -L eidolon_extra -m 0 -O ^has_journal -E root_owner=0:0 -d "$extra" \
    "$OUT/images/eidolon_extra.img" "${kib}K"
rm -rf "$extra"
cp "$LINEAGE/firmware-reference.txt" "$OUT/"
cp "$HERE/firmware_check.sh" "$HERE/install.sh" "$OUT/"
{
    echo "format=1"
    sed -n 's/^\(zip\|build\|kernel_release\)=/lineage_\1=/p' "$LINEAGE/MANIFEST.txt"
    echo "gsi=$(basename "$GSI")"
    echo "extra_apex=$(cd "$LINEAGE/system-apex" && ls | tr '\n' ' ')"
    echo "ssh_key=$([ -n "$SSH_KEY" ] && echo yes || echo no)"
    echo "flashable=untested"
} > "$OUT/PACKAGE.txt"
(cd "$OUT" && find . -type f ! -name SHA256SUMS -printf '%P\n' | sort | xargs -d '\n' sha256sum > SHA256SUMS)
echo "[+] $OUT ready. Install with: bash $OUT/install.sh $OUT --backup <backup>/MANIFEST.txt --dry-run"
