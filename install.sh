#!/usr/bin/env bash
# Eidolon: install in one command, on your Linux PC.
#
#   ./install.sh [--device NAME] [--kernel lineage|rebuilt|RUN_ID] [--run RUN_ID] [--no-gapps]
#
# Plug the phone in (bootloader unlocked; in the bootloader, or in Android
# with USB debugging) and run this from the repository's folder. It:
#   1. brings this checkout up to date (git pull; EIDOLON_NO_PULL=1: no),
#   2. finds out which phone it is (fastboot or adb) and takes its profile
#      from profiles/device/ (--device NAME: that profile, no question),
#   3. runs that profile's boot engine, which downloads what CI built, builds
#      the Arch root here with your SSH key, `fastboot boot`s the phone (never
#      flashes it) and opens SSH.
# Everything else happens on the phone, in the installer on its screen: Wi-Fi,
# package sets, your account. The phone downloads Arch packages from the
# mirrors, builds our own packages itself (eidolon-build) and downloads the
# small Android's binaries from this project's GitHub release
# (eidolon-android-fetch). What the phone built comes back to this PC's cache
# (~/.cache/eidolon/pkgs), so the next boot does not build it again.
#
# The small Android comes with Google's Play services and Play Store, which this PC
# downloads from MindTheGapps (0.5 GB, once). --no-gapps, each time, leaves them out.
#
# Nothing is written to the phone's storage: Arch lives in RAM until a reboot.
#
#   --device NAME   a file in profiles/device/ (without .toml)
#   --kernel K      rebuilt (default: the newest linux-kernel-build run), lineage
#                   (the official LineageOS kernel) or a run id of the build
#   --run RUN_ID    a live-lineage.yml run (default: the newest successful one)
#   --no-gapps      Android without Google's Play services and Store (EIDOLON_GAPPS=0)
#   --build-only    build the boot image, boot nothing
#   -h, --help      this text
# The engine's own settings (EIDOLON_*, see README.md) still work.
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
say() { echo "[*] $*" >&2; }
die() { echo "[!] $*" >&2; exit 1; }
usage() { sed -n '2,33p' "$HERE/install.sh" | sed 's/^# \{0,1\}//'; }

DEVICE="" RUN=""
while [ "$#" -gt 0 ]; do
    case "$1" in
        --device) [ "$#" -ge 2 ] || die "--device needs a name"; DEVICE="$2"; shift 2 ;;
        --device=*) DEVICE="${1#*=}"; shift ;;
        --kernel) [ "$#" -ge 2 ] || die "--kernel needs a value"; export EIDOLON_KERNEL="$2"; shift 2 ;;
        --kernel=*) export EIDOLON_KERNEL="${1#*=}"; shift ;;
        --run) [ "$#" -ge 2 ] || die "--run needs a run id"; RUN="$2"; shift 2 ;;
        --run=*) RUN="${1#*=}"; shift ;;
        --no-gapps) export EIDOLON_GAPPS=0; shift ;;
        --build-only) export EIDOLON_BUILD_ONLY=1; shift ;;
        -h|--help) usage; exit 0 ;;
        *) die "unknown argument $1 (./install.sh --help)" ;;
    esac
done
case "$RUN" in *[!0-9]*) die "--run takes a run id (a number)" ;; esac
case "$DEVICE" in *[!a-z0-9._-]*|.*) die "--device: a name from profiles/device/" ;; esac
case "${EIDOLON_KERNEL:-rebuilt}" in lineage|rebuilt) ;; *[!0-9]*|"") die "--kernel: lineage, rebuilt or a run id" ;; esac

# --- This checkout up to date (once; a changed script starts again) -----------
if [ -z "${EIDOLON_NO_PULL:-}" ] && [ -z "${EIDOLON_INSTALL_PULLED:-}" ] && [ -d "$HERE/.git" ]; then
    before="$(sha256sum "$HERE/install.sh" | cut -d' ' -f1)"
    say "git pull"
    git -C "$HERE" pull --ff-only || die "git pull failed; fix the checkout, or run with EIDOLON_NO_PULL=1."
    if [ "$(sha256sum "$HERE/install.sh" | cut -d' ' -f1)" != "$before" ]; then
        say "install.sh changed; starting the new one"
        EIDOLON_INSTALL_PULLED=1 exec bash "$HERE/install.sh" ${DEVICE:+--device "$DEVICE"} ${RUN:+--run "$RUN"}
    fi
fi
# The engine below must not pull again (this run already did, or was told not to).
export EIDOLON_NO_PULL=1

# --- Profiles -----------------------------------------------------------------
# toml_get FILE SECTION KEY: a "key = value" line of that [section], quotes
# and a trailing comment taken off. Enough for the flat profiles here, with
# no Python TOML module needed on the PC.
toml_get() {
    awk -v sec="$2" -v key="$3" '
        /^[ \t]*\[/ { s = $0; sub(/^[ \t]*\[/, "", s); sub(/\].*/, "", s); cur = s; next }
        cur == sec {
            line = $0; sub(/[ \t]+#.*$/, "", line)
            k = line; sub(/[ \t]*=.*/, "", k); gsub(/^[ \t]+/, "", k)
            if (k != key) next
            v = line; sub(/^[^=]*=[ \t]*/, "", v); gsub(/^"|"[ \t]*$/, "", v)
            print v; exit
        }' "$1"
}
PROFILES="$HERE/profiles/device"
installable=()
for f in "$PROFILES"/*.toml; do
    [ -f "$f" ] && [ -n "$(toml_get "$f" install engine)" ] && installable+=("$(basename "$f" .toml)")
done
[ "${#installable[@]}" -gt 0 ] || die "no phone profile in $PROFILES can be installed yet"

# What the phone says it is: fastboot's product, else Android's device name.
seen=""
if [ -z "$DEVICE" ]; then
    if command -v fastboot >/dev/null && [ -n "$(fastboot devices 2>/dev/null)" ]; then
        seen="$(fastboot getvar product 2>&1 | sed -n 's/^product: *//p' | head -n 1)"
        [ -n "$seen" ] && say "the phone in fastboot says it is \"$seen\""
    elif command -v adb >/dev/null && [ "$(adb get-state 2>/dev/null)" = device ]; then
        seen="$(adb shell getprop ro.product.device 2>/dev/null | tr -d '\r')"
        [ -n "$seen" ] && say "the phone in Android says it is \"$seen\""
    fi
    seen_l="$(printf '%s' "$seen" | tr 'A-Z' 'a-z')"
    if [ -n "$seen_l" ]; then
        for d in "${installable[@]}"; do
            f="$PROFILES/$d.toml"
            for want in "$(toml_get "$f" match codename)" $(toml_get "$f" install products | tr -d '[]",'); do
                [ -n "$want" ] && [ "$seen_l" = "$(printf '%s' "$want" | tr 'A-Z' 'a-z')" ] && { DEVICE="$d"; break 2; }
            done
        done
        [ -n "$DEVICE" ] || die "no profile for a phone that says it is \"$seen\". If it is one of: ${installable[*]}, run ./install.sh --device NAME (and tell us what it said, so the profile learns the name)."
    elif [ "${#installable[@]}" = 1 ]; then
        DEVICE="${installable[0]}"
        say "no phone answered yet; taking the only profile, $DEVICE (the engine waits for the phone)"
    else
        die "no phone answered; plug it in, or name it: ./install.sh --device NAME (one of: ${installable[*]})"
    fi
fi
PROFILE="$PROFILES/$DEVICE.toml"
[ -f "$PROFILE" ] || die "no profile $PROFILE"
ENGINE="$(toml_get "$PROFILE" install engine)"
[ -n "$ENGINE" ] || die "profile $DEVICE cannot be installed yet (no [install] engine)"
case "$ENGINE" in /*|*..*|*[!A-Za-z0-9/._-]*) die "odd engine in $PROFILE: $ENGINE" ;; esac
[ -f "$HERE/$ENGINE" ] || die "the engine of $DEVICE is missing: $ENGINE"
say "phone: $(toml_get "$PROFILE" match model) ($DEVICE), engine $ENGINE"
export EIDOLON_DEVICE="$DEVICE" EIDOLON_DEVICE_PROFILE="$PROFILE"
exec bash "$HERE/$ENGINE" ${RUN:+"$RUN"}
