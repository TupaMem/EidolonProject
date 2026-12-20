#!/usr/bin/env bash
# eidolon-xfer: pacman XferCommand wrapper around curl. One call = one mirror,
# so pacman's own server loop does the per-file failover. curl gives up after
# 10 s below 128 KiB/s and logs one line per attempt ("eidolon-xfer: URL bytes
# time speed"). After EIDOLON_XFER_STALLS consecutive curl 28 stalls a mirror is
# demoted for the rest of this boot (/run/eidolon/xfer): while another mirror in
# the mirrorlist is healthy, calls for the demoted one exit 28 at once so
# pacman moves on without another 10 s stall. A successful file clears the
# mirror's stall streak. When every mirror is demoted all are tried again.
set -u

OUT="${1:?eidolon-xfer: output file}"
URL="${2:?eidolon-xfer: url}"
CURL="${EIDOLON_CURL:-/usr/bin/curl}"
ML="${EIDOLON_MIRRORLIST:-/etc/pacman.d/mirrorlist}"
STATE="${EIDOLON_XFER_STATE:-/run/eidolon/xfer}"
STALLS="${EIDOLON_XFER_STALLS:-3}"
case "$STALLS" in ''|*[!0-9]*|0) STALLS=3 ;; esac
SPEED_LIMIT="${EIDOLON_XFER_SPEED_LIMIT:-131072}"
SPEED_TIME="${EIDOLON_XFER_SPEED_TIME:-10}"

mkdir -p "$STATE" 2>/dev/null || true
DEMOTED="$STATE/demoted"

USE_LOCK=0
if command -v flock >/dev/null 2>&1; then
    if exec 9>"$STATE/lock" 2>/dev/null; then USE_LOCK=1; fi
fi
lock_state() { [ "$USE_LOCK" = 1 ] && flock 9 || true; }
unlock_state() { [ "$USE_LOCK" = 1 ] && flock -u 9 || true; }

host_of() {
    local h="${1#*://}"
    printf '%s\n' "${h%%/*}"
}

safe_host() {
    printf '%s\n' "${1//[^A-Za-z0-9._-]/_}"
}

is_demoted() {
    grep -qxF "$1" "$DEMOTED" 2>/dev/null
}

record_ok() {
    local h="$1" f
    is_demoted "$h" && return 0
    f="$STATE/stalls.$(safe_host "$h")"
    lock_state
    rm -f "$f"
    unlock_state
}

# Returns 0 when this stall demoted the host, 1 otherwise.
record_stall() {
    local h="$1" f n=0
    f="$STATE/stalls.$(safe_host "$h")"
    lock_state
    if is_demoted "$h"; then
        unlock_state
        return 1
    fi
    if [ -r "$f" ]; then IFS= read -r n < "$f" || true; fi
    case "$n" in ''|*[!0-9]*) n=0 ;; esac
    n=$((n + 1))
    if [ "$n" -ge "$STALLS" ]; then
        printf '%s\n' "$h" >> "$DEMOTED"
        rm -f "$f"
        unlock_state
        return 0
    fi
    printf '%s\n' "$n" > "$f"
    unlock_state
    return 1
}

host="$(host_of "$URL")"
if is_demoted "$host" && [ -r "$ML" ]; then
    healthy=0
    while IFS= read -r line; do
        if [[ "$line" =~ ^[[:space:]]*Server[[:space:]]*=[[:space:]]*(.*)$ ]]; then
            h="$(host_of "${BASH_REMATCH[1]}")"
            if [ -n "$h" ] && ! is_demoted "$h"; then
                healthy=1
                break
            fi
        fi
    done < "$ML"
    if [ "$healthy" = 1 ]; then
        exit 28
    fi
fi

rc=0
"$CURL" -sS -L -C - -f --connect-timeout 10 \
    --speed-limit "$SPEED_LIMIT" --speed-time "$SPEED_TIME" \
    -o "$OUT" "$URL" \
    -w 'eidolon-xfer: %{url_effective} %{size_download}B %{time_total}s %{speed_download}B/s\n' || rc=$?
if [ "$rc" -eq 0 ]; then
    record_ok "$host"
    exit 0
fi
if [ "$rc" -eq 28 ]; then
    if record_stall "$host"; then
        printf 'eidolon-xfer: mirror %s demoted after %s stalls (curl 28)\n' "$host" "$STALLS"
    fi
fi
exit "$rc"
