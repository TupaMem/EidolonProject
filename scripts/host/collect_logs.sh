#!/usr/bin/env bash
# Collect logs from the phone after a trial run, into one archive on the PC.
#
#   bash scripts/host/collect_logs.sh [OUT_DIR]      (default: current folder)
#
# Read-only on the phone. It takes the first way that answers:
#   1. ssh root@172.16.42.1 (full OS or live mode over the USB cable):
#      the full OS runs eidolon-collect-logs (package eidolon-debug) and the archive
#      is copied back; live mode has no eidolon-collect-logs, so dmesg and the
#      /run/eidolon* logs are read directly.
#   2. adb in recovery: the kernel log of the failed boot (pstore), and the
#      Arch journal from userdata (eidolon/arch/var/log/journal) if /data mounts.
#   3. adb in Android: pstore (needs root adb), getprop, the last kernel log.
# It prints the path of the archive to send back.
#
# Test hooks: EIDOLON_SSH, EIDOLON_SCP, EIDOLON_ADB (tool paths), EIDOLON_HOST (address).
set -Eeuo pipefail
# Settings and folders under the old names still work for now (scripts/lib/old-names.sh).
source "$(dirname "${BASH_SOURCE[0]}")/../lib/old-names.sh"

OUT="${1:-.}"
SSH="${EIDOLON_SSH:-ssh}"
SCP="${EIDOLON_SCP:-scp}"
ADB="${EIDOLON_ADB:-adb}"
HOST="${EIDOLON_HOST:-172.16.42.1}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
W="$(mktemp -d)"
D="$W/eidolon-pc-logs-$STAMP"
mkdir -p "$D" "$OUT"
trap 'rm -rf "$W"' EXIT
SSHOPT=(-o ConnectTimeout=5 -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR)

say() { echo "[*] $*" >&2; }

finish() {
    tar -C "$W" -czf "$OUT/eidolon-pc-logs-$STAMP.tar.gz" "eidolon-pc-logs-$STAMP"
    echo "$OUT/eidolon-pc-logs-$STAMP.tar.gz"
    exit 0
}

# 1. ssh
if "$SSH" "${SSHOPT[@]}" "root@$HOST" true 2>/dev/null; then
    if "$SSH" "${SSHOPT[@]}" "root@$HOST" 'command -v eidolon-collect-logs' >/dev/null 2>&1; then
        say "full OS over ssh: running eidolon-collect-logs"
        remote="$("$SSH" "${SSHOPT[@]}" "root@$HOST" 'eidolon-collect-logs /tmp' | tail -n 1)"
        case "$remote" in /tmp/eidolon-logs-*.tar.gz) ;; *) echo "[!] unexpected answer: $remote" >&2; exit 1 ;; esac
        "$SCP" "${SSHOPT[@]}" "root@$HOST:$remote" "$OUT/"
        echo "$OUT/$(basename "$remote")"
        exit 0
    fi
    say "live mode over ssh"
    "$SSH" "${SSHOPT[@]}" "root@$HOST" 'dmesg' > "$D/dmesg.txt" 2>&1 || true
    "$SSH" "${SSHOPT[@]}" "root@$HOST" 'for f in /run/eidolon*; do [ -f "$f" ] && { echo "== $f"; cat "$f"; }; done; uname -a; cat /proc/cmdline' \
        > "$D/run-eidolon.txt" 2>&1 || true
    finish
fi

# 2 and 3. adb
state="$("$ADB" devices 2>/dev/null | awk 'NR > 1 && ($2 == "recovery" || $2 == "device") {print $2}' | head -n 1)"
[ -n "$state" ] || { echo "[!] no phone answers: no ssh at $HOST and no adb (Android or recovery)" >&2; exit 1; }
# A command that fails on the phone (no file, no tool in this recovery) must
# not end the collection: keep what came back and go on.
ash() { "$ADB" shell "$@" 2>&1 | tr -d '\r' || true; }
if [ "$state" = device ]; then
    "$ADB" root >/dev/null 2>&1 || true
    sleep 2
    "$ADB" wait-for-device
fi
say "adb in $state; reading the phone"
ash 'id; getprop ro.product.device; getprop ro.build.fingerprint; getprop ro.boot.slot_suffix' > "$D/phone.txt"
# pstore needs root. Android without adb root: try su (Magisk, KernelSU);
# the phone may ask to allow it on its screen.
SU=""
if [ "$state" = device ] && ! ash 'id -u' | grep -qx 0; then
    if ash "su -c 'id -u'" | grep -qx 0; then
        SU=1; say "root through su"
    else
        say "no root in Android: pstore and dmesg may come back empty"
    fi
fi
rsh() { if [ -n "$SU" ]; then ash "su -c '$1'"; else ash "$1"; fi; }
say "pstore (log of the previous boot)"
rsh 'ls -l /sys/fs/pstore/; for f in /sys/fs/pstore/*; do [ -f "$f" ] && { echo "== $f"; cat "$f"; }; done' > "$D/pstore.txt"
rsh 'dmesg' > "$D/dmesg-now.txt"
rsh 'cat /proc/last_kmsg 2>/dev/null; ls -l /sys/fs/pstore /proc/last_kmsg 2>&1; mount | grep -i pstore' > "$D/last-kmsg.txt"
if [ "$state" = recovery ]; then
    ash 'mount /data 2>/dev/null; ls -la /data/eidolon /data/eidolon/arch/var/log/journal 2>&1' > "$D/userdata.txt"
    if ash 'test -d /data/eidolon/arch/var/log/journal && echo yes' | grep -qx yes; then
        "$ADB" pull /data/eidolon/arch/var/log/journal "$D/journal" >/dev/null 2>&1 ||
            echo "journal pull failed" >> "$D/userdata.txt"
    fi
    ash 'cat /tmp/recovery.log' > "$D/recovery.log"
else
    ash 'getprop' > "$D/getprop.txt"
fi
finish
