#!/usr/bin/env bash
# Another SSH window to the phone in a live boot, for example for
# eidolon-dmesg while trying something in the first one:
#   bash scripts/live/eidolon-ssh.sh [command...]
# Live mode makes a new host key on every boot (the root runs from RAM), so
# the key is neither checked nor saved: plain ssh would warn that it changed.
# 172.16.42.1 is only reachable over the USB cable to that one phone.
#
# If the phone's USB adapter came back without this PC's address (the gadget
# reconnects, for example when the ADSP starts), the address is put back
# first (sudo asks for your password).
# A session ends by itself some 20 s after the phone stopped answering.
# EIDOLON_SSH_NOFIX=1 leaves the PC's address alone (for a session in the background).
# Settings and folders under the old names still work for now (scripts/lib/old-names.sh).
source "$(dirname "${BASH_SOURCE[0]}")/../lib/old-names.sh"
PC_ADDR="${EIDOLON_PC_ADDR:-172.16.42.2}"
for n in /sys/class/net/*; do
    [ "${EIDOLON_SSH_NOFIX:-0}" != 1 ] || break
    d="$(readlink -f "$n/device" 2>/dev/null)" || continue
    while [ -n "$d" ] && [ "$d" != / ]; do
        if [ -f "$d/idVendor" ]; then
            if [ "$(cat "$d/idVendor"):$(cat "$d/idProduct")" = 1d6b:0104 ] &&
                ! ip -4 -o addr show dev "${n##*/}" | grep -q " $PC_ADDR/"; then
                echo "[*] ${n##*/} lost $PC_ADDR; adding it again" >&2
                sudo ip addr add "$PC_ADDR/24" dev "${n##*/}" && sudo ip link set "${n##*/}" up
            fi
            break
        fi
        d="${d%/*}"
    done
done
exec ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR \
    -o ConnectTimeout=10 -o ServerAliveInterval=5 -o ServerAliveCountMax=4 \
    "root@${EIDOLON_PHONE_ADDR:-172.16.42.1}" "$@"
