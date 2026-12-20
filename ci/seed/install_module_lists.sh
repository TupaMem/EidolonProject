#!/usr/bin/env bash
# Put LineageOS's module load lists into the Arch root for eidolon-load-modules:
#   ROOT/usr/lib/eidolon/modules/<set>.load|.blocklist|.options
#   ROOT/usr/lib/modprobe.d/eidolon-<set>.conf  (options, and blocklist as
#                                             "blacklist" so udev skips them)
# LISTS is lineage_extract.py's OUT/modules (vendor_boot, system_dlkm,
# vendor_dlkm). Only file names and options are copied, never a module.
# With KERNEL_RELEASE set, every listed module must exist in
# ROOT/usr/lib/modules/KERNEL_RELEASE, or the build stops.
#
#   ROOT=/seed/root LISTS=/lineage/modules [KERNEL_RELEASE=6.6...] \
#   bash ci/seed/install_module_lists.sh
set -Eeuo pipefail

ROOT="${ROOT:?Set ROOT}"
LISTS="${LISTS:?Set LISTS}"
KERNEL_RELEASE="${KERNEL_RELEASE:-}"
die() { echo "[!] $*" >&2; exit 1; }

dest="$ROOT/usr/lib/eidolon/modules"
conf="$ROOT/usr/lib/modprobe.d"
install -d "$dest" "$conf"
have=""
if [ -n "$KERNEL_RELEASE" ]; then
    [ -d "$ROOT/usr/lib/modules/$KERNEL_RELEASE" ] || die "No modules for $KERNEL_RELEASE in the root."
    have="$(find "$ROOT/usr/lib/modules/$KERNEL_RELEASE" -name '*.ko*' -printf '%f\n' \
        | sed -E 's/\.ko(\.(xz|zst|gz))?$//' | sort -u)"
fi

total=0
missing=0
for set in vendor_boot system_dlkm vendor_dlkm; do
    src="$LISTS/$set"
    [ -f "$src/modules.load" ] || die "$src/modules.load is missing."
    sed -e 's/[[:space:]]*$//' -e '/^$/d' -e 's#.*/##' "$src/modules.load" > "$dest/$set.load"
    n="$(grep -c . "$dest/$set.load" || true)"
    total=$((total + n))
    : > "$conf/eidolon-$set.conf"
    if [ -f "$src/modules.blocklist" ]; then
        cp "$src/modules.blocklist" "$dest/$set.blocklist"
        sed -nE 's/^[[:space:]]*(blocklist|blacklist)[[:space:]]+([^[:space:]]+).*/blacklist \2/p' \
            "$src/modules.blocklist" >> "$conf/eidolon-$set.conf"
    fi
    if [ -f "$src/modules.options" ]; then
        cp "$src/modules.options" "$dest/$set.options"
        grep -E '^[[:space:]]*options[[:space:]]' "$src/modules.options" >> "$conf/eidolon-$set.conf" || true
    fi
    if [ -n "$KERNEL_RELEASE" ]; then
        while read -r ko; do
            name="${ko%.ko}"
            printf '%s\n' "$have" | grep -qxF "$name" && continue
            echo "[!] $set lists $ko, which the rebuilt kernel does not have" >&2
            missing=$((missing + 1))
        done < "$dest/$set.load"
    fi
    echo "[+] $set: $n modules listed"
done
[ "$missing" = 0 ] || die "$missing listed modules are missing from the kernel build."
echo "[+] module lists: $total entries in $dest"
