#!/usr/bin/env bash
# eidolon-klog: keeps the kernel log in /var/log/eidolon/kernel.log (and .1), so it
# outlives the kernel's ring buffer, which the lines below fill in minutes.
# Started at boot (systemd: eidolon-klog.service; busybox init: respawn). Lines
# that repeat for ever in live mode are left out; dmesg still has them.
#
# It looks every 5 s and takes all new lines at once: woken for each of the 30 lines a
# second, three programs kept the processor from sleeping (docs/POWER.md). A kernel that
# hangs takes the last seconds with it; `dmesg -w` over SSH still has every line at once.
# busybox init starts this with a short PATH.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}" LC_ALL=C
set -Euo pipefail

# profile: kernel lines that repeat for ever on this phone in live mode: the
# charger driver's retries (about 30 a second), the IPA asking for its
# firmware twice a second, the USB audio switch's reset poll every 15 s.
NOISE="${EIDOLON_KLOG_NOISE:-OPLUS_CHG|ipa_fws|ipa_smmu_perph_cb_probe|wcd_usbss_is_in_reset}"
# Rotate at this size (bytes); one old file is kept.
MAX="${EIDOLON_KLOG_MAX:-16777216}"
case "$MAX" in ''|*[!0-9]*) MAX=16777216 ;; esac
EVERY="${EIDOLON_KLOG_EVERY:-5}"   # s
case "$EVERY" in ''|*[!0-9]*|0) EVERY=5 ;; esac

DIR="${EIDOLON_KLOG_DIR:-/var/log/eidolon}"
mkdir -p "$DIR"

# All records there are now. dd ends with "Resource temporarily unavailable" at the last
# one; with "Broken pipe" the ring buffer overran us, and the next read goes on at its oldest.
drain() {
    local why
    while :; do
        { why="$(dd bs=8192 iflag=nonblock status=none <&3 2>&1 >&4)"; } 4>&1
        case "$why" in *"Broken pipe"*) ;; *) break ;; esac
    done
    echo   # the end of a batch: write it out
}

# A stop still takes what is there: the writer below ends only when this side does.
trap : TERM INT
{
    go=1
    trap 'go=0; kill "$!" 2>/dev/null' TERM INT
    while [ "$go" = 1 ]; do drain; sleep "$EVERY" & wait "$!"; done
    drain
} 3< "${EIDOLON_KLOG_SRC:-/dev/kmsg}" | (trap '' TERM INT; exec ${EIDOLON_KLOG_AWK:-awk} -v f="$DIR/kernel.log" -v max="$MAX" -v noise="$NOISE" '
    # A record: "6,1234,5678901,-;text", then lines that begin with a space (its device).
    function out(line) { print line >> f; n += length(line) + 1 }
    $0 == "" { fflush(f); if (n > max) { close(f); system("mv -f \"" f "\" \"" f ".1\""); n = 0 }; next }
    /^ / { next }
    { i = index($0, ";"); if (!i || split(substr($0, 1, i - 1), h, ",") < 3) next
      t = sprintf("[%5d.%06d] ", int(h[3] / 1000000), h[3] % 1000000)
      if (seq != "" && h[2] > seq + 1) out(t "eidolon-klog: " h[2] - seq - 1 " lines lost")
      seq = h[2]; s = substr($0, i + 1)
      if (s ~ noise) next
      gsub(/\\x09/, "\t", s); gsub(/\\x0a/, "\n" t, s); gsub(/\\x5c/, "\\", s)
      out(t s) }')
