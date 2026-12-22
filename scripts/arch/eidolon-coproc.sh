#!/bin/sh
# Starts the phone's DSPs in a live boot, as root on the phone. The live
# root runs it by itself right after boot (eidolon-coproc.service, or busybox
# init's "once"); by hand it is safe to run again:
#   eidolon-coproc
#
# 1. vendor_dlkm modules (eidolon-load-dlkm), which create the remoteprocs,
#    Wi-Fi (cnss2, qca_cld3) and the GPU driver.
# 2. The PD mapper, the service the DSPs ask for their protection domains.
#    The rebuilt kernel's own one (qcom_pd_mapper with the sun line) serves
#    as soon as the first DSP starts; on any other kernel pd-mapper from
#    /usr/local/bin starts first and reads the .jsn maps from the firmware.
#    EIDOLON_PDM=user takes pd-mapper on the rebuilt kernel too.
# 3. ADSP, CDSP and SoCCP. Never the modem: that is eidolon-modem-start.
# 4. The GPU (msm_kgsl).
#
# Why early: the OPLUS charger driver looks for its battery gauge on the ADSP
# for about 300 s after boot and then gives up until the next boot.
# The ADSP start makes the USB gadget reconnect once; the PC side puts its
# address back (eidolon-live-arch.sh, eidolon-ssh.sh).
set -u
export PATH=/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/bin
RUN=/run/eidolon-live
FW=/usr/lib/firmware
BIN=/usr/local/bin
mkdir -p "$RUN"
rm -f "$RUN/coproc.done"
say() { echo "eidolon-coproc: $*"; echo "eidolon-coproc: $*" > /dev/kmsg 2>/dev/null; }

up="$(cut -d. -f1 /proc/uptime)"
say "uptime ${up}s"
if [ "$up" -ge 280 ] && [ ! -d /sys/class/power_supply/battery ]; then
    say "past 280 s with no battery supply: the gauge has likely given up (no battery until the next boot)"
fi

# 1. vendor_dlkm, once per boot.
if [ ! -e "$RUN/vendor_dlkm.done" ] && command -v eidolon-load-dlkm >/dev/null; then
    eidolon-load-dlkm vendor_dlkm > "$RUN/vendor_dlkm.log" 2>&1
    grep -v '^eidolon-load-dlkm: + ' "$RUN/vendor_dlkm.log"
    touch "$RUN/vendor_dlkm.done"
fi

# Roots from before the firmware was flattened keep the maps in image/.
if [ -d "$FW/image" ]; then
    for j in "$FW"/image/*.jsn; do
        [ -e "$j" ] || continue
        [ -e "$FW/${j##*/}" ] || ln -s "image/${j##*/}" "$FW/${j##*/}"
    done
fi

rproc_by_name() {
    for r in /sys/class/remoteproc/remoteproc*; do
        [ -r "$r/name" ] || continue
        case "$(cat "$r/name")" in $1) echo "$r" ;; esac
    done
}
i=0
while [ -z "$(rproc_by_name '*adsp*')" ] && [ "$i" -lt 30 ]; do sleep 1; i=$((i + 1)); done
[ -n "$(rproc_by_name '*adsp*')" ] || say "no ADSP remoteproc after 30 s"

# 2. PD mapper. Stage 2 writes "sun" here when the kernel's qcom_pd_mapper
# carries the sun line.
patched=""
[ "$(cat /usr/lib/eidolon-live/pdm-kernel 2>/dev/null)" = sun ] && patched=1
pdm=user
[ -n "$patched" ] && pdm=kernel
[ "${EIDOLON_PDM:-}" = user ] && pdm=user
# The flag only says the module knows this SoC; nothing loads it (it is in
# none of LineageOS's lists). Without any PD mapper the ADSP's audio PD is
# never reported up: no APM, no sound card (2026-12-19). Load it here, or
# fall back to pd-mapper.
if [ "$pdm" = kernel ] && [ ! -d /sys/module/qcom_pd_mapper ]; then
    ko="$(find /usr/lib/eidolon-live/modules /lib/modules -name qcom_pd_mapper.ko 2>/dev/null | head -n 1)"
    if [ -n "$ko" ] && insmod "$ko" 2>/dev/null; then
        say "PD mapper: loaded $ko"
    else
        say "qcom_pd_mapper did not load (${ko:-no module file}); pd-mapper instead"
        pdm=user
    fi
fi
if [ "$pdm" = kernel ]; then
    say "PD mapper: the kernel's (qcom_pd_mapper)"
elif pidof pd-mapper >/dev/null; then
    say "PD mapper: pd-mapper already running"
elif [ -x "$BIN/pd-mapper" ]; then
    # Two locators would both answer the DSPs: the kernel's goes first.
    if [ -n "$patched" ] && [ -d /sys/module/qcom_pd_mapper ]; then
        rmmod qcom_pd_mapper 2>/dev/null || say "qcom_pd_mapper could not be unloaded"
    fi
    setsid "$BIN/pd-mapper" > "$RUN/pd-mapper.log" 2>&1 < /dev/null &
    sleep 1
    if pidof pd-mapper >/dev/null; then say "PD mapper: pd-mapper started"
    else say "pd-mapper stopped at once, see $RUN/pd-mapper.log"; fi
else
    say "no PD mapper: $BIN/pd-mapper is missing (root built without the qcom tools)"
fi

# Qualcomm's driver starts with recovery off, and then a crash of any DSP is a
# kernel panic (qcom_q6v5.c). Android's boot turns it on (ssr_setup); so do we:
# a DSP that crashes is restarted, and the phone goes on.
for r in /sys/class/remoteproc/remoteproc*/recovery; do
    [ -w "$r" ] && [ "$(cat "$r")" != enabled ] && echo enabled > "$r" 2>/dev/null
done

# 3. DSPs, never the modem.
for pat in '*adsp*' '*cdsp*' '*soccp*'; do
    for r in $(rproc_by_name "$pat"); do
        n="$(cat "$r/name")"
        case "$n" in *mss*|*modem*|*mpss*) continue ;; esac
        if [ "$(cat "$r/state")" = running ]; then
            say "$n already running"
            continue
        fi
        # The write can fail although the DSP comes up (build 39: ADSP
        # reported "did not start" and was running), so the state decides.
        err="$(echo start 2>&1 > "$r/state")" || true
        i=0
        while [ "$(cat "$r/state")" != running ] && [ "$i" -lt 20 ]; do
            sleep 0.5; i=$((i + 1))
        done
        if [ "$(cat "$r/state")" = running ]; then
            say "$n started"
        else
            say "$n did not start: state $(cat "$r/state"), ${err:-no error} (firmware $(cat "$r/firmware" 2>/dev/null))"
        fi
    done
done
# The modem and Wi-Fi only need the DSPs and the PD mapper. Mark them done
# before the GPU and the status waits below.
touch "$RUN/coproc.done"

# 4. GPU.
if [ ! -d /sys/module/msm_kgsl ]; then
    modprobe msm_kgsl 2>/dev/null || say "msm_kgsl did not load"
fi
[ -e /dev/kgsl-3d0 ] && say "GPU: /dev/kgsl-3d0"

sleep 15
say "power supplies: $(ls /sys/class/power_supply 2>/dev/null | tr '\n' ' ')"
[ -d /sys/class/power_supply/battery ] &&
    say "battery: $(cat /sys/class/power_supply/battery/capacity 2>/dev/null)%"
