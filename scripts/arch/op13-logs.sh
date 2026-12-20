#!/usr/bin/env bash
# op13-logs: every log of this boot in one tar.gz, on the phone. Generic.
#
#   op13-logs          writes /tmp/op13-logs-TIME.tar.gz and prints its path
#   op13-logs -        writes the archive to stdout (the PC script pulls it
#                      this way: ssh ... op13-logs - > file)
#
# In it: /var/log (op13-firstboot, the kernel log op13-klog keeps, syslog,
# pacman.log), /run/op13-live (stage 2: boot log, module errors), the
# journal when systemd runs, dmesg now, op13-doctor, /etc/op13-release,
# uname, mounts, memory, temperatures and the deferred-probe list.
set -Euo pipefail

TO="${1:-}"
case "$TO" in ""|-) ;; *) echo "usage: op13-logs [-]" >&2; exit 2 ;; esac
stamp="$(date -u +%Y%m%d-%H%M%S)"
work="$(mktemp -d)"
trap 'rm -rf -- "$work"' EXIT
d="$work/op13-logs-$stamp"
mkdir -p "$d"
snap() { local name="$1"; shift; "$@" > "$d/$name" 2>&1 || true; }

[ -d /var/log ] && cp -a /var/log "$d/var-log" 2>/dev/null
[ -d /run/op13-live ] && cp -a /run/op13-live "$d/run-op13-live" 2>/dev/null
[ -f /etc/op13-release ] && cp /etc/op13-release "$d/" 2>/dev/null
snap dmesg.txt dmesg
if [ "$(cat /proc/1/comm 2>/dev/null)" = systemd ] && command -v journalctl >/dev/null; then
    snap journal.txt journalctl -b --no-pager -o short-monotonic
    snap failed-units.txt systemctl --failed --no-pager
fi
command -v op13-doctor >/dev/null && snap doctor.txt op13-doctor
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
    tar -C "$work" -czf - "op13-logs-$stamp"
else
    out="/tmp/op13-logs-$stamp.tar.gz"
    tar -C "$work" -czf "$out" "op13-logs-$stamp"
    echo "$out"
fi
