#!/system/bin/sh
# Read-only firmware check for the full-OS installer (runs in recovery, as root).
#
#   sh firmware_check.sh firmware-reference.txt [--strict]
#
# firmware-reference.txt comes from scripts/lineage/lineage_extract.py: the
# name, size, SHA-256 and version string of every low-level firmware
# partition (modem, DSP, bootloader, ...) in the LineageOS build this package
# was made from. The installer never writes those partitions; this check only
# reads the phone's copies and says whether they are the ones that LineageOS
# build was made with. A difference is a warning: the phone keeps its
# firmware either way. LineageOS for dodge expects the Android 16 firmware
# (OxygenOS 16, or ColorOS 16 on the PJZ110); update it the official way (OS update, or LineageOS's own
# firmware steps) before installing if the check says it is older.
#
# It also reads, read-only, the Android version of the installed OS (from
# my_manifest or system, mounted read-only) and the model (androidboot.prjname:
# 23821 is the China PJZ110, 23893 the global models). LineageOS builds its
# firmware list from the global CPH2653 firmware, so on a PJZ110 still on
# ColorOS's own firmware every hash differs even when it is current; there
# the Android version is what counts.
#
# Exit status: 0 = checked (matches or only warnings), 1 = a warning and
# --strict was given, 2 = could not run.
#
# Test hooks: EIDOLON_BLOCK_DIR (default /dev/block/by-name), EIDOLON_SLOT
# (default: the running slot), EIDOLON_PRJNAME, EIDOLON_OS_PROPS (a build.prop file
# to read instead of mounting the installed OS).
set -u

REF="${1:-}"
STRICT=0
[ "${2:-}" = "--strict" ] && STRICT=1
BLOCK_DIR="${EIDOLON_BLOCK_DIR:-/dev/block/by-name}"

say() { echo "firmware check: $*"; }

[ -n "$REF" ] && [ -r "$REF" ] || { say "usage: firmware_check.sh firmware-reference.txt [--strict]"; exit 2; }
[ -d "$BLOCK_DIR" ] || { say "no $BLOCK_DIR"; exit 2; }

slot="${EIDOLON_SLOT:-}"
if [ -z "$slot" ] && command -v getprop >/dev/null 2>&1; then
    slot="$(getprop ro.boot.slot_suffix 2>/dev/null)"
fi
if [ -z "$slot" ] && [ -r /proc/bootconfig ]; then
    slot="$(sed -n 's/^androidboot\.slot_suffix = "\(_[ab]\)"$/\1/p' /proc/bootconfig)"
fi
case "$slot" in _a|_b|'') ;; *) say "unexpected slot suffix '$slot'"; exit 2 ;; esac

bootconfig_value() {
    [ -r /proc/bootconfig ] || return 0
    sed -n "s/^androidboot\.$1 = \"\([^\"]*\)\"$/\1/p" /proc/bootconfig | head -n 1
}

prjname="${EIDOLON_PRJNAME:-}"
if [ -z "$prjname" ] && command -v getprop >/dev/null 2>&1; then
    prjname="$(getprop ro.boot.prjname 2>/dev/null)"
fi
[ -n "$prjname" ] || prjname="$(bootconfig_value prjname)"
case "$prjname" in
    23821) model="PJZ110 (China)" ;;
    23893) model="global (CPH2649/CPH2653/CPH2655)" ;;
    '') model="unknown" ;;
    *) model="unknown (project $prjname)" ;;
esac

# Android version and build of the installed OS, read-only.
prop() { sed -n "s/^$1=//p" "$2" 2>/dev/null | head -n 1; }
read_os_props() {
    if [ -n "${EIDOLON_OS_PROPS:-}" ]; then
        cat "$EIDOLON_OS_PROPS"
        return 0
    fi
    mnt="/tmp/eidolon-fwcheck-mnt"
    for part in my_manifest system; do
        dev="/dev/block/mapper/$part$slot"
        [ -e "$dev" ] || continue
        mkdir -p "$mnt" || return 0
        if mount -t erofs -o ro "$dev" "$mnt" 2>/dev/null ||
           mount -t ext4 -o ro,noload "$dev" "$mnt" 2>/dev/null; then
            cat "$mnt/build.prop" "$mnt/system/build.prop" 2>/dev/null
            umount "$mnt" 2>/dev/null
        fi
        rmdir "$mnt" 2>/dev/null
    done
}
props="/tmp/eidolon-fwcheck-props.$$"
read_os_props > "$props" 2>/dev/null
os_android="$(prop ro.build.version.release "$props")"
os_build="$(prop ro.build.display.full_id "$props")"
[ -n "$os_build" ] || os_build="$(prop ro.build.display.id "$props")"
# A custom ROM (LineageOS, EvolutionX, ...) carries its own version, which
# says nothing about how old the firmware underneath is.
custom=""
if grep -qE '^ro\.(lineage|evolution|modversion|crdroid)' "$props" 2>/dev/null; then
    custom=1
fi
rm -f "$props"
say "model: $model; installed OS: Android ${os_android:-unknown}${os_build:+, $os_build}${custom:+ (custom ROM)}"

build="$(sed -n 's/^# Low-level firmware in \(.*\)\.$/\1/p' "$REF" | head -n 1)"
say "comparing with the firmware of ${build:-the LineageOS build} (slot ${slot:-none}); reading only"

version_of() {
    # $1 device, $2 size: first QC_IMAGE_VERSION_STRING, or -.
    v="$(head -c "$2" "$1" 2>/dev/null | tr -c '\041-\176' '\n' |
        grep 'QC_IMAGE_VERSION_STRING=' | head -n 1 | sed 's/.*QC_IMAGE_VERSION_STRING=//')"
    echo "${v:--}"
}

same=0; differ=0; missing=0
while read -r name size sha ref_ver; do
    case "$name" in ''|'#'*) continue ;; esac
    case "$name" in *[!A-Za-z0-9_]*) say "skipping odd name '$name'"; continue ;; esac
    case "$size" in ''|*[!0-9]*) say "skipping $name: bad size"; continue ;; esac
    dev=""
    for cand in "$BLOCK_DIR/$name$slot" "$BLOCK_DIR/$name"; do
        if [ -e "$cand" ]; then dev="$cand"; break; fi
    done
    if [ -z "$dev" ]; then
        missing=$((missing + 1))
        say "  $name: not on this phone"
        continue
    fi
    got="$(head -c "$size" "$dev" 2>/dev/null | sha256sum | cut -d' ' -f1)"
    if [ "$got" = "$sha" ]; then
        same=$((same + 1))
        continue
    fi
    differ=$((differ + 1))
    if [ "${ref_ver:--}" != "-" ]; then
        say "  $name: differs; phone has $(version_of "$dev" "$size"), LineageOS was made with $ref_ver"
    else
        say "  $name: differs"
    fi
done < "$REF"

say "same: $same, different: $differ, not present: $missing"
warn=0
case "$custom:$os_android" in
    1:*) say "a custom ROM is installed, so its Android version does not date the firmware; go by the partitions below" ;;
    :16|:16.*) ;;
    :) say "could not read the installed Android version" ;;
    *)
        warn=1
        say "WARNING: the installed OS is Android $os_android; this LineageOS build expects the Android 16 firmware."
        say "Do not downgrade without checking anti-rollback first."
        ;;
esac
if [ "$differ" -eq 0 ]; then
    say "the phone's firmware is the one this LineageOS build was made with"
elif [ "$prjname" = 23821 ] && [ -z "$custom" ]; then
    say "NOTE: on a PJZ110 with ColorOS's own firmware every partition differs from LineageOS's"
    say "list (taken from the global CPH2653 firmware), even when it is current. Nothing is changed."
    say "This combination (LineageOS vendor parts on ColorOS firmware) is untested."
else
    warn=1
    say "WARNING: the phone's firmware is not the one this LineageOS build was made with."
    say "Nothing is changed. If it is older, update it to the Android 16 firmware the official"
    say "way before installing; the kernel and vendor parts may not work otherwise."
fi
[ "$STRICT" -eq 1 ] && [ "$warn" -eq 1 ] && exit 1
exit 0
