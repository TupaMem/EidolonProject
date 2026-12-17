#!/usr/bin/env bash
# Make the Arch Linux ARM root image for the live (RAM-only) boot, on your PC.
#
#   ARCH_TARBALL=ArchLinuxARM-aarch64-latest.tar.gz \
#   ARCH_TARBALL_SHA256=<checksum you verified> \
#   STOCK_DIR=./op13-lineage          # from scripts/lineage/lineage_extract.py
#   SSH_PUBKEY=~/.ssh/id_ed25519.pub \
#   OUT=op13-live-root.erofs \
#   bash scripts/live/make_live_rootfs.sh
#
# Optional: TURNIP_ZIP and TURNIP_SHA256 (an A8xx Linux Turnip build, for
# example The412Banner's Banners-Turnip "A8xx-Linux" release), unpacked to
# /opt/op13-turnip with VK_ICD_FILENAMES set for login shells.
#
# The image is read-only (erofs). The phone downloads it into RAM and puts a
# RAM overlay on top, so nothing you do in the live system is kept. It runs
# without systemd: the LineageOS kernel lacks options systemd needs, so
# the live boot's busybox init stays PID 1 and starts sshd inside this root.
# Runs as your normal user under fakeroot: no loop mounts, no sudo.
set -Eeuo pipefail

die() {
    echo "[!] $*" >&2
    exit 1
}
: "${ARCH_TARBALL:?Set ARCH_TARBALL to the Arch Linux ARM aarch64 tarball}"
: "${ARCH_TARBALL_SHA256:?Set ARCH_TARBALL_SHA256 to the checksum you verified}"
: "${STOCK_DIR:?Set STOCK_DIR to the folder from scripts/lineage/lineage_extract.py}"
: "${SSH_PUBKEY:?Set SSH_PUBKEY to your SSH public key file}"
: "${OUT:?Set OUT to the image file to create}"
TURNIP_ZIP="${TURNIP_ZIP:-}"
# FIRMWARE_DIR: optional, lineage_extract.py --modem-files run on an official
# OxygenOS or ColorOS full OTA; its firmware fills what LineageOS lacks.
FIRMWARE_DIR="${FIRMWARE_DIR:-}"
TURNIP_SHA256="${TURNIP_SHA256:-}"
# QCOM_TOOLS: optional, op13-qcom-tools.tar.gz from a live-lineage run
# (qrtr, pd-mapper, rmtfs, tqftpserv built from pinned linux-msm commits),
# unpacked to /usr/local. op13-coproc and op13-modem-start use them.
QCOM_TOOLS="${QCOM_TOOLS:-}"

hex64() { case "$1" in *[!0-9a-fA-F]*|'') return 1 ;; esac; [ "${#1}" -eq 64 ]; }
hex64 "$ARCH_TARBALL_SHA256" || die "ARCH_TARBALL_SHA256 must be 64 hex characters."
[ -f "$ARCH_TARBALL" ] || die "Tarball not found: $ARCH_TARBALL"
[ -f "$STOCK_DIR/MANIFEST.txt" ] || die "$STOCK_DIR has no MANIFEST.txt; run scripts/lineage/lineage_extract.py first."
[ -f "$SSH_PUBKEY" ] || die "SSH public key not found: $SSH_PUBKEY"
grep -q '^ssh-' "$SSH_PUBKEY" || grep -q '^ecdsa-' "$SSH_PUBKEY" || die "$SSH_PUBKEY does not look like a public key."
grep -q 'PRIVATE KEY' "$SSH_PUBKEY" && die "$SSH_PUBKEY is a private key; give the .pub file."
[ ! -e "$OUT" ] || die "$OUT already exists; remove it yourself to rebuild."
if [ -n "$TURNIP_ZIP" ]; then
    [ -f "$TURNIP_ZIP" ] || die "TURNIP_ZIP not found: $TURNIP_ZIP"
    hex64 "$TURNIP_SHA256" || die "Set TURNIP_SHA256 to the checksum of $TURNIP_ZIP."
fi
for tool in fakeroot mkfs.erofs tar sha256sum; do
    command -v "$tool" >/dev/null || die "Missing $tool."
done
[ -z "$TURNIP_ZIP" ] || command -v unzip >/dev/null || die "Missing unzip."
if [ -n "$QCOM_TOOLS" ]; then
    [ -f "$QCOM_TOOLS" ] || die "QCOM_TOOLS not found: $QCOM_TOOLS"
    tar -tzf "$QCOM_TOOLS" | grep -qvE '^usr/(local(/.*)?)?$' && die "$QCOM_TOOLS holds files outside usr/local."
    QCOM_TOOLS="$(cd "$(dirname "$QCOM_TOOLS")" && pwd)/$(basename "$QCOM_TOOLS")"
fi

lower() { printf '%s' "$1" | tr 'A-F' 'a-f'; }
[ "$(sha256sum "$ARCH_TARBALL" | cut -d' ' -f1)" = "$(lower "$ARCH_TARBALL_SHA256")" ] ||
    die "SHA-256 mismatch for $ARCH_TARBALL; refusing to use it."
if [ -n "$TURNIP_ZIP" ]; then
    [ "$(sha256sum "$TURNIP_ZIP" | cut -d' ' -f1)" = "$(lower "$TURNIP_SHA256")" ] ||
        die "SHA-256 mismatch for $TURNIP_ZIP; refusing to use it."
fi
(cd "$STOCK_DIR" && sha256sum --quiet -c SHA256SUMS) || die "$STOCK_DIR does not match its SHA256SUMS."
if [ -n "$FIRMWARE_DIR" ]; then
    [ -f "$FIRMWARE_DIR/MANIFEST.txt" ] || die "FIRMWARE_DIR has no MANIFEST.txt; run lineage_extract.py --modem-files on the OTA."
    (cd "$FIRMWARE_DIR" && sha256sum --quiet -c SHA256SUMS) || die "$FIRMWARE_DIR does not match its SHA256SUMS."
    FIRMWARE_DIR="$(cd "$FIRMWARE_DIR" && pwd)"
fi

out_dir="$(cd "$(dirname "$OUT")" && pwd)"
STAGING="$(mktemp -d "$out_dir/op13-live-staging.XXXXXX")"
trap 'rm -rf -- "$STAGING"' EXIT
STOCK_DIR="$(cd "$STOCK_DIR" && pwd)"
# MODULES_DIR: the same layout as STOCK_DIR/modules (system_dlkm,
# vendor_dlkm), with the rebuilt kernel's modules in place of LineageOS's.
MODULES_DIR="${MODULES_DIR:-$STOCK_DIR/modules}"
MODULES_DIR="$(cd "$MODULES_DIR" && pwd)"
ARCH_SCRIPTS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../arch" && pwd)"
OP13_SETUP="$ARCH_SCRIPTS/op13-setup.sh"
for f in op13-setup.sh op13-coproc.sh op13-modem-start.sh op13-pacman-init.sh; do
    [ -f "$ARCH_SCRIPTS/$f" ] || die "Missing $ARCH_SCRIPTS/$f."
done
export STAGING ARCH_TARBALL STOCK_DIR SSH_PUBKEY OUT TURNIP_ZIP MODULES_DIR OP13_SETUP FIRMWARE_DIR ARCH_SCRIPTS QCOM_TOOLS

fakeroot -- bash -Eeuo pipefail -c '
    root="$STAGING/root"
    mkdir -p "$root"
    tar -xpzf "$ARCH_TARBALL" -C "$root" --numeric-owner
    [ -x "$root/usr/bin/sshd" ] || { echo "[!] no sshd in the tarball" >&2; exit 1; }

    # Kernel modules, flattened: stage 2 loads DIR/modules.load in order with
    # insmod, by file name.
    for part in system_dlkm vendor_dlkm; do
        src="$MODULES_DIR/$part"
        [ -f "$src/modules.load" ] || continue
        dst="$root/usr/lib/op13-live/modules/$part"
        mkdir -p "$dst"
        find "$src" -name "*.ko" -exec cp -- {} "$dst/" \;
        sed "s|.*/||" "$src/modules.load" > "$dst/modules.load"
        for f in modules.blocklist modules.options; do
            [ -f "$src/$f" ] && cp -- "$src/$f" "$dst/$f"
        done
        echo "[+] $part: $(grep -c . "$dst/modules.load") modules in load order"
    done

    # Firmware, flat, in the order the Android ueventd looks it up on this
    # build (firmware/search-order.txt, from its own ueventd.rc files: e.g.
    # /odm/firmware, /vendor/firmware, /odm/etc/wifi); the first copy of a
    # name wins. The OTA (FIRMWARE_DIR) only fills gaps in /vendor/firmware,
    # but its modem partition comes before LineageOS one. A folder from an
    # older extract has no order file and gets the old fixed order.
    fw="$root/usr/lib/firmware"
    mkdir -p "$fw"
    o="${FIRMWARE_DIR:-/nonexistent}/firmware"
    defaults=("$STOCK_DIR/firmware/vendor_firmware" "$o/vendor_firmware"
        "$o/vendor_firmware_mnt_image" "$STOCK_DIR/firmware/vendor_firmware_mnt_image"
        "$o/vendor_bt_firmware")
    srcs=()
    if [ -f "$STOCK_DIR/firmware/search-order.txt" ]; then
        while read -r n; do
            case "$n" in ""|*[!A-Za-z0-9._-]*|.|..) continue ;; esac
            if [ "$n" = vendor_firmware_mnt_image ]; then srcs+=("$o/$n"); fi
            srcs+=("$STOCK_DIR/firmware/$n")
            if [ "$n" = vendor_firmware ]; then srcs+=("$o/$n"); fi
        done < "$STOCK_DIR/firmware/search-order.txt"
    fi
    for d in "${defaults[@]}"; do
        case " ${srcs[*]-} " in *" $d "*) ;; *) srcs+=("$d") ;; esac
    done
    for src in "${srcs[@]}"; do
        [ -d "$src" ] || continue
        # mcopy -s ::/image/ may keep the folder: the files are then in image/.
        [ -d "$src/image" ] && src="$src/image"
        n=0
        while read -r f; do
            if [ -e "$fw/$f" ]; then continue; fi
            mkdir -p "$fw/$(dirname "$f")"
            cp -- "$src/$f" "$fw/$f"
            n=$((n + 1))
        done < <(cd "$src" && find . -type f)
        echo "[+] firmware: $n files from ${src#"$STOCK_DIR/"}"
    done

    if [ -n "$TURNIP_ZIP" ]; then
        mkdir -p "$root/opt/op13-turnip"
        unzip -q "$TURNIP_ZIP" -d "$root/opt/op13-turnip"
        icd="$(cd "$root" && find opt/op13-turnip -name "*icd*.json" | head -n 2)"
        if [ "$(printf "%s\n" "$icd" | grep -c .)" = 1 ]; then
            echo "export VK_ICD_FILENAMES=/$icd" > "$root/etc/profile.d/op13-turnip.sh"
            echo "[+] Turnip ICD: /$icd"
        else
            echo "[!] Turnip zip unpacked to /opt/op13-turnip; set VK_ICD_FILENAMES by hand" >&2
        fi
    fi

    mkdir -p "$root/root/.ssh"
    chmod 0700 "$root/root/.ssh"
    cp -- "$SSH_PUBKEY" "$root/root/.ssh/authorized_keys"
    chmod 0600 "$root/root/.ssh/authorized_keys"
    cat > "$root/usr/lib/op13-live/sshd-run" <<RUN
#!/bin/sh
# Started by the live boot (busybox init, PID 1) inside this root.
export PATH=/usr/local/sbin:/usr/local/bin:/usr/bin
mkdir -p /run/sshd
ssh-keygen -A >/dev/null 2>&1
exec /usr/bin/sshd -D -e -o PasswordAuthentication=no -o ListenAddress=172.16.42.1
RUN
    chmod 0755 "$root/usr/lib/op13-live/sshd-run"
    cat > "$root/etc/op13-live" <<MARK
OnePlus 13 live (RAM-only) root. Changes are lost on reboot.
stock_kernel=$(cat "$STOCK_DIR/kernel-release")
MARK
    echo op13-live > "$root/etc/hostname"
    # pacman 7 drops to the alpm user under Landlock to download; neither
    # kernel has Landlock, so the download fails. Live root only.
    # (No single quotes in this block: it runs inside fakeroot bash -c.)
    grep -q "^DisableSandbox" "$root/etc/pacman.conf" 2>/dev/null ||
        sed -i "/^\\[options\\]/a DisableSandbox" "$root/etc/pacman.conf"
    # op13-setup on the phone: keyring, cage + foot, the screen session.
    install -D -m 0755 "$OP13_SETUP" "$root/usr/local/bin/op13-setup"
    # DSPs early at boot (stage 2 starts it), and the modem only by hand.
    install -D -m 0755 "$ARCH_SCRIPTS/op13-coproc.sh" "$root/usr/local/bin/op13-coproc"
    install -D -m 0755 "$ARCH_SCRIPTS/op13-modem-start.sh" "$root/usr/local/bin/op13-modem-start"
    install -D -m 0755 "$ARCH_SCRIPTS/op13-pacman-init.sh" "$root/usr/local/bin/op13-pacman-init"
    if [ -n "$QCOM_TOOLS" ]; then
        tar -xzf "$QCOM_TOOLS" -C "$root" --no-same-owner
        echo "[+] qcom tools: $(ls "$root/usr/local/bin" | tr "\n" " ")"
    else
        echo "[!] no QCOM_TOOLS: no pd-mapper or rmtfs in this root" >&2
    fi
    # A press of the power key crashed the phone, likely logind powering it off
    # (2026-12-16). Ignored until the key blanks and wakes the screen.
    mkdir -p "$root/etc/systemd/logind.conf.d"
    printf "[Login]\nHandlePowerKey=ignore\nHandlePowerKeyLongPress=ignore\n" \
        > "$root/etc/systemd/logind.conf.d/op13-power-key.conf"
    cat > "$root/etc/motd" <<MOTD
OnePlus 13 live system: Arch Linux ARM on the LineageOS kernel, all in RAM.
Nothing here is written to the phone. Reboot returns to Android.
On the stock LineageOS kernel busybox runs this root (no FHANDLE or DEVTMPFS
for systemd; reboot and poweroff are live-mode wrappers). On the rebuilt
kernel systemd does. The display comes on by itself once SSH is up
(op13-display-on) and stays on with a black frame so touch works
(op13-screen; evtest /dev/input/event7). For colour bars: systemctl stop
op13-screen, then op13-drm-test. Terminal on the screen: op13-setup (needs
internet from the PC). pacman is set up by itself once the PC shares its
internet (op13-pacman-init; run it again by hand if needed). At boot op13-coproc loads vendor_dlkm (Wi-Fi,
sound, GPU), the PD mapper, ADSP, CDSP and SoCCP (battery) and the GPU
driver; its lines are in dmesg. The modem only by hand: op13-modem-start
(EFS read-only in RAM; with OP13_EFS=1 from this phone, or from a folder).
op13-dmesg: dmesg -w without the lines that repeat for ever.
With OP13_SMMU=hold: op13-camera-on.
MOTD
    mkfs.erofs --quiet -zlz4hc "$OUT" "$root"
'
echo "[+] Wrote $OUT ($(stat -c %s "$OUT") bytes)."
echo "    sha256: $(sha256sum "$OUT" | cut -d' ' -f1)  (pass it to op13_live_patch.py --root-sha256)"
