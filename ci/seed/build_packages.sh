#!/usr/bin/env bash
# Build the project's own pacman packages (packages/*/PKGBUILD) inside the
# Arch root that build_seed.sh is making, install them there and copy the
# built packages to ARTIFACT_DIR/packages. makepkg runs as a throwaway user;
# fakeroot and every package's makedepends are added for the build and
# removed afterwards, so the image keeps only what the packages depend on.
# A file a PKGBUILD shares with the rest of the project is a symlink in its
# directory (op13-lp.c -> ../../ci/boot/op13-lp.c); it is copied as a file.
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
    cp -rL "$PROJECT_ROOT/packages/$n" "$build/$n"
done

arch-chroot "$ROOT" /bin/bash -euc '
    pacman -Qq | sort > /var/tmp/op13-build/before
    pacman -S --noconfirm --needed fakeroot
    useradd -M -d /var/tmp/op13-build -s /usr/bin/nologin op13build
    chown -R op13build: /var/tmp/op13-build
    for n in "$@"; do
        cd "/var/tmp/op13-build/$n"
        mk="$(runuser -u op13build -- makepkg --printsrcinfo | sed -n "s/^[[:space:]]*makedepends = //p")"
        [ -z "$mk" ] || pacman -S --noconfirm --needed $mk
        # Runtime dependencies are checked by pacman -U below, against the real image.
        runuser -u op13build -- env PKGDEST=/var/tmp/op13-build/out \
            makepkg --nodeps --noconfirm --cleanbuild --clean
    done
    userdel op13build
    pacman -Qq | sort > /var/tmp/op13-build/after
    added="$(comm -13 /var/tmp/op13-build/before /var/tmp/op13-build/after)"
    [ -z "$added" ] || pacman -Rns --noconfirm $added
    pacman -U --noconfirm /var/tmp/op13-build/out/*.pkg.tar.*
' op13 "${names[@]}"
cp "$build"/out/*.pkg.tar.* "$ARTIFACT_DIR/packages/"
rm -rf "$build"
ls -l "$ARTIFACT_DIR/packages"
