#!/usr/bin/env bash
# Build an Arch package from this repository's packages/NAME on the phone
# itself and install it there, over the live boot's SSH (RAM only, gone at
# reboot unless the root is kept). No CI: the phone is an aarch64 Arch box.
#   bash scripts/live/op13-phone-makepkg.sh NAME
# makepkg does not run as root, so a system user op13build (made here, in
# RAM) builds in /var/tmp/op13-build; the package's dependencies come from
# pacman first, then pacman -U installs the result. Generic: any package
# directory works, nothing here is about one phone.
set -Eeuo pipefail
REPO="$(cd "$(dirname "$0")/../.." && pwd)"
name="${1:-}"
case "$name" in ''|*[!A-Za-z0-9._+-]*) echo "usage: $0 NAME (a directory in packages/)" >&2; exit 2 ;; esac
[ -f "$REPO/packages/$name/PKGBUILD" ] || { echo "[!] no packages/$name/PKGBUILD" >&2; exit 1; }
echo "[*] building $name on the phone (its log: /var/tmp/op13-build/$name.log)" >&2
SSH=(bash "$REPO/scripts/live/op13-ssh.sh")
tar -C "$REPO/packages" -cf - --exclude=src --exclude=pkg "$name" |
    "${SSH[@]}" "mkdir -p /var/tmp/op13-build && rm -rf /var/tmp/op13-build/$name && tar -C /var/tmp/op13-build -xf -"
"${SSH[@]}" "OP13_PKG=$name bash -s" <<'REMOTE'
set -Eeuo pipefail
B=/var/tmp/op13-build
say() { echo "[phone] $*" >&2; }
command -v makepkg >/dev/null && command -v fakeroot >/dev/null ||
    { say "installing base-devel"; pacman -S --needed --noconfirm base-devel >/dev/null; }
id op13build >/dev/null 2>&1 || useradd -r -M -d "$B" -s /usr/bin/nologin op13build
deps="$(cd "$B/$OP13_PKG" && bash -c 'source ./PKGBUILD; echo "${depends[*]} ${makedepends[*]}"')"
say "dependencies: $deps"
# shellcheck disable=SC2086
pacman -S --needed --noconfirm --asdeps $deps >/dev/null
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
REMOTE
