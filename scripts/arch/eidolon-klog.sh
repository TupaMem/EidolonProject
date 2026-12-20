#!/usr/bin/env bash
# eidolon-klog: keeps the kernel log in /var/log/eidolon/kernel.log (and .1), so it
# outlives the kernel's ring buffer, which the lines below fill in seconds.
# Started at boot (systemd: eidolon-klog.service; busybox init: respawn). Lines
# that repeat for ever in live mode are left out; dmesg still has them.
# busybox init starts this with a short PATH.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}"
set -Euo pipefail

# profile: kernel lines that repeat for ever on this phone in live mode: the
# charger driver's retries (about 30 a second), the IPA asking for its
# firmware twice a second, the USB audio switch's reset poll every 15 s.
NOISE="${EIDOLON_KLOG_NOISE:-OPLUS_CHG|ipa_fws|ipa_smmu_perph_cb_probe|wcd_usbss_is_in_reset}"
# Rotate at this size (bytes); one old file is kept.
MAX="${EIDOLON_KLOG_MAX:-16777216}"
case "$MAX" in ''|*[!0-9]*) MAX=16777216 ;; esac

DIR=/var/log/eidolon
mkdir -p "$DIR"
dmesg -w | grep --line-buffered -vE "$NOISE" |
    awk -v f="$DIR/kernel.log" -v max="$MAX" '
        { print >> f; fflush(f); n += length($0) + 1
          if (n > max) { close(f); system("mv -f \"" f "\" \"" f ".1\""); n = 0 } }'
