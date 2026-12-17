#!/bin/sh
# Runs on the phone as root, early in a live boot: starts the audio DSP
# (ADSP), the compute DSP (CDSP) and the power coprocessor (SoCCP), with
# pd-mapper started first.
#
# Why early: the OPLUS charger driver looks for its battery gauge on the ADSP
# for about 300 s after boot and then gives up for good (no battery in
# /sys/class/power_supply). Why pd-mapper first: without it the ADSP never
# learns its protection domains (audio_pd, sensor_pd, charger_pd stay down).
#
# The modem is never started: its rmtfs would read the phone's partitions.
#
# pd-mapper and libqrtr are not in the live root yet. Build them on the phone
# once (linux-msm/qrtr and linux-msm/pd-mapper), copy pd-mapper and
# libqrtr.so* to a folder (default /root/pdm), and run this so that an SSH
# drop (the USB gadget reconnects when the ADSP starts) does not stop it:
#   nohup sh op13-coproc.sh [PDM_DIR] > /tmp/op13-coproc.log 2>&1 &
set -u
PDM_DIR="${1:-/root/pdm}"
FW=/usr/lib/firmware

up="$(cut -d. -f1 /proc/uptime)"
echo "uptime ${up}s"
[ "$up" -lt 280 ] || echo "warning: past ~300 s the battery gauge has already given up"

# Firmware from the LineageOS modem partition may sit in image/.
if [ -d "$FW/image" ]; then
    echo "$FW/image" > /sys/module/firmware_class/parameters/path
    # pd-mapper looks for the .jsn maps next to each remoteproc's firmware
    # name under /lib/firmware, not in the firmware_class path.
    for j in "$FW"/image/*.jsn; do
        [ -e "$j" ] && ln -sf "image/${j##*/}" "$FW/${j##*/}"
    done
fi

if [ -x "$PDM_DIR/pd-mapper" ]; then
    if ls "$PDM_DIR"/libqrtr.so* >/dev/null 2>&1; then
        LD_LIBRARY_PATH="$PDM_DIR${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}"
        export LD_LIBRARY_PATH
    fi
    if pidof pd-mapper >/dev/null 2>&1; then
        echo "pd-mapper already running"
    else
        nohup "$PDM_DIR/pd-mapper" > /tmp/pd-mapper.log 2>&1 &
        sleep 2
        pidof pd-mapper >/dev/null 2>&1 && echo "pd-mapper started" ||
            { echo "pd-mapper exited:"; grep -v DEPRECATED /tmp/pd-mapper.log; }
    fi
else
    echo "no $PDM_DIR/pd-mapper: the DSPs start, but their domains stay down"
fi

for r in /sys/class/remoteproc/remoteproc*; do
    n="$(cat "$r/name")"
    case "$n" in
        *adsp*|*cdsp*|*soccp*)
            [ "$(cat "$r/state")" = running ] || echo start > "$r/state"
            echo "$n: $(cat "$r/state")" ;;
    esac
done

sleep 20
echo "power_supply: $(ls /sys/class/power_supply | tr '\n' ' ')"
