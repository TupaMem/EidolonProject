#!/usr/bin/env bash
# Serve the live root image to the phone over the USB cable, on your PC.
#
#   bash scripts/live/serve_live.sh eidolon-live-root.erofs
#
# Start it before or after `fastboot boot`. When the live boot is up, the
# phone appears as a USB network adapter and gives the PC 172.16.42.2 by
# DHCP; this script waits for that address, then serves only this one file
# over HTTP bound to that address, so it is never offered on any other
# network. The phone checks the file's SHA-256 before it uses it, downloads
# it into RAM, and never writes it anywhere. Ctrl+C stops it.
set -Eeuo pipefail

IMG="${1:-}"
PC_ADDR=172.16.42.2
PORT="${HTTP_PORT:-8000}"
die() {
    echo "[!] $*" >&2
    exit 1
}
[ -n "$IMG" ] || die "Usage: serve_live.sh <eidolon-live-root.erofs>"
[ -f "$IMG" ] || die "Image not found: $IMG"
command -v python3 >/dev/null || die "Missing python3."
command -v ip >/dev/null || die "Missing ip (iproute2)."

# The phone asks for this port (it is packed into the boot image), so it has
# to be free here; something else listening on it would answer instead.
port_busy() {
    ss -Hltn "sport = :$PORT" 2>/dev/null | awk '{print $4}' |
        grep -Eq "^(0\.0\.0\.0|\*|\[::\]|$PC_ADDR):$PORT\$"
}
if command -v ss >/dev/null && port_busy; then
    echo "[!] Port $PORT is already in use on this PC:" >&2
    ss -ltnp "sport = :$PORT" >&2 2>/dev/null || true
    die "Stop that program first (an earlier serve_live.sh?), then start again."
fi

DIR="$(mktemp -d)"
trap 'rm -rf -- "$DIR"' EXIT
ln -s "$(readlink -f "$IMG")" "$DIR/eidolon-live-root.erofs"
echo "[*] sha256 $(sha256sum "$IMG" | cut -d' ' -f1); it must match the one you patched in."

have_addr() { ip -4 -o addr show | grep -q " inet $PC_ADDR/"; }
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
echo "[+] $PC_ADDR is up. Serving on http://$PC_ADDR:$PORT/eidolon-live-root.erofs"
echo "    When the phone is ready: ssh root@172.16.42.1"
PYTHONUNBUFFERED=1 python3 -u -m http.server --bind "$PC_ADDR" --directory "$DIR" "$PORT"
