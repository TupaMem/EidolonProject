#!/usr/bin/env bash
# Make the Arch Linux ARM root image for the RAM-only test boot, on your PC.
#
# The phone never stores this image. The PC serves it over the USB cable
# (scripts/host/serve_rootfs.sh) and the test kernel mounts it with NBD.
# Runs as your normal user under fakeroot: no loop mounts, no sudo.
#
#   ARCH_TARBALL=ArchLinuxARM-aarch64-latest.tar.gz \
#   ARCH_TARBALL_SHA256=<checksum you verified> \
#   MODULES_TARBALL=modules.tar.gz \
#   OUT_IMG=op13-root.img \
#   bash scripts/host/make_rootfs_image.sh
#
# Optional: IMG_SIZE (default 8G, sparse), FIRMWARE_DIR (files copied to
# /usr/lib/firmware/qcom/sm8750/OnePlus, for example the GPU zap shader from
# scripts/host/pull_firmware.sh).
set -Eeuo pipefail

die() {
    echo "[!] $*" >&2
    exit 1
}

: "${ARCH_TARBALL:?Set ARCH_TARBALL to the Arch Linux ARM aarch64 tarball}"
: "${ARCH_TARBALL_SHA256:?Set ARCH_TARBALL_SHA256 to the checksum you verified}"
: "${MODULES_TARBALL:?Set MODULES_TARBALL to modules.tar.gz from the test image build}"
: "${OUT_IMG:?Set OUT_IMG to the image file to create}"
IMG_SIZE="${IMG_SIZE:-8G}"
FIRMWARE_DIR="${FIRMWARE_DIR:-}"

case "$ARCH_TARBALL_SHA256" in
    *[!0-9a-fA-F]*) die "ARCH_TARBALL_SHA256 must be 64 hex characters." ;;
esac
[ "${#ARCH_TARBALL_SHA256}" -eq 64 ] || die "ARCH_TARBALL_SHA256 must be 64 hex characters."
[ -f "$ARCH_TARBALL" ] || die "Tarball not found: $ARCH_TARBALL"
[ -f "$MODULES_TARBALL" ] || die "Modules tarball not found: $MODULES_TARBALL"
[ ! -e "$OUT_IMG" ] || die "$OUT_IMG already exists; remove it yourself to rebuild."
[ -z "$FIRMWARE_DIR" ] || [ -d "$FIRMWARE_DIR" ] || die "FIRMWARE_DIR is not a directory: $FIRMWARE_DIR"
case "$IMG_SIZE" in
    *[!0-9KMGT]*|"") die "IMG_SIZE must look like 8G." ;;
esac
for tool in fakeroot mkfs.ext4 tar sha256sum; do
    command -v "$tool" >/dev/null || die "Missing $tool."
done

actual="$(sha256sum "$ARCH_TARBALL" | awk '{print $1}')"
expected="$(printf '%s' "$ARCH_TARBALL_SHA256" | tr 'A-F' 'a-f')"
[ "$actual" = "$expected" ] || die "SHA-256 mismatch for $ARCH_TARBALL; refusing to use it."

# The modules tarball must hold usr/lib/modules/<release>/ and nothing else.
releases="$(tar -tzf "$MODULES_TARBALL" | awk -F/ '
    $0 ~ /^usr\/(lib\/)?$/ { next }
    $0 !~ /^usr\/lib\/modules(\/|$)/ || $0 ~ /(^|\/)\.\.(\/|$)/ { bad = 1 }
    NF >= 4 && $4 != "" { print $4 }
    END { exit bad }' | sort -u)" || die "$MODULES_TARBALL has paths outside usr/lib/modules."
[ "$(printf '%s\n' "$releases" | grep -c .)" -eq 1 ] || die "$MODULES_TARBALL must hold exactly one kernel release."
KERNEL_RELEASE="$releases"

out_dir="$(cd "$(dirname "$OUT_IMG")" && pwd)"
STAGING="$(mktemp -d "$out_dir/op13-rootfs-staging.XXXXXX")"
cleanup() {
    # fakeroot-created files are owned by you, so a plain rm removes them.
    rm -rf -- "$STAGING"
}
trap cleanup EXIT

export STAGING ARCH_TARBALL MODULES_TARBALL FIRMWARE_DIR KERNEL_RELEASE OUT_IMG IMG_SIZE
fakeroot -- bash -Eeuo pipefail -c '
    root="$STAGING/root"
    mkdir -p "$root"
    tar -xpzf "$ARCH_TARBALL" -C "$root" --numeric-owner
    [ -x "$root/usr/lib/systemd/systemd" ] || { echo "[!] no systemd in the tarball" >&2; exit 1; }
    tar -xzf "$MODULES_TARBALL" -C "$root" --no-same-owner --no-overwrite-dir

    if [ -n "$FIRMWARE_DIR" ]; then
        mkdir -p "$root/usr/lib/firmware/qcom/sm8750/OnePlus"
        find "$FIRMWARE_DIR" -maxdepth 1 -type f -exec cp -- {} "$root/usr/lib/firmware/qcom/sm8750/OnePlus/" \;
    fi

    cat > "$root/etc/op13-rootfs" <<MARK
This root image is for the OnePlus 13 RAM-only test boot (ci/mainline).
kernel_release=$KERNEL_RELEASE
MARK
    echo op13 > "$root/etc/hostname"
    cat > "$root/etc/fstab" <<FSTAB
# Root comes from the PC over USB (NBD); the phone has no disk for this system.
/dev/nbd0  /  ext4  rw,noatime  0 1
FSTAB
    # Keep the address the initramfs gave usb0, so the root link never drops.
    mkdir -p "$root/etc/systemd/network"
    cat > "$root/etc/systemd/network/10-op13-usb0.network" <<NET
[Match]
Name=usb0

[Link]
RequiredForOnline=no

[Network]
Address=172.16.42.1/24
KeepConfiguration=yes
LinkLocalAddressing=no
IPv6AcceptRA=no
NET
    mkdir -p "$root/etc/systemd/system/getty.target.wants"
    ln -sf /usr/lib/systemd/system/serial-getty@.service \
        "$root/etc/systemd/system/getty.target.wants/serial-getty@ttyGS0.service"

    mkfs.ext4 -q -F -L op13root -E root_owner=0:0 -d "$root" "$OUT_IMG" "$IMG_SIZE"
'
echo "[+] Wrote $OUT_IMG for kernel $KERNEL_RELEASE."
echo "    Arch Linux ARM's default logins are alarm/alarm and root/root; change them after the first boot."
