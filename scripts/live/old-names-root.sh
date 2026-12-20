#!/usr/bin/env bash
# eidolon-rename: keep (tools/eidolon-rename.py leaves this file alone)
#
# Transition from the op13 names to eidolon (2026-12-20): inside the phone's
# root, the old command and file names point at the new ones, so
# op13-doctor, /etc/op13-release and the like still work. Called by
# make_live_rootfs.sh with the root folder. Remove with scripts/lib/old-names.sh.
set -Eeuo pipefail
root="$1"
for f in "$root"/usr/local/bin/eidolon-*; do
    [ -e "$f" ] || continue
    n="${f##*/}"
    ln -sfn "$n" "$root/usr/local/bin/op13-${n#eidolon-}"
done
ln -sfn eidolon-release "$root/etc/op13-release"
mkdir -p "$root/etc/eidolon"
ln -sfn eidolon "$root/etc/op13"
mkdir -p "$root/var/log/eidolon"
ln -sfn eidolon "$root/var/log/op13"
