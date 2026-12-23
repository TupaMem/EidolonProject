#!/usr/bin/env bash
# Can the phone sleep and wake up again? One step after another, with the
# kernel's log on the PC (docs/POWER.md, "Suspend"):
#
#   bash scripts/host/eidolon-suspend-try.sh
#
# The cable stays in. Steps: freezer, devices, platform, processors, core (the
# kernel's pm_test: each goes that far and comes back after 5 s), then, after an
# Enter, a real sleep of 30 s. It ends at the first step that fails or does not
# come back. Nothing is written to the phone's partitions, but a driver that
# hangs needs a restart by hand (hold power and volume up), so close your work.
set -Eeuo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SSH=(bash "${EIDOLON_SSH:-$HERE/scripts/live/eidolon-ssh.sh}")
WAIT="${EIDOLON_SUSPEND_TRIES:-40}"
LOG="eidolon-suspend-$(date +%Y%m%d-%H%M%S).txt"
D=/run/eidolon-suspend-try
klog=""
stop_klog() { [ -z "$klog" ] || { kill "$klog" 2>/dev/null || true; wait "$klog" 2>/dev/null || true; klog=""; }; }
trap stop_klog EXIT
say() { echo "[*] $*" >&2; }
end() { stop_klog; echo "[!] $*" | tee -a "$LOG" >&2; echo "[+] send $LOG" >&2; exit 1; }

echo "[*] The phone may hang and need a restart by hand. Close what is open on it, leave the cable in," >&2
echo "[*] stop the Android container if it runs, and press Enter (Ctrl-C: not now)." >&2
read -r _ || true
"${SSH[@]}" "set -e; mkdir -p $D; cat > $D/eidolon-power.sh; uname -r; cat /sys/power/state /sys/power/mem_sleep /sys/power/pm_test" \
    < "$HERE/scripts/arch/eidolon-power.sh" | tee "$LOG" || end "the phone does not answer, or has no /sys/power/pm_test"

step() {  # STAGE
    say "$1"
    echo "######## $1" >> "$LOG"
    # Only the new lines; the log goes on by itself when the cable's network comes back late.
    EIDOLON_SSH_NOFIX=1 "${SSH[@]}" "dmesg -W 2>/dev/null || dmesg -w" < /dev/null >> "$LOG" 2>/dev/null & klog=$!
    sleep "${EIDOLON_SUSPEND_PAUSE:-2}"
    "${SSH[@]}" "rm -f $D/out; { setsid nohup bash -c 'sleep 2; bash $D/eidolon-power.sh suspend-test $1; echo \"exit \$?\"' > $D/out 2>&1 < /dev/null & }" \
        < /dev/null || end "$1: could not start it"
    sleep "${EIDOLON_SUSPEND_AFTER:-9}"
    local i out=""
    for ((i = 0; i < WAIT; i++)); do
        out="$("${SSH[@]}" "cat $D/out" < /dev/null 2>/dev/null)" || out=""
        case "$out" in *"exit "[0-9]*) break ;; esac
        sleep 3
    done
    stop_klog
    case "$out" in *"exit "[0-9]*) ;; *) end "$1: the phone did not come back. This is the step that hangs it." ;; esac
    { echo "---- $1, result"; echo "$out"; echo "---- $1, kernel log after it"
      "${SSH[@]}" "dmesg | tail -n 300" < /dev/null || true; } >> "$LOG" 2>/dev/null
    echo "$out" | sed 's/^/    /' >&2
    case "$out" in *"exit 0") ;; *) end "$1: refused" ;; esac
}
for s in freezer devices platform processors core; do step "$s"; done
say "All test steps came back. Press Enter for a real sleep of 30 s: the phone wakes by itself, if not press its power key."
read -r _ || true
step real
echo "[+] it slept and came back: send $LOG" >&2
