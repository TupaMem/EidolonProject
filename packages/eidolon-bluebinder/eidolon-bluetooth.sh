#!/usr/bin/env bash
# eidolon-bluetooth: the phone's Bluetooth chip for BlueZ (docs/BLUETOOTH.md).
#
#   eidolon-bluetooth up       get ready what bluebinder needs: the kernel's
#                              modules, the chip's nodes, the HAL host with the
#                              vendor's Bluetooth HAL
#   eidolon-bluetooth run      up, then bluebinder (busybox init; systemd does
#                              the same with eidolon-bluetooth.service)
#   eidolon-bluetooth status   each link of the chain; 0 if BlueZ has an adapter
#
# Facts about the chip come from [bluetooth] of the profiles (profiles/soc,
# profiles/device; the phone's own values first), in /usr/lib/eidolon/profile on
# the phone. With no profile or backend = "off" nothing is done.
set -u
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}"
LC_ALL=C; export LC_ALL

PROFILE="${EIDOLON_BT_PROFILE:-/usr/lib/eidolon/profile}"
RUN="${EIDOLON_BT_RUN:-/run/eidolon}"
SYS="${EIDOLON_BT_SYS:-/sys}"
DEV="${EIDOLON_BT_DEV:-/dev}"
MINI="${EIDOLON_ANDROID_MINI:-/usr/lib/eidolon/eidolon-android-mini}"
MOUNTS="${EIDOLON_ANDROID_MOUNTS:-/usr/lib/eidolon/eidolon-android-mounts}"
BLUEBINDER="${EIDOLON_BT_BLUEBINDER:-/usr/lib/eidolon/bluebinder}"
INIT="${EIDOLON_BT_INIT:-$(cat /proc/1/comm 2>/dev/null)}"
WAIT="${EIDOLON_BT_WAIT:-15}"   # s for a HAL that is restarting
SERVICE=android.hardware.bluetooth.IBluetoothHci/default
UNIT=eidolon-android-hal.service

say() { echo "eidolon-bluetooth: $*"; }
die() { echo "eidolon-bluetooth: $*" >&2; exit 1; }

prof() {  # KEY DEFAULT: a string or a list (one a line) of [bluetooth]
    local f out
    for f in "$PROFILE/device.toml" "$PROFILE/soc.toml"; do
        [ -r "$f" ] || continue
        out="$(awk -v k="$1" '
            /^[ \t]*\[/ { sub(/[ \t]*(#.*)?$/, ""); on = ($0 == "[bluetooth]"); next }
            on && index($0, "=") {
                key = $0; sub(/[ \t]*=.*/, "", key); sub(/^[ \t]*/, "", key)
                if (key != k) next
                v = $0; sub(/^[^=]*=[ \t]*/, "", v); sub(/[ \t]*#.*$/, "", v)
                gsub(/[]["]/, "", v); gsub(/[ \t]*,[ \t]*/, "\n", v)
                print v; exit
            }' "$f")"
        [ -z "$out" ] || { echo "$out"; return; }
    done
    echo "$2"
}

settings() {
    [ "$(prof backend off)" = bluebinder ]
}

registered() { "$MINI" --hal exec /system/bin/service check "$SERVICE" 2>/dev/null | grep -q ': found'; }

host() {  # start or stop the HAL host, by systemd where it runs
    if [ "$INIT" = systemd ]; then systemctl "$1" "$UNIT"; return; fi
    export EIDOLON_ANDROID_USER=hal
    "$MINI" --hal stop > /dev/null 2>&1
    "$MOUNTS" stop > /dev/null 2>&1
    [ "$1" = stop ] || { "$MOUNTS" start && "$MINI" --hal start; }
}

up() {
    local m n i
    settings || die "off: no [bluetooth] with backend = \"bluebinder\" in $PROFILE"
    for m in $(prof modules ""); do
        [ -d "$SYS/module/$m" ] || modprobe "$m" || say "the module $m did not load" >&2
    done
    for n in $(prof nodes ""); do
        [ -e "$DEV/${n#/dev/}" ] || die "no $n: the chip's driver is not loaded (dmesg | grep -i btpower)"
    done
    # A host whose Android ended still counts as started in systemd: restart.
    "$MINI" --hal status > /dev/null 2>&1 || host restart || die "the HAL host did not start (journalctl -u $UNIT)"
    i=0
    until registered; do  # Android's init starts a HAL that ended after 5 s
        i=$((i + 1))
        [ "$i" -lt "$WAIT" ] || die "no $SERVICE in the HAL host in ${WAIT} s"
        sleep 1
    done
    mkdir -p "$RUN"
    {
        echo "BLUEBINDER_BINDER=${EIDOLON_ANDROID_BASE:-/run/eidolon/android}/hal/binderfs/binder"
        echo "BLUEBINDER_TRANSPORT=$(prof transport auto)"
        case "$(prof chip_off on)" in off) echo "BLUEBINDER_POWER=always" ;; *) echo "BLUEBINDER_POWER=follow" ;; esac
    } > "$RUN/bluetooth.env"
}

line() { printf '%-10s %s\n' "$1" "$2"; }

status() {
    local m n a s ok=1
    settings || { line profile "off ($PROFILE)"; return 1; }
    for m in $(prof modules ""); do
        [ -d "$SYS/module/$m" ] || line kernel "no module $m"
    done
    for n in $(prof nodes ""); do
        [ -e "$DEV/${n#/dev/}" ] || line chip "no $n"
    done
    if ! "$MINI" --hal status > /dev/null 2>&1; then line hal "the HAL host does not run"
    elif registered; then line hal "$SERVICE"
    else line hal "the host runs, the HAL does not"; fi
    if pidof -s bluebinder > /dev/null; then line bluebinder runs; else line bluebinder "does not run"; fi
    for a in "$SYS"/class/bluetooth/hci*; do
        [ -e "$a" ] || continue
        case "${a##*/}" in *:*) continue ;; esac   # a connection
        s=""; [ ! -r "$a/address" ] || s=" $(cat "$a/address")"
        line adapter "${a##*/}$s"; ok=0
    done
    [ "$ok" = 0 ] || line adapter none
    return "$ok"
}

case "${1:-}" in
    up) up ;;
    run)
        settings || { sleep 600; exit 0; }
        (up) || { sleep 60; exit 1; }   # busybox starts it again at once
        set -a
        # shellcheck disable=SC1091 # written by up
        . "$RUN/bluetooth.env"
        exec "$BLUEBINDER" ;;
    status) status ;;
    *) echo "usage: eidolon-bluetooth up|run|status" >&2; exit 2 ;;
esac
