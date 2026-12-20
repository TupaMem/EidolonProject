#!/usr/bin/env bash
# op13-pacman-init: makes pacman usable on the phone, run as root. The PC
# script runs it by itself once it shares the PC's internet; it can also be
# run by hand, and running it again is harmless. In the live boot all of it
# stays in RAM.
#
#   1. DNS: /etc/resolv.conf gets public servers if names do not resolve.
#   2. Mirrors: the regional mirrors that deliver a 128 KiB range from the
#      phone go through a 4 MiB range test; the fastest three go to the top
#      of /etc/pacman.d/mirrorlist, with known fallbacks after them.
#      The geo name is only the fallback: through a VPN on the PC it pointed
#      to va.us and downloads stalled (2026-12-18). OP13_MIRRORS sets the
#      names to try (default: tw de3 de sg au) before the file's own list.
#   3. Keyring: pacman-key --init and --populate archlinuxarm, once.
#   4. Pacman settings: DisableSandbox in pacman.conf when the kernel has no
#      Landlock (pacman 7 cannot download otherwise), and a curl XferCommand
#      that drops a mirror below 128 KiB/s for 10 s (2026-12-19: de4 held a
#      package at 12 KB/s after 110 MB; 2026-12-20: it held a whole package
#      at 87 KB/s, above the old 50 KiB/s limit),
#      and DownloadUser commented out: pacman 7.1 runs a custom XferCommand
#      as that user (alpm), which cannot write the root-owned sync and cache
#      dirs (2026-12-19: every sync failed with Permission denied).
#   5. pacman -Syy, then a fresh archlinuxarm-keyring; each tried a few
#      times, since a shared phone link can stall past pacman's 10 s limit.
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

# Bytes per second of a ranged extra.db transfer, bigger is better. The first
# pass uses 128 KiB to drop dead hosts; the second uses 4 MiB because a
# mirror can burst a small range and then throttle packages (2026-12-20).
probe_mirror() {
    local h="$1" range="${2:-0-131071}" secs="${3:-6}"
    command -v curl >/dev/null || return 1
    timeout $((secs + 2)) curl -fsSL --connect-timeout 4 --max-time "$secs" \
        -r "$range" -o /dev/null -w '%{speed_download}' \
        "http://$h/aarch64/extra/extra.db" 2>/dev/null |
        awk '{ if ($1 > 0) printf "%.0f\n", $1; else exit 1 }'
}

# Run pacman a few times: downloads over the shared PC link can stall for
# more than the 10 s low-speed limit; files already downloaded are cached.
pacman_retry() {
    local n=1 max="${OP13_PACMAN_TRIES:-4}"
    case "$max" in ''|*[!0-9]*|0) max=4 ;; esac
    until "$@"; do
        if [ "$n" -ge "$max" ]; then return 1; fi
        say "pacman failed (try $n of $max); trying again"
        n=$((n + 1))
        sleep 5
    done
}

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
t_start="$(date +%s)"

# 3. Keyring. A marker says it was populated: a run that failed half way
# (2026-12-18: the clock in 1970, no /dev/fd) leaves a keyring with only the
# master key, and that must not count as done.
KR=/etc/pacman.d/gnupg
if [ ! -e "$KR/.op13-populated" ]; then
    say "pacman keyring (takes a few seconds)"
    t_stage="$(date +%s)"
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
    say "keyring: $(( $(date +%s) - t_stage ))s"
fi

# 4. Pacman settings.
if pacman --help 2>&1 | grep -q -- --disable-sandbox &&
        ! grep -qw landlock /sys/kernel/security/lsm 2>/dev/null &&
        ! grep -q '^DisableSandbox' /etc/pacman.conf; then
    sed -i '/^\[options\]/a DisableSandbox' /etc/pacman.conf
    say "no Landlock in this kernel: DisableSandbox in pacman.conf"
fi
# pacman itself only drops a mirror below 1 B/s; a mirror at 12-90 KB/s keeps
# every later package stuck on it. curl gives up after 10 s below 128 KiB/s so
# pacman moves on to the next Server in the mirrorlist. Each file also leaves
# one line in the log with its mirror, bytes, time and speed ("op13-xfer:").
if command -v curl >/dev/null; then
    xcmd="/usr/bin/curl -sS -L -C - -f --connect-timeout 10 --speed-limit 131072 --speed-time 10 -o %o %u -w 'op13-xfer: %{url_effective} %{size_download}B %{time_total}s %{speed_download}B/s\\n'"
    xcmd_sed="${xcmd//\\/\\\\}"
    if ! grep -q '^XferCommand' /etc/pacman.conf; then
        sed -i "/^\[options\]/a XferCommand = $xcmd_sed" /etc/pacman.conf
        say "pacman: slow mirrors dropped (curl below 128 KiB/s for 10 s)"
    elif ! grep -qxF "XferCommand = $xcmd" /etc/pacman.conf; then
        sed -i "s|^XferCommand = .*|XferCommand = $xcmd_sed|" /etc/pacman.conf
        say "pacman: slow-mirror limit updated (curl below 128 KiB/s for 10 s)"
    fi
    # pacman 7.1 runs a custom XferCommand as DownloadUser (alpm in the Arch
    # ARM tarball); that user cannot write the root-owned sync and cache dirs.
    if grep -q '^DownloadUser' /etc/pacman.conf; then
        sed -i 's/^DownloadUser/#&/' /etc/pacman.conf
        say "pacman: DownloadUser off so curl can write the sync dbs and cache"
    fi
fi

[ "$OFFLINE" = 0 ] || { say "keyring and sandbox ready (offline part)"; exit 0; }

# 1. DNS.
if ! resolves archlinux.org; then
    say "no DNS; writing public servers to /etc/resolv.conf"
    rm -f /etc/resolv.conf
    printf 'nameserver 1.1.1.1\nnameserver 8.8.8.8\n' > /etc/resolv.conf
    resolves archlinux.org || die "still no DNS: share the PC's internet first (op13-live-arch.sh asks)"
fi

# 1b. Wi-Fi power save. With it on the phone's Wi-Fi holds TCP cwnd near 10
# over the ~160 ms mirror path: ~0.4 MB/s on, 3-5 MB/s off (2026-12-19).
WIFI_IF="${OP13_WIFI_IF:-wlan0}"
if [ -d "/sys/class/net/$WIFI_IF" ] && command -v iw >/dev/null &&
        iw dev "$WIFI_IF" set power_save off 2>/dev/null; then
    say "Wi-Fi power save off on $WIFI_IF"
fi

# 2. Mirrors.
ML=/etc/pacman.d/mirrorlist
GEO=mirror.archlinuxarm.org
cands="${OP13_MIRRORS:-tw de3 de sg au}"
file_hosts="$(sed -n 's|^[# ]*Server *= *https\?://\([a-z0-9.-]*\.mirror\.archlinuxarm\.org\)/.*|\1|p' "$ML" 2>/dev/null | sort -u)"
hosts="$( { for c in $cands; do echo "$c.$GEO"; done
            printf '%s\n' $file_hosts; } | awk 'NF && !seen[$0]++' )"
t_mirror="$(date +%s)"
probe_dir="$(mktemp -d)"
for h in $hosts; do
    case "$h" in *[!a-z0-9.-]*|"$GEO") continue ;; esac
    ( if speed="$(probe_mirror "$h")"; then printf '%s %s\n' "$speed" "$h" > "$probe_dir/$h"; fi ) &
done
wait
probed="$( { cat "$probe_dir"/* 2>/dev/null || true; } | sort -nr -k1,1 )"
[ -z "$probed" ] || say "mirror 128 KiB probe (KiB/s): $(printf '%s\n' "$probed" | awk '{ printf "%s=%.0f ", $2, $1/1024 }')"
short="$(printf '%s\n' "$probed" | awk '!seen[$2]++ { print $2 }' | head -n 4)"
rm -rf -- "$probe_dir"
deep_dir="$(mktemp -d)"
for h in $short; do
    if speed="$(probe_mirror "$h" 0-4194303 6)"; then
        printf '%s %s\n' "$speed" "$h" > "$deep_dir/$h"
    fi
done
deep="$( { cat "$deep_dir"/* 2>/dev/null || true; } | sort -nr -k1,1 )"
[ -z "$deep" ] || say "mirror 4 MiB probe (KiB/s): $(printf '%s\n' "$deep" | awk '{ printf "%s=%.0f ", $2, $1/1024 }')"
ranked="$(printf '%s\n' "$deep" | awk '!seen[$2]++ { print $2 }' | head -n 3 | tr '\n' ' ')"
if [ -z "$ranked" ]; then
    ranked="$(printf '%s\n' $short | head -n 3 | tr '\n' ' ')"
fi
rm -rf -- "$deep_dir"
ranked="${ranked% }"
# A boot-time probe can catch only one mirror (2026-12-20: de3 alone was
# kept, then held package downloads at 16 KB/s). Keep known fallbacks after
# the winners so one stalled server cannot stop pacman.
if [ -n "$ranked" ]; then
    for h in de4.$GEO dk.$GEO fr.$GEO; do
        case " $ranked " in *" $h "*) continue ;; esac
        ranked="$ranked $h"
    done
fi
if [ -n "$ranked" ]; then
    tmp="$(mktemp)"
    {
        echo "# op13-pacman-init: begin mirrors that answered from this phone, fastest first"
        for h in $ranked; do echo "Server = http://$h/\$arch/\$repo"; done
        echo "# op13-pacman-init: end"
        if [ -r "$ML" ]; then
            awk '
                /^# op13-pacman-init: begin/ { skip = 1; next }
                /^# op13-pacman-init: end$/  { skip = 0; next }
                skip { next }
                /^# op13-pacman-init: .* did not resolve here$/ { old = 1; next }
                old && /^Server = / { old = 0; next }
                { old = 0; print }
            ' "$ML"
        fi
    } > "$tmp"
    install -m 0644 "$tmp" "$ML"; rm -f -- "$tmp"
    say "mirror: $ranked"
    say "mirror selection: $(( $(date +%s) - t_mirror ))s"
elif resolves "$GEO"; then
    say "mirror: $GEO (no regional mirror answered)"
else
    die "neither $GEO nor a regional mirror answers"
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
t_stage="$(date +%s)"
pacman_retry pacman -Syy --noconfirm >/dev/null || die "pacman -Syy failed"
pacman_retry pacman -S --needed --noconfirm archlinuxarm-keyring >/dev/null ||
    die "archlinuxarm-keyring install failed"
say "package lists and keyring: $(( $(date +%s) - t_stage ))s"
say "pacman is ready (try: pacman -S evtest)"
say "op13-pacman-init: total $(( $(date +%s) - t_start ))s"
