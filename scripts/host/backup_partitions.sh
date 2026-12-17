#!/usr/bin/env bash
# Back up the phone's partitions to your PC before any installation.
#
#   adb root            # LineageOS: Developer options > Rooted debugging first
#   bash scripts/host/backup_partitions.sh ./op13-backup
#
# Where Android gives no root adb (EvolutionX and other user builds), a root
# app's su (Magisk, KernelSU) is used when adb shell is not root, or boot the
# phone's recovery instead ("adb reboot recovery", then enable ADB in its
# menu): adb in LineageOS-based recovery is root, and the script accepts a
# phone in recovery as well.
#
# Read-only on the phone: it reads each /dev/block/by-name entry with cat over
# adb and checks the SHA-256 on both ends. It skips userdata (your Android
# data, encrypted and specific to this install) and, unless INCLUDE_SUPER=1,
# super (system/vendor/odm; large, and the LineageOS ZIP can rewrite it).
# UNIQUE_ONLY=1 copies only the device-unique partitions (modem EFS, persist,
# NV backups, OPLUS reserve and calibration areas), which no ROM or firmware
# package can give back; it takes a minute instead of the full run.
# The folder holds device-unique data (modem calibration, keys): keep it
# private, never upload or commit it.
set -Eeuo pipefail

OUT="${1:-}"
INCLUDE_SUPER="${INCLUDE_SUPER:-0}"
UNIQUE_ONLY="${UNIQUE_ONLY:-0}"
is_unique() {
    case "$1" in
        modemst1|modemst2|fsg|fsc|persist*|*efs*|*nv*|*stanvbk*|oplusreserve*|devinfo*|cdt*) return 0 ;;
    esac
    return 1
}
die() {
    echo "[!] $*" >&2
    exit 1
}
[ -n "$OUT" ] || die "Usage: backup_partitions.sh <output folder>"
command -v adb >/dev/null || die "Missing adb (Android platform tools)."
[ "$(adb devices | awk 'NR > 1 && ($2 == "device" || $2 == "recovery")' | wc -l)" -eq 1 ] ||
    die "Connect exactly one phone, with Android booted and USB debugging on, or in recovery with ADB on."
if [ -e "$OUT" ] && [ -n "$(find "$OUT" -mindepth 1 -maxdepth 1 -print -quit 2>/dev/null)" ]; then
    die "$OUT is not empty; pick a new folder."
fi
SU=""
ash() {
    if [ -n "$SU" ]; then adb shell "su -c '$*'" | tr -d '\r'; else adb shell "$@" | tr -d '\r'; fi
}
pull() { if [ -n "$SU" ]; then adb exec-out su -c "cat $1"; else adb exec-out "cat $1"; fi; }
device="$(ash getprop ro.product.device)"
[ "$device" = dodge ] || [ "$(ash getprop ro.lineage.device)" = dodge ] ||
    die "This is '$device', not a OnePlus 13 (dodge)."
if [ "$(ash id -u)" != 0 ]; then
    # A root app's su; the phone asks to allow it the first time.
    if [ "$(adb shell "su -c 'id -u'" 2>/dev/null | tr -d '\r')" = 0 ]; then
        SU=1; echo "[*] using su on the phone"
    else
        die "adb is not root. On LineageOS enable Developer options > Rooted debugging, then run: adb root (or use recovery: adb reboot recovery, or allow su for the shell in Magisk)"
    fi
fi

mkdir -p "$OUT/partitions"
free_kb="$(df -Pk "$OUT" | awk 'NR == 2 {print $4}')"
echo "[*] Free space here: $((free_kb / 1024 / 1024)) GiB"

parts="$(ash 'ls /dev/block/by-name' | sort)"
{
    echo "device=$device"
    echo "slot=$(ash getprop ro.boot.slot_suffix)"
    echo "build=$(ash getprop ro.build.fingerprint)"
    echo "serial=$(ash getprop ro.serialno)"
    echo "unique_only=$UNIQUE_ONLY"
    echo "backed_up_utc=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
} > "$OUT/MANIFEST.txt"

total=0
unstable=""
for p in $parts; do
    case "$p" in
        userdata) echo "    skip $p (Android data)"; continue ;;
        super) [ "$INCLUDE_SUPER" = 1 ] || { echo "    skip $p (set INCLUDE_SUPER=1 to include)"; continue; } ;;
        *[!A-Za-z0-9_.-]*) echo "    skip odd name $p"; continue ;;
    esac
    if [ "$UNIQUE_ONLY" = 1 ] && ! is_unique "$p"; then continue; fi
    echo "[*] reading $p ..."
    node="/dev/block/by-name/$p"
    # Hash on the phone before and after the copy. A partition that the
    # running modem writes (modemst1/modemst2) can change between reads;
    # such a copy may be torn, so it is retried and, if it keeps changing,
    # kept aside as .unstable instead of being listed as good.
    ok=""; moving=""
    for try in 1 2 3; do
        want="$(ash "sha256sum $node 2>/dev/null" | cut -d' ' -f1)"
        if [ -z "$want" ]; then break; fi
        pull "$node" > "$OUT/partitions/$p.img"
        got="$(sha256sum "$OUT/partitions/$p.img" | cut -d' ' -f1)"
        after="$(ash "sha256sum $node 2>/dev/null" | cut -d' ' -f1)"
        if [ "$want" = "$got" ] && [ "$got" = "$after" ]; then ok=1; break; fi
        [ "$want" = "$after" ] || moving=1
        echo "    $p changed or did not match (try $try of 3)"
    done
    if [ -z "$want" ]; then
        echo "    skip $p (not readable)"
        continue
    fi
    if [ -z "$ok" ]; then
        [ -n "$moving" ] || die "$p copy does not match the phone; check the cable and run again."
        mv "$OUT/partitions/$p.img" "$OUT/partitions/$p.img.unstable"
        unstable="$unstable $p"
        echo "[!] $p keeps changing on the phone (the modem writes it); kept as $p.img.unstable"
        continue
    fi
    size="$(stat -c %s "$OUT/partitions/$p.img")"
    total=$((total + size))
    printf '%s  %s\n' "$got" "partitions/$p.img" >> "$OUT/SHA256SUMS"
    echo "[+] $p ($size bytes)"
done

cat > "$OUT/RESTORE.txt" <<'TXT'
Restoring from this backup (from fastboot or fastbootd):

Safe to restore if needed, slot by slot (X = a or b):
  boot_X, init_boot_X, vendor_boot_X, dtbo_X, vbmeta_X, vbmeta_system_X,
  vendor_kernel_boot_X (if present), and super (only from fastbootd).
  Example: fastboot flash boot_a partitions/boot_a.img

Device-unique, restore only to this phone and only to repair it
(never restore a *.img.unstable file, it may be torn):
  modemst1, modemst2, fsg, fsc, persist, and anything with "efs" or "nv"
  in its name. These hold the modem calibration and IMEI data.

Never restore (an older copy can trip anti-rollback and brick the phone):
  xbl*, abl*, tz*, hyp*, devcfg*, aop*, keymaster*, uefi*, qupfw*, cpucp*,
  shrm*, imagefv*, featenabler*, and every other bootloader or firmware
  partition. Update those only with an official firmware or ROM package.

The simplest way back to stock Android is still to flash the official
LineageOS ZIP from recovery and then Format data.
TXT
echo "[+] $((total / 1024 / 1024)) MiB in $OUT. Read $OUT/RESTORE.txt before restoring anything."
echo "    Nothing on the phone was changed."
if [ -n "$unstable" ]; then
    echo "[!] Not a clean copy:$unstable. Android's modem was writing them."
    echo "    Run this again from recovery (adb reboot recovery, Enable ADB),"
    echo "    where the modem is normally not running, into a new folder."
    printf 'unstable=%s\n' "${unstable# }" >> "$OUT/MANIFEST.txt"
fi
