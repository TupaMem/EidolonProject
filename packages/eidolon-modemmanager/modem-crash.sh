#!/usr/bin/env bash
# modem-crash: ModemManager's unit runs this after each end of the daemon. If that was a crash,
# it keeps what explains it, since the journal is in RAM (docs/MOBILE_DATA.md):
#
#   /var/lib/eidolon/modem-crash/DATE.txt   the last $KEEP, only for root
#
# The daemon must be back soon and the core dump takes a moment, so the writing is a unit of its own.
set -u
export PATH="${PATH:+$PATH:}/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin" LC_ALL=C
DIR="${EIDOLON_MODEM_CRASH_DIR:-/var/lib/eidolon/modem-crash}"
KLOG="${EIDOLON_MODEM_CRASH_KLOG:-/var/log/eidolon/kernel.log}"
RPROC="${EIDOLON_MODEM_CRASH_RPROC:-/sys/class/remoteproc}"
WAIT="${EIDOLON_MODEM_CRASH_WAIT:-15}"   # s for the core dump
KEEP=5

if [ "${1:-}" != write ]; then
    # systemd's words for how the daemon ended (systemd.exec(5)).
    case "${SERVICE_RESULT:-success}" in success) exit 0 ;; esac
    exec systemd-run --quiet --no-block --collect -p Type=oneshot \
        "$(readlink -f "$0")" write "$SERVICE_RESULT" "${EXIT_CODE:-}" "${EXIT_STATUS:-}" "$(date +%s)"
fi

result="$2" code="$3" status="$4" at="$5"
umask 077
mkdir -p "$DIR" || exit 1
out="$DIR/$(date -d "@$at" +%Y%m%d-%H%M%S).txt"
{
    echo "ModemManager ended: $result, $code $status, $(date -d "@$at" '+%F %T')"
    echo "up since: $(uptime -s 2>/dev/null)"
    for r in "$RPROC"/remoteproc*; do
        [ -r "$r/name" ] && echo "$(cat "$r/name"): $(cat "$r/state" 2>/dev/null), recovery $(cat "$r/recovery" 2>/dev/null)"
    done
    echo; echo "== The kernel about the modem, last lines"
    { [ -r "$KLOG" ] && tail -n 4000 "$KLOG" || dmesg; } 2>/dev/null | grep -iE 'remoteproc|mss|modem|qrtr|rmnet|ipa|ssr|sysmon' | tail -n 60
    echo; echo "== ModemManager, last lines"
    journalctl -u ModemManager --no-pager -o short-precise --since "@$((at - 600))" --until "@$((at + 1))" 2>/dev/null | tail -n 200
    echo; echo "== Where it was"
    i=0
    until core="$(coredumpctl info --no-pager --since "@$((at - 60))" /usr/lib/eidolon/ModemManager 2>/dev/null)" && [[ $core == *"Stack trace"* ]]; do
        i=$((i + 1)); [ "$i" -le "$WAIT" ] || break; sleep 1
    done
    echo "${core:-no core dump}"
} > "$out"
# shellcheck disable=SC2012 # our own names, with no spaces
ls -1t "$DIR"/*.txt | tail -n +$((KEEP + 1)) | while read -r f; do rm -f -- "$f"; done
echo "ModemManager crashed ($result, $status): $out"
