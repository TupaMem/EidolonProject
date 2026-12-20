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
#                                 built already; one package path per line
#   eidolon-build -f NAME...      build again even when it is built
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
    if [ "$FORCE" = 0 ] && pkg="$(built_file "$name")"; then
        say "$name $(pkg_version "$name") is built already"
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
    say "$name: makepkg (log: $log)"
    if ! (cd "$B/$name" && runuser -u "$BUILD_USER" -- env SRCDEST="$B/sources" \
            makepkg -f --noconfirm --nodeps > "$log" 2>&1); then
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
