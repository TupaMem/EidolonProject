#!/usr/bin/env bash
# eidolon-firstboot: first setup of the Arch root, on the phone, by itself.
# Started at every boot (systemd: eidolon-firstboot.service; busybox init: the
# root's /usr/lib/eidolon/inittab). Generic: nothing here is about one phone.
#
#   eidolon-firstboot          the boot service: offline part now, then waits
#                           for a default route and does the online part
#   eidolon-firstboot --now    the online part now, in the foreground (the PC
#                           script runs this once it shares its internet)
#   eidolon-firstboot --status done or not, and the last lines of the log
#
# Offline part (no network): pacman keyring and sandbox flag
# (eidolon-pacman-init --offline). Online part: DNS, mirror, pacman -Syy,
# archlinuxarm-keyring (eidolon-pacman-init), then the marker
# /var/lib/eidolon/firstboot.done. Log: /var/log/eidolon/firstboot.log. In the
# live boot /var is in RAM, so this runs at every live boot; once the root is
# on storage it runs once.
#
# A full -Syu, not -Syy alone: an old root with new package lists breaks the
# next pacman -S (2026-12-18: wpa_supplicant wanted libssl.so.4). In the live
# boot that download happens at every boot (Isaac's choice).
#
# With the on-screen installer (/usr/lib/eidolon/installer.on) the boot service
# does only the offline part: the online part waits for the installer
# (eidolon-installer install), which runs --now with the chosen package sets.
#
# EIDOLON_NET_WAIT: seconds to wait for a route (default 3600).
# EIDOLON_SKIP_INIT=1: --now without eidolon-pacman-init (the installer ran it).
# EIDOLON_EXTRA_PKGS: more packages for this -Syu (the installer's sets).
# busybox init starts this with a short PATH.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}"
set -Euo pipefail

STATE=/var/lib/eidolon
DONE="$STATE/firstboot.done"
LOGDIR=/var/log/eidolon
LOG="$LOGDIR/firstboot.log"
# profile: packages added at the first upgrade, one or more per line
PKGS=/usr/lib/eidolon/firstboot.pkgs
NET_WAIT="${EIDOLON_NET_WAIT:-3600}"
case "$NET_WAIT" in ''|*[!0-9]*) NET_WAIT=3600 ;; esac
PACMAN_TRIES="${EIDOLON_PACMAN_TRIES:-4}"
case "$PACMAN_TRIES" in ''|*[!0-9]*|0) PACMAN_TRIES=4 ;; esac

mkdir -p "$STATE" "$LOGDIR"
say() {
    echo "[*] eidolon-firstboot: $*"
    echo "$(date -u +%FT%TZ) $*" >> "$LOG"
    command -v logger >/dev/null && logger -t eidolon-firstboot -- "$*" 2>/dev/null
    return 0
}
have_route() { ip -4 route show default 2>/dev/null | grep -q .; }

online() {
    if [ -e "$DONE" ] && [ -z "${EIDOLON_EXTRA_PKGS:-}" ]; then say "already done ($(cat "$DONE"))"; return 0; fi
    t_online="$(date +%s)"
    if [ "${EIDOLON_SKIP_INIT:-0}" != 1 ]; then
        say "online part: eidolon-pacman-init"
        t_stage="$(date +%s)"
        if ! eidolon-pacman-init 2>&1 | tee -a "$LOG"; then
            say "eidolon-pacman-init failed; see $LOG"
            say "stage eidolon-pacman-init: $(( $(date +%s) - t_stage ))s"
            return 1
        fi
        say "stage eidolon-pacman-init: $(( $(date +%s) - t_stage ))s"
    fi
    pkgs="$(grep -v '^#' "$PKGS" 2>/dev/null | tr -s ' \n' ' ')"
    extra="${EIDOLON_EXTRA_PKGS:-}"
    case "$extra" in *[!a-z0-9@._+\ -]*) say "bad package names in EIDOLON_EXTRA_PKGS"; return 1 ;; esac
    pkgs="$pkgs $extra"
    say "pacman -Syu ${pkgs:+with $pkgs}"
    t_stage="$(date +%s)"
    attempt=1
    while :; do
        # shellcheck disable=SC2086
        if pacman -Syu --needed --noconfirm $pkgs 2>&1 | tee -a "$LOG"; then
            break
        fi
        if [ "$attempt" -ge "$PACMAN_TRIES" ]; then
            say "pacman -Syu failed after $attempt try(s); see $LOG"
            say "stage pacman -Syu: $(( $(date +%s) - t_stage ))s"
            return 1
        fi
        say "pacman -Syu failed (try $attempt of $PACMAN_TRIES); trying again"
        attempt=$((attempt + 1))
        sleep 5
    done
    say "stage pacman -Syu: $(( $(date +%s) - t_stage ))s"
    # The live root lives in RAM: the downloaded packages only take room.
    [ -e /etc/eidolon-live ] && rm -f /var/cache/pacman/pkg/*.pkg.tar.*
    say "stage online: $(( $(date +%s) - t_online ))s"
    start_nm
    date -u +%FT%TZ > "$DONE"
    say "done: system up to date, pacman ready"
    return 0
}
# Under busybox init eidolon-netd starts NetworkManager by itself once it is
# there; under systemd it is a unit to enable.
start_nm() {
    [ -x /usr/bin/NetworkManager ] || return 0
    if [ "$(cat /proc/1/comm 2>/dev/null)" = systemd ]; then
        systemctl daemon-reload
        systemctl enable --now NetworkManager.service 2>&1 | tee -a "$LOG"
    fi
    say "NetworkManager installed: eidolon-wifi lists networks, eidolon-wifi NAME connects"
}

case "${1:-}" in
    --status)
        if [ -e "$DONE" ]; then echo "eidolon-firstboot: done $(cat "$DONE")"; else echo "eidolon-firstboot: not done"; fi
        tail -n 8 "$LOG" 2>/dev/null
        exit 0 ;;
    --now)
        have_route || { say "no default route: share the PC's internet first"; exit 1; }
        online; exit $? ;;
    "") ;;
    *) echo "usage: eidolon-firstboot [--now|--status]" >&2; exit 2 ;;
esac

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 1; }
say "boot: offline part"
eidolon-pacman-init --offline 2>&1 | tee -a "$LOG" || say "offline part failed"
if [ -e /usr/lib/eidolon/installer.on ]; then
    say "the online part waits for the installer (screen, or eidolon-installer install)"
    exit 0
fi
waited=0
until [ -e "$DONE" ]; do
    if have_route; then
        online && break
        sleep 60; waited=$((waited + 60))
    else
        sleep 10; waited=$((waited + 10))
    fi
    if [ "$waited" -ge "$NET_WAIT" ]; then
        say "no network after $NET_WAIT s; run eidolon-firstboot --now once there is"
        break
    fi
done
exit 0
