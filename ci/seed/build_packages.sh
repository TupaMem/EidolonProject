#!/usr/bin/env bash
# Build the project's own pacman packages (packages/*/PKGBUILD) inside the
# Arch root that build_seed.sh is making, install them there and copy the
# built packages to ARTIFACT_DIR/packages. makepkg runs as a throwaway user;
# fakeroot is added for the build and removed afterwards, so the image keeps
# only what the packages depend on.
#
#   ROOT=/seed/root ARTIFACT_DIR=/out bash ci/seed/build_packages.sh [NAME...]
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
ROOT="${ROOT:?Set ROOT to the Arch root}"
ARTIFACT_DIR="${ARTIFACT_DIR:?Set ARTIFACT_DIR}"
die() { echo "[!] $*" >&2; exit 1; }

if [ "$#" -gt 0 ]; then
    names=("$@")
else
    names=()
    for p in "$PROJECT_ROOT"/packages/*/PKGBUILD; do
        [ -f "$p" ] && names+=("$(basename "$(dirname "$p")")")
    done
fi
[ "${#names[@]}" -gt 0 ] || { echo "[*] No project packages"; exit 0; }

build="$ROOT/var/tmp/op13-build"
rm -rf "$build"
mkdir -p "$build/out" "$ARTIFACT_DIR/packages"
for n in "${names[@]}"; do
    case "$n" in *[!a-z0-9-]*|'') die "Bad package directory name: $n" ;; esac
    [ -f "$PROJECT_ROOT/packages/$n/PKGBUILD" ] || die "packages/$n has no PKGBUILD"
    cp -r "$PROJECT_ROOT/packages/$n" "$build/$n"
done

had_fakeroot=1
arch-chroot "$ROOT" pacman -Q fakeroot >/dev/null 2>&1 || had_fakeroot=0
arch-chroot "$ROOT" /bin/bash -euc '
    had_fakeroot="$1"; shift
    [ "$had_fakeroot" = 1 ] || pacman -S --noconfirm --needed fakeroot
    useradd -M -d /var/tmp/op13-build -s /usr/bin/nologin op13build
    chown -R op13build: /var/tmp/op13-build
    for n in "$@"; do
        cd "/var/tmp/op13-build/$n"
        # Dependencies are checked by pacman -U below, against the real image.
        runuser -u op13build -- env PKGDEST=/var/tmp/op13-build/out \
            makepkg --nodeps --noconfirm --cleanbuild --clean
    done
    pacman -U --noconfirm /var/tmp/op13-build/out/*.pkg.tar.*
    userdel op13build
    [ "$had_fakeroot" = 1 ] || pacman -Rns --noconfirm fakeroot
' op13 "$had_fakeroot" "${names[@]}"
cp "$build"/out/*.pkg.tar.* "$ARTIFACT_DIR/packages/"
rm -rf "$build"
ls -l "$ARTIFACT_DIR/packages"
