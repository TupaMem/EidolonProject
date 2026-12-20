#!/usr/bin/env bash
# eidolon-wifi: Wi-Fi through NetworkManager, so anything that speaks to
# NetworkManager (nmcli, nmtui, a desktop's network menu) sees the same
# connections. A thin wrapper over nmcli:
#
#   eidolon-wifi             the networks in range
#   eidolon-wifi NAME        connect; the password is asked here, on the phone
#   eidolon-wifi --status    the Wi-Fi device and its connection
#   eidolon-wifi --off       disconnect
#
# NetworkManager keeps the password with the connection, as it always does
# (/etc/NetworkManager/system-connections; in the live boot that is RAM).
# Wi-Fi on this phone needs its MAC from the modem: eidolon-modem-start first.
set -u
# profile: the Wi-Fi interface
WIFI_IF="${EIDOLON_WIFI_IF:-wlan0}"

die() { echo "[!] eidolon-wifi: $*" >&2; exit 1; }
command -v nmcli >/dev/null || die "no NetworkManager yet (eidolon-firstboot installs it once there is internet: eidolon-firstboot --status)"
nmcli -t -f RUNNING general 2>/dev/null | grep -q running || die "NetworkManager is not running"
[ -d "/sys/class/net/$WIFI_IF" ] || die "no $WIFI_IF (its MAC comes from the modem: eidolon-modem-start)"

case "${1:-}" in
    "") nmcli device wifi rescan ifname "$WIFI_IF" 2>/dev/null; sleep 2
        nmcli -f IN-USE,SSID,SIGNAL,SECURITY device wifi list ifname "$WIFI_IF" ;;
    --status) nmcli -f GENERAL.STATE,GENERAL.CONNECTION,IP4.ADDRESS,IP4.GATEWAY device show "$WIFI_IF" ;;
    --off) nmcli device disconnect "$WIFI_IF" ;;
    -*) echo "usage: eidolon-wifi [NAME|--status|--off]" >&2; exit 2 ;;
    *) nmcli --ask device wifi connect "$1" ifname "$WIFI_IF" ;;
esac
