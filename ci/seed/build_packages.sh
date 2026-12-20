#!/usr/bin/env bash
# Build the project's own pacman packages (packages/*/PKGBUILD) inside the
# Arch root that build_seed.sh is making, install them there and copy the
# built packages to ARTIFACT_DIR/packages. makepkg runs as a throwaway user;
# base-devel and every package's makedepends are added for the build and
# removed afterwards, so the image keeps only what the packages depend on.
# A file a PKGBUILD shares with the rest of the project is a symlink in its
# directory (eidolon-lp.c -> ../../ci/boot/eidolon-lp.c); it is copied as a file.
#
# With no NAME, every package is built except those in EIDOLON_SKIP_PACKAGES
# (space-separated; seed-image.yml leaves out eidolon-hwc2-compat when asked to).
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
        [ -f "$p" ] || continue
        n="$(basename "$(dirname "$p")")"
        case " ${EIDOLON_SKIP_PACKAGES:-} " in *" $n "*) echo "[*] Leaving out $n"; continue ;; esac
        names+=("$n")
    done
fi
[ "${#names[@]}" -gt 0 ] || { echo "[*] No project packages"; exit 0; }

build="$ROOT/var/tmp/eidolon-build"
rm -rf "$build"
mkdir -p "$build/out" "$ARTIFACT_DIR/packages"
for n in "${names[@]}"; do
    case "$n" in *[!a-z0-9.-]*|.*|'') die "Bad package directory name: $n" ;; esac
    [ -f "$PROJECT_ROOT/packages/$n/PKGBUILD" ] || die "packages/$n has no PKGBUILD"
    cp -rL "$PROJECT_ROOT/packages/$n" "$build/$n"
done

install -m755 "$PROJECT_ROOT/ci/seed/build_packages_chroot.sh" "$build/build.sh"
arch-chroot "$ROOT" /bin/bash /var/tmp/eidolon-build/build.sh "${names[@]}"
cp "$build"/out/*.pkg.tar.* "$ARTIFACT_DIR/packages/"
rm -rf "$build"
ls -l "$ARTIFACT_DIR/packages"
