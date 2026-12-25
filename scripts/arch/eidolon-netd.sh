#!/usr/bin/env bash
# eidolon-netd: the standard network stack under busybox init, where no systemd
# starts it. Each part is one line in the root's /usr/lib/eidolon/inittab
# ("respawn"), so busybox restarts it if it stops:
#
#   eidolon-netd udev   systemd-udevd (NetworkManager, libinput and the
#                    compositors read devices from udev), then a trigger of
#                    the network devices only
#   eidolon-netd dbus   the system D-Bus
#   eidolon-netd wpa    wpa_supplicant on D-Bus for NetworkManager: Arch's D-Bus
#                    file starts it only through systemd, so without
#                    systemd NetworkManager shows Wi-Fi as "unavailable"
#   eidolon-netd nm     NetworkManager, once eidolon-firstboot has installed it
#   eidolon-netd bt     the phone's Bluetooth chip, once eidolon-bluebinder is
#                    installed (docs/BLUETOOTH.md)
#   eidolon-netd bluez  bluetoothd, once there is an adapter
#
# Under systemd the same are ordinary units and this is not used.
# Module loading stays with stage 2: the root masks udev's 80-drivers.rules,
# and interface names stay as the kernel gives them (wlan0, usb0).
# busybox init starts this with a short PATH.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}"
set -u

[ "$(cat /proc/1/comm 2>/dev/null)" = systemd ] && { sleep 3600; exit 0; }
mkdir -p /run/eidolon-live
wait_for() { # path seconds
    local i=0
    while [ ! -e "$1" ] && [ "$i" -lt "$2" ]; do sleep 1; i=$((i + 1)); done
    [ -e "$1" ]
}

case "${1:-}" in
    udev)
        UDEVD=/usr/lib/systemd/systemd-udevd
        [ -x "$UDEVD" ] || { sleep 600; exit 0; }
        "$UDEVD" &
        pid=$!
        if wait_for /run/udev/control 20; then
            udevadm trigger --subsystem-match=net --action=add
            udevadm settle -t 20
        fi
        wait "$pid" ;;
    dbus)
        [ -x /usr/bin/dbus-daemon ] || { sleep 600; exit 0; }
        mkdir -p /run/dbus
        rm -f /run/dbus/pid
        dbus-uuidgen --ensure=/etc/machine-id 2>/dev/null
        dbus-uuidgen --ensure 2>/dev/null
        exec /usr/bin/dbus-daemon --system --nofork --nopidfile ;;
    wpa)
        [ -x /usr/bin/wpa_supplicant ] || { sleep 30; exit 0; }
        wait_for /run/dbus/system_bus_socket 30 || exit 0
        exec /usr/bin/wpa_supplicant -u -s -O /run/wpa_supplicant ;;
    nm)
        # Until eidolon-firstboot has installed it, look again every 30 s.
        [ -x /usr/bin/NetworkManager ] || { sleep 30; exit 0; }
        wait_for /run/dbus/system_bus_socket 30 || exit 0
        # NetworkManager looks for wpa_supplicant once, at start: started
        # before it, wlan0 stays "unavailable" until NM restarts. So wait (up
        # to 30 s) for the wpa role's supplicant to take its bus name.
        if [ -x /usr/bin/wpa_supplicant ] && command -v busctl >/dev/null; then
            i=0
            until busctl --system --no-legend list 2>/dev/null | grep -q '^fi\.w1\.wpa_supplicant1 ' ||
                [ "$i" -ge 30 ]; do sleep 1; i=$((i + 1)); done
        fi
        exec /usr/bin/NetworkManager --no-daemon ;;
    bt)
        [ -x /usr/bin/eidolon-bluetooth ] || { sleep 30; exit 0; }
        exec eidolon-bluetooth run ;;
    bluez)
        [ -x /usr/lib/bluetooth/bluetoothd ] && wait_for /sys/class/bluetooth/hci0 30 || { sleep 30; exit 0; }
        wait_for /run/dbus/system_bus_socket 30 || exit 0
        exec /usr/lib/bluetooth/bluetoothd --nodetach ;;
    *) echo "usage: eidolon-netd udev|dbus|wpa|nm|bt|bluez" >&2; sleep 5; exit 2 ;;
esac
