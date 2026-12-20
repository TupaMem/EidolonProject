#!/usr/bin/env bash
# Build eidolon_seed: the base Arch root (systemd) as a read-only erofs image.
#
# Runs as root on an x86_64 or aarch64 Linux host. On x86_64 it needs
# qemu-user-static with binfmt (the Ubuntu package registers it). Nothing
# here touches a phone. Output, in ARTIFACT_DIR:
#   eidolon-seed.erofs      the image the installer writes to the eidolon_seed partition
#   eidolon-seed.sha256     "<sha256> <size>" for the installer and the initramfs
#   packages.txt         every installed package and version
#   packages/            the project's own packages (packages/*), as built
#   BUILD_INFO.txt
#
#   SEED_WORKSPACE=/empty/dir ARTIFACT_DIR=/out \
#   [MODULES_TARBALL=modules.tar.gz from linux-kernel-build.yml] \
#   [MODULE_LISTS=OUT/modules from lineage_extract.py] \
#   bash ci/seed/build_seed.sh
#
# SEED_ONLY_PACKAGES="a b" builds just those project packages (in order of
# their dependencies, so list the local ones they need too) on the base root
# and stops: no image, for trying a package quickly.
set -Eeuo pipefail

PROJECT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
HERE="$PROJECT_ROOT/ci/seed"
source "$HERE/pins.env"
WORKSPACE="${SEED_WORKSPACE:?Set SEED_WORKSPACE to an empty directory outside the project}"
ARTIFACT_DIR="${ARTIFACT_DIR:?Set ARTIFACT_DIR}"
MODULES_TARBALL="${MODULES_TARBALL:-}"
MODULE_LISTS="${MODULE_LISTS:-}"
ROOT="$WORKSPACE/root"

die() { echo "[!] $*" >&2; exit 1; }

case "$WORKSPACE" in
    "$PROJECT_ROOT"|"$PROJECT_ROOT"/*) die "SEED_WORKSPACE must be outside the checked-out project." ;;
esac
if [ -d "$WORKSPACE" ] && [ -n "$(find "$WORKSPACE" -mindepth 1 -maxdepth 1 -print -quit)" ]; then
    echo "[!] Refusing to use a non-empty workspace: $WORKSPACE" >&2
    exit 2
fi
[ "$(id -u)" = 0 ] || die "Run as root (the root tree needs real owners)."
[ -z "$MODULES_TARBALL" ] || [ -f "$MODULES_TARBALL" ] || die "MODULES_TARBALL not found: $MODULES_TARBALL"
[ -z "$MODULE_LISTS" ] || [ -d "$MODULE_LISTS" ] || die "MODULE_LISTS not found: $MODULE_LISTS"
for tool in curl gpg bsdtar arch-chroot mkfs.erofs getcap sha256sum; do
    command -v "$tool" >/dev/null || die "Missing $tool."
done
mkdir -p "$ROOT" "$ARTIFACT_DIR"

echo "[*] Arch Linux ARM tarball"
tarball="$WORKSPACE/alarm.tar.gz"
curl -fsSL --retry 3 -o "$tarball" "$ALARM_TARBALL_URL"
curl -fsSL --retry 3 -o "$tarball.sig" "$ALARM_TARBALL_URL.sig"
export GNUPGHOME="$WORKSPACE/gnupg"
mkdir -m 700 "$GNUPGHOME"
gpg --batch --quiet --keyserver "$ALARM_KEYSERVER" --recv-keys "$ALARM_KEY_FPR"
status="$(gpg --batch --status-fd 1 --verify "$tarball.sig" "$tarball" 2>/dev/null || true)"
printf '%s\n' "$status" | grep -q "^\[GNUPG:\] VALIDSIG $ALARM_KEY_FPR " \
    || { printf '%s\n' "$status" >&2; die "The tarball is not signed by $ALARM_KEY_FPR."; }
TARBALL_SHA256="$(sha256sum "$tarball" | cut -d' ' -f1)"
echo "[+] signature ok, sha256 $TARBALL_SHA256"
bsdtar -xpf "$tarball" -C "$ROOT"
rm -f "$tarball" "$tarball.sig"

echo "[*] Packages"
# Inside qemu-user, pacman's download sandbox and free-space check fail.
sed -i -e 's/^CheckSpace/#CheckSpace/' -e 's/^#\?DisableSandbox.*//' "$ROOT/etc/pacman.conf"
sed -i -e '/^\[options\]/a DisableSandbox' "$ROOT/etc/pacman.conf"
mapfile -t PACKAGES < <(sed -e 's/#.*//' -e '/^[[:space:]]*$/d' "$HERE/packages.txt")
arch-chroot "$ROOT" /bin/bash -euc '
    pacman-key --init
    pacman-key --populate archlinuxarm
    pacman -Syu --noconfirm --needed "$@"
    # The generic image brings its own kernel and firmware; the phone uses
    # the rebuilt LineageOS kernel and the firmware partitions instead.
    for p in linux-aarch64 linux-firmware mkinitcpio; do
        if pacman -Q "$p" >/dev/null 2>&1; then pacman -Rns --noconfirm "$p" || true; fi
    done
    pacman -Q > /var/tmp/eidolon-packages.txt
' eidolon "${PACKAGES[@]}"
mv "$ROOT/var/tmp/eidolon-packages.txt" "$ARTIFACT_DIR/packages.txt"

echo "[*] Configuration"
echo eidolon > "$ROOT/etc/hostname"
: > "$ROOT/etc/machine-id"
# The generic image ships root/root and alarm/alarm; neither may stay.
arch-chroot "$ROOT" /bin/bash -euc '
    passwd -l root
    if id alarm >/dev/null 2>&1; then userdel -r alarm; fi
'
install -D -m 0755 "$HERE/apply-caps" "$ROOT/usr/lib/eidolon/apply-caps"
install -D -m 0644 "$HERE/eidolon-seed-caps.service" "$ROOT/usr/lib/systemd/system/eidolon-seed-caps.service"
arch-chroot "$ROOT" systemctl enable eidolon-seed-caps.service

if [ -n "${SEED_ONLY_PACKAGES:-}" ]; then
    echo "[*] Only these project packages: $SEED_ONLY_PACKAGES"
    # shellcheck disable=SC2086  # a list of names
    ROOT="$ROOT" ARTIFACT_DIR="$ARTIFACT_DIR" bash "$HERE/build_packages.sh" $SEED_ONLY_PACKAGES
    printf 'only_packages=%s\nno image\n' "$SEED_ONLY_PACKAGES" > "$ARTIFACT_DIR/BUILD_INFO.txt"
    exit 0
fi

KERNEL_RELEASE=none
if [ -n "$MODULES_TARBALL" ]; then
    echo "[*] Kernel modules"
    releases="$(tar -tzf "$MODULES_TARBALL" | awk -F/ '$1=="lib" && $2=="modules" && $3!="" {print $3}' | sort -u)"
    [ "$(printf '%s\n' "$releases" | grep -c .)" -eq 1 ] || die "$MODULES_TARBALL must hold exactly one lib/modules/<release>."
    tar -tzf "$MODULES_TARBALL" | grep -Ev '^lib/modules(/|$)' | grep -q . && die "$MODULES_TARBALL has files outside lib/modules."
    KERNEL_RELEASE="$releases"
    tar -xzf "$MODULES_TARBALL" -C "$ROOT/usr" --no-same-owner
    arch-chroot "$ROOT" depmod "$KERNEL_RELEASE"
fi

if [ -n "$MODULE_LISTS" ]; then
    echo "[*] LineageOS module lists"
    ROOT="$ROOT" LISTS="$MODULE_LISTS" \
        KERNEL_RELEASE="$([ "$KERNEL_RELEASE" = none ] || echo "$KERNEL_RELEASE")" \
        bash "$HERE/install_module_lists.sh"
fi

echo "[*] Project packages"
ROOT="$ROOT" ARTIFACT_DIR="$ARTIFACT_DIR" bash "$HERE/build_packages.sh"
arch-chroot "$ROOT" pacman -Q > "$ARTIFACT_DIR/packages.txt"

arch-chroot "$ROOT" pacman -Scc --noconfirm >/dev/null
rm -rf "$ROOT/var/lib/pacman/sync" "$ROOT/var/cache/pacman/pkg"/* "$ROOT/var/log"/*.log
# Capabilities are lost by the busybox copy in the initramfs; record them.
(getcap -r "$ROOT" 2>/dev/null || true) | sed -e "s#^$ROOT##" | awk 'NF==2' > "$ROOT/etc/eidolon-arch.caps"
echo "[+] $(wc -l < "$ROOT/etc/eidolon-arch.caps") files with capabilities recorded"

cat > "$ROOT/etc/eidolon-arch" <<INFO
# Base Arch root for the OnePlus 13 project (eidolon_seed). The initramfs boots
# userdata/eidolon/arch only when this file is present.
tarball_sha256=$TARBALL_SHA256
kernel_release=$KERNEL_RELEASE
module_lists=$([ -n "$MODULE_LISTS" ] && echo lineageos || echo none)
project_packages=$(cd "$ARTIFACT_DIR/packages" && ls | tr '\n' ' ')
INFO

echo "[*] erofs image"
mkfs.erofs -zlz4hc,12 "$ARTIFACT_DIR/eidolon-seed.erofs" "$ROOT" >/dev/null
SIZE="$(stat -c %s "$ARTIFACT_DIR/eidolon-seed.erofs")"
SHA="$(sha256sum "$ARTIFACT_DIR/eidolon-seed.erofs" | cut -d' ' -f1)"
echo "$SHA $SIZE" > "$ARTIFACT_DIR/eidolon-seed.sha256"
ROOT_BYTES="$(du -sb "$ROOT" | cut -f1)"
cat > "$ARTIFACT_DIR/BUILD_INFO.txt" <<INFO
artifact_type=eidolon_seed base Arch root (systemd), erofs lz4hc
alarm_tarball=$ALARM_TARBALL_URL
alarm_tarball_sha256=$TARBALL_SHA256
alarm_signing_key=$ALARM_KEY_FPR
root_tree_bytes=$ROOT_BYTES
image_bytes=$SIZE
image_budget_bytes=$SEED_MAX_BYTES
kernel_release=$KERNEL_RELEASE
module_lists=$([ -n "$MODULE_LISTS" ] && echo lineageos || echo none)
project_packages=$(cd "$ARTIFACT_DIR/packages" && ls | tr '\n' ' ')
root_password=locked
default_user=removed
device_tested=no
INFO
echo "[+] eidolon-seed.erofs: $SIZE bytes (tree $ROOT_BYTES bytes), sha256 $SHA"
[ "$SIZE" -le "$SEED_MAX_BYTES" ] || die "The image is larger than the $SEED_MAX_BYTES-byte budget."
