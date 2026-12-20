#!/usr/bin/env bash
# eidolon-setup: sets up Arch Linux ARM on the OnePlus 13 itself, run as root on
# the phone. In the live boot everything stays in RAM; the same script is
# meant for the later install to userdata.
#
#   eidolon-setup              keyring, packages, screen session, start it
#   eidolon-setup --no-start   the same without starting the session
#
# Steps: pacman keyring (pacman-key --init and --populate, then
# archlinuxarm-keyring), a full upgrade with cage, foot and a font, the
# screen session eidolon-session (cage + foot, software rendering) and its
# systemd unit, which takes the panel over from eidolon-screen and gives it
# back when it stops. The power key is ignored by logind until wake handling
# exists (a press crashed the phone, likely logind powering it off, 2026-12-16).
#
# Environment: EIDOLON_FONT_PX (default 56) is the terminal's font height in
# pixels; EIDOLON_PACKAGES adds packages; EIDOLON_IGNORE (default linux-aarch64)
# keeps packages out of the upgrade (the phone runs Android's kernel).
set -Eeuo pipefail

START=1
case "${1:-}" in
    --no-start) START=0 ;;
    "") ;;
    *) echo "usage: eidolon-setup [--no-start]" >&2; exit 2 ;;
esac
FONT_PX="${EIDOLON_FONT_PX:-56}"
IGNORE="${EIDOLON_IGNORE:-linux-aarch64}"
PACKAGES="cage foot ttf-dejavu ${EIDOLON_PACKAGES:-}"

die() { echo "[!] $*" >&2; exit 1; }
step() { echo "[*] $*"; }

[ "$(id -u)" = 0 ] || die "Run as root."
case "$FONT_PX" in ''|*[!0-9]*) die "EIDOLON_FONT_PX must be a number." ;; esac
systemd_pid1=0
[ "$(cat /proc/1/comm 2>/dev/null)" = systemd ] && systemd_pid1=1

# pacman 7 downloads as the alpm user under Landlock, which neither kernel
# has; older pacman has no such option.
sandbox=()
pacman --help 2>&1 | grep -q -- --disable-sandbox && sandbox=(--disable-sandbox)

# DNS, a mirror that resolves, the keyring, fresh package lists (the ones in
# the root are as old as the tarball): eidolon-pacman-init, also run by the PC
# script when it shares its internet.
step "pacman: DNS, mirror, keyring, package lists"
if command -v eidolon-pacman-init >/dev/null; then
    eidolon-pacman-init
else
    getent hosts mirror.archlinuxarm.org >/dev/null ||
        die "No DNS: share the PC's internet first (eidolon-live-arch.sh asks), then check /etc/resolv.conf."
    pacman-key --init
    pacman-key --populate archlinuxarm
    pacman -Syy "${sandbox[@]}" --noconfirm
    pacman -S "${sandbox[@]}" --needed --noconfirm archlinuxarm-keyring
fi

step "upgrade and install: $PACKAGES"
ignore=()
for p in $IGNORE; do ignore+=(--ignore "$p"); done
# shellcheck disable=SC2086
pacman -Syu "${sandbox[@]}" --needed --noconfirm "${ignore[@]}" $PACKAGES

step "terminal font: ${FONT_PX} px"
mkdir -p /etc/xdg/foot
cat > /etc/xdg/foot/foot.ini <<INI
# Written by eidolon-setup. The panel is 1440x3168 at about 515 dpi.
font=DejaVu Sans Mono:pixelsize=$FONT_PX
INI

step "screen session: /usr/local/bin/eidolon-session"
mkdir -p /usr/local/bin
cat > /usr/local/bin/eidolon-session <<'SESSION'
#!/bin/sh
# cage with foot on the phone's panel, software rendering (no GPU driver yet).
# Started by eidolon-session.service, or by hand from SSH.
export LIBSEAT_BACKEND=noop WLR_RENDERER=pixman LANG=C.UTF-8
export XDG_RUNTIME_DIR=/run/user/0
mkdir -p "$XDG_RUNTIME_DIR" && chmod 0700 "$XDG_RUNTIME_DIR"
# The black frame that keeps touch on holds the panel; let go of it.
if [ "$(cat /proc/1/comm)" = systemd ]; then
    systemctl stop eidolon-screen.service 2>/dev/null
else
    pkill -f "eidolon-drm-test hold" 2>/dev/null
    sleep 1
fi
exec cage -- foot
SESSION
chmod 0755 /usr/local/bin/eidolon-session

mkdir -p /etc/systemd/system
cat > /etc/systemd/system/eidolon-session.service <<'UNIT'
[Unit]
Description=Terminal on the phone's screen (cage + foot)
After=eidolon-display.service
Conflicts=eidolon-screen.service
OnFailure=eidolon-screen.service
StartLimitIntervalSec=120
StartLimitBurst=3

[Service]
ExecStart=/usr/local/bin/eidolon-session
ExecStopPost=-/usr/bin/systemctl --no-block start eidolon-screen.service
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
UNIT

step "power key ignored by logind (no wake handling yet)"
mkdir -p /etc/systemd/logind.conf.d
cat > /etc/systemd/logind.conf.d/eidolon-power-key.conf <<'CONF'
# Written by eidolon-setup: a press crashed the phone. Remove once the power
# key blanks and wakes the screen.
[Login]
HandlePowerKey=ignore
HandlePowerKeyLongPress=ignore
CONF

if [ "$systemd_pid1" = 1 ]; then
    systemctl daemon-reload
    systemctl try-restart systemd-logind.service || true
    if [ -e /etc/eidolon-live ]; then
        :   # live boot: the root is in RAM, so enabling would not outlast it
    else
        systemctl enable eidolon-session.service
        systemctl disable eidolon-screen.service 2>/dev/null || true
    fi
    if [ "$START" = 1 ]; then
        step "starting eidolon-session"
        systemctl start eidolon-session.service
    fi
else
    echo "[*] No systemd here (busybox init): start it with eidolon-session &"
fi
echo "[+] Done. Stop the terminal: systemctl stop eidolon-session (the black frame comes back)."
