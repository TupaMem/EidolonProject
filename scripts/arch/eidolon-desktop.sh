#!/usr/bin/env bash
# eidolon-desktop: a Wayland desktop on the phone's own screen, for any
# compositor (sway by default). The GPU is Turnip on KGSL with Zink for
# OpenGL (package eidolon-turnip-kgsl); what a compositor still needs from the
# system is here, as data and plain files, not as compositor settings.
#
#   eidolon-desktop files ROOT   (on the PC, building the root) the system files:
#                             libinput quirk for the touch panel, udev rules
#                             that switch off connectors that are never a
#                             screen and open the GPU's dma-buf heap and
#                             backlight to the video group
#   eidolon-desktop setup [SET]  (installer, as root, after the install) seatd,
#                             groups seat, video, input and audio for the
#                             account of the account screen, linger and the
#                             standard uwsm systemd user session in place of
#                             the installer's screen at the next systemd
#                             start; SET desktop: sway, SET hyprland:
#                             Hyprland, eidolon-turnip-kgsl built from GitHub
#                             sources, and the hyprphone shell from its
#                             GitHub installer
#   eidolon-desktop backlight    panel light to half when it is off (the
#                             installer's screen leaves it at 0)
#   eidolon-desktop run          the compositor by hand (the user session starts
#                             the standard wayland-sessions entry through uwsm)
#
# EIDOLON_COMPOSITOR (or COMPOSITOR in /etc/eidolon/desktop): sway (default),
# hyprland, or any other command, run with the same environment.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}"
set -Eeuo pipefail

# profile: (device oneplus-dodge) the touch panel's input name, and the axes
# libinput must not use: it reports min == max on them and libinput then
# drops the whole panel ("kernel bug: device has min == max on ABS_PRESSURE").
# Read from the kernel on the phone on 2026-12-19 (EVIOCGABS, min == max):
# with these three gone libinput took the panel in Hyprland.
TOUCH_NAME="touchpanel"
TOUCH_DROP="ABS_PRESSURE ABS_MT_WIDTH_MAJOR ABS_MT_PRESSURE"
# profile: (soc sm8750, msm_drm) connectors that are never a screen; while
# they show as connected, compositors put them in the atomic commit and the
# commit fails with EINVAL (2026-12-19, sway). "off" in their status file
# keeps them disconnected for every compositor.
FAKE_CONNECTORS="Virtual-1 Virtual-2"
# profile: (soc sm8750) the display's DRM card.
DRM_CARD="/dev/dri/card0"
# profile: (device oneplus-dodge) the panel's connector and a scale for its
# 1440x3168 at about 510 ppi.
PANEL="DSI-1"
PANEL_SCALE="3"
# profile: the dma-buf heap Turnip on KGSL allocates shared buffers from
# (a compositor and its clients run as a user, the heap is root-only).
GPU_HEAP="system"
# profile: the GitHub sources of eidolon-turnip-kgsl (packages/eidolon-turnip-kgsl);
# setup fetches the branch recorded in release.build unless EIDOLON_GPU_SRC is set.
GPU_REPO="${EIDOLON_GPU_REPO:-https://github.com/TupaMem/oneplus13-headless-linux-sm8750}"
# profile: hyprphone's archive with its install.sh and shell config.
HYPRPHONE_URL="${EIDOLON_HYPRPHONE_URL:-https://github.com/TupaMem/hyprphone/archive/refs/heads/main.tar.gz}"
CONF=/etc/eidolon/desktop

die() { echo "eidolon-desktop: $*" >&2; exit 1; }

CLEANUP=()
cleanup() { [ "${#CLEANUP[@]}" -eq 0 ] || rm -rf -- "${CLEANUP[@]}" 2>/dev/null || true; }
trap cleanup EXIT

# pacman 7.1 retries a stalled package on the next mirror but not its .sig;
# a 10 s curl 28 on a signature fails the whole transaction. Files already
# downloaded stay cached, and after 3 stalls the mirror is demoted so the
# next try gets the file from another mirror.
pacman_retry() {
    local n=1 max="${EIDOLON_PACMAN_TRIES:-4}"
    case "$max" in ''|*[!0-9]*|0) max=4 ;; esac
    until "$@"; do
        if [ "$n" -ge "$max" ]; then return 1; fi
        echo "eidolon-desktop: pacman failed (try $n of $max); trying again" >&2
        n=$((n + 1))
        sleep 5
    done
}

files() {
    local root="${1:?usage: eidolon-desktop files ROOT}" a q="" c rules=""
    [ -d "$root" ] || die "no such root: $root"
    for a in $TOUCH_DROP; do q="$q-$a;"; done
    install -d "$root/usr/share/libinput" "$root/usr/lib/udev/rules.d" \
        "$root/usr/share/eidolon"
    printf '%s\n' "# eidolon-desktop (profile data): axes this panel reports with min == max" \
        "[eidolon $TOUCH_NAME]" "MatchName=$TOUCH_NAME" "AttrEventCode=$q" \
        > "$root/usr/share/libinput/90-eidolon.quirks"
    for c in $FAKE_CONNECTORS; do
        rules="${rules}ACTION==\"add|change\", SUBSYSTEM==\"drm\", KERNEL==\"card*-$c\", ATTR{status}=\"off\"
"
    done
    # Backlight: add only. Writing brightness 0 emits a change event; running
    # backlight() there turned the screen back on right after the UI slept.
    printf '%s\n%s%s%s\n' "# eidolon-desktop (profile data): connectors that are never a screen stay off," \
        "$rules" \
        "SUBSYSTEM==\"dma_heap\", KERNEL==\"$GPU_HEAP\", GROUP=\"video\", MODE=\"0660\"
" \
        "ACTION==\"add\", SUBSYSTEM==\"backlight\", RUN+=\"/usr/bin/chgrp video /sys/class/backlight/%k/brightness\", RUN+=\"/usr/bin/chmod 0660 /sys/class/backlight/%k/brightness\", RUN+=\"/usr/local/bin/eidolon-desktop backlight\"
" \
        > "$root/usr/lib/udev/rules.d/71-eidolon-desktop.rules"
    # sway on a phone: no keyboard at first, so a terminal comes up with it.
    printf '%s\n' "# eidolon-desktop: sway's own config plus a terminal at start." \
        "# Your ~/.config/sway/config replaces this file." \
        "include /etc/sway/config" "exec foot" > "$root/usr/share/eidolon/sway.conf"
}

gpu_ref() {
    local b
    b="$(sed -n 's/^EIDOLON_ROOT_BRANCH=//p' /usr/lib/eidolon/release.build 2>/dev/null | head -n 1)"
    case "$b" in ''|*[!A-Za-z0-9._/-]*) b=main ;; esac
    printf '%s\n' "$b"
}

# The live boot masks udev's coldplug, so rules that arrive after boot and
# default device permissions (such as the input group on /dev/input/event*)
# only apply when triggered with action add. udevadm trigger needs a sysfs
# match, not a /dev path (2026-12-20: /dev/kgsl-3d0 stayed root-only, Zink
# failed with VK_ERROR_INITIALIZATION_FAILED; /dev/input/event7 stayed
# root-only, so Hyprland had no touchpanel).
udev_refresh() {
    command -v udevadm >/dev/null || return 0
    udevadm control --reload-rules 2>/dev/null || true
    udevadm trigger --action=add --sysname-match=kgsl-3d0 2>/dev/null || true
    udevadm trigger --action=add --subsystem-match=dma_heap 2>/dev/null || true
    udevadm trigger --action=add --subsystem-match=input 2>/dev/null || true
    udevadm trigger --action=add --subsystem-match=backlight 2>/dev/null || true
}

# eidolon-turnip-kgsl on the phone, from this repository's package sources on
# GitHub (the root's branch), makepkg as the unprivileged eidolonbuild user.
gpu_setup() {
    if pacman -Q eidolon-turnip-kgsl >/dev/null 2>&1; then
        echo "GPU driver already installed: $(pacman -Q eidolon-turnip-kgsl)"
        return 0
    fi
    command -v pacman >/dev/null || die "no pacman here"
    local tmp url inst src deps missing pkg log=/var/log/eidolon/gpu-build.log
    tmp="$(mktemp -d /var/tmp/eidolon-desktop.XXXXXX)"
    chmod 0755 "$tmp"
    CLEANUP+=("$tmp")
    url="${EIDOLON_GPU_SRC:-$GPU_REPO/archive/refs/heads/$(gpu_ref).tar.gz}"
    echo "GPU driver sources: $url"
    curl -fsSL --retry 3 --connect-timeout 15 -o "$tmp/src.tar.gz" "$url" ||
        die "cannot download GPU driver sources: $url"
    tar -xzf "$tmp/src.tar.gz" -C "$tmp" || die "cannot unpack GPU driver sources"
    inst="$(find "$tmp" -path '*/packages/eidolon-turnip-kgsl/PKGBUILD' -type f -print -quit)"
    [ -n "$inst" ] || die "no packages/eidolon-turnip-kgsl in $url"
    src="$(dirname "$inst")"
    if ! command -v makepkg >/dev/null || ! command -v fakeroot >/dev/null; then
        pacman_retry pacman -S --needed --noconfirm base-devel >/dev/null ||
            die "cannot install base-devel"
    fi
    id eidolonbuild >/dev/null 2>&1 ||
        useradd -r -M -d /var/tmp/eidolon-build -s /usr/bin/nologin eidolonbuild
    mkdir -p "$tmp/sources" "$(dirname "$log")"
    cp -a "$src" "$tmp/eidolon-turnip-kgsl"
    chown -R eidolonbuild: "$tmp/eidolon-turnip-kgsl" "$tmp/sources"
    # shellcheck disable=SC2086
    deps="$(cd "$tmp/eidolon-turnip-kgsl" && bash -c 'source ./PKGBUILD; printf "%s %s\n" "${depends[*]}" "${makedepends[*]}"')"
    # shellcheck disable=SC2086
    missing="$(pacman -T $deps 2>/dev/null || true)"
    if [ -n "$missing" ]; then
        # shellcheck disable=SC2086
        pacman_retry pacman -S --needed --noconfirm --asdeps $missing >/dev/null ||
            die "cannot install GPU driver dependencies"
    fi
    echo "building eidolon-turnip-kgsl on the phone (log: $log)"
    if ! (cd "$tmp/eidolon-turnip-kgsl" &&
        runuser -u eidolonbuild -- env SRCDEST="$tmp/sources" makepkg -f --noconfirm --nodeps) > "$log" 2>&1; then
        tail -n 30 "$log" >&2
        die "GPU driver build failed; log: $log"
    fi
    pkg="$(ls -t "$tmp/eidolon-turnip-kgsl"/eidolon-turnip-kgsl-*.pkg.tar.* 2>/dev/null | grep -v '\.sig$' | head -n 1 || true)"
    [ -n "$pkg" ] || die "no built eidolon-turnip-kgsl package"
    pacman -U --noconfirm "$pkg" >/dev/null || die "cannot install $(basename "$pkg")"
    pacman -Q eidolon-turnip-kgsl >/dev/null || die "eidolon-turnip-kgsl is not installed"
    udev_refresh
    echo "GPU driver installed: $(basename "$pkg")"
}

# The shell is installed by hyprphone's own install.sh from GitHub, as the
# desktop user. Its repository packages come with the hyprland set.
hyprphone_setup() {
    local user="${1:-}" home tmp inst src
    tmp="$(mktemp -d /var/tmp/eidolon-hyprphone.XXXXXX)"
    chmod 0755 "$tmp"
    CLEANUP+=("$tmp")
    echo "hyprphone: $HYPRPHONE_URL"
    curl -fsSL --retry 3 --connect-timeout 15 -o "$tmp/hyprphone.tar.gz" "$HYPRPHONE_URL" ||
        die "cannot download hyprphone: $HYPRPHONE_URL"
    tar -xzf "$tmp/hyprphone.tar.gz" -C "$tmp" || die "cannot unpack hyprphone"
    inst="$(find "$tmp" -maxdepth 3 -name install.sh -type f -print -quit)"
    [ -n "$inst" ] || die "no hyprphone install.sh in the archive"
    src="$(dirname "$inst")"
    [ -d "$src/config/shell" ] && [ -d "$src/config/hypr" ] ||
        die "hyprphone archive has no config/shell or config/hypr"
    if [ -n "$user" ] && [ "$user" != root ]; then
        id "$user" >/dev/null 2>&1 || die "no user $user"
        home="$(getent passwd "$user" | cut -d: -f6)"
        runuser -u "$user" -- env HOME="$home" USER="$user" \
            bash "$src/install.sh" --yes --no-packages --no-autologin --scale "$PANEL_SCALE" ||
            die "hyprphone install failed for $user"
    else
        home="${HOME:-/root}"
        HOME="$home" bash "$src/install.sh" --yes --no-packages --no-autologin --scale "$PANEL_SCALE" ||
            die "hyprphone install failed"
    fi
    [ -d "$home/.config/quickshell/nandoroid" ] && [ -f "$home/.config/hypr/hyprland.lua" ] ||
        die "hyprphone files are missing in $home"
    echo "hyprphone installed for ${user:-root}"
}

setup() {
    local set="${1:-desktop}" comp user home="" uid="" gid="" ud l
    local links dirs seat
    user="${EIDOLON_DESKTOP_USER:-$(head -n 1 /etc/eidolon/user 2>/dev/null || true)}"
    case "$set" in
        desktop) comp=sway ;;
        hyprland) comp=hyprland; command -v start-hyprland >/dev/null || die "Hyprland is not installed" ;;
        *) die "no desktop set $set" ;;
    esac
    command -v seatd >/dev/null || die "seatd is not installed"
    command -v uwsm >/dev/null || die "uwsm is not installed"
    [ -f /usr/lib/systemd/user/wayland-session@.target ] || die "uwsm session units are missing"
    [ -f "/usr/share/wayland-sessions/$comp.desktop" ] || die "no $comp.desktop session entry"
    if [ -n "$user" ] && [ "$user" != root ]; then
        id "$user" >/dev/null 2>&1 || die "no user $user"
        home="$(getent passwd "$user" | cut -d: -f6)"
        uid="$(id -u "$user")"
        gid="$(id -g "$user")"
    else
        home="${HOME:-/root}"
    fi
    getent group seat >/dev/null || groupadd -r seat
    getent group input >/dev/null || groupadd -r input
    if [ "$comp" = hyprland ]; then
        gpu_setup
        hyprphone_setup "$user"
    fi
    mkdir -p /etc/eidolon
    if [ -n "$uid" ]; then
        usermod -a -G seat,video,input,audio "$user"
        # Standard systemd user session at boot: logind starts user@UID for
        # a lingering user; it gets the device groups from /etc/group and
        # /run/user/UID from user-runtime-dir@UID. No seatd session without
        # a VT: the compositor opens card0 and input itself.
        install -d -m 0755 /var/lib/systemd/linger
        : > "/var/lib/systemd/linger/$user"
        chmod 0644 "/var/lib/systemd/linger/$user"
    fi
    ud="$home/.config/systemd/user"
    dirs=("$home/.config" "$ud" "$ud/default.target.wants" "$ud/sockets.target.wants" \
        "$ud/pipewire.service.wants" "$home/.config/uwsm")
    if [ -n "$uid" ]; then
        install -d -m 0755 -o "$user" -g "$gid" "${dirs[@]}"
    else
        install -d -m 0755 "${dirs[@]}"
    fi
    # Standard upstream units only, linked as systemctl --user enable would:
    # uwsm's Wayland session target runs the compositor's wayland-sessions
    # desktop entry, and PipeWire's own units run audio. (busybox is PID 1
    # while setup runs, so there is no user manager to ask.)
    links=(
        "default.target.wants/wayland-session@$comp.desktop.target|/usr/lib/systemd/user/wayland-session@.target"
        "default.target.wants/pipewire.service|/usr/lib/systemd/user/pipewire.service"
        "default.target.wants/pipewire-pulse.service|/usr/lib/systemd/user/pipewire-pulse.service"
        "sockets.target.wants/pipewire.socket|/usr/lib/systemd/user/pipewire.socket"
        "sockets.target.wants/pipewire-pulse.socket|/usr/lib/systemd/user/pipewire-pulse.socket"
        "pipewire.service.wants/wireplumber.service|/usr/lib/systemd/user/wireplumber.service"
        "pipewire-session-manager.service|/usr/lib/systemd/user/wireplumber.service"
    )
    for l in "${links[@]}"; do
        ln -sfn "${l#*|}" "$ud/${l%%|*}"
        if [ -n "$uid" ]; then chown -h "$user:$gid" "$ud/${l%%|*}"; fi
    done
    # Drop the custom units of earlier live images: standard units only.
    rm -f "$ud/default.target.wants/sway.service" "$ud/default.target.wants/hyprland.service" \
        /etc/systemd/user/sway.service /etc/systemd/user/hyprland.service \
        /etc/systemd/system/eidolon-desktop.service
    rm -rf /etc/systemd/system/eidolon-desktop.service.d
    # uwsm's environment preloader sources this before starting the session:
    # profile values and the no-VT libseat backend.
    seat=noop
    [ -S /run/seatd.sock ] && [ -e /sys/class/tty/tty0 ] && seat=seatd
    cat > "$home/.config/uwsm/env" <<ENV
# eidolon-desktop (profile data): environment for the Wayland session.
export LIBSEAT_BACKEND=$seat
export WLR_RENDERER="\${WLR_RENDERER:-gles2}"
export WLR_NO_HARDWARE_CURSORS=1
export WLR_DRM_DEVICES="\${WLR_DRM_DEVICES:-$DRM_CARD}"
export AQ_DRM_DEVICES="\${AQ_DRM_DEVICES:-$DRM_CARD}"
ENV
    if [ -n "$uid" ]; then chown "$user:$gid" "$home/.config/uwsm/env"; fi
    if [ "$comp" = sway ] && [ ! -e "$home/.config/sway/config" ]; then
        if [ -n "$uid" ]; then
            install -d -m 0755 -o "$user" -g "$gid" "$home/.config/sway"
        else
            install -d -m 0755 "$home/.config/sway"
        fi
        install -m 0644 /usr/share/eidolon/sway.conf "$home/.config/sway/config"
        if [ -n "$uid" ]; then chown "$user:$gid" "$home/.config/sway/config"; fi
    fi
    # Apply the GPU, dma-buf heap and backlight rules at once (the live boot
    # masks coldplug); the user session can start right after setup.
    udev_refresh
    printf 'COMPOSITOR=%s\n' "$comp" > "$CONF"
    # Hyprland 0.57 reads Lua: its own example, then the phone's panel and
    # a terminal at start (tried on the phone on 2026-12-19).
    if [ "$comp" = hyprland ] && [ -f /usr/share/hypr/hyprland.lua ]; then
        { cat /usr/share/hypr/hyprland.lua
          printf '\n-- eidolon-desktop: the phone panel, a terminal at start.\n'
          printf '%s\n' '-- Your ~/.config/hypr/hyprland.lua replaces this file.'
          printf 'hl.monitor({ output = "%s", mode = "preferred", position = "auto", scale = "%s" })\n' "$PANEL" "$PANEL_SCALE"
          printf 'hl.on("hyprland.start", function () hl.exec_cmd("foot") end)\n'
        } > /usr/share/eidolon/hyprland.lua
    fi
    # Plain links, the same as systemctl enable: busybox runs PID 1 here.
    ln -sf /usr/lib/systemd/system/seatd.service /etc/systemd/system/multi-user.target.wants/seatd.service
    # The installer's screen (and an old custom desktop service) give way to
    # the user session.
    rm -f /etc/systemd/system/multi-user.target.wants/eidolon-screen.service \
        /etc/systemd/system/multi-user.target.wants/eidolon-desktop.service
    echo "desktop on for ${user:-root}: wayland-session@$comp.desktop.target (uwsm, systemd user session)"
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
    local comp="${EIDOLON_COMPOSITOR:-}"
    [ -n "$comp" ] || comp="$(sed -n 's/^COMPOSITOR=//p' "$CONF" 2>/dev/null | head -n 1)"
    comp="${comp:-sway}"
    # seatd needs a VT (tty0) to make a session active; without one (live
    # boot, this kernel) open the devices directly with the user's
    # video/input groups.
    if [ -S /run/seatd.sock ] && [ -e /sys/class/tty/tty0 ]; then export LIBSEAT_BACKEND=seatd
    else export LIBSEAT_BACKEND=noop; fi
    if [ -z "${XDG_RUNTIME_DIR:-}" ]; then
        export XDG_RUNTIME_DIR="/run/user/$(id -u)"
        mkdir -p -m 0700 "$XDG_RUNTIME_DIR"
    fi
    # wlroots: GLES2 through Zink is what was tested (2026-12-19); the
    # panel's cursor plane failed in legacy mode, so the cursor is drawn.
    export WLR_RENDERER="${WLR_RENDERER:-gles2}" WLR_NO_HARDWARE_CURSORS=1
    export WLR_DRM_DEVICES="${WLR_DRM_DEVICES:-$DRM_CARD}" XDG_SESSION_TYPE=wayland
    # Under the systemd user unit the user bus is already there; by hand
    # from a bare shell, use it if it exists, else give the compositor one
    # of its own.
    local dbus=()
    if [ -z "${DBUS_SESSION_BUS_ADDRESS:-}" ]; then
        if [ -S "$XDG_RUNTIME_DIR/bus" ]; then
            export DBUS_SESSION_BUS_ADDRESS="unix:path=$XDG_RUNTIME_DIR/bus"
        else
            dbus=(dbus-run-session --)
        fi
    fi
    cd ~ 2>/dev/null || true
    if [ "$comp" = hyprland ]; then
        local args=()
        export AQ_DRM_DEVICES="${AQ_DRM_DEVICES:-$DRM_CARD}"
        [ -e "${XDG_CONFIG_HOME:-$HOME/.config}/hypr/hyprland.lua" ] ||
            [ -e "${XDG_CONFIG_HOME:-$HOME/.config}/hypr/hyprland.conf" ] ||
            args+=(-c /usr/share/eidolon/hyprland.lua)
        # Hyprland refuses root unless told; a user account is the normal way.
        [ "$(id -u)" = 0 ] && args+=(--i-am-really-stupid)
        exec "${dbus[@]}" start-hyprland -- "${args[@]}"
    fi
    if [ "$comp" = sway ] && [ ! -e "${XDG_CONFIG_HOME:-$HOME/.config}/sway/config" ]; then
        exec "${dbus[@]}" sway -c /usr/share/eidolon/sway.conf
    fi
    # shellcheck disable=SC2086
    exec "${dbus[@]}" $comp
}

case "${1:-}" in
    files) shift; files "$@" ;;
    setup) shift; setup "$@" ;;
    backlight) backlight ;;
    run) run ;;
    *) echo "usage: eidolon-desktop files ROOT|setup [USER]|backlight|run" >&2; exit 2 ;;
esac
