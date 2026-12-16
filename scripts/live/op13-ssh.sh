#!/usr/bin/env bash
# Another SSH window to the phone in a live boot, for example for
# op13-dmesg while trying something in the first one:
#   bash scripts/live/op13-ssh.sh [command...]
# Live mode makes a new host key on every boot (the root runs from RAM), so
# the key is neither checked nor saved: plain ssh would warn that it changed.
# 172.16.42.1 is only reachable over the USB cable to that one phone.
exec ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR \
    "root@${OP13_PHONE_ADDR:-172.16.42.1}" "$@"
