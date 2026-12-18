#!/usr/bin/env bash
# op13-firstboot: first setup of the Arch root, on the phone, by itself.
# Started at every boot (systemd: op13-firstboot.service; busybox init: the
# root's /usr/lib/op13/inittab). Generic: nothing here is about one phone.
#
#   op13-firstboot          the boot service: offline part now, then waits
#                           for a default route and does the online part
#   op13-firstboot --now    the online part now, in the foreground (the PC
#                           script runs this once it shares its internet)
#   op13-firstboot --status done or not, and the last lines of the log
#
# Offline part (no network): pacman keyring and sandbox flag
# (op13-pacman-init --offline). Online part: DNS, mirror, pacman -Syy,
# archlinuxarm-keyring (op13-pacman-init), then the marker
# /var/lib/op13/firstboot.done. Log: /var/log/op13/firstboot.log. In the
# live boot /var is in RAM, so this runs at every live boot; once the root is
# on storage it runs once.
#
# A full -Syu, not -Syy alone: an old root with new package lists breaks the
# next pacman -S (2026-12-18: wpa_supplicant wanted libssl.so.4). In the live
# boot that download happens at every boot (Isaac's choice).
#
# OP13_NET_WAIT: seconds to wait for a route (default 3600).
# busybox init starts this with a short PATH.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}"
set -Euo pipefail

STATE=/var/lib/op13
DONE="$STATE/firstboot.done"
LOGDIR=/var/log/op13
LOG="$LOGDIR/firstboot.log"
# profile: packages added at the first upgrade, one or more per line
PKGS=/usr/lib/op13/firstboot.pkgs
NET_WAIT="${OP13_NET_WAIT:-3600}"
case "$NET_WAIT" in ''|*[!0-9]*) NET_WAIT=3600 ;; esac

mkdir -p "$STATE" "$LOGDIR"
say() {
    echo "[*] op13-firstboot: $*"
    echo "$(date -u +%FT%TZ) $*" >> "$LOG"
    command -v logger >/dev/null && logger -t op13-firstboot -- "$*" 2>/dev/null
    return 0
}
have_route() { ip -4 route show default 2>/dev/null | grep -q .; }

online() {
    if [ -e "$DONE" ]; then say "already done ($(cat "$DONE"))"; return 0; fi
    say "online part: op13-pacman-init"
    if ! op13-pacman-init 2>&1 | tee -a "$LOG"; then
        say "op13-pacman-init failed; see $LOG"
        return 1
    fi
    pkgs="$(grep -v '^#' "$PKGS" 2>/dev/null | tr -s ' \n' ' ')"
    say "pacman -Syu ${pkgs:+with $pkgs}"
    # shellcheck disable=SC2086
    pacman -Syu --needed --noconfirm $pkgs 2>&1 | tee -a "$LOG"
    if [ "${PIPESTATUS[0]}" != 0 ]; then
        say "pacman -Syu failed; see $LOG"
        return 1
    fi
    # The live root lives in RAM: the downloaded packages only take room.
    [ -e /etc/op13-live ] && rm -f /var/cache/pacman/pkg/*.pkg.tar.*
    start_nm
    date -u +%FT%TZ > "$DONE"
    say "done: system up to date, pacman ready"
    return 0
}
# Under busybox init op13-netd starts NetworkManager by itself once it is
# there; under systemd it is a unit to enable.
start_nm() {
    [ -x /usr/bin/NetworkManager ] || return 0
    if [ "$(cat /proc/1/comm 2>/dev/null)" = systemd ]; then
        systemctl daemon-reload
        systemctl enable --now NetworkManager.service 2>&1 | tee -a "$LOG"
    fi
    say "NetworkManager installed: op13-wifi lists networks, op13-wifi NAME connects"
}

case "${1:-}" in
    --status)
        if [ -e "$DONE" ]; then echo "op13-firstboot: done $(cat "$DONE")"; else echo "op13-firstboot: not done"; fi
        tail -n 8 "$LOG" 2>/dev/null
        exit 0 ;;
    --now)
        have_route || { say "no default route: share the PC's internet first"; exit 1; }
        online; exit $? ;;
    "") ;;
    *) echo "usage: op13-firstboot [--now|--status]" >&2; exit 2 ;;
esac

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
say "boot: offline part"
op13-pacman-init --offline 2>&1 | tee -a "$LOG" || say "offline part failed"
waited=0
until [ -e "$DONE" ]; do
    if have_route; then
        online && break
        sleep 60; waited=$((waited + 60))
    else
        sleep 10; waited=$((waited + 10))
    fi
    if [ "$waited" -ge "$NET_WAIT" ]; then
        say "no network after $NET_WAIT s; run op13-firstboot --now once there is"
        break
    fi
done
exit 0
