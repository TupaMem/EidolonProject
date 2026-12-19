#!/usr/bin/env bash
# op13-desktop: a Wayland desktop on the phone's own screen, for any
# compositor (sway by default). The GPU is Turnip on KGSL with Zink for
# OpenGL (package op13-turnip-kgsl); what a compositor still needs from the
# system is here, as data and plain files, not as compositor settings.
#
#   op13-desktop files ROOT   (on the PC, building the root) the system files:
#                             libinput quirk for the touch panel, udev rules
#                             that switch off connectors that are never a
#                             screen and open the GPU's dma-buf heap to the
#                             video group, the systemd unit
#   op13-desktop setup [USER] (installer, as root, after the install) seatd,
#                             groups seat and video, the desktop instead of
#                             the installer's screen at the next systemd start
#   op13-desktop backlight    panel light to half when it is off (the
#                             installer's screen leaves it at 0)
#   op13-desktop run          the compositor (op13-desktop.service runs it)
#
# OP13_COMPOSITOR (or COMPOSITOR in /etc/op13/desktop): sway (default) or
# any other command, run with the same environment.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}"
set -Eeuo pipefail

# profile: (device oneplus-dodge) the touch panel's input name, and the axes
# libinput must not use: it reports min == max on them and libinput then
# drops the whole panel ("kernel bug: device has min == max on ABS_PRESSURE").
TOUCH_NAME="touchpanel"
TOUCH_DROP="ABS_PRESSURE ABS_MT_PRESSURE"
# profile: (soc sm8750, msm_drm) connectors that are never a screen; while
# they show as connected, compositors put them in the atomic commit and the
# commit fails with EINVAL (2026-12-19, sway). "off" in their status file
# keeps them disconnected for every compositor.
FAKE_CONNECTORS="Virtual-1 Virtual-2"
# profile: (soc sm8750) the display's DRM card.
DRM_CARD="/dev/dri/card0"
# profile: the dma-buf heap Turnip on KGSL allocates shared buffers from
# (a compositor and its clients run as a user, the heap is root-only).
GPU_HEAP="system"
CONF=/etc/op13/desktop
UNIT=op13-desktop.service

die() { echo "op13-desktop: $*" >&2; exit 1; }

files() {
    local root="${1:?usage: op13-desktop files ROOT}" a q="" c rules=""
    [ -d "$root" ] || die "no such root: $root"
    for a in $TOUCH_DROP; do q="$q-$a;"; done
    install -d "$root/usr/share/libinput" "$root/usr/lib/udev/rules.d" \
        "$root/etc/systemd/system" "$root/usr/share/op13"
    printf '%s\n' "# op13-desktop (profile data): axes this panel reports with min == max" \
        "[op13 $TOUCH_NAME]" "MatchName=$TOUCH_NAME" "AttrEventCode=$q" \
        > "$root/usr/share/libinput/90-op13.quirks"
    for c in $FAKE_CONNECTORS; do
        rules="${rules}ACTION==\"add|change\", SUBSYSTEM==\"drm\", KERNEL==\"card*-$c\", ATTR{status}=\"off\"
"
    done
    printf '%s\n%s%s\n' "# op13-desktop (profile data): connectors that are never a screen stay off," \
        "$rules" "SUBSYSTEM==\"dma_heap\", KERNEL==\"$GPU_HEAP\", GROUP=\"video\", MODE=\"0660\"" \
        > "$root/usr/lib/udev/rules.d/71-op13-desktop.rules"
    # sway on a phone: no keyboard at first, so a terminal comes up with it.
    printf '%s\n' "# op13-desktop: sway's own config plus a terminal at start." \
        "# Your ~/.config/sway/config replaces this file." \
        "include /etc/sway/config" "exec foot" > "$root/usr/share/op13/sway.conf"
    cat > "$root/etc/systemd/system/$UNIT" <<'UNIT'
[Unit]
Description=Desktop on the phone screen (op13-desktop; sway unless /etc/op13/desktop says otherwise)
Wants=seatd.service
After=seatd.service systemd-user-sessions.service op13-display.service
Conflicts=op13-screen.service

[Service]
ExecStartPre=+/usr/local/bin/op13-desktop backlight
ExecStart=/usr/local/bin/op13-desktop run
PAMName=login
Restart=on-failure
RestartSec=3

[Install]
WantedBy=multi-user.target
UNIT
}

setup() {
    local user="${1:-}"
    [ -n "$user" ] || user="$(head -n 1 /etc/op13/user 2>/dev/null || true)"
    command -v seatd >/dev/null || die "seatd is not installed"
    [ -f "/etc/systemd/system/$UNIT" ] || die "no $UNIT in this root"
    getent group seat >/dev/null || groupadd -r seat
    mkdir -p /etc/op13 /etc/systemd/system/multi-user.target.wants "/etc/systemd/system/$UNIT.d"
    if [ -n "$user" ] && [ "$user" != root ]; then
        id "$user" >/dev/null 2>&1 || die "no user $user"
        usermod -a -G seat,video "$user"
        printf '[Service]\nUser=%s\n' "$user" > "/etc/systemd/system/$UNIT.d/user.conf"
    else
        rm -f "/etc/systemd/system/$UNIT.d/user.conf"
    fi
    [ -f "$CONF" ] || printf 'COMPOSITOR=sway\n' > "$CONF"
    # Plain links, the same as systemctl enable: busybox runs PID 1 here.
    ln -sf /usr/lib/systemd/system/seatd.service /etc/systemd/system/multi-user.target.wants/seatd.service
    ln -sf "../$UNIT" "/etc/systemd/system/multi-user.target.wants/$UNIT"
    # The installer's screen shows the SSH address; the desktop replaces it.
    rm -f /etc/systemd/system/multi-user.target.wants/op13-screen.service
    echo "desktop on for ${user:-root}: $UNIT"
}

backlight() {
    local b max
    for b in /sys/class/backlight/*; do
        [ -w "$b/brightness" ] || continue
        max="$(cat "$b/max_brightness" 2>/dev/null || echo 0)"
        [ "$(cat "$b/brightness" 2>/dev/null || echo 0)" = 0 ] && [ "$max" -gt 0 ] &&
            echo $((max / 2)) > "$b/brightness"
    done
    return 0
}

run() {
    local comp="${OP13_COMPOSITOR:-}"
    [ -n "$comp" ] || comp="$(sed -n 's/^COMPOSITOR=//p' "$CONF" 2>/dev/null | head -n 1)"
    comp="${comp:-sway}"
    # seatd for a user; as root without seatd, libseat's noop backend.
    if [ -S /run/seatd.sock ]; then export LIBSEAT_BACKEND=seatd
    elif [ "$(id -u)" = 0 ]; then export LIBSEAT_BACKEND=noop; fi
    if [ -z "${XDG_RUNTIME_DIR:-}" ]; then
        export XDG_RUNTIME_DIR="/run/user/$(id -u)"
        mkdir -p -m 0700 "$XDG_RUNTIME_DIR"
    fi
    # wlroots: GLES2 through Zink is what was tested (2026-12-19); the
    # panel's cursor plane failed in legacy mode, so the cursor is drawn.
    export WLR_RENDERER="${WLR_RENDERER:-gles2}" WLR_NO_HARDWARE_CURSORS=1
    export WLR_DRM_DEVICES="${WLR_DRM_DEVICES:-$DRM_CARD}" XDG_SESSION_TYPE=wayland
    cd ~ 2>/dev/null || true
    if [ "$comp" = sway ] && [ ! -e "${XDG_CONFIG_HOME:-$HOME/.config}/sway/config" ]; then
        exec dbus-run-session sway -c /usr/share/op13/sway.conf
    fi
    # shellcheck disable=SC2086
    exec dbus-run-session $comp
}

case "${1:-}" in
    files) shift; files "$@" ;;
    setup) shift; setup "$@" ;;
    backlight) backlight ;;
    run) run ;;
    *) echo "usage: op13-desktop files ROOT|setup [USER]|backlight|run" >&2; exit 2 ;;
esac
