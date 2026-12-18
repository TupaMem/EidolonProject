#!/usr/bin/env bash
# op13-pacman-init: makes pacman usable on the phone, run as root. The PC
# script runs it by itself once it shares the PC's internet; it can also be
# run by hand, and running it again is harmless. In the live boot all of it
# stays in RAM.
#
#   1. DNS: /etc/resolv.conf gets public servers if names do not resolve.
#   2. Mirror: if the geo name mirror.archlinuxarm.org does not resolve (seen
#      through a VPN on the PC, 2026-12-17), the first regional mirror that
#      does goes to the top of /etc/pacman.d/mirrorlist. OP13_MIRRORS sets
#      the order to try (default: tw de3 de sg au, then the file's own list).
#   3. Keyring: pacman-key --init and --populate archlinuxarm, once.
#   4. Sandbox: DisableSandbox in pacman.conf when the kernel has no Landlock
#      (pacman 7 cannot download otherwise).
#   5. pacman -Syy, then a fresh archlinuxarm-keyring.
# 3 and 4 run first, since they need no network.
#
#   op13-pacman-init            all five
#   op13-pacman-init --offline  only 3 and 4, which need no network (op13-firstboot
#                               runs this at boot, before the PC shares its internet)
#
# One run at a time (a lock in /run): op13-firstboot and the PC script may
# both ask.
set -Eeuo pipefail

OFFLINE=0
case "${1:-}" in
    --offline) OFFLINE=1 ;;
    "") ;;
    *) echo "usage: op13-pacman-init [--offline]" >&2; exit 2 ;;
esac

say() { echo "[*] op13-pacman-init: $*"; }
die() { echo "[!] op13-pacman-init: $*" >&2; exit 1; }
[ "$(id -u)" = 0 ] || die "run as root"
command -v pacman >/dev/null || die "no pacman here"
if [ -z "${OP13_PACMAN_INIT_LOCKED:-}" ] && command -v flock >/dev/null; then
    mkdir -p /run/lock
    OP13_PACMAN_INIT_LOCKED=1 exec flock -w 900 /run/lock/op13-pacman-init "$0" "$@"
fi

resolves() { getent hosts "$1" >/dev/null 2>&1; }

# 0. Clock: the phone starts in 1970 and stage 2 sets the root's build time
# as a floor; gpg refuses keys that look made in the future. Here only the
# same floor (the online part sets the real time).
clock_floor() {
    b="$(sed -n 's/^OP13_ROOT_BUILT=\(.*\)$/\1/p' /usr/lib/op13/release.build 2>/dev/null)"
    [ -n "$b" ] || return 0
    w="$(date -u -d "$b" +%s 2>/dev/null)" || return 0
    if [ "$(date -u +%s)" -lt "$w" ]; then
        date -u -s "@$w" >/dev/null && say "clock was before this root was built; set to $b"
    fi
}
clock_floor

# 3. Keyring. A marker says it was populated: a run that failed half way
# (2026-12-18: the clock in 1970, no /dev/fd) leaves a keyring with only the
# master key, and that must not count as done.
KR=/etc/pacman.d/gnupg
if [ ! -e "$KR/.op13-populated" ]; then
    say "pacman keyring (takes a few seconds)"
    [ -d /dev/fd ] || ln -s /proc/self/fd /dev/fd 2>/dev/null || true
    if [ -s "$KR/pubring.gpg" ] || [ -s "$KR/pubring.kbx" ]; then
        if [ -e "$KR/.op13-failed" ]; then  # half made: start again
            rm -rf "$KR"
            pacman-key --init >/dev/null
        fi
    else
        pacman-key --init >/dev/null
    fi
    if pacman-key --populate archlinuxarm >/dev/null; then
        rm -f "$KR/.op13-failed"; : > "$KR/.op13-populated"
    else
        : > "$KR/.op13-failed"
        die "pacman-key --populate failed (clock now $(date -u +%FT%TZ))"
    fi
fi

# 4. Sandbox.
if pacman --help 2>&1 | grep -q -- --disable-sandbox &&
        ! grep -qw landlock /sys/kernel/security/lsm 2>/dev/null &&
        ! grep -q '^DisableSandbox' /etc/pacman.conf; then
    sed -i '/^\[options\]/a DisableSandbox' /etc/pacman.conf
    say "no Landlock in this kernel: DisableSandbox in pacman.conf"
fi

[ "$OFFLINE" = 0 ] || { say "keyring and sandbox ready (offline part)"; exit 0; }

# 1. DNS.
if ! resolves archlinux.org; then
    say "no DNS; writing public servers to /etc/resolv.conf"
    rm -f /etc/resolv.conf
    printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > /etc/resolv.conf
    resolves archlinux.org || die "still no DNS: share the PC's internet first (op13-live-arch.sh asks)"
fi

# 2. Mirror.
ML=/etc/pacman.d/mirrorlist
GEO=mirror.archlinuxarm.org
if resolves "$GEO"; then
    say "mirror: $GEO"
else
    pick=""
    cands="${OP13_MIRRORS:-tw de3 de sg au}"
    file_hosts="$(sed -n 's|^[# ]*Server *= *https\?://\([a-z0-9.-]*\.mirror\.archlinuxarm\.org\)/.*|\1|p' "$ML" 2>/dev/null | sort -u)"
    for h in $(for c in $cands; do echo "$c.$GEO"; done) $file_hosts; do
        case "$h" in *[!a-z0-9.-]*|'') continue ;; esac
        if resolves "$h"; then pick="$h"; break; fi
    done
    [ -n "$pick" ] || die "neither $GEO nor a regional mirror resolves"
    if ! grep -q "^Server = http://$pick/" "$ML" 2>/dev/null; then
        tmp="$(mktemp)"
        { echo "# op13-pacman-init: $GEO did not resolve here"
          echo "Server = http://$pick/\$arch/\$repo"
          cat "$ML" 2>/dev/null; } > "$tmp"
        install -m 0644 "$tmp" "$ML"; rm -f "$tmp"
    fi
    say "mirror: $pick ($GEO does not resolve)"
fi

# 0, online: the real time from an HTTPS answer's Date header (no NTP
# client in this root), when it is more than a minute off.
net_time() {
    command -v curl >/dev/null || return 0
    d="$(curl -fsSI --max-time 10 https://archlinux.org/ 2>/dev/null | tr -d '\r' | sed -n 's/^[Dd]ate: *//p' | head -1)"
    [ -n "$d" ] || { say "clock: no Date from the network; kept $(date -u +%FT%TZ)"; return 0; }
    t="$(date -u -d "$d" +%s 2>/dev/null)" || return 0
    now="$(date -u +%s)"
    if [ $((t - now)) -gt 60 ] || [ $((now - t)) -gt 60 ]; then
        date -u -s "@$t" >/dev/null && say "clock set from the network: $(date -u +%FT%TZ)"
    fi
}
net_time

# 5. Package lists and a current keyring.
say "pacman -Syy"
pacman -Syy --noconfirm >/dev/null
pacman -S --needed --noconfirm archlinuxarm-keyring >/dev/null
say "pacman is ready (try: pacman -S evtest)"
