#!/usr/bin/env bash
# Build an Arch package from this repository's packages/NAME on the phone
# itself and install it there, over the live boot's SSH (RAM only, gone at
# reboot unless the root is kept). No CI: the phone is an aarch64 Arch box.
#   bash scripts/live/op13-phone-makepkg.sh NAME
#   bash scripts/live/op13-phone-makepkg.sh --fetch NAME   (copy only)
# makepkg does not run as root, so a system user op13build (made here, in
# RAM) builds in /var/tmp/op13-build; the package's dependencies come from
# pacman first, then pacman -U installs the result. Generic: any package
# directory works, nothing here is about one phone.
set -Eeuo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
# --fetch NAME: no build, only the copy of the phone's last build to the PC.
fetch=0; [ "${1:-}" = --fetch ] && { fetch=1; shift; }
name="${1:-}"
case "$name" in ''|*[!A-Za-z0-9._+-]*) echo "usage: $0 NAME (a directory in packages/)" >&2; exit 2 ;; esac
[ -f "$REPO/packages/$name/PKGBUILD" ] || { echo "[!] no packages/$name/PKGBUILD" >&2; exit 1; }
SSH=(bash "$REPO/scripts/live/op13-ssh.sh")
if [ "$fetch" = 1 ]; then
    pkg_path="$("${SSH[@]}" "ls -t /var/tmp/op13-build/$name/$name-*.pkg.tar.* 2>/dev/null | grep -v '\.sig\$' | head -n 1")"
    [ -n "$pkg_path" ] || { echo "[!] no built $name on the phone" >&2; exit 1; }
else
echo "[*] building $name on the phone (its log: /var/tmp/op13-build/$name.log)" >&2
# -h: a source that is a link into the repository (op13-lp.c) goes as the file.
tar -C "$REPO/packages" -chf - --exclude=src --exclude=pkg "$name" |
    "${SSH[@]}" "mkdir -p /var/tmp/op13-build && rm -rf /var/tmp/op13-build/$name && tar -C /var/tmp/op13-build -xf -"
pkg_path="$("${SSH[@]}" "OP13_PKG=$name bash -s" <<'REMOTE' | tail -n 1
set -Eeuo pipefail
B=/var/tmp/op13-build
say() { echo "[phone] $*" >&2; }
command -v makepkg >/dev/null && command -v fakeroot >/dev/null ||
    { say "installing base-devel"; pacman -S --needed --noconfirm base-devel >/dev/null; }
id op13build >/dev/null 2>&1 || useradd -r -M -d "$B" -s /usr/bin/nologin op13build
deps="$(cd "$B/$OP13_PKG" && bash -c 'source ./PKGBUILD; echo "${depends[*]} ${makedepends[*]}"')"
say "dependencies: $deps"
# Only what is missing (pacman -T): a dependency built here earlier, such
# as op13-lp, is in no repository.
# shellcheck disable=SC2086
missing="$(pacman -T $deps || true)"
# shellcheck disable=SC2086
[ -z "$missing" ] || pacman -S --needed --noconfirm --asdeps $missing >/dev/null
# Downloads are kept between builds (a new pkgrel does not fetch Mesa again).
mkdir -p "$B/sources"
chown -R op13build: "$B/$OP13_PKG" "$B/sources"
say "makepkg (this takes a while)"
if ! (cd "$B/$OP13_PKG" && runuser -u op13build -- env SRCDEST="$B/sources" makepkg -f --noconfirm --nodeps > "$B/$OP13_PKG.log" 2>&1); then
    tail -n 30 "$B/$OP13_PKG.log" >&2
    say "makepkg failed; whole log: $B/$OP13_PKG.log"
    exit 1
fi
pkg="$(ls -t "$B/$OP13_PKG"/*.pkg.tar.* | grep -v '\.sig$' | head -n 1)"
pacman -U --noconfirm "$pkg" >/dev/null
say "installed $(basename "$pkg")"
echo "$pkg"
REMOTE
)"
fi
# A copy on the PC, so the next live root carries it (op13-live-arch.sh
# offers it in the installer); older builds of the same package go.
PKGS="${OP13_PKGS:-$HOME/.cache/op13/pkgs}"
pkg_file="$(basename -- "$pkg_path")"
case "$pkg_file" in "$name"-*.pkg.tar.*) ;; *) echo "[!] unexpected package path: $pkg_path" >&2; exit 1 ;; esac
mkdir -p "$PKGS"
"${SSH[@]}" "cat -- '$pkg_path'" > "$PKGS/$pkg_file.part"
find "$PKGS" -maxdepth 1 -name "$name-[0-9]*.pkg.tar.*" ! -name "$pkg_file.part" -delete
mv -- "$PKGS/$pkg_file.part" "$PKGS/$pkg_file"
echo "[*] copy on this PC: $PKGS/$pkg_file (the next live root carries it)" >&2
