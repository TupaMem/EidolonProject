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
# firmware either way. LineageOS for dodge expects the Android 16 OxygenOS
# firmware; update it the official way (OxygenOS update, or LineageOS's own
# firmware steps) before installing if the check says it is older.
#
# Exit status: 0 = checked (matches or only warnings), 1 = differs and
# --strict was given, 2 = could not run.
#
# Test hooks: OP13_BLOCK_DIR (default /dev/block/by-name), OP13_SLOT
# (default: the running slot).
set -u

REF="${1:-}"
STRICT=0
[ "${2:-}" = "--strict" ] && STRICT=1
BLOCK_DIR="${OP13_BLOCK_DIR:-/dev/block/by-name}"

say() { echo "firmware check: $*"; }

[ -n "$REF" ] && [ -r "$REF" ] || { say "usage: firmware_check.sh firmware-reference.txt [--strict]"; exit 2; }
[ -d "$BLOCK_DIR" ] || { say "no $BLOCK_DIR"; exit 2; }

slot="${OP13_SLOT:-}"
if [ -z "$slot" ] && command -v getprop >/dev/null 2>&1; then
    slot="$(getprop ro.boot.slot_suffix 2>/dev/null)"
fi
if [ -z "$slot" ] && [ -r /proc/bootconfig ]; then
    slot="$(sed -n 's/^androidboot\.slot_suffix = "\(_[ab]\)"$/\1/p' /proc/bootconfig)"
fi
case "$slot" in _a|_b|'') ;; *) say "unexpected slot suffix '$slot'"; exit 2 ;; esac

build="$(sed -n 's/^# Low-level firmware in \(.*\)\.$/\1/p' "$REF" | head -n 1)"
say "comparing with the firmware of ${build:-the LineageOS build} (slot ${slot:-none}); reading only"

version_of() {
    # $1 device, $2 size: first QC_/OEM_IMAGE_VERSION_STRING, or -.
    v="$(head -c "$2" "$1" 2>/dev/null | tr -c '\041-\176' '\n' |
        grep -E '(QC|OEM)_IMAGE_VERSION_STRING=' | head -n 1 | sed 's/.*_IMAGE_VERSION_STRING=//')"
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
if [ "$differ" -eq 0 ]; then
    say "the phone's firmware is the one this LineageOS build was made with"
    exit 0
fi
say "WARNING: the phone's firmware is not the one this LineageOS build was made with."
say "Nothing is changed. If it is older, update it to the Android 16 OxygenOS firmware"
say "the official way before installing; the kernel and vendor parts may not work otherwise."
[ "$STRICT" -eq 1 ] && exit 1
exit 0
