#!/usr/bin/env bash
# eidolon-logs: every log of this boot in one tar.gz, on the phone. Generic.
#
#   eidolon-logs          writes /tmp/eidolon-logs-TIME.tar.gz and prints its path
#   eidolon-logs -        writes the archive to stdout (the PC script pulls it
#                      this way: ssh ... eidolon-logs - > file)
#
# In it: /var/log (eidolon-firstboot, the kernel log eidolon-klog keeps, syslog,
# pacman.log), /run/eidolon-live (stage 2: boot log, module errors), the
# journal when systemd runs, dmesg now, eidolon-doctor, /etc/eidolon-release,
# uname, mounts, memory, temperatures and the deferred-probe list.
set -Euo pipefail

TO="${1:-}"
case "$TO" in ""|-) ;; *) echo "usage: eidolon-logs [-]" >&2; exit 2 ;; esac
stamp="$(date -u +%Y%m%d-%H%M%S)"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
d="$work/eidolon-logs-$stamp"
mkdir -p "$d"
snap() { local name="$1"; shift; "$@" > "$d/$name" 2>&1 || true; }

[ -d /var/log ] && cp -a /var/log "$d/var-log" 2>/dev/null
[ -d /run/eidolon-live ] && cp -a /run/eidolon-live "$d/run-eidolon-live" 2>/dev/null
[ -f /etc/eidolon-release ] && cp /etc/eidolon-release "$d/" 2>/dev/null
snap dmesg.txt dmesg
if [ "$(cat /proc/1/comm 2>/dev/null)" = systemd ] && command -v journalctl >/dev/null; then
    snap journal.txt journalctl -b --no-pager -o short-monotonic
    snap failed-units.txt systemctl --failed --no-pager
fi
command -v eidolon-doctor >/dev/null && snap doctor.txt eidolon-doctor
snap uname.txt uname -a
snap mounts.txt cat /proc/mounts
snap meminfo.txt cat /proc/meminfo
snap pressure.txt sh -c 'cat /proc/pressure/cpu /proc/pressure/memory /proc/pressure/io 2>/dev/null; echo "# /sys/fs/cgroup/memory.pressure"; cat /sys/fs/cgroup/memory.pressure 2>&1'
command -v oomctl >/dev/null && snap oomctl.txt oomctl
command -v systemd-cgtop >/dev/null && snap cgtop.txt systemd-cgtop -b -n 1 --depth=3
snap ps.txt ps -eo pid,ppid,stat,etime,comm,args
snap ip.txt ip -br addr
[ -r /sys/kernel/debug/devices_deferred ] && snap deferred.txt cat /sys/kernel/debug/devices_deferred
{ for z in /sys/class/thermal/thermal_zone*; do
      [ -r "$z/temp" ] && echo "$(cat "$z/type" 2>/dev/null) $(cat "$z/temp" 2>/dev/null)"
  done; } > "$d/thermal.txt" 2>/dev/null

if [ "$TO" = - ]; then
    tar -C "$work" -czf - "eidolon-logs-$stamp"
else
    out="/tmp/eidolon-logs-$stamp.tar.gz"
    tar -C "$work" -czf "$out" "eidolon-logs-$stamp"
    echo "$out"
fi
