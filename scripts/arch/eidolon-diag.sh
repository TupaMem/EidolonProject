#!/usr/bin/env bash
# eidolon-diag: run a diagnostic command with limits, so a stuck tool cannot
# pin a core or heat the phone.  This kernel has no CFS bandwidth control
# (CONFIG_CFS_BANDWIDTH is off), so CPUQuota= cannot do this; a wall timeout,
# RLIMIT_CPU and (as root) a low uclamp max are the tools that work here.
#
#   eidolon-diag [-w SECONDS] [-c CPU_SECONDS] [-m UCLAMP_MAX] [-n NICE] -- COMMAND [ARG...]
#
# Defaults: 120 s wall, 60 CPU-seconds (hard kill 5 s later), uclamp max
# 200 (keeps the task on little cores), nice 10.  uclamp needs
# CAP_SYS_NICE, so it is applied only as root; the other limits always are.
set -Eeuo pipefail

wall="${EIDOLON_DIAG_WALL:-120}"
cpu="${EIDOLON_DIAG_CPU:-60}"
clamp="${EIDOLON_DIAG_UCLAMP:-200}"
nice_n="${EIDOLON_DIAG_NICE:-10}"

usage() {
    echo "usage: eidolon-diag [-w SECONDS] [-c CPU_SECONDS] [-m UCLAMP_MAX] [-n NICE] -- COMMAND [ARG...]" >&2
    exit 2
}

while getopts ":w:c:m:n:h" opt; do
    case "$opt" in
        w) wall="$OPTARG" ;;
        c) cpu="$OPTARG" ;;
        m) clamp="$OPTARG" ;;
        n) nice_n="$OPTARG" ;;
        h) usage ;;
        :) echo "eidolon-diag: -$OPTARG needs an argument" >&2; exit 2 ;;
        \?) echo "eidolon-diag: no option -$OPTARG" >&2; exit 2 ;;
    esac
done
shift $((OPTIND - 1))

[ "$#" -gt 0 ] || usage
case "$wall" in ''|*[!0-9]*|0) echo "eidolon-diag: wall must be a positive integer" >&2; exit 2 ;; esac
case "$cpu" in ''|*[!0-9]*|0) echo "eidolon-diag: cpu must be a positive integer" >&2; exit 2 ;; esac
case "$clamp" in ''|*[!0-9]*) echo "eidolon-diag: uclamp must be 0..1024" >&2; exit 2 ;; esac
[ "$clamp" -le 1024 ] || { echo "eidolon-diag: uclamp must be 0..1024" >&2; exit 2; }
case "$nice_n" in ''|*[!0-9]*) echo "eidolon-diag: nice must be a non-negative integer" >&2; exit 2 ;; esac
[ "$nice_n" -le 19 ] || { echo "eidolon-diag: nice must be 0..19" >&2; exit 2; }

runner=(timeout --kill-after=5 "$wall" prlimit --cpu="$cpu:$((cpu + 5))")
if [ "$(id -u)" = 0 ] && command -v uclampset >/dev/null 2>&1; then
    runner+=(uclampset -M "$clamp")
fi
if command -v nice >/dev/null 2>&1; then
    runner+=(nice -n "$nice_n")
fi
exec "${runner[@]}" "$@"
