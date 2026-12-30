#!/usr/bin/env bash
# Make the Arch Linux ARM root image for the live (RAM-only) boot, on your PC.
#
#   ARCH_TARBALL=ArchLinuxARM-aarch64-latest.tar.gz \
#   ARCH_TARBALL_SHA256=<checksum you verified> \
#   STOCK_DIR=./eidolon-lineage          # from scripts/lineage/lineage_extract.py
#   SSH_PUBKEY=~/.ssh/id_ed25519.pub \
#   OUT=eidolon-live-root.erofs \
#   bash scripts/live/make_live_rootfs.sh
#
# Optional: TURNIP_ZIP and TURNIP_SHA256 (an A8xx Linux Turnip build, for
# example The412Banner's Banners-Turnip "A8xx-Linux" release), unpacked to
# /opt/eidolon-turnip with VK_ICD_FILENAMES set for login shells.
#
# The image is read-only (erofs). The phone downloads it into RAM and puts a
# RAM overlay on top, so nothing you do in the live system is kept. It runs
# without systemd: the LineageOS kernel lacks options systemd needs, so
# the live boot's busybox init stays PID 1 and starts sshd inside this root.
# Runs as your normal user under fakeroot: no loop mounts, no sudo.
set -Eeuo pipefail
# Settings and folders under the old names still work for now (scripts/lib/old-names.sh).
source "$(dirname "${BASH_SOURCE[0]}")/../lib/old-names.sh"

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
# QCOM_TOOLS: optional, eidolon-qcom-tools.tar.gz from a live-lineage run
# (qrtr, pd-mapper, rmtfs, tqftpserv built from pinned linux-msm commits),
# unpacked to /usr/local. eidolon-coproc and eidolon-modem-start use them.
QCOM_TOOLS="${QCOM_TOOLS:-}"
# EIDOLON_UI_BIN: optional, an eidolon-ui built on this PC (eidolon-live-arch.sh does
# it when aarch64-linux-gnu-gcc is there). It goes to /usr/lib/eidolon/eidolon-ui,
# which screen-run prefers to the copy in the boot image's ramdisk, so the
# screen changes with a root rebuild and no CI run.
EIDOLON_UI_BIN="${EIDOLON_UI_BIN:-}"
# EIDOLON_LOCAL_PKGS: optional, a folder of packages built on the phone
# (*.pkg.tar.*; eidolon-phone-makepkg.sh keeps them on the PC).
EIDOLON_LOCAL_PKGS="${EIDOLON_LOCAL_PKGS:-}"
if [ -n "$EIDOLON_LOCAL_PKGS" ]; then
    ls "$EIDOLON_LOCAL_PKGS"/*.pkg.tar.* >/dev/null 2>&1 || EIDOLON_LOCAL_PKGS=""
    [ -z "$EIDOLON_LOCAL_PKGS" ] || EIDOLON_LOCAL_PKGS="$(cd "$EIDOLON_LOCAL_PKGS" && pwd)"
fi
if [ -n "$EIDOLON_UI_BIN" ]; then
    [ -f "$EIDOLON_UI_BIN" ] || die "EIDOLON_UI_BIN not found: $EIDOLON_UI_BIN"
    case "$(file -b "$EIDOLON_UI_BIN")" in
        *"ARM aarch64"*"statically linked"*) ;;
        *) die "EIDOLON_UI_BIN is not a static aarch64 binary: $EIDOLON_UI_BIN" ;;
    esac
    EIDOLON_UI_BIN="$(cd "$(dirname "$EIDOLON_UI_BIN")" && pwd)/$(basename "$EIDOLON_UI_BIN")"
fi
# EIDOLON_ROOT_TRIM=1 (default): leave out what this kernel never uses: Arch's
# own kernel (linux-aarch64, /boot, its modules) and linux-firmware (the
# phone's firmware comes from LineageOS), man pages, docs and other
# languages' messages, also for later pacman installs (NoExtract). 0 keeps
# the tarball whole.
EIDOLON_ROOT_TRIM="${EIDOLON_ROOT_TRIM:-1}"
case "$EIDOLON_ROOT_TRIM" in 0|1) ;; *) die "EIDOLON_ROOT_TRIM must be 0 or 1." ;; esac
# erofs options. The LineageOS kernel's erofs reads lz4 and lz4hc only (no
# lzma, no deflate, no squashfs; its /proc/config.gz, 2026-12-18), so the
# gain comes from big clusters, tail packing, fragments and dedupe, which
# 6.6 reads.
EROFS_OPTS="${EIDOLON_EROFS_OPTS:--zlz4hc,12 -C65536 -Eztailpacking}"
# Packages eidolon-firstboot adds at its first pacman -Syu on the phone (the
# root is built from the tarball without network, so nothing is added here).
FIRSTBOOT_PKGS="${EIDOLON_FIRSTBOOT_PKGS:-networkmanager wpa_supplicant iw}"
case "$FIRSTBOOT_PKGS" in *[!a-z0-9@._+\ -]*) die "EIDOLON_FIRSTBOOT_PKGS: package names only." ;; esac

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
STAGING="$(mktemp -d "$out_dir/eidolon-live-staging.XXXXXX")"
trap 'rm -rf -- "$STAGING"' EXIT
STOCK_DIR="$(cd "$STOCK_DIR" && pwd)"
# MODULES_DIR: the same layout as STOCK_DIR/modules (system_dlkm,
# vendor_dlkm), with the rebuilt kernel's modules in place of LineageOS's.
MODULES_DIR="${MODULES_DIR:-$STOCK_DIR/modules}"
MODULES_DIR="$(cd "$MODULES_DIR" && pwd)"
ARCH_SCRIPTS="$(cd "$(dirname "${BASH_SOURCE[0]}")/../arch" && pwd)"
EIDOLON_SETUP="$ARCH_SCRIPTS/eidolon-setup.sh"
for f in eidolon-setup.sh eidolon-coproc.sh eidolon-modem-start.sh eidolon-pacman-init.sh \
         eidolon-firstboot.sh eidolon-logs.sh eidolon-klog.sh eidolon-doctor.sh eidolon-netd.sh eidolon-wifi.sh \
         eidolon-diag.sh eidolon-app.sh eidolon-power.sh eidolon-build.sh eidolon-android-fetch.sh eidolon-boost.py eidolon-apf.py; do
    [ -f "$ARCH_SCRIPTS/$f" ] || die "Missing $ARCH_SCRIPTS/$f."
done
# Where this root came from, for /etc/eidolon-release (stage 2 adds the boot's
# own lines).
REPO_DIR="$(cd "$ARCH_SCRIPTS/../.." && pwd)"
RELEASE_BUILD="EIDOLON_ROOT_COMMIT=$(git -C "$REPO_DIR" rev-parse --short=12 HEAD 2>/dev/null || echo unknown)$(git -C "$REPO_DIR" diff --quiet HEAD 2>/dev/null || echo -dirty)
EIDOLON_ROOT_BRANCH=$(git -C "$REPO_DIR" rev-parse --abbrev-ref HEAD 2>/dev/null || echo unknown)
EIDOLON_ROOT_BUILT=$(date -u +%FT%TZ)
EIDOLON_ROOT_ARCH_TARBALL=$(lower "$ARCH_TARBALL_SHA256" | cut -c1-12)
EIDOLON_ROOT_LINEAGE_KERNEL=$(cat "$STOCK_DIR/kernel-release" 2>/dev/null || echo unknown)
EIDOLON_ROOT_TRIMMED=$EIDOLON_ROOT_TRIM"
OLD_NAMES_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)/old-names-root.sh"
# The sources of our packages, so the phone builds them itself (eidolon-build).
PKG_SRC_DIR="$REPO_DIR/packages"
export PKG_SRC_DIR
# profile: the phone this root is for, a file in profiles/device; its [match]
# names the SoC profile. eidolon-power reads both on the phone.
DEVICE_PROFILE="$REPO_DIR/profiles/device/${EIDOLON_DEVICE:-oneplus-dodge}.toml"
[ -f "$DEVICE_PROFILE" ] || die "no $DEVICE_PROFILE"
SOC_PROFILE="$REPO_DIR/profiles/soc/$(sed -n 's/^soc = "\([a-z0-9._-]*\)".*/\1/p' "$DEVICE_PROFILE" | head -n 1).toml"
[ -f "$SOC_PROFILE" ] || die "no SoC profile for $DEVICE_PROFILE"
# [wifi] driver_ini: "NAME=VALUE" settings put into the Wi-Fi driver's own file.
WIFI_INI="$(sed -n 's/^driver_ini = \[\([^]]*\)\].*/\1/p' "$DEVICE_PROFILE" "$SOC_PROFILE" | head -n 1 | tr -d '" ' | tr ',' '\n')"
export DEVICE_PROFILE SOC_PROFILE WIFI_INI
export RELEASE_BUILD EIDOLON_ROOT_TRIM EROFS_OPTS FIRSTBOOT_PKGS OLD_NAMES_ROOT
export STAGING ARCH_TARBALL STOCK_DIR SSH_PUBKEY OUT TURNIP_ZIP MODULES_DIR EIDOLON_SETUP FIRMWARE_DIR ARCH_SCRIPTS QCOM_TOOLS EIDOLON_UI_BIN EIDOLON_LOCAL_PKGS

fakeroot -- bash -Eeuo pipefail -c '
    root="$STAGING/root"
    mkdir -p "$root"
    tar -xpzf "$ARCH_TARBALL" -C "$root" --numeric-owner
    [ -x "$root/usr/bin/sshd" ] || { echo "[!] no sshd in the tarball" >&2; exit 1; }

    # Trim (EIDOLON_ROOT_TRIM=1), before the phone modules and firmware go in.
    if [ "$EIDOLON_ROOT_TRIM" = 1 ]; then
        before="$(du -sm "$root" | cut -f1)"
        rm -rf "$root"/boot/* "$root"/usr/lib/modules/* "$root"/usr/lib/firmware/* \
            "$root"/usr/share/man/* "$root"/usr/share/info/* "$root"/usr/share/doc/* \
            "$root"/usr/share/gtk-doc/* "$root"/var/cache/pacman/pkg/*
        find "$root/usr/share/locale" -mindepth 1 -maxdepth 1 ! -name "en*" ! -name locale.alias \
            -exec rm -rf {} + 2>/dev/null || true
        # So pacman does not count them as installed (their files are gone)
        # and does not pull them back in.
        for db in "$root"/var/lib/pacman/local/*/; do
            n="$(basename "$db")"
            case "$n" in linux-aarch64-[0-9]*|linux-firmware*|firmware-*) rm -rf -- "$db"; echo "[+] trim: $n" ;; esac
        done
        conf="$root/etc/pacman.conf"
        grep -q "^IgnorePkg *= *linux-aarch64" "$conf" ||
            sed -i "/^\[options\]/a IgnorePkg = linux-aarch64 linux-firmware" "$conf"
        grep -q "^NoExtract = usr/share/man" "$conf" ||
            sed -i "/^\[options\]/a NoExtract = usr/share/man/* usr/share/info/* usr/share/doc/* usr/share/gtk-doc/* usr/share/locale/* !usr/share/locale/en* !usr/share/locale/locale.alias" "$conf"
        echo "[+] trim: $before MiB -> $(du -sm "$root" | cut -f1) MiB before the phone files"
    fi

    # Kernel modules, flattened: stage 2 loads DIR/modules.load in order with
    # insmod, by file name.
    for part in system_dlkm vendor_dlkm; do
        src="$MODULES_DIR/$part"
        [ -f "$src/modules.load" ] || continue
        dst="$root/usr/lib/eidolon-live/modules/$part"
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
    # Our settings of the Wi-Fi driver, first in its file: it stops reading at "END".
    if [ -n "$WIFI_INI" ]; then
        while read -r f; do
            for kv in $WIFI_INI; do
                sed -i -e "1i $kv" -e "/^[[:space:]]*${kv%%=*}[[:space:]]*=/d" "$f"
            done
            echo "[+] Wi-Fi driver: $WIFI_INI in ${f#"$fw/"}"
        done < <(find "$fw" -name WCNSS_qcom_cfg.ini -type f)
    fi

    if [ -n "$TURNIP_ZIP" ]; then
        mkdir -p "$root/opt/eidolon-turnip"
        unzip -q "$TURNIP_ZIP" -d "$root/opt/eidolon-turnip"
        icd="$(cd "$root" && find opt/eidolon-turnip -name "*icd*.json" | head -n 2)"
        if [ "$(printf "%s\n" "$icd" | grep -c .)" = 1 ]; then
            echo "export VK_ICD_FILENAMES=/$icd" > "$root/etc/profile.d/eidolon-turnip.sh"
            echo "[+] Turnip ICD: /$icd"
        else
            echo "[!] Turnip zip unpacked to /opt/eidolon-turnip; set VK_ICD_FILENAMES by hand" >&2
        fi
    fi

    mkdir -p "$root/root/.ssh"
    chmod 0700 "$root/root/.ssh"
    cp -- "$SSH_PUBKEY" "$root/root/.ssh/authorized_keys"
    chmod 0600 "$root/root/.ssh/authorized_keys"
    # Password login on in sshd_config itself; accounts stay locked with "*"
    # until a password is set on the screen (or by eidolon-installer password).
    sed -i "s/^#*PasswordAuthentication .*/PasswordAuthentication yes/" "$root/etc/ssh/sshd_config"
    grep -q "^PasswordAuthentication yes" "$root/etc/ssh/sshd_config" ||
        echo "PasswordAuthentication yes" >> "$root/etc/ssh/sshd_config"
    cat > "$root/usr/lib/eidolon-live/sshd-run" <<RUN
#!/bin/sh
# Started by the live boot (busybox init, PID 1) inside this root.
export PATH=/usr/local/sbin:/usr/local/bin:/usr/bin
mkdir -p /run/sshd
ssh-keygen -A >/dev/null 2>&1
# Over USB and Wi-Fi alike: root, and your own account once it was made on
# the screen (eidolon-installer user). Key login always; password login
# (PasswordAuthentication yes in sshd_config) once an account has a password;
# root by password only after eidolon-installer password.
users=root
[ -s /etc/eidolon/user ] && users="root \$(head -n 1 /etc/eidolon/user)"
rl=prohibit-password
[ -e /etc/eidolon/root-password ] && rl=yes
exec /usr/bin/sshd -D -e -o "AllowUsers \$users" -o PermitRootLogin=\$rl
RUN
    chmod 0755 "$root/usr/lib/eidolon-live/sshd-run"
    # No password works until one is set on the screen: the tarball ships
    # root/root and alarm/alarm, and SSH now listens on Wi-Fi too. "*" and not
    # "!": sshd refuses even key logins for an account locked with "!".
    sed -i -e "s/^root:[^:]*:/root:*:/" -e "s/^alarm:[^:]*:/alarm:*:/" "$root/etc/shadow"
    # The screen (busybox init respawns this): the installer UI, which turns
    # the panel on; without it, or if it cannot start, the black frame that
    # keeps touch alive.
    cat > "$root/usr/lib/eidolon-live/screen-run" <<RUN
#!/bin/sh
export PATH=/usr/local/sbin:/usr/local/bin:/usr/bin
if [ ! -e /run/eidolon-display.done ]; then
    [ -x /usr/local/bin/eidolon-display-on ] && /usr/local/bin/eidolon-display-on
    : > /run/eidolon-display.done
fi
# Settings for the screen (EIDOLON_UI_FLIP=0: no page flips), KEY=VALUE lines.
if [ -r /etc/eidolon/ui.env ]; then set -a; . /etc/eidolon/ui.env; set +a; fi
# The desktop picked in the installer, once it is installed (AUTOSTART=1 in
# /etc/eidolon/desktop): it takes the screen as the account user. When it
# ends, this script ends and is started again; after five failed starts in a
# row (exit 3) the installer screen comes back.
if [ -x /usr/local/bin/eidolon-desktop ] && grep -q "^AUTOSTART=1" /etc/eidolon/desktop 2>/dev/null; then
    /usr/local/bin/eidolon-desktop session >> /var/log/eidolon/desktop.log 2>&1
    [ \$? = 3 ] || exit 0
fi
# The UI: the copy in this root (built on the PC, or copied in over SSH)
# before the one from the boot image. Five tries per binary (busybox init starts this again
# each time it ends), so a new one put in place gets its own five:
#   scp eidolon-ui root@PHONE:/usr/lib/eidolon/eidolon-ui && ssh root@PHONE pkill -x eidolon-ui
ui=""
for u in /usr/lib/eidolon/eidolon-ui /usr/local/bin/eidolon-ui; do
    [ -x "\$u" ] && { ui=\$u; break; }
done
if [ -n "\$ui" ]; then
    id="\$ui \$(stat -c %s.%Y "\$ui")"
    n=0
    [ "\$(head -n 1 /run/eidolon-ui.tries 2>/dev/null)" = "\$id" ] && n=\$(sed -n 2p /run/eidolon-ui.tries)
    if [ "\${n:-0}" -lt 5 ]; then
        printf "%s\\n%s\\n" "\$id" \$((\${n:-0} + 1)) > /run/eidolon-ui.tries
        echo "screen-run: \$id, try \$((\${n:-0} + 1))" >> /var/log/eidolon/ui.log
        exec "\$ui" >> /var/log/eidolon/ui.log 2>&1
    fi
fi
exec /usr/local/bin/eidolon-drm-test hold
RUN
    chmod 0755 "$root/usr/lib/eidolon-live/screen-run"
    cat > "$root/etc/eidolon-live" <<MARK
OnePlus 13 live (RAM-only) root. Changes are lost on reboot.
stock_kernel=$(cat "$STOCK_DIR/kernel-release")
MARK
    echo eidolon-live > "$root/etc/hostname"
    # pacman 7 drops to the alpm user under Landlock to download; neither
    # kernel has Landlock, so the download fails. Live root only.
    # (No single quotes in this block: it runs inside fakeroot bash -c.)
    grep -q "^DisableSandbox" "$root/etc/pacman.conf" 2>/dev/null ||
        sed -i "/^\\[options\\]/a DisableSandbox" "$root/etc/pacman.conf"
    # Built-in parallel downloads (ParallelDownloads in pacman.conf); no
    # XferCommand, since a custom XferCommand disables parallelism. pacman 7.1
    # runs a custom XferCommand as DownloadUser (alpm), which cannot write the
    # root-owned sync and cache dirs; keep DownloadUser off.
    sed -i "/^XferCommand/d" "$root/etc/pacman.conf"
    grep -q "^ParallelDownloads" "$root/etc/pacman.conf" 2>/dev/null ||
        sed -i "/^\\[options\\]/a ParallelDownloads = 5" "$root/etc/pacman.conf"
    sed -i "s/^DownloadUser/#&/" "$root/etc/pacman.conf"
    # eidolon-setup on the phone: keyring, cage + foot, the screen session.
    install -D -m 0755 "$EIDOLON_SETUP" "$root/usr/local/bin/eidolon-setup"
    # DSPs early at boot (stage 2 starts it), and the modem only by hand.
    install -D -m 0755 "$ARCH_SCRIPTS/eidolon-coproc.sh" "$root/usr/local/bin/eidolon-coproc"
    install -D -m 0755 "$ARCH_SCRIPTS/eidolon-modem-start.sh" "$root/usr/local/bin/eidolon-modem-start"
    install -D -m 0755 "$ARCH_SCRIPTS/eidolon-pacman-init.sh" "$root/usr/local/bin/eidolon-pacman-init"
    # First setup, logs and the health check, the same under both inits.
    for t in eidolon-firstboot eidolon-logs eidolon-klog eidolon-doctor eidolon-netd eidolon-wifi eidolon-installer eidolon-modem-auto eidolon-desktop eidolon-diag eidolon-app eidolon-build eidolon-android-fetch eidolon-power; do
        install -D -m 0755 "$ARCH_SCRIPTS/$t.sh" "$root/usr/local/bin/$t"
    done
    install -D -m 0755 "$ARCH_SCRIPTS/eidolon-boost.py" "$root/usr/local/bin/eidolon-boost"
    install -D -m 0755 "$ARCH_SCRIPTS/eidolon-apf.py" "$root/usr/local/bin/eidolon-apf"
    mkdir -p "$root/var/log/eidolon" "$root/var/lib/eidolon" "$root/usr/lib/eidolon"
    install -D -m 0644 "$DEVICE_PROFILE" "$root/usr/lib/eidolon/profile/device.toml"
    install -D -m 0644 "$SOC_PROFILE" "$root/usr/lib/eidolon/profile/soc.toml"
    printf "%s\n" "$RELEASE_BUILD" > "$root/usr/lib/eidolon/release.build"
    # busybox init (stock LineageOS kernel): stage 2 reads this list and runs
    # each line inside this root ("once" or "respawn", then the command).
    printf "%s\n" "# kind command (stage 2 runs these in this root under busybox init)" \
        "respawn /usr/local/bin/eidolon-klog" "respawn /usr/local/bin/eidolon-netd udev" \
        "respawn /usr/local/bin/eidolon-netd dbus" "respawn /usr/local/bin/eidolon-netd wpa" \
        "respawn /usr/local/bin/eidolon-netd nm" "respawn /usr/local/bin/eidolon-netd mm" \
        "once /usr/local/bin/eidolon-firstboot" "once /usr/local/bin/eidolon-modem-auto" \
        "once /usr/local/bin/eidolon-power daemon" \
        > "$root/usr/lib/eidolon/inittab"
    # The on-screen installer: package sets (ID, ticked or not, title,
    # packages), and the marker that makes eidolon-firstboot wait for it.
    install -D -m 0644 "$ARCH_SCRIPTS/install.profiles" "$root/usr/lib/eidolon/install.profiles"
    : > "$root/usr/lib/eidolon/installer.on"
    # The desktop set: touch quirk, connector and GPU heap rules, its unit
    # (enabled only by eidolon-desktop setup after an install that chose it).
    bash "$ARCH_SCRIPTS/eidolon-desktop.sh" files "$root"
    # Packages built on the phone (eidolon-phone-makepkg.sh keeps a copy on the
    # PC): the installer offers them as a local repository.
    if [ -n "$EIDOLON_LOCAL_PKGS" ]; then
        mkdir -p "$root/usr/lib/eidolon/pkgs"
        cp -- "$EIDOLON_LOCAL_PKGS"/*.pkg.tar.* "$root/usr/lib/eidolon/pkgs/"
        echo "[+] local packages: $(ls "$root/usr/lib/eidolon/pkgs" | tr "\n" " ")"
    fi
    # The sources of our own packages (eidolon-*): the installer has the phone
    # build the ones a chosen set needs (eidolon-build). -h: a source that is
    # a link into the repository goes as the file.
    mkdir -p "$root/usr/share/eidolon/packages"
    (cd "$PKG_SRC_DIR" && tar -chf - --exclude=src --exclude=pkg --exclude="*.pkg.tar.*" eidolon-*) |
        tar -C "$root/usr/share/eidolon/packages" -xf -
    echo "[+] package sources: $(ls "$root/usr/share/eidolon/packages" | tr "\n" " ")"
    # The screen itself, when it was built on the PC (see EIDOLON_UI_BIN).
    if [ -n "$EIDOLON_UI_BIN" ]; then
        install -D -m 0755 "$EIDOLON_UI_BIN" "$root/usr/lib/eidolon/eidolon-ui"
        [ -f "$EIDOLON_UI_BIN.licenses" ] &&
            install -D -m 0644 "$EIDOLON_UI_BIN.licenses" "$root/usr/share/licenses/eidolon-ui/LICENSES"
    fi
    # The first upgrade (eidolon-firstboot) adds these: the standard network
    # stack, so nmcli, nmtui and a desktop network menu all work.
    printf "%s\n" "# packages eidolon-firstboot adds at its pacman -Syu" $FIRSTBOOT_PKGS \
        > "$root/usr/lib/eidolon/firstboot.pkgs"
    # NetworkManager leaves the USB link alone (SSH runs over it) and the
    # interface of the modem driver (rmnet_ipa0): it would take that down, and
    # the kernel crashes when it is brought up a second time. Mobile data runs
    # over qmapmux* links, which ModemManager hands to NetworkManager
    # (docs/MOBILE_DATA.md). DNS stays the public servers
    # of eidolon-pacman-init, which work over USB and Wi-Fi alike. Wi-Fi power
    # save is off: on this phone it holds TCP cwnd near 10 on long paths
    # (~0.4 MB/s on, 3-5 MB/s off, 2026-12-19). eidolon-power switches it on
    # while nothing loads, and again after each new connection.
    mkdir -p "$root/etc/NetworkManager/conf.d"
    printf "[main]\ndns=none\n\n[connection]\nwifi.powersave = 2\n\n[keyfile]\nunmanaged-devices=interface-name:usb*;interface-name:ncm*;interface-name:rndis*;interface-name:eth0;interface-name:rmnet*;interface-name:dummy*\n" \
        > "$root/etc/NetworkManager/conf.d/eidolon.conf"
    # No saved Wi-Fi profiles in the image: the password is typed on the phone
    # (or eidolon-installer join) and lives only in RAM, never in the root image.
    rm -rf "$root/etc/NetworkManager/system-connections"
    # Stage 2 loads the modules, not udev, and interfaces keep the kernel
    # names (wlan0, usb0) that the scripts and the gadget use.
    mkdir -p "$root/etc/udev/rules.d" "$root/etc/systemd/network"
    ln -sf /dev/null "$root/etc/udev/rules.d/80-drivers.rules"
    ln -sf /dev/null "$root/etc/systemd/network/99-default.link"
    # systemd (rebuilt kernel): the same two as units, and the journal in RAM.
    u="$root/etc/systemd/system"
    mkdir -p "$u/multi-user.target.wants" "$root/etc/systemd/journald.conf.d"
    printf "[Unit]\nDescription=eidolon first setup (pacman keyring, mirror, package lists)\nAfter=network.target\n\n[Service]\nType=simple\nExecStart=/usr/local/bin/eidolon-firstboot\n\n[Install]\nWantedBy=multi-user.target\n" \
        > "$u/eidolon-firstboot.service"
    printf "[Unit]\nDescription=eidolon kernel log to /var/log/eidolon/kernel.log\n\n[Service]\nExecStart=/usr/local/bin/eidolon-klog\nRestart=always\nRestartSec=5\n\n[Install]\nWantedBy=multi-user.target\n" \
        > "$u/eidolon-klog.service"
    ln -sf ../eidolon-firstboot.service "$u/multi-user.target.wants/eidolon-firstboot.service"
    ln -sf ../eidolon-klog.service "$u/multi-user.target.wants/eidolon-klog.service"
    # Limits by temperature and while the screen is off (docs/POWER.md). After
    # the governor switch, which waits for SSH: build 35 hung before USB.
    printf "[Unit]\nDescription=eidolon limits by temperature and while the screen is off\nAfter=eidolon-governor.service\n\n[Service]\nExecStart=/usr/local/bin/eidolon-power daemon\nRestart=on-failure\nRestartSec=30\nNice=-5\n\n[Install]\nWantedBy=multi-user.target\n" \
        > "$u/eidolon-power.service"
    ln -sf ../eidolon-power.service "$u/multi-user.target.wants/eidolon-power.service"
    # A GPU clock floor while the phone is touched (docs/POWER.md); needs python,
    # which the desktop sets bring.
    printf "[Unit]\nDescription=eidolon input boost for the GPU\nConditionPathExists=/sys/class/kgsl/kgsl-3d0/min_clock_mhz\nConditionPathExists=/usr/bin/python3\n\n[Service]\nExecStart=/usr/local/bin/eidolon-boost\nExecStopPost=/usr/local/bin/eidolon-boost off\nRestart=on-failure\nRestartSec=5\n\n[Install]\nWantedBy=multi-user.target\n" \
        > "$u/eidolon-boost.service"
    ln -sf ../eidolon-boost.service "$u/multi-user.target.wants/eidolon-boost.service"
    # Without the kernel log, which eidolon-klog keeps: journald woke up for each line.
    printf "[Journal]\nStorage=volatile\nRuntimeMaxUse=64M\nReadKMsg=no\n" > "$root/etc/systemd/journald.conf.d/eidolon.conf"
    # Android-like resource control with upstream systemd: the user manager
    # gets MemoryHigh/MemoryMax; oomd watches its memory pressure and kills
    # the leaf cgroup (needs cgroup PSI; the stock kernel disables it via
    # cgroup_disable=pressure); app/session slices get CPUWeight 200 vs 30
    # background. Freezer and uclamp are per process (eidolon-app, eidolon-diag).
    mkdir -p "$root/etc/systemd/system/multi-user.target.wants" \
        "$root/etc/systemd/system/sockets.target.wants" \
        "$root/etc/systemd/system/user@.service.d" \
        "$root/etc/systemd/user/app.slice.d" \
        "$root/etc/systemd/user/app-graphical.slice.d"
    printf "[Service]\nManagedOOMMemoryPressure=kill\nManagedOOMMemoryPressureLimit=40%%\nManagedOOMMemoryPressureDurationSec=10s\nMemoryHigh=75%%\nMemoryMax=90%%\n" \
        > "$root/etc/systemd/system/user@.service.d/50-eidolon-resources.conf"
    printf "[Slice]\nCPUWeight=200\n" > "$root/etc/systemd/user/app.slice.d/50-eidolon.conf"
    printf "[Slice]\nCPUWeight=200\n" > "$root/etc/systemd/user/app-graphical.slice.d/50-eidolon.conf"
    ln -sf /usr/lib/systemd/system/systemd-oomd.service "$root/etc/systemd/system/multi-user.target.wants/systemd-oomd.service"
    ln -sf /usr/lib/systemd/system/systemd-oomd.socket "$root/etc/systemd/system/sockets.target.wants/systemd-oomd.socket"
    ln -sf /usr/lib/systemd/system/systemd-oomd.service "$root/etc/systemd/system/dbus-org.freedesktop.oom1.service"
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
        > "$root/etc/systemd/logind.conf.d/eidolon-power-key.conf"
    cat > "$root/etc/motd" <<MOTD
Eidolon live system on the OnePlus 13: Arch Linux ARM on the LineageOS kernel, all in RAM.
Nothing here is written to the phone. Reboot returns to Android.
On the stock LineageOS kernel busybox runs this root (no FHANDLE or DEVTMPFS
for systemd; reboot and poweroff are live-mode wrappers). On the rebuilt
kernel systemd does. The display comes on by itself once SSH is up
(eidolon-display-on) and stays on with a black frame so touch works
(eidolon-screen; evtest /dev/input/event7). For colour bars: systemctl stop
eidolon-screen, then eidolon-drm-test. Terminal on the screen: eidolon-setup (needs
internet from the PC). pacman is set up by itself once the PC shares its
internet (eidolon-pacman-init; run it again by hand if needed). At boot eidolon-coproc loads vendor_dlkm (Wi-Fi,
sound, GPU), the PD mapper, ADSP, CDSP and SoCCP (battery) and the GPU
driver; its lines are in dmesg. The modem only by hand: eidolon-modem-start
(EFS read-only in RAM; with EIDOLON_EFS=1 from this phone, or from a folder).
eidolon-dmesg: dmesg -w without the lines that repeat for ever.
eidolon-doctor: what came up (USB, net, DSPs, battery, screen, touch, GPU, Wi-Fi).
eidolon-logs: every log of this boot in one archive (the PC script pulls it).
eidolon-diag [-w S] [-c S] -- CMD: run a diagnostic with wall/CPU limits and low uclamp.
eidolon-app [--background] -- CMD: run an app in its own user scope (freeze/thaw, oomd).
eidolon-power status: temperatures, limits and what keeps the phone awake.
pacman sets itself up once there is internet: a full pacman -Syu plus
NetworkManager (eidolon-firstboot --status). Wi-Fi: eidolon-wifi, eidolon-wifi NAME.
Kernel log: /var/log/eidolon/kernel.log. Release: /etc/eidolon-release.
With EIDOLON_SMMU=hold: eidolon-camera-on.
MOTD
    bash "$OLD_NAMES_ROOT" "$root"
    echo "[*] packing the root: mkfs.erofs $EROFS_OPTS ($(du -sm "$root" | cut -f1) MiB, a few minutes)"
    # shellcheck disable=SC2086
    mkfs.erofs --quiet $EROFS_OPTS "$OUT" "$root"
'
echo "[+] Wrote $OUT ($(stat -c %s "$OUT") bytes)."
echo "    sha256: $(sha256sum "$OUT" | cut -d' ' -f1)  (pass it to eidolon_live_patch.py --root-sha256)"
