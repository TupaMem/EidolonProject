#!/usr/bin/env bash
# The container's Android from the official LineageOS build for dodge, so that
# nothing of it comes from what the phone happens to have installed:
#
#   bash scripts/host/eidolon-android-images.sh LINEAGE_ZIP OUT
#
# OUT gets system, system_ext, product, vendor and odm as .img files (erofs)
# and the Bluetooth chip's firmware (bluetooth.img, FAT, as it is), for EIDOLON_ANDROID_IMAGES. Needs fakeroot, erofs-utils and e2fsprogs.
set -euo pipefail
[ $# = 2 ] || { echo "usage: $0 LINEAGE_ZIP OUT" >&2; exit 1; }
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ZIP="$1"; OUT="$2"; W="$OUT.part"
for t in fakeroot mkfs.erofs fsck.erofs debugfs; do command -v "$t" >/dev/null || { echo "[!] needs $t" >&2; exit 1; }; done
rm -rf -- "$W"; mkdir -p "$W/raw"
PYTHONDONTWRITEBYTECODE=1 python3 - "$HERE/scripts/lineage" "$ZIP" "$W/raw" <<"PY"
import pathlib, sys, zipfile
sys.path.insert(0, sys.argv[1])
import lineage_extract as L
zip_path, out = pathlib.Path(sys.argv[2]), pathlib.Path(sys.argv[3])
with zipfile.ZipFile(zip_path) as zf:
    L.ota_metadata(zf, zip_path.name)  # stops on a build for another phone
    with zf.open("payload.bin") as fh:
        payload = L.Payload(fh)
        for name in ("system", "system_ext", "product", "vendor", "odm"):
            payload.extract(name, out / f"{name}.img")
            print(f"[+] {name}")
        if "bluetooth" in payload.partitions:
            payload.extract("bluetooth", out / "bluetooth.img")
            print("[+] bluetooth")
PY
# ext4 images are unpacked and packed again compressed, to fit the RAM of a
# live boot. fakeroot keeps Android's owners.
# shortcut: xattrs (a few file capabilities) are lost, keep the ext4 image if a
# service needs one. odm goes without the camera's photo models (2 GB), put
# them back when the camera is bridged.
fakeroot sh -euc '
    cd "$1"
    for p in system system_ext product odm; do
        mkdir "$p"
        case "$p" in
            odm) fsck.erofs --extract="$p" "raw/$p.img" >/dev/null
                 rm -rf odm/etc/camera odm/lib64/camera odm/lib64/aiframe \
                        odm/lib64/libarcsoft* odm/lib64/libAnc* odm/lib64/libcvface* ;;
            *) debugfs -R "rdump / $p" "raw/$p.img" >/dev/null 2>&1
                [ -n "$(ls -A "$p")" ] || { echo "[!] nothing came out of $p.img" >&2; exit 1; } ;;
        esac
        # What trim.list leaves out. The system image is Android root itself.
        while read -r t; do
            case "$t" in "$p"/*) ;; *) continue ;; esac
            case "$t" in *..*) continue ;; esac
            [ "$p" != system ] || t="system/$t"
            rm -rf -- $t
        done < "$2"
        mkfs.erofs --quiet -zlz4hc "$p.img" "$p"
        rm -rf "$p" "raw/$p.img"
    done
    mv raw/*.img . && rmdir raw
    sha256sum ./*.img > SHA256SUMS
' sh "$W" "$HERE/packages/eidolon-android/trim.list"
rm -rf -- "$OUT"; mv -- "$W" "$OUT"
du -sh "$OUT"
