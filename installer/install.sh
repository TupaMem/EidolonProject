#!/usr/bin/env bash
# Full-OS installer for the OnePlus 13 (dodge), run on the PC.
#
#   bash installer/install.sh PACKAGE_DIR --backup op13-backup/MANIFEST.txt [--dry-run]
#
# NOT TESTED ON A PHONE YET. It erases userdata (every Android app and file)
# and replaces the Android system on the active slot. Only the fake-tool
# tests in tests/test_installer.py have run it.
#
# Why a PC script and not a recovery ZIP: creating and resizing logical
# partitions in super (eidolon_seed, the Halium system) needs fastbootd, the
# userspace fastboot that LineageOS recovery starts with "adb reboot
# fastboot". A sideload ZIP would need a static lptools of our own inside
# recovery. Driving recovery (adb) and fastbootd from the PC uses only the
# phone's own, tested code for every write.
#
# Order, each step checked before the next:
#   1. Package: every file matches SHA256SUMS, every image is on the fixed
#      write list, none is named in firmware-reference.txt.
#   2. Recovery (adb): device is dodge, serial matches the backup MANIFEST
#      made by scripts/host/backup_partitions.sh, firmware_check.sh (read-only).
#   3. fastbootd: same serial, bootloader unlocked, no update merge pending,
#      active slot known; the logical partitions of that slot are read.
#   4. The plan is shown; nothing is written until "yes" is typed.
#   5. Writes, active slot only: logical (system = Halium GSI, vendor, odm,
#      vendor_dlkm, system_dlkm, eidolon_seed, eidolon_extra), physical (boot, init_boot,
#      vendor_boot, dtbo, then vbmeta with verity and verification off),
#      then userdata formatted ext4 and left empty.
# It never writes firmware, calibration, recovery, metadata, misc, the
# chained vbmeta_system/vbmeta_vendor, or anything on the other slot.
#
# --dry-run does steps 1 to 4 (it does reboot the phone into fastbootd to
# read the layout) and writes nothing.
#
# Test hooks: EIDOLON_ADB, EIDOLON_FASTBOOT (tool paths), EIDOLON_WAIT_SECONDS.
set -Eeuo pipefail

ADB="${EIDOLON_ADB:-adb}"
FASTBOOT="${EIDOLON_FASTBOOT:-fastboot}"
WAIT_SECONDS="${EIDOLON_WAIT_SECONDS:-180}"

# The fixed write list. Nothing outside it is ever written.
LOGICAL_IMAGES=(system vendor odm vendor_dlkm system_dlkm eidolon_seed eidolon_extra)
# The project's own logical partitions: created on the first install,
# resized to the image after that. eidolon_extra holds Android parts from the
# LineageOS system image that the GSI container needs (the tethering APEX).
OWN_LOGICAL=(eidolon_seed eidolon_extra)
PHYSICAL_IMAGES=(boot init_boot vendor_boot dtbo vbmeta)
# Logical partitions of the active slot that the Halium system replaces.
# On ColorOS the my_* ones exist too; they go with the OS they belong to.
DELETE_LOGICAL=(system_ext product)
# Never written, whatever the package says.
FORBIDDEN=(persist modemst1 modemst2 fsg fsc metadata misc frp recovery
    vbmeta_system vbmeta_vendor userdata super devinfo keystore)

die() { echo "[!] $*" >&2; exit 1; }
say() { echo "[*] $*"; }

PKG=""
BACKUP=""
DRY_RUN=0
while [ $# -gt 0 ]; do
    case "$1" in
        --backup) BACKUP="${2:-}"; shift 2 ;;
        --dry-run) DRY_RUN=1; shift ;;
        -h|--help) sed -n '2,36p' "$0"; exit 0 ;;
        -*) die "unknown option $1" ;;
        *) [ -z "$PKG" ] || die "one package folder only"; PKG="$1"; shift ;;
    esac
done
[ -n "$PKG" ] && [ -d "$PKG" ] || die "usage: install.sh PACKAGE_DIR --backup MANIFEST.txt [--dry-run]"
[ -n "$BACKUP" ] && [ -r "$BACKUP" ] || die "--backup: give the MANIFEST.txt of a backup made by scripts/host/backup_partitions.sh"
command -v "$ADB" >/dev/null || die "missing adb (Android platform tools)"
command -v "$FASTBOOT" >/dev/null || die "missing fastboot (Android platform tools)"

in_list() {
    local x="$1"; shift
    local y
    for y in "$@"; do [ "$x" = "$y" ] && return 0; done
    return 1
}

# --- 1. Package --------------------------------------------------------------
say "Checking the package in $PKG"
[ -r "$PKG/SHA256SUMS" ] || die "no SHA256SUMS in the package"
[ -r "$PKG/firmware-reference.txt" ] || die "no firmware-reference.txt in the package"
[ -r "$PKG/firmware_check.sh" ] || die "no firmware_check.sh in the package"
(cd "$PKG" && sha256sum --quiet -c SHA256SUMS) || die "package files do not match SHA256SUMS"
while read -r _ f; do
    f="${f#\*}"
    case "$f" in
        */*|..*) [ "${f%%/*}" = images ] || die "unexpected path in SHA256SUMS: $f" ;;
    esac
done < "$PKG/SHA256SUMS"

FW_NAMES=()
while read -r name _; do
    case "$name" in ''|'#'*) continue ;; esac
    FW_NAMES+=("$name")
done < "$PKG/firmware-reference.txt"
[ "${#FW_NAMES[@]}" -gt 0 ] || die "firmware-reference.txt lists no partitions"

declare -A IMAGE
for path in "$PKG"/images/*.img; do
    [ -e "$path" ] || continue
    name="$(basename "$path" .img)"
    in_list "$name" "${FW_NAMES[@]}" && die "$name is a firmware partition; this installer never writes it"
    in_list "$name" "${FORBIDDEN[@]}" && die "$name is never written by this installer"
    in_list "$name" "${LOGICAL_IMAGES[@]}" "${PHYSICAL_IMAGES[@]}" || die "$name is not on the installer's write list"
    grep -qE "^[0-9a-f]{64}  \*?images/$name\.img$" "$PKG/SHA256SUMS" || die "images/$name.img is not in SHA256SUMS"
    IMAGE[$name]="$path"
done
for name in "${LOGICAL_IMAGES[@]}" "${PHYSICAL_IMAGES[@]}"; do
    [ -n "${IMAGE[$name]:-}" ] || die "the package has no images/$name.img"
done

# --- 2. Recovery -------------------------------------------------------------
want_serial="$(sed -n 's/^serial=//p' "$BACKUP" | head -n 1)"
want_device="$(sed -n 's/^device=//p' "$BACKUP" | head -n 1)"
[ -n "$want_serial" ] || die "$BACKUP names no serial"
[ "$want_device" = dodge ] || die "$BACKUP is not from a OnePlus 13 (device=$want_device)"

mapfile -t rec < <("$ADB" devices | awk 'NR > 1 && $2 == "recovery" {print $1}')
[ "${#rec[@]}" -eq 1 ] || die "connect exactly one phone booted into LineageOS recovery, with adb on (Advanced > Enable ADB)"
SERIAL="${rec[0]}"
ash() { "$ADB" -s "$SERIAL" shell "$@" | tr -d '\r'; }
device="$(ash getprop ro.product.device)"
[ "$device" = dodge ] || [ "$(ash getprop ro.lineage.device)" = dodge ] || die "this is '$device', not a OnePlus 13 (dodge)"
phone_serial="$(ash getprop ro.serialno)"
[ "$phone_serial" = "$want_serial" ] || die "the phone's serial is not the one in $BACKUP; back up this phone first"
say "Phone: dodge, serial matches the backup"

say "Firmware check (read-only)"
"$ADB" -s "$SERIAL" push "$PKG/firmware_check.sh" /tmp/eidolon-firmware_check.sh >/dev/null
"$ADB" -s "$SERIAL" push "$PKG/firmware-reference.txt" /tmp/eidolon-firmware-reference.txt >/dev/null
fw_rc=0
ash 'sh /tmp/eidolon-firmware_check.sh /tmp/eidolon-firmware-reference.txt --strict; echo "eidolon-rc=$?"' > "${TMPDIR:-/tmp}/eidolon-fwcheck.$$" || true
sed '/^eidolon-rc=/d' "${TMPDIR:-/tmp}/eidolon-fwcheck.$$"
fw_rc="$(sed -n 's/^eidolon-rc=//p' "${TMPDIR:-/tmp}/eidolon-fwcheck.$$")"
rm -f "${TMPDIR:-/tmp}/eidolon-fwcheck.$$"
case "$fw_rc" in
    0) FW_NOTE="firmware matches the LineageOS build" ;;
    1) FW_NOTE="FIRMWARE DIFFERS from the LineageOS build (see above); it is not changed either way" ;;
    *) die "the firmware check could not run (exit ${fw_rc:-none})" ;;
esac

# --- 3. fastbootd ------------------------------------------------------------
say "Rebooting into fastbootd to read the partition layout"
"$ADB" -s "$SERIAL" reboot fastboot
found=0
for _ in $(seq 1 "$WAIT_SECONDS"); do
    if "$FASTBOOT" devices | awk '{print $1}' | grep -qxF "$SERIAL"; then found=1; break; fi
    sleep 1
done
[ "$found" = 1 ] || die "the phone did not show up in fastbootd with the same serial"

fb() { "$FASTBOOT" -s "$SERIAL" "$@"; }
getvar() { fb getvar "$1" 2>&1 | tr -d '\r' | sed -n "s/^$1: //p" | head -n 1; }
[ "$(getvar is-userspace)" = yes ] || die "this is not fastbootd (is-userspace is not yes)"
[ "$(getvar unlocked)" = yes ] || die "the bootloader is locked"
snap="$(getvar snapshot-update-status)"
[ "$snap" = none ] || die "an update merge is pending in super (snapshot-update-status: ${snap:-unknown}); boot the current OS once to finish it"
slot="$(getvar current-slot)"
case "$slot" in a|b) S="_$slot" ;; *) die "unknown active slot '$slot'" ;; esac

declare -A LOGICAL
while IFS= read -r line; do
    case "$line" in
        *"is-logical:"*": yes")
            n="${line#*is-logical:}"; n="${n%%: *}"
            LOGICAL[$n]=1 ;;
    esac
done < <(fb getvar all 2>&1 | tr -d '\r' | sed 's/^(bootloader) //')

TO_DELETE=()
for n in "${!LOGICAL[@]}"; do
    case "$n" in *"$S") ;; *) continue ;; esac   # other slot: never touched
    base="${n%"$S"}"
    if in_list "$base" "${LOGICAL_IMAGES[@]}"; then continue; fi
    if in_list "$base" "${DELETE_LOGICAL[@]}" || [ "${base#my_}" != "$base" ]; then
        TO_DELETE+=("$n")
    else
        die "unknown logical partition $n on the active slot; refusing to guess"
    fi
done
mapfile -t TO_DELETE < <(printf '%s\n' "${TO_DELETE[@]}" | sed '/^$/d' | sort)

# --- 4. Plan -----------------------------------------------------------------
echo
echo "Plan for serial $SERIAL, active slot $slot (the other slot is not touched):"
echo "  $FW_NOTE"
for n in "${TO_DELETE[@]}"; do echo "  delete  $n"; done
for name in "${LOGICAL_IMAGES[@]}"; do
    verb=write
    in_list "$name" "${OWN_LOGICAL[@]}" && [ -z "${LOGICAL[$name$S]:-}" ] && verb=create
    echo "  $verb   ${name}$S  ($(stat -c %s "${IMAGE[$name]}") bytes)"
done
for name in "${PHYSICAL_IMAGES[@]}"; do
    extra=""
    [ "$name" = vbmeta ] && extra="  (verity and verification off)"
    echo "  write   ${name}$S$extra"
done
echo "  format  userdata as ext4: EVERY ANDROID APP AND FILE IS ERASED"
echo

if [ "$DRY_RUN" = 1 ]; then
    say "Dry run: nothing was written. The phone is in fastbootd; 'fastboot reboot' starts the current OS again."
    exit 0
fi

printf 'Type yes to write this to the phone: '
read -r answer || answer=""
[ "$answer" = yes ] || die "not confirmed; nothing was written"

# --- 5. Writes ---------------------------------------------------------------
for n in "${TO_DELETE[@]}"; do
    say "delete $n"
    fb delete-logical-partition "$n"
done
for name in "${LOGICAL_IMAGES[@]}"; do
    if in_list "$name" "${OWN_LOGICAL[@]}"; then
        size="$(stat -c %s "${IMAGE[$name]}")"
        if [ -n "${LOGICAL[$name$S]:-}" ]; then
            fb resize-logical-partition "$name$S" "$size"
        else
            fb create-logical-partition "$name$S" "$size"
        fi
    fi
    say "flash ${name}$S"
    fb flash "${name}$S" "${IMAGE[$name]}"
done
for name in boot init_boot vendor_boot dtbo; do
    say "flash ${name}$S"
    fb flash "${name}$S" "${IMAGE[$name]}"
done
say "flash vbmeta$S (verity and verification off)"
fb --disable-verity --disable-verification flash "vbmeta$S" "${IMAGE[vbmeta]}"
say "format userdata (ext4)"
fb format:ext4 userdata

say "Done. 'fastboot reboot' starts the new system; the first boot unpacks Arch from eidolon_seed."
