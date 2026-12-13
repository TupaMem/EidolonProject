#!/system/bin/sh
# Arch Linux ARM in a chroot under rooted Android (test ladder step 1).
#
# UNTESTED ON A PHONE. No boot, slot or partition change. Everything lives in
# one directory on /data, and `enter` runs in a private mount namespace, so
# its mounts disappear when the shell exits and never show up in Android.
#
#   ARCH_TARBALL=/data/local/tmp/ArchLinuxARM-aarch64-latest.tar.gz \
#   ARCH_TARBALL_SHA256=<sha256 you verified on your PC> \
#   sh arch_chroot.sh install
#   sh arch_chroot.sh enter        # root shell inside Arch
#   sh arch_chroot.sh status
#
# Remove everything later with: rm -rf "$ARCH_DIR" (default /data/local/arch).
set -eu

MODE="${1:-status}"
ARCH_DIR="${ARCH_DIR:-/data/local/arch}"
DNS_SERVER="${DNS_SERVER:-1.1.1.1}"
MIN_FREE_KB="${MIN_FREE_KB:-4194304}"

die() {
    echo "[!] $*" >&2
    exit 1
}

require_root() {
    [ "$(id -u)" = "0" ] || die "Run as root (su)."
}

check_arch_dir() {
    case "$ARCH_DIR" in
        /data/local/*|/data/adb/*) ;;
        *) die "ARCH_DIR must be under /data/local or /data/adb: $ARCH_DIR" ;;
    esac
    case "$ARCH_DIR" in
        *[!A-Za-z0-9._/-]*|*/../*|*/..|*/./*|*/.|*/) die "ARCH_DIR has unsupported characters: $ARCH_DIR" ;;
    esac
}

cmd_status() {
    check_arch_dir
    if [ -x "$ARCH_DIR/usr/bin/pacman" ]; then
        echo "arch_dir=$ARCH_DIR"
        echo "installed=yes"
        [ -r "$ARCH_DIR/etc/os-release" ] && grep '^PRETTY_NAME=' "$ARCH_DIR/etc/os-release" || true
    else
        echo "arch_dir=$ARCH_DIR"
        echo "installed=no"
    fi
    for node in /dev/kgsl-3d0 /dev/dri /dev/dma_heap; do
        if [ -e "$node" ]; then echo "host_node.$node=present"; else echo "host_node.$node=absent"; fi
    done
}

cmd_install() {
    require_root
    check_arch_dir
    : "${ARCH_TARBALL:?Set ARCH_TARBALL to the Arch Linux ARM aarch64 tarball}"
    : "${ARCH_TARBALL_SHA256:?Set ARCH_TARBALL_SHA256 to the checksum you verified on your PC}"
    case "$ARCH_TARBALL_SHA256" in
        *[!0-9a-fA-F]*) die "ARCH_TARBALL_SHA256 must be 64 hex characters." ;;
    esac
    [ "${#ARCH_TARBALL_SHA256}" -eq 64 ] || die "ARCH_TARBALL_SHA256 must be 64 hex characters."
    [ -f "$ARCH_TARBALL" ] || die "Tarball not found: $ARCH_TARBALL"

    actual="$(sha256sum "$ARCH_TARBALL" | awk '{print $1}')"
    expected="$(printf '%s' "$ARCH_TARBALL_SHA256" | tr 'A-F' 'a-f')"
    [ "$actual" = "$expected" ] || die "SHA-256 mismatch; refusing to extract."

    if [ -e "$ARCH_DIR" ] && [ -n "$(ls -A "$ARCH_DIR" 2>/dev/null)" ]; then
        die "$ARCH_DIR is not empty; remove it yourself before reinstalling."
    fi
    parent="$(dirname "$ARCH_DIR")"
    free_kb="$(df -Pk "$parent" | awk 'NR == 2 { print $4 }')"
    [ -n "$free_kb" ] && [ "$free_kb" -ge "$MIN_FREE_KB" ] \
        || die "Less than $MIN_FREE_KB KiB free under $parent."

    mkdir -p "$ARCH_DIR"
    chmod 0755 "$ARCH_DIR"
    echo "[*] Extracting into $ARCH_DIR ..."
    tar -xpzf "$ARCH_TARBALL" -C "$ARCH_DIR"
    [ -x "$ARCH_DIR/usr/bin/pacman" ] || die "Extraction finished but pacman is missing."

    # The tarball's resolv.conf is a symlink into systemd-resolved; replace it.
    rm -f "$ARCH_DIR/etc/resolv.conf"
    printf 'nameserver %s\n' "$DNS_SERVER" > "$ARCH_DIR/etc/resolv.conf"
    echo "[+] Installed. Next: sh $0 enter"
    echo "    Inside, run once: pacman-key --init && pacman-key --populate archlinuxarm"
}

bind_node() {
    src="$1"
    dst="$2"
    [ -e "$src" ] || return 0
    if [ -d "$src" ]; then
        mkdir -p "$dst"
    else
        : > "$dst"
    fi
    mount -o bind "$src" "$dst"
}

# Runs inside the private mount namespace created by cmd_enter.
cmd_enter_ns() {
    mount --make-rprivate / 2>/dev/null || mount -o rprivate / 2>/dev/null \
        || die "Could not make mounts private; stopping so nothing leaks into Android."
    root="$ARCH_DIR"
    mount -o bind "$root" "$root"
    mount -o remount,bind,suid,dev "$root"
    mount -t proc proc "$root/proc"
    mount -t sysfs sysfs "$root/sys"
    mount -t tmpfs -o mode=0755,nosuid tmpfs "$root/dev"
    for node in null zero full random urandom tty; do
        bind_node "/dev/$node" "$root/dev/$node"
    done
    # GPU (KGSL), DRM/KMS if present, and DMA-BUF heaps for Mesa.
    bind_node /dev/kgsl-3d0 "$root/dev/kgsl-3d0"
    bind_node /dev/dri "$root/dev/dri"
    bind_node /dev/dma_heap "$root/dev/dma_heap"
    mkdir -p "$root/dev/pts" "$root/dev/shm"
    mount -t devpts -o newinstance,ptmxmode=0666,mode=0620 devpts "$root/dev/pts"
    ln -sf pts/ptmx "$root/dev/ptmx"
    mount -t tmpfs -o mode=1777,nosuid,nodev tmpfs "$root/dev/shm"
    mount -t tmpfs -o mode=1777,nosuid,nodev tmpfs "$root/tmp"
    exec chroot "$root" /usr/bin/env -i \
        HOME=/root TERM="${TERM:-xterm-256color}" \
        PATH=/usr/local/sbin:/usr/local/bin:/usr/bin \
        /bin/bash -l
}

cmd_enter() {
    require_root
    check_arch_dir
    [ -x "$ARCH_DIR/usr/bin/pacman" ] || die "Not installed in $ARCH_DIR; run install first."
    command -v unshare >/dev/null 2>&1 || die "unshare is not available; refusing to mount in Android's namespace."
    exec unshare -m sh "$0" __enter_ns
}

case "$MODE" in
    install) cmd_install ;;
    enter) cmd_enter ;;
    __enter_ns) check_arch_dir; cmd_enter_ns ;;
    status) cmd_status ;;
    *) echo "Usage: $0 {install|enter|status}" >&2; exit 2 ;;
esac
