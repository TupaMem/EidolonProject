#!/usr/bin/env bash
# The Arch Linux ARM base for the live root, built natively on an arm64
# runner: the official aarch64 tarball (signature checked against the Arch
# Linux ARM build key), without its kernel and linux-firmware (the phone runs
# the LineageOS kernel and takes firmware from the LineageOS build), brought
# up to date with pacman -Syu and with NetworkManager, wpa_supplicant and iw
# added, so the phone can join Wi-Fi from its own screen with no PC.
#
# Output (ARTIFACT_DIR): eidolon-arch-base.tar.gz (gzip, numeric owners, the
# format make_live_rootfs.sh unpacks) and eidolon-arch-base.txt (the tarball's
# checksum and the package list). The pacman keyring made here is removed:
# every phone makes its own (eidolon-pacman-init).
set -Eeuo pipefail
OUT="${ARTIFACT_DIR:?Set ARTIFACT_DIR}"
WS="${BASE_WORKSPACE:?Set BASE_WORKSPACE to an empty folder}"
ALARM_URL="${ALARM_URL:-http://os.archlinuxarm.org/os/ArchLinuxARM-aarch64-latest.tar.gz}"
ALARM_KEY=68B3537F39A313B3E574D06777193F152BDBE6A6
# What the root gets on top of the tarball (the phone's network stack).
EXTRA_PKGS="networkmanager wpa_supplicant iw"
# What it loses: Arch's own kernel and firmware.
DROP_PKGS_RE='^(linux-aarch64|linux-aarch64-headers|linux-firmware.*)$'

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
echo "[+] signature good, sha256 $ALARM_SHA"

R="$WS/root"
rm -rf "$R"
mkdir -p "$R"
tar -xpzf alarm.tar.gz -C "$R" --numeric-owner
rm -f alarm.tar.gz

cleanup() {
    for m in dev/pts dev proc sys; do mountpoint -q "$R/$m" && umount -l "$R/$m"; done
    mountpoint -q "$R" && umount -l "$R"
}
trap cleanup EXIT
# The root has to be a mount point of its own (as arch-chroot does it):
# pacman's free space check looks the cache folder up in /proc/mounts and
# stops with "could not determine cachedir mount point" otherwise.
mount --bind "$R" "$R"
mount -t proc proc "$R/proc"
mount -t sysfs sys "$R/sys"
mount --bind /dev "$R/dev"
mount --bind /dev/pts "$R/dev/pts"
mv "$R/etc/resolv.conf" "$R/etc/resolv.conf.eidolon" 2>/dev/null || true
cp -L /etc/resolv.conf "$R/etc/resolv.conf"

in_root() { chroot "$R" /usr/bin/env -i PATH=/usr/bin:/usr/sbin LANG=C.UTF-8 "$@"; }

echo "[*] pacman keyring (temporary)"
in_root pacman-key --init >/dev/null
in_root pacman-key --populate archlinuxarm >/dev/null
sb=""
in_root pacman --help 2>&1 | grep -q -- --disable-sandbox && sb=--disable-sandbox
drop="$(in_root pacman -Qq | grep -E "$DROP_PKGS_RE" | tr '\n' ' ' || true)"
if [ -n "$drop" ]; then
    echo "[*] removing: $drop"
    # shellcheck disable=SC2086
    in_root pacman -Rdd --noconfirm $sb $drop >/dev/null
fi
sb=""
in_root pacman --help 2>&1 | grep -q -- --disable-sandbox && sb=--disable-sandbox
echo "[*] pacman -Syu $EXTRA_PKGS"
# shellcheck disable=SC2086
in_root pacman -Syu --needed --noconfirm --noprogressbar $sb $EXTRA_PKGS
in_root pacman -Q > "$OUT/packages.txt"

echo "[*] cleaning up"
rm -rf "$R"/var/cache/pacman/pkg/* "$R"/var/lib/pacman/sync/* "$R/etc/pacman.d/gnupg" \
    "$R"/boot/* "$R"/var/log/pacman.log "$R"/root/.bash_history "$R"/tmp/* "$R"/var/tmp/*
rm -f "$R/etc/resolv.conf"
mv "$R/etc/resolv.conf.eidolon" "$R/etc/resolv.conf" 2>/dev/null || true
cleanup
trap - EXIT

echo "[*] packing"
tar -C "$R" --numeric-owner -cpf - . | gzip -6 > "$OUT/eidolon-arch-base.tar.gz"
{
    echo "alarm_url=$ALARM_URL"
    echo "alarm_sha256=$ALARM_SHA"
    echo "alarm_key=$ALARM_KEY"
    echo "added=$EXTRA_PKGS"
    echo "removed=${drop:-none}"
    echo "built=$(date -u +%Y-%m-%dT%H:%M:%SZ)"
    echo "size_mib=$(du -sm "$R" | cut -f1)"
    echo
    cat "$OUT/packages.txt"
} > "$OUT/eidolon-arch-base.txt"
rm -f "$OUT/packages.txt"
rm -rf "$R"
ls -l "$OUT"
