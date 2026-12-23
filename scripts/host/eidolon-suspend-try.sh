#!/usr/bin/env bash
# Can the phone sleep and wake up again? One step after another, on battery
# (docs/POWER.md, "Suspend"); a log on the PC:
#
#   bash scripts/host/eidolon-suspend-try.sh
#   bash scripts/host/eidolon-suspend-try.sh long [MIN]   # asleep for MIN minutes (15): the draw
#
# Copies eidolon-power and the profiles into the phone's RAM and starts
# "eidolon-power suspend-trial" there. With the cable pulled it goes through
# the kernel's pm_test (freezer, devices, platform, processors, core: that far
# and back after 5 s), then sleeps for 30 s for real, and ends at the first step
# that fails. The screen blinks once before step 1, twice before step 2 and so
# on: if the phone hangs, that number says where. Nothing is written to the
# phone's partitions, but a hang needs a restart by hand (hold power and volume
# up), so close your work first.
set -Eeuo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
DEV="$HERE/profiles/device/${EIDOLON_DEVICE:-oneplus-dodge}.toml"
[ -f "$DEV" ] || { echo "[!] no $DEV" >&2; exit 1; }
SOC="$HERE/profiles/soc/$(sed -n 's/^soc = "\([a-z0-9._-]*\)".*/\1/p' "$DEV" | head -n 1).toml"
[ -f "$SOC" ] || { echo "[!] no $SOC" >&2; exit 1; }
TRIAL=suspend-trial
if [ "${1:-}" = long ]; then
    MIN="${2:-15}"
    case "$MIN" in ''|*[!0-9]*|0*) echo "[!] minutes: a number" >&2; exit 2 ;; esac
    TRIAL="sleep-trial $MIN"
fi
SSH=(bash "${EIDOLON_SSH:-$HERE/scripts/live/eidolon-ssh.sh}")
LOG="eidolon-suspend-$(date +%Y%m%d-%H%M%S).txt"
D=/run/eidolon-suspend-try
tmp="$(mktemp -d)"; trap 'rm -rf -- "$tmp"' EXIT
cp "$HERE/scripts/arch/eidolon-power.sh" "$tmp/"; cp "$DEV" "$tmp/device.toml"; cp "$SOC" "$tmp/soc.toml"

echo "[*] The phone may hang and need a restart by hand. Close what is open on it, stop the Android" >&2
echo "[*] container if it runs, switch the screen on, and press Enter (Ctrl-C: not now)." >&2
read -r _ || true
tar -C "$tmp" -cf - . | "${SSH[@]}" "set -e; rm -rf $D; mkdir -p $D; tar -C $D -xf -
    EIDOLON_POWER_PROFILE=$D setsid nohup bash $D/eidolon-power.sh $TRIAL > $D/log 2>&1 < /dev/null &"
if [ "$TRIAL" != suspend-trial ]; then
    echo "[*] Pull the cable now and leave the phone alone for $MIN minutes; the screen stays dark." >&2
else
    echo "[*] Pull the cable now and count the blinks of the screen: 1 to 6, a few seconds between them." >&2
    echo "[*] After six blinks it sleeps for 30 s and wakes by itself; if not, press its power key." >&2
    echo "[*] The screen going dark for 4 s and back means: finished, however it went. That takes 1 to 5 minutes." >&2
fi
echo "[*] Then plug the cable in and press Enter." >&2
read -r _ || true
for _ in $(seq "${EIDOLON_POWER_TRIES:-24}"); do
    "${SSH[@]}" "cat $D/log" < /dev/null > "$LOG" 2>/dev/null && grep -q '^trial: done' "$LOG" && break
    sleep 5
done
grep -E '^(########|trial:|before:|after:|eidolon-power:|suspend-test:|failed_|last_|Wi-Fi:|==|battery |sleep [0-9]|-- .*, try)' "$LOG" >&2 || true
grep -q '^trial: done' "$LOG" ||
    { echo "[!] no finished log came back: the phone hung or restarted. After how many blinks? What there is: $LOG" >&2; exit 1; }
echo "[+] send $LOG" >&2
