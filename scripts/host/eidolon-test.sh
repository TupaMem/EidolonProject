#!/usr/bin/env bash
# One PC-side script for trial runs on the OnePlus 13: download images, boot
# them, watch the USB port, collect logs, back up and install.
#
#   bash scripts/host/eidolon-test.sh fetch RUN_ID [DIR]      download a CI run's artifacts into a new folder (with progress; run again to resume), check SHA256SUMS
#   bash scripts/host/eidolon-test.sh state                   what the phone is on USB right now
#   bash scripts/host/eidolon-test.sh watch [SECONDS]         log every USB change and read the serial port (default: until Ctrl-C)
#   bash scripts/host/eidolon-test.sh boot IMAGE [SECONDS]    fastboot boot IMAGE (never flash), then watch (default 1000 s)
#   While USB shows nothing, a live "nothing for N s" line counts up in the terminal.
#   bash scripts/host/eidolon-test.sh probes DIR              the probe images in order, then the shell image, one log
#   bash scripts/host/eidolon-test.sh logs [DIR]              collect logs from the phone (collect_logs.sh)
#   bash scripts/host/eidolon-test.sh backup DIR              back up partitions (backup_partitions.sh, read-only)
#   bash scripts/host/eidolon-test.sh install PKG MANIFEST [--dry-run]   installer/install.sh with its output saved
#
# "boot" and "probes" only ever use "fastboot boot": nothing is written to the
# phone. "install" erases userdata (see docs/TRIAL_RUN.md); it asks before
# writing, as install.sh does. Logs go to ./eidolon-test-logs/ unless EIDOLON_LOGDIR
# is set. Reading /dev/ttyACM* may need sudo or the uucp group.
#
# Test hooks: EIDOLON_ADB, EIDOLON_FASTBOOT, EIDOLON_GH, EIDOLON_USB_SYSFS, EIDOLON_TTY_GLOB.
set -Eeuo pipefail
# Settings and folders under the old names still work for now (scripts/lib/old-names.sh).
source "$(dirname "${BASH_SOURCE[0]}")/../lib/old-names.sh"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO="$(cd "$HERE/../.." && pwd)"
ADB="${EIDOLON_ADB:-adb}"
FASTBOOT="${EIDOLON_FASTBOOT:-fastboot}"
GH="${EIDOLON_GH:-gh}"
USBSYS="${EIDOLON_USB_SYSFS:-/sys/bus/usb/devices}"
TTYGLOB="${EIDOLON_TTY_GLOB:-/dev/ttyACM*}"
LOGDIR="${EIDOLON_LOGDIR:-./eidolon-test-logs}"
GH_REPO="TupaMem/oneplus13-headless-linux-sm8750"

die() { echo "[!] $*" >&2; exit 1; }
say() { echo "[*] $*" >&2; }

# What the phone is, by its USB id: one word per device seen.
usb_state() {
    local d vid pid out=""
    for d in "$USBSYS"/*; do
        [ -r "$d/idVendor" ] || continue
        vid="$(cat "$d/idVendor")"; pid="$(cat "$d/idProduct")"
        case "$vid:$pid" in
            18d1:d00d) out="$out fastboot" ;;
            1d6b:0104) out="$out live-usb" ;;
            18d1:d001|18d1:4ee0) out="$out recovery-adb" ;;
            22d9:*) out="$out android" ;;
            18d1:*) out="$out android-or-recovery($pid)" ;;
        esac
    done
    echo "${out# }"
}

# watch SECONDS LOG: log USB state changes with elapsed time, and copy any
# serial port that appears into the log. SECONDS=0: until Ctrl-C.
watch_usb() {
    local limit="$1" log="$2" start now last="" cur tty readers="" readers_ttys=""
    local since live=0 shown=-1
    # A live "nothing for N s" counter on one terminal line; not in the log.
    [ -t 2 ] && live=1
    start="$(date +%s)"; since="$start"
    say "watching USB, log: $log (Ctrl-C to stop)"
    echo "== watch started $(date -u +%FT%TZ)" >> "$log"
    # ${readers:-}: the RETURN trap stays set after this function returns and
    # fires again on later returns, where the local is gone (set -u).
    # Each reader is a subshell running (sudo) cat | sed; kill its children
    # first, or the cat lives on and keeps taking the serial port's output.
    trap 'for p in ${readers:-}; do pkill -P "$p" 2>/dev/null || true; kill "$p" 2>/dev/null || true; done; trap - RETURN' RETURN
    while :; do
        now="$(date +%s)"
        cur="$(usb_state)"
        if [ "$cur" != "$last" ]; then
            [ "$live" = 1 ] && [ "$shown" -ge 0 ] && printf '\r\033[K' >&2
            shown=-1
            if [ -z "$last" ] && [ "$now" -gt "$since" ]; then
                echo "+$((now - start))s usb: ${cur:-nothing} (after $((now - since))s of nothing)" | tee -a "$log" >&2
            else
                echo "+$((now - start))s usb: ${cur:-nothing}" | tee -a "$log" >&2
            fi
            last="$cur"; since="$now"
        elif [ -z "$cur" ] && [ "$live" = 1 ] && [ "$((now - since))" != "$shown" ]; then
            shown=$((now - since))
            printf '\r\033[K  nothing for %ss (+%ss)' "$shown" "$((now - start))" >&2
        fi
        for tty in $TTYGLOB; do
            [ -e "$tty" ] || continue
            case " $readers_ttys " in *" $tty "*) continue ;; esac
            readers_ttys="$readers_ttys $tty"
            if [ "$live" = 1 ] && [ "$shown" -ge 0 ]; then printf '\r\033[K' >&2; shown=-1; fi
            echo "+$((now - start))s serial port $tty appeared; copying it into the log" | tee -a "$log" >&2
            if [ -r "$tty" ]; then
                ( stty -F "$tty" raw -echo 115200 2>/dev/null || true; cat "$tty" | sed "s|^|[$tty] |" >> "$log" ) &
            else
                ( sudo stty -F "$tty" raw -echo 115200 2>/dev/null || true; sudo cat "$tty" | sed "s|^|[$tty] |" >> "$log" ) &
            fi
            readers="$readers $!"
        done
        if [ "$limit" -gt 0 ] && [ $((now - start)) -ge "$limit" ]; then
            if [ "$live" = 1 ] && [ "$shown" -ge 0 ]; then printf '\r\033[K' >&2; shown=-1; fi
            echo "+$((now - start))s watch ended, last usb: ${cur:-nothing}" | tee -a "$log" >&2
            break
        fi
        sleep 0.5
    done
}

to_fastboot() {
    if [ "$(usb_state)" = fastboot ] || "$FASTBOOT" devices 2>/dev/null | grep -q fastboot; then return 0; fi
    if "$ADB" get-state >/dev/null 2>&1; then
        say "rebooting the phone into the bootloader"
        "$ADB" reboot bootloader
    else
        say "put the phone into the bootloader: power off, then hold Power + Volume down"
    fi
    local i=0
    until "$FASTBOOT" devices 2>/dev/null | grep -q fastboot; do
        i=$((i + 1)); [ "$i" -le 120 ] || die "no phone in fastboot after 120 s"
        sleep 1
    done
}

boot_image() {
    local img="$1" secs="$2" log="$3"
    [ -f "$img" ] || die "no image $img"
    case "$img" in *.img) ;; *) die "$img is not an .img" ;; esac
    to_fastboot
    echo "== fastboot boot $(basename "$img") $(date -u +%FT%TZ)" >> "$log"
    "$FASTBOOT" boot "$img" 2>&1 | tee -a "$log"
    watch_usb "$secs" "$log"
}

cmd="${1:-}"; [ $# -gt 0 ] && shift
mkdir -p "$LOGDIR"
STAMP="$(date +%Y%m%d-%H%M%S)"
case "$cmd" in
    fetch)
        run="${1:-}"; dir="${2:-./eidolon-run-${1:-}}"
        case "$run" in ''|*[!0-9]*) die "usage: eidolon-test.sh fetch RUN_ID [DIR]" ;; esac
        # A folder this command started for the same run is resumed: finished
        # artifacts are skipped, the rest downloaded again.
        if [ -e "$dir" ] && [ -n "$(ls -A "$dir" 2>/dev/null)" ] && [ ! -e "$dir/.eidolon-fetch-$run" ]; then
            die "$dir is not empty; pick a new folder"
        fi
        mkdir -p "$dir"; : > "$dir/.eidolon-fetch-$run"
        arts="$("$GH" api "repos/$GH_REPO/actions/runs/$run/artifacts?per_page=100" \
            --jq '.artifacts[] | select(.expired | not) | "\(.id) \(.name) \(.size_in_bytes)"')" \
            || die "could not list the artifacts of run $run (gh auth login?)"
        [ -n "$arts" ] || die "run $run has no artifacts (still running, or expired)"
        token="$("$GH" auth token 2>/dev/null || true)"
        while read -r id name size; do
            case "$id$name" in *[!A-Za-z0-9._-]*) die "unexpected artifact entry: $id $name" ;; esac
            if [ -e "$dir/$name/.complete" ]; then say "$name already here"; continue; fi
            say "downloading $name ($((size / 1048576)) MiB)"
            rm -rf -- "${dir:?}/$name" "$dir/$name.zip"
            if [ -n "$token" ] && command -v curl >/dev/null && command -v unzip >/dev/null; then
                # curl shows progress and retries; it does not send the token on
                # to the storage host GitHub redirects to.
                curl -fL --retry 5 --retry-delay 3 --connect-timeout 30 --progress-bar \
                    -H "Authorization: Bearer $token" -o "$dir/$name.zip" \
                    "https://api.github.com/repos/$GH_REPO/actions/artifacts/$id/zip" \
                    || die "download of $name failed; run the same command again to retry"
                unzip -q -o "$dir/$name.zip" -d "$dir/$name" || die "$name.zip did not unpack; run the same command again"
                rm -f -- "$dir/$name.zip"
            else
                "$GH" run download "$run" -R "$GH_REPO" -n "$name" -D "$dir/$name" \
                    || die "download of $name failed; run the same command again to retry"
            fi
            : > "$dir/$name/.complete"
        done <<< "$arts"
        while IFS= read -r sums; do
            say "checking $sums"
            (cd "$(dirname "$sums")" && sha256sum -c SHA256SUMS)
        done < <(find "$dir" -name SHA256SUMS)
        find "$dir" -name '*.img' -printf '%P\n' | sort
        ;;
    state)
        usb_state
        ;;
    watch)
        watch_usb "${1:-0}" "$LOGDIR/watch-$STAMP.log"
        ;;
    boot)
        [ -n "${1:-}" ] || die "usage: eidolon-test.sh boot IMAGE [SECONDS]"
        boot_image "$1" "${2:-1000}" "$LOGDIR/boot-$(basename "$1" .img)-$STAMP.log"
        ;;
    probes)
        dir="${1:-}"; [ -d "$dir" ] || die "usage: eidolon-test.sh probes DIR (the folder with eidolon-live-probe-*.img)"
        log="$LOGDIR/probes-$STAMP.log"
        for p in stage1 kexec modules; do
            img="$(find "$dir" -name "eidolon-live-probe-$p.img" | head -n 1)"
            [ -n "$img" ] || die "no eidolon-live-probe-$p.img in $dir"
            say "probe $p: the phone should restart a few seconds after booting. Enter to start."
            read -r _
            boot_image "$img" 150 "$log"
            echo "Did it restart, and into what? (Enter to go on)"; read -r note
            echo "== probe $p: $note" >> "$log"
        done
        img="$(find "$dir" -name 'eidolon-live-lineage-shell.img' | head -n 1)"
        if [ -n "$img" ]; then
            say "shell image: wait for /dev/ttyACM0. With no USB it restarts after about 2 minutes:"
            say "hold Volume down during that restart, then pick Recovery, turn on ADB and run: eidolon-test.sh logs"
            read -r _
            boot_image "$img" 240 "$log"
        fi
        say "log: $log"
        ;;
    logs)
        bash "$REPO/scripts/host/collect_logs.sh" "${1:-$LOGDIR}"
        ;;
    backup)
        [ -n "${1:-}" ] || die "usage: eidolon-test.sh backup DIR"
        bash "$REPO/scripts/host/backup_partitions.sh" "$1" 2>&1 | tee "$LOGDIR/backup-$STAMP.log"
        ;;
    install)
        [ -n "${1:-}" ] && [ -n "${2:-}" ] || die "usage: eidolon-test.sh install PKG MANIFEST [--dry-run]"
        bash "$REPO/installer/install.sh" "$1" --backup "$2" ${3:+"$3"} 2>&1 | tee "$LOGDIR/install-$STAMP.log"
        ;;
    *)
        sed -n '2,20p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'
        [ -z "$cmd" ] || exit 2
        ;;
esac
