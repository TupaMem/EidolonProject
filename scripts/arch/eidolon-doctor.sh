#!/usr/bin/env bash
# eidolon-doctor: what came up on this boot, one line per part.
#
#   eidolon-doctor         ok / -- (not up) / !! (failed) per part
#   eidolon-doctor --env   the same as KEY=VALUE lines, for scripts and for the
#                       later hwprobe (docs/UNIVERSAL_LAYER.md)
#
# Reads only /sys, /proc and /run; changes nothing. The checks are generic;
# what to look for on this phone is in the profile lines below.
set -Euo pipefail

# profile: OnePlus 13 (dodge, sm8750). Remote processors started at boot
# (eidolon-coproc), the touch controller's input name, the battery supply, the
# GPU node, the Wi-Fi interface, the USB gadget made by stage 2.
REMOTEPROCS="${EIDOLON_DOCTOR_RPROCS:-adsp cdsp soccp}"
TOUCH_NAME="${EIDOLON_DOCTOR_TOUCH:-touchpanel}"
BATTERY="${EIDOLON_DOCTOR_BATTERY:-battery}"
GPU_NODE="${EIDOLON_DOCTOR_GPU:-/dev/kgsl-3d0}"
WIFI_IF="${EIDOLON_DOCTOR_WIFI:-wlan0}"
GADGET="${EIDOLON_DOCTOR_GADGET:-/sys/kernel/config/usb_gadget/eidolon}"

ENV=0
[ "${1:-}" = --env ] && ENV=1
row() { # key state detail
    if [ "$ENV" = 1 ]; then printf '%s=%s\n' "$1" "$2"
    else
        case "$2" in ok) m="ok" ;; fail) m="!!" ;; *) m="--" ;; esac
        printf '%s %-10s %s\n' "$m" "$1" "$3"
    fi
}
rd() { cat "$1" 2>/dev/null | head -n 1; }

rel="$(sed -n 's/^EIDOLON_BUILD=//p' /etc/eidolon-release 2>/dev/null)"
row release "$([ -n "$rel" ] && echo ok || echo none)" "${rel:-no /etc/eidolon-release} $(uname -r)"
row init ok "PID 1 is $(rd /proc/1/comm), up $(cut -d. -f1 /proc/uptime) s"

udc="$(rd "$GADGET/UDC")"
row usb "$([ -n "$udc" ] && echo ok || echo none)" "${udc:-no USB gadget bound}"
if ip -4 route show default 2>/dev/null | grep -q .; then
    if getent hosts archlinux.org >/dev/null 2>&1; then row net ok "default route and DNS"
    else row net fail "default route, but no DNS"; fi
else row net none "no default route (the PC shares its internet on request)"; fi

for want in $REMOTEPROCS; do
    st=""; nm=""
    for r in /sys/class/remoteproc/remoteproc*; do
        n="$(rd "$r/name")"
        case "$n" in *"$want"*) nm="$n"; st="$(rd "$r/state")"; break ;; esac
    done
    case "$st" in
        running) row "$want" ok "$nm running" ;;
        "") row "$want" none "no remote processor named $want" ;;
        crashed) row "$want" fail "$nm crashed" ;;
        *) row "$want" none "$nm $st" ;;
    esac
done
for r in /sys/class/remoteproc/remoteproc*; do
    n="$(rd "$r/name")"; case "$n" in *modem*|*mpss*) row modem "$([ "$(rd "$r/state")" = running ] && echo ok || echo none)" "$n $(rd "$r/state") (started by hand: eidolon-modem-start)"; break ;; esac
done

ps_="/sys/class/power_supply/$BATTERY"
if [ -d "$ps_" ]; then row battery ok "$(rd "$ps_/capacity")% $(rd "$ps_/status")"
else row battery none "no $BATTERY supply (needs the ADSP before ~300 s)"; fi

conn=""
for c in /sys/class/drm/card*-*; do
    [ "$(rd "$c/status")" = connected ] && conn="$conn ${c##*/}"
done
row display "$([ -n "$conn" ] && echo ok || echo none)" "${conn:- no connected panel}"
tp=""
for i in /sys/class/input/event*; do
    [ "$(rd "$i/device/name")" = "$TOUCH_NAME" ] && tp="/dev/input/${i##*/}"
done
row touch "$([ -n "$tp" ] && echo ok || echo none)" "${tp:-no $TOUCH_NAME input}"
row gpu "$([ -e "$GPU_NODE" ] && echo ok || echo none)" "$GPU_NODE"
row wifi "$([ -d "/sys/class/net/$WIFI_IF" ] && echo ok || echo none)" "$WIFI_IF $(rd "/sys/class/net/$WIFI_IF/operstate")"
if ! command -v nmcli >/dev/null; then row networkmanager none "not installed yet (eidolon-firstboot adds it)"
elif nmcli -t -f RUNNING general 2>/dev/null | grep -q running; then
    row networkmanager ok "running; $(nmcli -t -f DEVICE,STATE device 2>/dev/null | grep "^$WIFI_IF:" | cut -d: -f2-)"
else row networkmanager fail "installed, not running"; fi
# The modem as ModemManager sees it. No number, IMEI or IMSI goes in here.
if ! command -v mmcli >/dev/null; then row mobile none "ModemManager not installed"
elif mm="$(timeout 5 mmcli -m any -K 2>/dev/null)" && [ -n "$mm" ]; then
    mmf() { printf '%s\n' "$mm" | sed -n "s/^modem\.$1 *: *//p" | head -n 1; }
    st="$(mmf generic.state)"
    case "$st" in
        registered|connected) s=ok; d="$(mmf 3gpp.operator-name), $(mmf 'generic.access-technologies.value\[1\]'), signal $(mmf generic.signal-quality.value)%" ;;
        failed) s=fail; d="$(mmf generic.state-failed-reason)" ;;
        *) s=none; d="not registered yet" ;;
    esac
    row mobile "$s" "$st: $d"
else row mobile none "no modem in ModemManager (mmcli -L)"; fi
if ! command -v eidolon-rmnet >/dev/null; then row mobile-data none "eidolon-modemmanager not installed (docs/MOBILE_DATA.md)"
elif md="$(eidolon-rmnet status 2>&1)"; then row mobile-data ok "$(printf '%s\n' "$md" | tail -n 1 | tr -s ' ')"
else row mobile-data none "$(printf '%s\n' "$md" | tail -n 1 | tr -s ' ')"; fi
# Android's drivers, which Arch's sound and Bluetooth stand on (docs/ANDROID_APPS.md).
unit() { systemctl is-active "$1" 2>/dev/null; }
M=/usr/lib/eidolon/eidolon-android-mini
if [ ! -x "$M" ]; then row android none "eidolon-android not installed"
elif [ ! -e /var/lib/eidolon/android/images/system.img ]; then row android none "no Android images (docs/ANDROID_APPS.md)"
elif "$M" status >/dev/null 2>&1; then row android ok "drivers run; apps: $("$M" status apps >/dev/null 2>&1 && echo up || echo not loaded)"
else row android fail "eidolon-android-mini is $(unit eidolon-android-mini)"; fi
if [ -e /usr/lib/systemd/system/eidolon-sound.service ]; then
    if [ "$(unit eidolon-sound)" = active ]; then
        case "$(unit eidolon-headset)" in
            active) h="$(cat /run/eidolon-headset/jack 2>/dev/null)"; h="headset jack: ${h:-empty}" ;;
            *) h="headset jack not watched (docs/SOUND.md)" ;;
        esac
        row sound ok "$(grep -lsq RUNNING /proc/asound/card*/pcm*p/sub*/status && echo playing || echo "ready, nothing plays"); $h"
    else row sound fail "eidolon-sound is $(unit eidolon-sound)"; fi
fi
if [ ! -e /usr/lib/eidolon/eidolon-bt.py ]; then row bluetooth none "eidolon-bluetooth not installed (docs/BLUETOOTH.md)"
elif [ "$(unit eidolon-bluetooth)" != active ]; then row bluetooth fail "eidolon-bluetooth is $(unit eidolon-bluetooth): journalctl -b -u eidolon-bluetooth"
elif bt="$(timeout 5 bluetoothctl show 2>/dev/null)" && [ -n "$bt" ]; then
    row bluetooth ok "$(printf '%s\n' "$bt" | sed -n 's/.*Powered: yes.*/on/p;s/.*Powered: no.*/off/p'), connected: $(timeout 5 bluetoothctl devices Connected 2>/dev/null | grep -c '^Device')"
else row bluetooth fail "the chip runs, but BlueZ shows no adapter ($(unit bluetooth))"; fi

if [ ! -e /usr/bin/eidolon-call ]; then row calls none "eidolon-calls not installed (docs/CALLS.md)"
elif [ "$(unit eidolon-call-audio.socket)" != active ]; then row calls fail "eidolon-call-audio.socket is $(unit eidolon-call-audio.socket)"
elif ! pgrep -f '^/usr/bin/python3 .*eidolon-call-audio.py' >/dev/null; then row calls fail "the desktop user's eidolon-call-audio does not run: journalctl --user -u eidolon-call-audio"
else row calls ok "ready for the sound of calls"; fi

if [ ! -e /usr/bin/eidolon-sensors ]; then row sensors none "eidolon-sensors not installed (docs/SENSORS.md)"
elif s="$(eidolon-sensors status 2>/dev/null)"; then row sensors ok "$s"
else row sensors none "no answer ($(unit eidolon-sensors)): journalctl -b -u eidolon-sensors"; fi

hot=""; hv=0
for z in /sys/class/thermal/thermal_zone*; do
    t="$(rd "$z/temp")"; case "$t" in ''|*[!0-9-]*) continue ;; esac
    [ "$t" -gt "$hv" ] && { hv="$t"; hot="$(rd "$z/type")"; }
done
row thermal "$([ "$hv" -lt 70000 ] && echo ok || echo fail)" "hottest $hot $((hv / 1000)) C"

if [ -r /proc/pressure/cpu ]; then
    p_cpu="$(awk '/^some/{print $2}' /proc/pressure/cpu 2>/dev/null | cut -d= -f2)"
    p_mem="$(awk '/^some/{print $2}' /proc/pressure/memory 2>/dev/null | cut -d= -f2)"
    p_io="$(awk '/^some/{print $2}' /proc/pressure/io 2>/dev/null | cut -d= -f2)"
    row pressure ok "cpu ${p_cpu:-?}% memory ${p_mem:-?}% io ${p_io:-?}% (some, 10 s)"
else
    row pressure none "no /proc/pressure"
fi
if command -v systemctl >/dev/null 2>&1; then
    if systemctl is-active --quiet systemd-oomd.service 2>/dev/null; then
        if [ -r /sys/fs/cgroup/memory.pressure ]; then
            row oomd ok "systemd-oomd active, cgroup PSI available"
        else
            row oomd warn "systemd-oomd active, but cgroup PSI is off (cgroup_disable=pressure): cannot kill"
        fi
    else
        row oomd none "systemd-oomd not active"
    fi
else
    row oomd none "no systemctl"
fi

[ -r /sys/kernel/debug/devices_deferred ] || mount -t debugfs debugfs /sys/kernel/debug 2>/dev/null
nd="$(grep -c . /sys/kernel/debug/devices_deferred 2>/dev/null || echo "?")"
row deferred "$([ "$nd" = 0 ] && echo ok || echo none)" "$nd devices still waiting for a driver"
nf="$(grep -c '^failed' /run/eidolon-live/eidolon-modules.err 2>/dev/null || echo 0)"
row modules "$([ "$nf" = 0 ] && echo ok || echo fail)" "$nf modules failed at boot (/run/eidolon-live/eidolon-modules.err)"
if [ -e /var/lib/eidolon/firstboot.done ]; then row firstboot ok "pacman ready since $(rd /var/lib/eidolon/firstboot.done)"
else row firstboot none "pacman not set up yet (waits for internet; eidolon-firstboot --status)"; fi
