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
# OP13_NET_WAIT: seconds to wait for a route (default 3600).
set -Euo pipefail

STATE=/var/lib/op13
DONE="$STATE/firstboot.done"
LOGDIR=/var/log/op13
LOG="$LOGDIR/firstboot.log"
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
    if op13-pacman-init 2>&1 | tee -a "$LOG"; then
        date -u +%FT%TZ > "$DONE"
        say "done: pacman is ready"
        return 0
    fi
    say "op13-pacman-init failed; see $LOG"
    return 1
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
