#!/usr/bin/env bash
# eidolon-desktop: a Wayland desktop on the phone's own screen, for any
# compositor (sway by default). The GPU is Turnip on KGSL with Zink for
# OpenGL (package eidolon-turnip-kgsl); what a compositor still needs from the
# system is here, as data and plain files, not as compositor settings.
#
#   eidolon-desktop files ROOT   (on the PC, building the root) the system files:
#                             libinput quirk for the touch panel, udev rules
#                             that switch off connectors that are never a
#                             screen and open the GPU's dma-buf heap, backlight
#                             and flashlight to the video group
#   eidolon-desktop setup [SET]  (installer, as root, after the install) seatd,
#                             groups seat, video, input and audio for the
#                             account of the account screen, linger and the
#                             standard uwsm systemd user session in place of
#                             the installer's screen at the next systemd
#                             start; SET desktop: sway, SET hyprland:
#                             Hyprland and the hyprphone shell from its
#                             GitHub installer
#                             SET screen: cage with foot on the whole
#                             screen. Every set also marks the desktop to
#                             start by itself (AUTOSTART=1 in
#                             /etc/eidolon/desktop): screen-run starts it in
#                             place of the installer's screen, under busybox
#                             (the LineageOS kernel) too
#   eidolon-desktop session      (screen-run, as root) the chosen desktop as
#                             the account's user, at most five tries in a row,
#                             then the installer's screen comes back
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
# profile: (soc sm8750, leds-qti-flash) the flashlight: the current of each LED and the
# switches that light them. For the video group, which the desktop user is in.
TORCH_LEDS="led:torch_*|led:switch_*"
# profile: hyprphone's archive with its install.sh and shell config.
HYPRPHONE_URL="${EIDOLON_HYPRPHONE_URL:-https://github.com/TupaMem/hyprphone/archive/refs/heads/main.tar.gz}"
CONF="${EIDOLON_DESKTOP_CONF:-/etc/eidolon/desktop}"

die() { echo "eidolon-desktop: $*" >&2; exit 1; }

CLEANUP=()
cleanup() { [ "${#CLEANUP[@]}" -eq 0 ] || rm -rf -- "${CLEANUP[@]}" 2>/dev/null || true; }
trap cleanup EXIT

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
        "SUBSYSTEM==\"dma_heap\", KERNEL==\"$GPU_HEAP|qcom,system|qcom,display\", GROUP=\"video\", MODE=\"0660\"
KERNEL==\"kgsl-3d0\", MODE=\"0666\"
KERNEL==\"uinput\", GROUP=\"input\", MODE=\"0660\"
SUBSYSTEM==\"leds\", ACTION==\"add\", KERNEL==\"$TORCH_LEDS\", RUN+=\"/usr/bin/chgrp video /sys/class/leds/%k/brightness\", RUN+=\"/usr/bin/chmod 0660 /sys/class/leds/%k/brightness\"
" \
        "ACTION==\"add\", SUBSYSTEM==\"backlight\", RUN+=\"/usr/bin/chgrp video /sys/class/backlight/%k/brightness\", RUN+=\"/usr/bin/chmod 0660 /sys/class/backlight/%k/brightness\", RUN+=\"/usr/local/bin/eidolon-desktop backlight\"
" \
        > "$root/usr/lib/udev/rules.d/71-eidolon-desktop.rules"
    # sway on a phone: no keyboard at first, so a terminal comes up with it.
    printf '%s\n' "# eidolon-desktop: sway's own config plus a terminal at start." \
        "# Your ~/.config/sway/config replaces this file." \
        "include /etc/sway/config" "exec foot" > "$root/usr/share/eidolon/sway.conf"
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
    udevadm trigger --action=add --subsystem-match=leds 2>/dev/null || true
}

# hyprphone builds its keyboard, gestures and Hyprland plugin here. The compilers
# are about 0.9 GB, in RAM on a live root: they stay only if they were there
# before. eidolon-update brings them back for a build after an update (TOOLS there).
BUILD_TOOLS=(rust pkgconf)
build_tools() {
    local n
    ! command -v cargo >/dev/null || return 0
    echo "installing for the build: ${BUILD_TOOLS[*]}"
    for n in 1 2 3; do
        if pacman -S --needed --noconfirm --asdeps "${BUILD_TOOLS[@]}"; then
            BUILD_TOOLS_ADDED=1
            [ ! -e /etc/eidolon-live ] || rm -f /var/cache/pacman/pkg/*.pkg.tar.*
            return 0
        fi
        sleep 5
    done
    die "cannot install ${BUILD_TOOLS[*]}"
}
build_tools_off() {
    [ -n "${BUILD_TOOLS_ADDED:-}" ] || return 0
    pacman -Rs --noconfirm "${BUILD_TOOLS[@]}" || echo "eidolon-desktop: the build tools stay: pacman could not remove them" >&2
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
    build_tools
    tar -xzf "$tmp/hyprphone.tar.gz" -C "$tmp" || die "cannot unpack hyprphone"
    inst="$(find "$tmp" -maxdepth 3 -name install.sh -type f -print -quit)"
    [ -n "$inst" ] || die "no hyprphone install.sh in the archive"
    src="$(dirname "$inst")"
    [ -d "$src/config/shell" ] && [ -d "$src/config/hypr" ] ||
        die "hyprphone archive has no config/shell or config/hypr"
    if [ -n "$user" ] && [ "$user" != root ]; then
        id "$user" >/dev/null 2>&1 || die "no user $user"
        home="$(getent passwd "$user" | cut -d: -f6)"
        # Unpacked as root; install.sh builds in the archive as the user and needs to write there.
        chown -R "$user" "$src"
        runuser -u "$user" -- env HOME="$home" USER="$user" CARGO_HOME="$src/.cargo-home" \
            bash "$src/install.sh" --yes --no-packages --no-autologin --scale "$PANEL_SCALE" ||
            die "hyprphone install failed for $user"
    else
        home="${HOME:-/root}"
        HOME="$home" CARGO_HOME="$src/.cargo-home" bash "$src/install.sh" --yes --no-packages --no-autologin --scale "$PANEL_SCALE" ||
            die "hyprphone install failed"
    fi
    build_tools_off
    [ -d "$home/.config/quickshell/nandoroid" ] && [ -f "$home/.config/hypr/hyprland.lua" ] ||
        die "hyprphone files are missing in $home"
    # quickshell's PipeWire client loads libpipewire-module-rt, which sets RLIMIT_RTTIME=0 on the shell;
    # the kernel then SIGKILLs it when a panel opens. No PipeWire daemon runs on the phone: leave the module out.
    [ -r /usr/share/pipewire/client.conf ] || die "pipewire is not installed: no /usr/share/pipewire/client.conf"
    mkdir -p "$home/.config/pipewire"
    sed '/{ name = libpipewire-module-rt/,/^    }$/d' /usr/share/pipewire/client.conf > "$home/.config/pipewire/client.conf" ||
        die "cannot write $home/.config/pipewire/client.conf"
    [ -z "$user" ] || [ "$user" = root ] || chown -R "$user" "$home/.config/pipewire"
    echo "hyprphone installed for ${user:-root}"
}

# The desktop user lingers with no login session, so logind asks for a password
# to power off, and the shell's buttons did nothing.
power_setup() {
    mkdir -p /etc/polkit-1/rules.d
    cat > /etc/polkit-1/rules.d/49-eidolon-power.rules <<RULES
polkit.addRule(function(action, subject) {
    if (subject.user == "$1" &&
        /^org\.freedesktop\.login1\.(power-off|reboot)(-multiple-sessions)?$/.test(action.id))
        return polkit.Result.YES;
});
// Calls and SMS: without a seat session polkit does not see this user as local.
polkit.addRule(function(action, subject) {
    if (subject.user == "$1" && /^org\.freedesktop\.ModemManager1\.(Messaging|Voice)$/.test(action.id))
        return polkit.Result.YES;
});
// For the same reason NetworkManager asked for a password each time the shell
// looked for Wi-Fi networks. BlueZ does not ask polkit at all.
polkit.addRule(function(action, subject) {
    if (subject.user == "$1" && action.id == "org.freedesktop.NetworkManager.wifi.scan")
        return polkit.Result.YES;
});
RULES
    chmod 0644 /etc/polkit-1/rules.d/49-eidolon-power.rules
}

# The shell turns the screen off itself (dimmed first, "screen.offAfter" in its config).
# hypridle, enabled by earlier setups, would do it a second time regardless of that.
idle_setup() {
    local home
    home="$(getent passwd "${1:-root}" | cut -d: -f6)"
    rm -f "${home:-/root}/.config/systemd/user/graphical-session.target.wants/hypridle.service"
}

setup() {
    local set="${1:-desktop}" comp user home="" uid="" gid="" ud l
    local links dirs seat
    user="${EIDOLON_DESKTOP_USER:-$(head -n 1 /etc/eidolon/user 2>/dev/null || true)}"
    case "$set" in
        desktop) comp=sway ;;
        hyprland) comp=hyprland; command -v start-hyprland >/dev/null || die "Hyprland is not installed" ;;
        screen) screen_setup "$user"; return ;;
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
        hyprphone_setup "$user"
        idle_setup "$user"
    fi
    mkdir -p /etc/eidolon
    if [ -n "$uid" ]; then
        usermod -a -G seat,video,input,audio "$user"
        power_setup "$user"
        # Standard systemd user session at boot: logind starts user@UID for
        # a lingering user; it gets the device groups from /etc/group and
        # /run/user/UID from user-runtime-dir@UID. No seatd session without
        # a VT: the compositor opens card0 and input itself.
        install -d -m 0755 /var/lib/systemd/linger
        : > "/var/lib/systemd/linger/$user"
        chmod 0644 "/var/lib/systemd/linger/$user"
    fi
    # uwsm's preloader gets the login session from `uwsm start`'s runtime
    # files or deduces it from logind on a VT. A lingering user has no login
    # session and this kernel has no VT (no tty0): prepare-env fails. Supply
    # the two runtime files it expects; upstream user-tmpfiles copies them
    # into /run/user/UID/uwsm when the user manager starts.
    printf 'XDG_SEAT=seat0\000XDG_SESSION_ID=1' > /etc/eidolon/uwsm-env-login
    printf 'XDG_SEAT=seat0\nXDG_SESSION_ID=1\n' > /etc/eidolon/uwsm-env-session.conf
    chmod 0644 /etc/eidolon/uwsm-env-login /etc/eidolon/uwsm-env-session.conf
    ud="$home/.config/systemd/user"
    dirs=("$home/.config" "$ud" "$ud/default.target.wants" "$ud/basic.target.wants" \
        "$ud/sockets.target.wants" "$ud/pipewire.service.wants" \
        "$home/.config/uwsm" "$home/.config/user-tmpfiles.d")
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
        "basic.target.wants/systemd-tmpfiles-setup.service|/usr/lib/systemd/user/systemd-tmpfiles-setup.service"
        "sockets.target.wants/pipewire.socket|/usr/lib/systemd/user/pipewire.socket"
        "sockets.target.wants/pipewire-pulse.socket|/usr/lib/systemd/user/pipewire-pulse.socket"
        "pipewire.service.wants/wireplumber.service|/usr/lib/systemd/user/wireplumber.service"
        "pipewire-session-manager.service|/usr/lib/systemd/user/wireplumber.service"
    )
    for l in "${links[@]}"; do
        ln -sfn "${l#*|}" "$ud/${l%%|*}"
        if [ -n "$uid" ]; then chown -h "$user:$gid" "$ud/${l%%|*}"; fi
    done
    cat > "$home/.config/user-tmpfiles.d/eidolon-desktop.conf" <<'TMPFILES'
d %t/uwsm 0700 - - -
C %t/uwsm/env_login 0600 - - - /etc/eidolon/uwsm-env-login
C %t/uwsm/env_session.conf 0600 - - - /etc/eidolon/uwsm-env-session.conf
TMPFILES
    if [ -n "$uid" ]; then chown "$user:$gid" "$home/.config/user-tmpfiles.d/eidolon-desktop.conf"; fi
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
    printf 'COMPOSITOR=%s\nAUTOSTART=1\n' "$comp" > "$CONF"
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
    # seatd 0.9.3-1 has ProtectSystem=strict and then cannot bind /run/seatd.sock.
    install -d -m 0755 /etc/systemd/system/seatd.service.d
    printf "[Service]\nReadWritePaths=/run\n" > /etc/systemd/system/seatd.service.d/eidolon.conf
    # Plain links, the same as systemctl enable: busybox runs PID 1 here.
    ln -sf /usr/lib/systemd/system/seatd.service /etc/systemd/system/multi-user.target.wants/seatd.service
    # The installer's screen (and an old custom desktop service) give way to
    # the user session.
    rm -f /etc/systemd/system/multi-user.target.wants/eidolon-screen.service \
        /etc/systemd/system/multi-user.target.wants/eidolon-desktop.service
    echo "desktop on for ${user:-root}: wayland-session@$comp.desktop.target (uwsm, systemd user session)"
}

# The terminal set: cage runs foot on the whole screen; no session manager.
screen_setup() {
    local user="${1:-}"
    command -v cage >/dev/null && command -v foot >/dev/null || die "cage or foot is not installed"
    if [ -n "$user" ] && [ "$user" != root ]; then
        id "$user" >/dev/null 2>&1 || die "no user $user"
        getent group seat >/dev/null || groupadd -r seat
        getent group input >/dev/null || groupadd -r input
        usermod -a -G seat,video,input,audio "$user"
    fi
    udev_refresh
    mkdir -p /etc/eidolon
    printf 'COMPOSITOR=%s\nAUTOSTART=1\n' "cage -- foot" > "$CONF"
    echo "terminal on for ${user:-root}: cage and foot in place of the installer's screen"
}

# The desktop as the account's user, from screen-run (root, busybox or
# eidolon-screen.service). Exit 3: nothing to start, or five failed starts
# in a row; screen-run then shows the installer's screen. Any other exit is
# the desktop's own: screen-run ends and is started again (another try).
session() {
    local user uid gid home rt tries n
    grep -q '^AUTOSTART=1' "$CONF" 2>/dev/null || exit 3
    user="${EIDOLON_DESKTOP_USER:-$(head -n 1 /etc/eidolon/user 2>/dev/null || true)}"
    tries="${EIDOLON_DESKTOP_TRIES:-/run/eidolon-desktop.tries}"
    n="$(cat "$tries" 2>/dev/null || echo 0)"
    case "$n" in ''|*[!0-9]*) n=0 ;; esac
    if [ "$n" -ge 5 ]; then
        echo "eidolon-desktop: the desktop failed 5 times; the installer's screen again (rm $tries to retry)" >&2
        exit 3
    fi
    echo $((n + 1)) > "$tries"
    # A start that lasts a minute counts as working: the tries start over.
    ( sleep 60; kill -0 "$$" 2>/dev/null && echo 0 > "$tries" ) &
    backlight
    # udevadm trigger does nothing in this chroot ("Running in chroot"); a kernel add
    # event makes udevd tag the touch panel, or Hyprland skips it as unconfigured.
    for u in /sys/class/input/event*/uevent; do echo add > "$u" 2>/dev/null || true; done
    # The stage 2 mdev rule can miss a node that appears late: card0 once came up root:root,
    # and Hyprland failed to open it five times. The desktop user needs the video and input groups.
    [ -e "$DRM_CARD" ] && chgrp video "$DRM_CARD" && chmod 0660 "$DRM_CARD" || true
    for e in /dev/input/event*; do [ -e "$e" ] && chgrp input "$e" && chmod 0660 "$e" || true; done
    # udevd missed the backlight add event after boot (2026-12-21): the panel light stayed root:root 0644.
    for b in /sys/class/backlight/*; do [ -e "$b/brightness" ] && chgrp video "$b/brightness" && chmod 0660 "$b/brightness" || true; done
    # The flashlight likewise: its udev rule had not run (2026-12-30).
    for b in /sys/class/leds/led:torch_* /sys/class/leds/led:switch_*; do [ -e "$b/brightness" ] && chgrp video "$b/brightness" && chmod 0660 "$b/brightness" || true; done
    # SPR (docs/DISPLAY_SPR.md): the CRTC property goes on before Hyprland's first commit. An older binary
    # takes "--spr" as a device and waits; the timeout ends it.
    ui=/usr/lib/eidolon/eidolon-ui; [ -x "$ui" ] || ui=/usr/local/bin/eidolon-ui
    [ -x "$ui" ] && timeout 10 "$ui" --spr || true
    sleep 1
    if [ -z "$user" ] || [ "$user" = root ] || ! id "$user" >/dev/null 2>&1; then
        HOME=/root exec "$0" run
    fi
    uid="$(id -u "$user")"; gid="$(id -g "$user")"
    home="$(getent passwd "$user" | cut -d: -f6)"
    rt="/run/user/$uid"
    install -d -m 0755 /run/user
    install -d -m 0700 -o "$uid" -g "$gid" "$rt"
    echo "eidolon-desktop: starting $(sed -n 's/^COMPOSITOR=//p' "$CONF" | head -n 1) for $user (try $((n + 1)))" >&2
    exec runuser -u "$user" -- env -i PATH="$PATH" HOME="$home" USER="$user" LOGNAME="$user" \
        SHELL="$(getent passwd "$user" | cut -d: -f7)" XDG_RUNTIME_DIR="$rt" LANG="${LANG:-C.UTF-8}" \
        XDG_SEAT=seat0 "$0" run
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
    session) session ;;
    *) echo "usage: eidolon-desktop files ROOT|setup [SET]|session|backlight|run" >&2; exit 2 ;;
esac
