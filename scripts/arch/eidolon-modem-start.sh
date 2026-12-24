#!/bin/sh
# Starts the modem in a live boot, by hand, as root on the phone. UNTESTED.
#   eidolon-modem-start           read the EFS from this phone (needs EIDOLON_EFS=1)
#   eidolon-modem-start DIR       take the EFS files from DIR (copied from the PC)
#
# The modem keeps its calibration and IMEI in a few partitions (the EFS) and
# asks the rmtfs service for them. Here rmtfs never sees a partition:
#   1. with EIDOLON_EFS=1, the UFS driver goes in now (not at boot), every disk
#      and partition is set read-only before anything reads it, and only the
#      EFS partitions are read, each twice; both reads must give the same
#      SHA-256. Nothing is mounted.
#   2. the copies sit in RAM (/run/efs) and rmtfs serves them with -r: what
#      the modem writes stays in RAM and is lost at reboot.
#   3. you see the copies and their checksums, then type yes to start the
#      modem (remoteproc mss). Wi-Fi gets its MAC from the modem after that.
# rmtfs is never started with -P (partitions) or -s (it would start the modem
# itself). A reboot leaves the phone exactly as it was.
set -u
export PATH=/usr/local/sbin:/usr/local/bin:/usr/bin:/usr/sbin:/bin
RUN=/run/eidolon-live
EFS=/run/efs
EFSMOD=/usr/lib/eidolon-live/efs
BIN=/usr/local/bin
mkdir -p "$RUN"
say() { echo "eidolon-modem-start: $*"; echo "eidolon-modem-start: $*" > /dev/kmsg 2>/dev/null; }
die() { say "stopped: $*"; exit 1; }
[ "$(id -u)" = 0 ] || die "run it as root"

mss=""
for r in /sys/class/remoteproc/remoteproc*; do
    [ -r "$r/name" ] || continue
    case "$(cat "$r/name")" in *mss*|*modem*|*mpss*) mss="$r" ;; esac
done
[ -n "$mss" ] || die "no modem remoteproc; run eidolon-coproc first"
[ "$(cat "$mss/state")" != running ] || die "the modem is already running"
[ -e "$RUN/coproc.done" ] || say "eidolon-coproc has not finished; the PD mapper may be missing"
for t in rmtfs qrtr-lookup; do
    [ -x "$BIN/$t" ] || die "$BIN/$t missing (root built without the qcom tools)"
done
pidof rmtfs >/dev/null && die "rmtfs already runs; reboot to start over"

# Names rmtfs asks for (its -o folder) and the partition each comes from.
# The OnePlus NV backups are taken from the slot the phone booted.
slot="$(sed -n 's/.*androidboot.slot_suffix = "\(_[ab]\)".*/\1/p' /proc/bootconfig 2>/dev/null | head -n 1)"
[ -n "$slot" ] || slot="$(tr ' ' '\n' < /proc/cmdline | sed -n 's/^androidboot.slot_suffix=//p' | head -n 1)"
[ -n "$slot" ] || slot=_a
MAP="modem_fs1:modemst1 modem_fs2:modemst2 modem_fsc:fsc modem_fsg:fsg oem_stanvbk:oplusstanvbk$slot oem_dycnvbk:oplusdycnvbk"

mkdir -p "$EFS"
chmod 0700 "$EFS"
if [ $# -ge 1 ]; then
    # --- From files --------------------------------------------------------
    src="$1"
    [ -f "$src/modem_fs1" ] && [ -f "$src/modem_fs2" ] || die "$src has no modem_fs1 and modem_fs2"
    for m in $MAP; do
        f="${m%%:*}"
        [ -f "$src/$f" ] && cp -- "$src/$f" "$EFS/$f"
    done
else
    # --- From this phone, read-only ----------------------------------------
    [ -r "$EFSMOD/modules.load" ] ||
        die "this boot has no EFS mode; start it with EIDOLON_EFS=1, or give a folder with the files"
    ro_all() {
        for b in /sys/block/*; do
            n="${b##*/}"
            case "$n" in loop*|ram*|zram*|dm-*) continue ;; esac
            for p in "$b" "$b"/"$n"*; do
                [ -e "$p/dev" ] || continue
                pn="${p##*/}"
                [ -b "/dev/$pn" ] || mknod "/dev/$pn" b $(tr ':' ' ' < "$p/dev") 2>/dev/null
                blockdev --setro "/dev/$pn" 2>/dev/null
            done
        done
    }
    say "loading the UFS driver (read-only use)"
    # Up to three passes: a module whose dependency comes later in the list
    # loads on the next pass. Every disk is made read-only after each module.
    for pass in 1 2 3; do
        left=0
        while read -r m; do
            [ -f "$EFSMOD/$m.ko" ] || continue
            [ -d "/sys/module/$(echo "$m" | tr - _)" ] && continue
            say "+ $m (pass $pass)"
            if ! insmod "$EFSMOD/$m.ko" 2>>"$RUN/efs.err"; then
                echo "failed: $m (pass $pass)" >> "$RUN/efs.err"; left=1
            fi
            ro_all
        done < "$EFSMOD/modules.load"
        [ "$left" = 0 ] && break
    done
    [ "$left" = 0 ] || { say "some UFS modules did not load:"; tail -n 12 "$RUN/efs.err"; }
    # Partitions show up a moment after the driver; each round sets them read-only.
    want="modemst1 modemst2"
    i=0
    while [ "$i" -lt 30 ]; do
        ro_all
        miss=""
        for w in $want; do grep -qx "PARTNAME=$w" /sys/class/block/*/uevent 2>/dev/null || miss=1; done
        [ -z "$miss" ] && break
        sleep 1; i=$((i + 1))
    done
    ro_all
    part_of() {
        for u in /sys/class/block/*/uevent; do
            grep -qx "PARTNAME=$1" "$u" && { d="${u%/uevent}"; echo "${d##*/}"; return 0; }
        done
        return 1
    }
    for m in $MAP; do
        f="${m%%:*}"; p="${m#*:}"
        n="$(part_of "$p")" || { say "no partition $p (left out)"; continue; }
        disk="$(basename "$(dirname "$(readlink -f "/sys/class/block/$n")")")"
        [ "$(cat "/sys/class/block/$n/ro")" = 1 ] && [ "$(cat "/sys/block/$disk/ro" 2>/dev/null)" = 1 ] ||
            die "$p ($n) is not read-only; nothing was read"
        dd if="/dev/$n" of="$EFS/$f" bs=1M 2>/dev/null || die "reading $p failed"
        dd if="/dev/$n" of="$EFS/$f.again" bs=1M 2>/dev/null || die "reading $p again failed"
        a="$(sha256sum "$EFS/$f" | cut -d' ' -f1)"; b="$(sha256sum "$EFS/$f.again" | cut -d' ' -f1)"
        rm -f "$EFS/$f.again"
        [ "$a" = "$b" ] || die "$p gave two different reads; not starting the modem"
    done
fi
[ -f "$EFS/modem_fs1" ] && [ -f "$EFS/modem_fs2" ] || die "no modemst1/modemst2 copy"
chmod 0600 "$EFS"/*

echo
echo "EFS copies in RAM ($EFS), served read-only:"
for f in "$EFS"/*; do
    nz="$(tr -d '\0' < "$f" | wc -c)"
    printf '  %-12s %9s bytes  %8s non-zero  sha256 %.16s\n' "${f##*/}" "$(stat -c %s "$f")" "$nz" "$(sha256sum "$f" | cut -d' ' -f1)"
done
echo "Compare with your backup on the PC: sha256sum ~/op13-unique/partitions/{modemst1,modemst2}.img"
echo

# rmtfs's shared memory: the uio device named rmtfs.
uio=""
for u in /sys/class/uio/uio*; do
    [ "$(cat "$u/name" 2>/dev/null)" = rmtfs ] && uio="${u##*/}"
done
[ -n "$uio" ] || die "no uio device named rmtfs"
[ -c "/dev/$uio" ] || mknod "/dev/$uio" c $(tr ':' ' ' < "/sys/class/uio/$uio/dev")
ln -sf "/dev/$uio" /dev/qcom_rmtfs_uio1

setsid "$BIN/rmtfs" -r -v -o "$EFS" > "$RUN/rmtfs.log" 2>&1 < /dev/null &
i=0
while ! pidof rmtfs >/dev/null && [ "$i" -lt 20 ]; do sleep 0.5; i=$((i + 1)); done
pidof rmtfs >/dev/null || { tail -n 20 "$RUN/rmtfs.log"; die "rmtfs stopped"; }
say "rmtfs serves $EFS read-only (log $RUN/rmtfs.log)"
if [ -x "$BIN/tqftpserv" ] && ! pidof tqftpserv >/dev/null; then
    setsid "$BIN/tqftpserv" > "$RUN/tqftpserv.log" 2>&1 < /dev/null &
    say "tqftpserv started (modem config files from the firmware, writes go to /tmp)"
fi

if [ "${EIDOLON_MODEM_YES:-}" != 1 ]; then
    printf 'Start the modem now? Type yes: '
    read -r ans
    [ "$ans" = yes ] || { say "modem not started; rmtfs keeps running"; exit 0; }
fi
echo start > "$mss/state" || die "the modem did not start (dmesg)"
say "modem started"
i=0
while [ "$i" -lt 60 ] && [ "$(cat "$mss/state")" != running ]; do sleep 0.5; i=$((i + 1)); done
say "modem state: $(cat "$mss/state")"
dmesg | grep -iE 'mss|modem|rmtfs|sysmon|pdr|dms' | tail -n 25

# Wi-Fi asks the modem's Device Management Service (QMI service 2) for its
# MAC, and gives up 10 s after it is told to go on; so wait for DMS first.
dms_up() { "$BIN/qrtr-lookup" 2 2>/dev/null | awk 'NR > 1 && $1 == 2' | grep -q .; }
i=0
while [ "$i" -lt 180 ] && ! dms_up; do sleep 0.5; i=$((i + 1)); done
if dms_up; then
    say "the modem's DMS is up"
else
    say "no DMS from the modem after 90 s; Wi-Fi will not get its MAC (dmesg, $RUN/rmtfs.log)"
fi
# 2026-12-18: in a boot where 15000000.apps-smmu never bound, the Wi-Fi
# PCIe link (pci-msm-rc, cnss_pci) had started without its SMMU ("deferred
# probe timeout, ignoring dependency"), and the phone reset with no reason
# written right after "PCIe RC0 link initialized", when the Wi-Fi chip woke.
# So Wi-Fi is not woken without the SMMU; EIDOLON_WIFI_NO_SMMU=1 forces it.
SMMU_DEV=/sys/bus/platform/devices/15000000.apps-smmu
if [ -d "$SMMU_DEV" ] && [ ! -e "$SMMU_DEV/driver" ] && [ "${EIDOLON_WIFI_NO_SMMU:-0}" != 1 ]; then
    say "Wi-Fi not started: the apps SMMU is not bound in this boot, and waking the Wi-Fi chip without it resets the phone. Reboot the live system and try again."
    touch "$RUN/wifi-held-no-smmu"
elif [ -w /sys/kernel/cnss/fs_ready ]; then
    echo 1 > /sys/kernel/cnss/fs_ready
    say "Wi-Fi told to go on (cnss fs_ready); see: ip link; dmesg | grep -i cnss"
    wlan_up() { ip -br link 2>/dev/null | grep -iq wlan; }
    i=0
    while [ "$i" -lt 30 ] && ! wlan_up; do sleep 0.5; i=$((i + 1)); done
    ip -br link | grep -i wlan || say "no wlan interface yet"
fi

# Mobile data: open the modem's data pipes (docs/MOBILE_DATA.md). Under systemd
# udev has done it when the interface appeared, and this finds it open.
if command -v eidolon-rmnet >/dev/null; then
    say "$(eidolon-rmnet setup 2>&1)"
fi
