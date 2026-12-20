#!/usr/bin/env bash
# eidolon-app: run a program in its own systemd user scope, so it can be frozen
# and thawed (systemctl --user freeze/thaw) or picked by systemd-oomd
# without taking the compositor down; --background puts it in
# background.slice at nice 10, like Android's background apps.
#
#   eidolon-app [--background] [-n NAME] -- COMMAND [ARG...]
set -Eeuo pipefail

bg=0 name=""
usage() {
    echo "usage: eidolon-app [--background] [-n NAME] -- COMMAND [ARG...]" >&2
    exit 2
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --) shift; break ;;
        --background|-b) bg=1; shift ;;
        -n|--name)
            [ "$#" -ge 2 ] || { echo "eidolon-app: $1 needs an argument" >&2; exit 2; }
            name="$2"; shift 2 ;;
        --name=*) name="${1#*=}"; shift ;;
        -h|--help) usage ;;
        -*) echo "eidolon-app: no option $1" >&2; exit 2 ;;
        *) break ;;
    esac
done

[ "$#" -gt 0 ] || usage
command -v systemd-run >/dev/null 2>&1 || { echo "eidolon-app: systemd-run not found" >&2; exit 1; }

base="${name:-$(basename -- "$1")}"
base="${base//[^A-Za-z0-9_.-]/-}"
base="${base:0:32}"
[ -n "$base" ] || base=app
slice=app.slice
[ "$bg" = 1 ] && slice=background.slice

unit="eidolon-$base.scope"
n=2
while command -v systemctl >/dev/null 2>&1 && systemctl --user -q is-active "$unit" 2>/dev/null; do
    unit="eidolon-$base-$n.scope"
    n=$((n + 1))
done

run=(systemd-run --user --scope --quiet --collect --slice="$slice"
    --description="eidolon-app: $1" --unit="$unit" --)
[ "$bg" = 1 ] && run+=(nice -n 10)
exec "${run[@]}" "$@"
