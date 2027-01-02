#!/usr/bin/env bash
# Our Arch packages built in CI, so the phone downloads them instead of
# building them (eidolon-build takes them from the release eidolon-packages
# when the version matches its PKGBUILD, and builds itself otherwise).
#
#   sudo -E bash ci/packages/build_eidolon_packages.sh NAME...
#
# Natively on an arm64 runner, in a chroot of the official Arch Linux ARM
# tarball (signature checked against its build key) brought up to date with
# pacman -Syu, the same system the phone runs after its install. Each NAME is
# a folder in packages/; its dependencies come from the repositories, makepkg
# runs as an unprivileged user.
#
# With TRY=1 a package that has a ci/packages/try_NAME.sh is then installed
# there and tried out by it, in the same chroot as root; its failure fails the run.
#
# Output (ARTIFACT_DIR): the packages, SHA256SUMS, BUILD_INFO and, for a
# package built from Mesa, Mesa's license text (MESA-LICENSE).
set -Eeuo pipefail
OUT="${ARTIFACT_DIR:?Set ARTIFACT_DIR}"
WS="${PKG_WORKSPACE:?Set PKG_WORKSPACE to an empty folder}"
ALARM_URL="${ALARM_URL:-http://os.archlinuxarm.org/os/ArchLinuxARM-aarch64-latest.tar.gz}"
ALARM_KEY=68B3537F39A313B3E574D06777193F152BDBE6A6
REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"

[ "$#" -gt 0 ] || { echo "usage: $0 NAME..." >&2; exit 2; }
for n in "$@"; do
    case "$n" in ''|-*|*[!a-z0-9@._+-]*) echo "[!] bad package name: $n" >&2; exit 2 ;; esac
    [ -f "$REPO/packages/$n/PKGBUILD" ] || { echo "[!] no packages/$n/PKGBUILD" >&2; exit 2; }
done
[ "$(uname -m)" = aarch64 ] || { echo "[!] Run this on an arm64 machine." >&2; exit 2; }
[ "$(id -u)" = 0 ] || { echo "[!] Run this as root (sudo)." >&2; exit 2; }
mkdir -p "$WS" "$OUT"
cd "$WS"

echo "[*] downloading $ALARM_URL"
curl -fsSL --retry 4 -o alarm.tar.gz "$ALARM_URL"
curl -fsSL --retry 4 -o alarm.tar.gz.sig "$ALARM_URL.sig"
export GNUPGHOME="$WS/gnupg"
mkdir -p -m 0700 "$GNUPGHOME"
gpg --batch --keyserver hkps://keyserver.ubuntu.com --recv-keys "$ALARM_KEY" >/dev/null 2>&1 ||
    gpg --batch --keyserver hkps://keys.openpgp.org --recv-keys "$ALARM_KEY" >/dev/null 2>&1 ||
    { echo "[!] could not get the Arch Linux ARM build key" >&2; exit 1; }
status="$(gpg --batch --status-fd 1 --verify alarm.tar.gz.sig alarm.tar.gz 2>/dev/null || true)"
echo "$status" | grep -q '^\[GNUPG:\] GOODSIG ' &&
    echo "$status" | grep -Eq "^\[GNUPG:\] VALIDSIG .*$ALARM_KEY" ||
    { echo "[!] the tarball is not signed by the Arch Linux ARM build key" >&2; exit 1; }
ALARM_SHA="$(sha256sum alarm.tar.gz | cut -d' ' -f1)"

R="$WS/root"
rm -rf "$R"; mkdir -p "$R"
tar -xpzf alarm.tar.gz -C "$R" --numeric-owner
rm -f alarm.tar.gz
cleanup() {
    for m in dev/pts dev proc sys; do mountpoint -q "$R/$m" && umount -l "$R/$m"; done
    mountpoint -q "$R" && umount -l "$R"
    return 0
}
trap cleanup EXIT
# A mount point of its own, as arch-chroot does it (pacman's space check).
mount --bind "$R" "$R"
mount -t proc proc "$R/proc"
mount -t sysfs sys "$R/sys"
mount --bind /dev "$R/dev"
mount --bind /dev/pts "$R/dev/pts"
rm -f "$R/etc/resolv.conf"
cp -L /etc/resolv.conf "$R/etc/resolv.conf"
in_root() { chroot "$R" /usr/bin/env -i PATH=/usr/bin:/usr/sbin LANG=C.UTF-8 HOME=/root "$@"; }

in_root pacman-key --init >/dev/null
in_root pacman-key --populate archlinuxarm >/dev/null
sb=""
in_root pacman --help 2>&1 | grep -q -- --disable-sandbox && sb=--disable-sandbox
echo "[*] pacman -Syu base-devel"
in_root pacman -Syu --needed --noconfirm --noprogressbar $sb base-devel >/dev/null
in_root useradd -m -s /bin/bash eidolonbuild

for n in "$@"; do
    echo "[*] $n"
    rm -rf "$R/home/eidolonbuild/$n"
    # -h: a source that is a link into the repository goes as the file.
    tar -C "$REPO/packages" -chf - --exclude=src --exclude=pkg "$n" | tar -C "$R/home/eidolonbuild" -xf -
    in_root chown -R eidolonbuild: "/home/eidolonbuild/$n"
    deps="$(in_root bash -c "cd /home/eidolonbuild/$n && source ./PKGBUILD && echo \"\${depends[*]} \${makedepends[*]}\"")"
    # Our own packages (eidolon-*) are not in the repositories; makepkg runs with --nodeps.
    deps="$(for d in $deps; do case "$d" in eidolon-*) ;; *) printf '%s ' "$d" ;; esac; done)"
    echo "[*] dependencies: $deps"
    # shellcheck disable=SC2086
    in_root pacman -S --needed --noconfirm --noprogressbar --asdeps $sb $deps >/dev/null
    in_root runuser -u eidolonbuild -- bash -c "cd /home/eidolonbuild/$n && makepkg -f --noconfirm --nodeps"
    for p in "$R/home/eidolonbuild/$n"/*.pkg.tar.*; do
        case "$p" in *.sig) continue ;; esac
        cp -- "$p" "$OUT/"
        echo "[+] $(basename "$p")"
    done
    # Mesa's own license goes with a package built from Mesa.
    lic="$(ls "$R/home/eidolonbuild/$n"/src/mesa-*/docs/license.rst 2>/dev/null | head -n 1 || true)"
    [ -z "$lic" ] || cp -- "$lic" "$OUT/MESA-LICENSE"
done

if [ "${TRY:-}" = 1 ]; then
    for n in "$@"; do
        [ -f "$REPO/ci/packages/try_$n.sh" ] || continue
        echo "[*] trying $n"
        install -m 0755 "$REPO/ci/packages/try_$n.sh" "$R/usr/local/bin/try.sh"
        in_root bash -c "bash /usr/local/bin/try.sh /home/eidolonbuild/$n/*.pkg.tar.*"
    done
fi

(cd "$OUT" && sha256sum -- *.pkg.tar.* > SHA256SUMS)
{
    echo "commit=$(git -C "$REPO" rev-parse HEAD 2>/dev/null || echo unknown)"
    echo "alarm_url=$ALARM_URL"
    echo "alarm_sha256=$ALARM_SHA"
    echo "built=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "packages=$*"
    echo
    in_root pacman -Q
} > "$OUT/BUILD_INFO"
cleanup
trap - EXIT
rm -rf "$R"
ls -l "$OUT"
