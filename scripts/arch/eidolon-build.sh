#!/usr/bin/env bash
# eidolon-build: build our own Arch packages on the phone itself, from the
# sources the image carries (this repository's packages/, put in the root by
# make_live_rootfs.sh). The installer calls it for a chosen set that names one
# of our packages (eidolon-*); it works the same by hand over SSH.
#
#   eidolon-build list            the packages this image can build:
#                                 NAME<TAB>VERSION<TAB>built (1/0)
#   eidolon-build NAME...         build each (and any of our packages it
#                                 needs first) unless the same version is
#                                 built already, or download it when CI
#                                 built that version (the release
#                                 eidolon-packages); one package path per line
#   eidolon-build -f NAME...      build here even when it is built or in CI
#   eidolon-build --install NAME  build, then pacman -U the result
#
# makepkg does not run as root, so the system user eidolonbuild (made here)
# builds in /var/tmp/eidolon-build. Dependencies come from pacman
# (--needed --asdeps); call it after the system is up to date (the installer
# runs it after its pacman -Syu), so nothing is a partial upgrade. The
# result goes to the local repository's folder (EIDOLON_LOCAL_PKGS), older
# builds of the same package go. Generic: nothing here is about one phone.
export PATH="${PATH:+$PATH:}/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin"
set -Eeuo pipefail

SRC="${EIDOLON_PKG_SRC:-/usr/share/eidolon/packages}"
OUT="${EIDOLON_LOCAL_PKGS:-/usr/lib/eidolon/pkgs}"
B="${EIDOLON_BUILD_DIR:-/var/tmp/eidolon-build}"
BUILD_USER="${EIDOLON_BUILD_USER:-eidolonbuild}"
LOG_DIR="${EIDOLON_BUILD_LOGS:-/var/log/eidolon/build}"

# Load and heat. The phone has no Android thermal service in the live
# system, so the build keeps itself in bounds: EIDOLON_BUILD_JOBS jobs (all
# cores but two), nice 19 and idle I/O, and a pause (SIGSTOP of the whole
# build) while a CPU zone is at EIDOLON_BUILD_CPU_HOT °C or the battery at
# EIDOLON_BUILD_BATT_HOT °C, until they are back at the _COOL values.
THERMAL="${EIDOLON_THERMAL:-/sys/class/thermal}"
CPU_HOT="${EIDOLON_BUILD_CPU_HOT:-80}" CPU_COOL="${EIDOLON_BUILD_CPU_COOL:-65}"
BATT_HOT="${EIDOLON_BUILD_BATT_HOT:-42}" BATT_COOL="${EIDOLON_BUILD_BATT_COOL:-38}"

# Packages CI built (eidolon-packages.yml): the release folder with
# SHA256SUMS. A package there at the PKGBUILD's version is downloaded and
# checked instead of built; EIDOLON_BUILD_PREBUILT=0 always builds here.
GH_REPO="${EIDOLON_GH_REPO:-TupaMem/EidolonProject}"
PREBUILT_URL="${EIDOLON_PKG_RELEASE:-https://github.com/$GH_REPO/releases/download/eidolon-packages}"

say() { echo "eidolon-build: $*" >&2; }
die() { say "$*"; exit 1; }

valid_name() { case "$1" in ''|-*|*[!a-z0-9@._+-]*) return 1 ;; esac; }

# pacman 7.1 does not fail a stalled .sig over to the next mirror; retry the
# dependency installs (files already downloaded stay cached).
pacman_retry() {
    local n=1 max="${EIDOLON_PACMAN_TRIES:-4}"
    case "$max" in ''|*[!0-9]*|0) max=4 ;; esac
    until "$@"; do
        if [ "$n" -ge "$max" ]; then return 1; fi
        say "pacman failed (try $n of $max); trying again"
        n=$((n + 1))
        sleep 5
    done
}

# Jobs for the compiler: every online core but two (the screen, SSH and the
# DSP daemons keep some room), at least one.
build_jobs() {
    local n="${EIDOLON_BUILD_JOBS:-}"
    case "$n" in ''|*[!0-9]*|0) n="$(nproc 2>/dev/null || echo 1)"; n=$((n > 4 ? n - 2 : (n > 1 ? n - 1 : 1))) ;; esac
    echo "$n"
}

# "CPU BATTERY": the hottest CPU zone and the battery in whole °C (0: none).
zone_temps() {
    local z t typ cpu=0 bat=0
    for z in "$THERMAL"/thermal_zone*; do
        typ="$(cat "$z/type" 2>/dev/null)" || continue
        t="$(cat "$z/temp" 2>/dev/null)" || continue
        case "$t" in ''|*[!0-9]*) continue ;; esac
        t=$((t / 1000))
        [ "$t" -gt 0 ] && [ "$t" -lt 150 ] || continue
        case "$typ" in
            cpu*|*cpuss*|*-cpu-*) [ "$t" -le "$cpu" ] || cpu=$t ;;
            battery|*batt*) [ "$t" -le "$bat" ] || bat=$t ;;
        esac
    done
    echo "$cpu $bat"
}

# thermal_guard PGID LOG: stop the build's process group while it is too
# hot, go on when it has cooled; ends with the group.
thermal_guard() {
    local g="$1" log="$2" paused=0 cpu bat i=0
    # The group exists once setsid has run in the child.
    until kill -0 -- "-$g" 2>/dev/null; do
        kill -0 "$g" 2>/dev/null && [ "$i" -lt 100 ] || return 0
        i=$((i + 1)); sleep 0.1
    done
    while kill -0 -- "-$g" 2>/dev/null; do
        read -r cpu bat <<< "$(zone_temps)"
        if [ "$paused" = 0 ] && { [ "$cpu" -ge "$CPU_HOT" ] || [ "$bat" -ge "$BATT_HOT" ]; }; then
            kill -STOP -- "-$g" 2>/dev/null && paused=1 &&
                echo "eidolon-build: $(date -u +%T) too hot (CPU ${cpu} °C, battery ${bat} °C): build paused" >> "$log"
        elif [ "$paused" = 1 ] && [ "$cpu" -le "$CPU_COOL" ] && [ "$bat" -le "$BATT_COOL" ]; then
            kill -CONT -- "-$g" 2>/dev/null; paused=0
            echo "eidolon-build: $(date -u +%T) cooled (CPU ${cpu} °C, battery ${bat} °C): build goes on" >> "$log"
        fi
        # runuser stops itself when it sees its child stopped, which can
        # happen after the CONT above: the build then hangs for good.
        [ "$paused" = 1 ] || kill -CONT -- "-$g" 2>/dev/null || true
        sleep "${EIDOLON_BUILD_TEMP_EVERY:-5}"
    done
    [ "$paused" = 0 ] || kill -CONT -- "-$g" 2>/dev/null || true
}

# fetch_prebuilt NAME: the CI build of NAME at its PKGBUILD's version into
# OUT, checked against the release's SHA256SUMS; prints its path.
fetch_prebuilt() {
    local name="$1" v sums line sum file tmp
    [ "${EIDOLON_BUILD_PREBUILT:-1}" = 1 ] || return 1
    case "$PREBUILT_URL" in https://*) ;; *) return 1 ;; esac
    command -v curl >/dev/null || return 1
    v="$(pkg_version "$name")"
    sums="$(curl -fsSL --retry 2 --connect-timeout 20 "$PREBUILT_URL/SHA256SUMS" 2>/dev/null)" || return 1
    line="$(printf '%s\n' "$sums" | awk -v p="$name-$v-" 'index($2, p) == 1 && $2 ~ /\.pkg\.tar\.[a-z0-9]+$/ { print; exit }')"
    [ -n "$line" ] || { say "$name $v: no CI build of this version"; return 1; }
    sum="${line%% *}"; file="${line##* }"; file="${file#\*}"
    case "$file" in *[!A-Za-z0-9@._+-]*) return 1 ;; esac
    case "$sum" in *[!0-9a-f]*) return 1 ;; esac
    [ "${#sum}" = 64 ] || return 1
    mkdir -p "$OUT"
    tmp="$OUT/.$file.part"
    say "$name $v: downloading the CI build"
    curl -fsSL --retry 3 --connect-timeout 20 -o "$tmp" "$PREBUILT_URL/$file" 2>/dev/null &&
        [ "$(sha256sum "$tmp" | cut -d' ' -f1)" = "$sum" ] ||
        { rm -f "$tmp"; say "$name: the CI build did not download or does not match; building here"; return 1; }
    find "$OUT" -maxdepth 1 -name "$name-[0-9]*.pkg.tar.*" -delete
    mv -f "$tmp" "$OUT/$file"
    printf '%s\n' "$OUT/$file"
}

# NAME's PKGBUILD values, read in a subshell (a PKGBUILD is bash).
pkg_field() {
    (cd "$SRC/$1" && bash -c 'source ./PKGBUILD >/dev/null 2>&1; eval "printf \"%s \" \"\${$0[@]}\""' "$2")
}
pkg_version() {
    (cd "$SRC/$1" && bash -c 'source ./PKGBUILD >/dev/null 2>&1; printf "%s%s-%s" "${epoch:+$epoch:}" "$pkgver" "$pkgrel"')
}
buildable() { valid_name "$1" && [ -f "$SRC/$1/PKGBUILD" ]; }

# The built package of NAME at the PKGBUILD's version, if there is one.
built_file() {
    local v f
    v="$(pkg_version "$1")"
    for f in "$OUT/$1-$v"-*.pkg.tar.*; do
        case "$f" in *.sig|*'*'*) continue ;; esac
        [ -f "$f" ] && { printf '%s\n' "$f"; return 0; }
    done
    return 1
}

list() {
    local d n
    for d in "$SRC"/*/; do
        n="$(basename "$d")"
        buildable "$n" || continue
        if built_file "$n" >/dev/null; then
            printf '%s\t%s\t1\n' "$n" "$(pkg_version "$n")"
        else
            printf '%s\t%s\t0\n' "$n" "$(pkg_version "$n")"
        fi
    done
}

# Our packages NAME needs first (depends and makedepends that we build too).
our_deps() {
    local d
    for d in $(pkg_field "$1" depends) $(pkg_field "$1" makedepends); do
        d="${d%%[<>=]*}"
        [ "$d" != "$1" ] && buildable "$d" && printf '%s\n' "$d"
    done
    return 0
}

FORCE=0
declare -A SEEN=()
build_one() {
    local name="$1" deps missing pkg log
    [ -n "${SEEN[$name]:-}" ] && return 0
    SEEN[$name]=1
    buildable "$name" || die "no sources for $name in $SRC"
    local d
    for d in $(our_deps "$name"); do build_one "$d"; done
    # The deps for every path below: pacman -U (the installer) installs the CI
    # build and the file built earlier, and fetches nothing.
    local rdeps="" odeps=""
    # shellcheck disable=SC2046
    for d in $(pacman -T $(pkg_field "$name" depends) 2>/dev/null || true); do
        if buildable "${d%%[<>=]*}"; then odeps="$odeps $(built_file "${d%%[<>=]*}")"; else rdeps="$rdeps $d"; fi
    done
    # shellcheck disable=SC2086
    [ -z "$odeps" ] || pacman_retry pacman -U --needed --noconfirm --asdeps $odeps >/dev/null
    # shellcheck disable=SC2086
    [ -z "$rdeps" ] || pacman_retry pacman -S --needed --noconfirm --asdeps $rdeps >/dev/null
    if [ "$FORCE" = 0 ] && pkg="$(built_file "$name")"; then
        say "$name $(pkg_version "$name") is built already"
        printf '%s\n' "$pkg"
        return 0
    fi
    if [ "$FORCE" = 0 ] && pkg="$(fetch_prebuilt "$name")"; then
        say "$name: CI build $(basename "$pkg")"
        printf '%s\n' "$pkg"
        return 0
    fi
    command -v makepkg >/dev/null && command -v fakeroot >/dev/null ||
        { say "installing base-devel"; pacman_retry pacman -S --needed --noconfirm base-devel >/dev/null; }
    id "$BUILD_USER" >/dev/null 2>&1 || useradd -r -M -d "$B" -s /usr/bin/nologin "$BUILD_USER"
    mkdir -p "$B/sources" "$OUT" "$LOG_DIR"
    rm -rf -- "${B:?}/$name"
    # -h: a source that is a link (eidolon-lp.c) goes as the file.
    tar -C "$SRC" -chf - --exclude=src --exclude=pkg "$name" | tar -C "$B" -xf -
    chown -R "$BUILD_USER": "$B/$name" "$B/sources"
    # Dependencies: our own ones from the local folder (built just above),
    # the rest from the repositories; only what is missing (pacman -T).
    deps="$(pkg_field "$name" depends) $(pkg_field "$name" makedepends)"
    # shellcheck disable=SC2086
    missing="$(pacman -T $deps || true)"
    local repo_deps="" own_deps=""
    for d in $missing; do
        if buildable "${d%%[<>=]*}"; then own_deps="$own_deps $(built_file "${d%%[<>=]*}")"
        else repo_deps="$repo_deps $d"; fi
    done
    say "$name: dependencies:${repo_deps:- none}${own_deps:+ (ours:$own_deps)}"
    # shellcheck disable=SC2086
    [ -z "$own_deps" ] || pacman_retry pacman -U --needed --noconfirm --asdeps $own_deps >/dev/null
    # shellcheck disable=SC2086
    [ -z "$repo_deps" ] || pacman_retry pacman -S --needed --noconfirm --asdeps $repo_deps >/dev/null
    log="$LOG_DIR/$name.log"
    local jobs gpid rc=0 t0
    jobs="$(build_jobs)"
    # ninja (meson) reads no MAKEFLAGS: meson runs $NINJA, a wrapper with the
    # same job count and a load limit.
    mkdir -p "$B/.bin"
    printf '#!/bin/sh\nexec /usr/bin/ninja -j %s -l %s "$@"\n' "$jobs" "$jobs" > "$B/.bin/ninja"
    chmod 0755 "$B/.bin/ninja"
    read -r cpu_t bat_t <<< "$(zone_temps)"
    say "$name: makepkg with $jobs of $(nproc 2>/dev/null || echo '?') cores, nice 19, pause at CPU $CPU_HOT °C or battery $BATT_HOT °C (now ${cpu_t} and ${bat_t}; log: $log)"
    t0="$(date +%s)"
    # Its own process group (setsid), so the heat guard can stop all of it.
    (cd "$B/$name" && exec setsid nice -n 19 ionice -c 3 runuser -u "$BUILD_USER" -- \
        env SRCDEST="$B/sources" MAKEFLAGS="-j$jobs" NINJA="$B/.bin/ninja" PATH="$B/.bin:$PATH" \
        makepkg -f --noconfirm --nodeps) > "$log" 2>&1 &
    gpid=$!
    thermal_guard "$gpid" "$log" &
    wait "$gpid" || rc=$?
    wait $! 2>/dev/null || true
    say "$name: makepkg took $(( $(date +%s) - t0 )) s"
    if [ "$rc" != 0 ]; then
        tail -n 30 "$log" >&2
        die "$name: makepkg failed; whole log: $log"
    fi
    pkg="$(ls -t "$B/$name"/*.pkg.tar.* | grep -v '\.sig$' | head -n 1)"
    [ -n "$pkg" ] || die "$name: makepkg made no package"
    # Older builds of the same package go (the name, then a digit).
    find "$OUT" -maxdepth 1 -name "$name-[0-9]*.pkg.tar.*" -delete
    # Whole or not at all (the PC copies new packages from here).
    install -m 0644 "$pkg" "$OUT/.$(basename "$pkg").part"
    mv -f "$OUT/.$(basename "$pkg").part" "$OUT/$(basename "$pkg")"
    say "built $(basename "$pkg")"
    printf '%s\n' "$OUT/$(basename "$pkg")"
}

[ "${EIDOLON_BUILD_LIB:-0}" = 1 ] && return 0 2>/dev/null

install_after=0
case "${1:-}" in
    list) list; exit 0 ;;
    ""|-h|--help) sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
esac
while [ "$#" -gt 0 ]; do
    case "$1" in
        -f|--force) FORCE=1; shift ;;
        --install) install_after=1; shift ;;
        -*) die "unknown option $1" ;;
        *) break ;;
    esac
done
[ "$#" -gt 0 ] || die "no package names"
[ "$(id -u)" = 0 ] || die "run as root (makepkg itself runs as $BUILD_USER)"
for n in "$@"; do valid_name "$n" || die "bad package name: $n"; done
# In this shell (not a subshell), so a failure stops here and each of our
# packages is built once.
for n in "$@"; do build_one "$n"; done
if [ "$install_after" = 1 ]; then
    # The ones named on the command line (their own deps came in with them).
    for n in "$@"; do
        p="$(built_file "$n")" && pacman -U --needed --noconfirm "$p" >/dev/null && say "installed $(basename "$p")"
    done
fi
