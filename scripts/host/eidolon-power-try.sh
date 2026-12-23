#!/usr/bin/env bash
# What the heat and battery limits of eidolon-power change on the phone, in
# one log on the PC. The phone needs no new image:
#
#   bash scripts/host/eidolon-power-try.sh [SECONDS [LEVEL...]]
#
# Copies eidolon-power and the profiles into the phone's RAM and starts
# "eidolon-power trial" there: with the cable pulled and the screen dark it
# measures without the limits, with them and without them again, SECONDS each
# (120); with LEVELs, once at each of these dark levels. Then plug the cable back in. Nothing is written to the phone's
# partitions; the clock limits last as long as the trial, and it never suspends.
set -Eeuo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SECS="${1:-120}"
case "$SECS" in ''|*[!0-9]*) echo "usage: $0 [SECONDS [LEVEL...]]" >&2; exit 2 ;; esac
[ $# = 0 ] || shift
for l in "$@"; do case "$l" in ''|*[!0-9]*) echo "[!] a level is a number: $l" >&2; exit 2 ;; esac; done
PHASES=$(($# > 0 ? $# + 2 : 3))
DEV="$HERE/profiles/device/${EIDOLON_DEVICE:-oneplus-dodge}.toml"
[ -f "$DEV" ] || { echo "[!] no $DEV" >&2; exit 1; }
SOC="$HERE/profiles/soc/$(sed -n 's/^soc = "\([a-z0-9._-]*\)".*/\1/p' "$DEV" | head -n 1).toml"
[ -f "$SOC" ] || { echo "[!] no $SOC" >&2; exit 1; }
SSH=(bash "${EIDOLON_SSH:-$HERE/scripts/live/eidolon-ssh.sh}")
LOG="eidolon-power-$(date +%Y%m%d-%H%M%S).txt"
D=/run/eidolon-power-try
tmp="$(mktemp -d)"; trap 'rm -rf -- "$tmp"' EXIT
cp "$HERE/scripts/arch/eidolon-power.sh" "$tmp/"; cp "$DEV" "$tmp/device.toml"; cp "$SOC" "$tmp/soc.toml"

echo "[*] to the phone's RAM" >&2
tar -C "$tmp" -cf - . | "${SSH[@]}" "set -e; rm -rf $D; mkdir -p $D; tar -C $D -xf -
    EIDOLON_POWER_PROFILE=$D setsid nohup bash $D/eidolon-power.sh trial $SECS $* > $D/log 2>&1 < /dev/null &"
echo "[*] Pull the cable now and leave the phone alone: its screen goes dark by itself." >&2
echo "[*] It lights up again after about $(((SECS * PHASES + 30 * PHASES) / 60 + 1)) minutes. Then plug the cable in and press Enter." >&2
read -r _ || true
for _ in $(seq "${EIDOLON_POWER_TRIES:-60}"); do
    "${SSH[@]}" "cat $D/log" < /dev/null > "$LOG" 2>/dev/null && grep -q '^trial: done' "$LOG" && break
    sleep 5
done
grep -q '^trial: done' "$LOG" || { echo "[!] no finished trial came back; what there is: $LOG" >&2; exit 1; }
cat "$LOG"
echo "[+] $LOG" >&2
