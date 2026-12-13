#!/usr/bin/env bash
# Serve the test root image to the phone over the USB cable, on your PC.
#
#   bash scripts/host/serve_rootfs.sh op13-root.img
#
# Start it before or after `fastboot boot`. When the test kernel is up, the
# phone appears as a USB network adapter and gives the PC 172.16.42.2 by
# DHCP; this script waits for that address, then runs qemu-nbd bound to it
# only, so the image is never offered on any other network. Ctrl+C stops it.
# Do not mount or open the image on the PC while the phone uses it.
set -Eeuo pipefail

IMG="${1:-}"
PC_ADDR=172.16.42.2
PORT="${NBD_PORT:-10809}"
EXPORT_NAME=op13root

die() {
    echo "[!] $*" >&2
    exit 1
}

[ -n "$IMG" ] || die "Usage: serve_rootfs.sh <root image>"
[ -f "$IMG" ] || die "Image not found: $IMG"
command -v qemu-nbd >/dev/null || die "Missing qemu-nbd (package qemu-utils, qemu-img or qemu-base)."
command -v ip >/dev/null || die "Missing ip (iproute2)."
if command -v findmnt >/dev/null && findmnt -rn -o SOURCE | grep -qF -- "$(readlink -f "$IMG")"; then
    die "$IMG is mounted on this PC; unmount it first."
fi

have_addr() {
    ip -4 -o addr show | grep -q " inet $PC_ADDR/"
}

echo "[*] Waiting for the phone's USB network ($PC_ADDR on this PC)."
waited=0
until have_addr; do
    if [ $((waited % 30)) -eq 0 ]; then
        candidates="$(ip -o link show | awk -F': ' '{print $2}' | grep -E '^(usb|enx|enp.*u)' || true)"
        echo "    Not yet. If the phone's adapter is up but has no address, set it by hand:"
        echo "      sudo ip addr add $PC_ADDR/24 dev <adapter>"
        [ -z "$candidates" ] || echo "    USB network adapters seen: $(echo "$candidates" | tr '\n' ' ')"
    fi
    sleep 2
    waited=$((waited + 2))
done
echo "[+] $PC_ADDR is up. Serving $IMG as '$EXPORT_NAME' on $PC_ADDR:$PORT."
exec qemu-nbd --persistent --shared=1 --format=raw --cache=writeback \
    --bind="$PC_ADDR" --port="$PORT" --export-name="$EXPORT_NAME" "$IMG"
