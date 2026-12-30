#!/usr/bin/env bash
# The whole Arch live boot in one command, on your PC.
#
#   bash scripts/live/eidolon-live-arch.sh [RUN_ID]
#   bash scripts/live/eidolon-live-arch.sh ArchLinuxARM-aarch64-latest.tar.gz [RUN_ID]
#
# It downloads the live image artifact of a live-lineage.yml run (the newest
# successful one without RUN_ID) and the LineageOS build that run used,
# checks both, builds the Arch root here with your SSH key (the key never
# leaves this PC), builds a direct boot image (the LineageOS kernel starts our
# ramdisk, docs/DIRECT_BOOT.md), `fastboot boot`s the phone and opens SSH.
# The root goes inside that image when it fits the bootloader's
# max-download-size (EIDOLON_ROOT_IN_IMAGE=auto), otherwise over the USB cable.
# Nothing is written to the phone: the image is booted, never flashed, and
# the root lives in RAM. Tested on a phone: direct boot with the root over
# USB (2026-12-18); the root inside the image is not tested yet.
#
# The Arch root comes from the run's eidolon-arch-base.tar.gz (the signed Arch
# Linux ARM tarball, brought up to date with NetworkManager by the run, so the
# phone can join Wi-Fi from its own screen). A tarball you give instead needs
# its .sig next to it; the signature is checked against the Arch Linux ARM
# build key, and that root has no NetworkManager (Wi-Fi by hand, eidolon-wifi). Work files go to ./eidolon-live-work
# (EIDOLON_WORK); a second run reuses the downloads and the root.
#
# Updates without CI: the scripts (scripts/arch) and the package sets go
# into the root built here, and so does the screen (eidolon-ui) when this PC
# has aarch64-linux-gnu-gcc (EIDOLON_UI=0 keeps the boot image's copy). A
# change to any of them rebuilds only the root, here on this PC. Stage 2
# comes from this checkout too; only busybox and the other C tools in
# ci/live need a live-lineage run.
set -Eeuo pipefail
# Settings and folders under the old names still work for now (scripts/lib/old-names.sh).
source "$(dirname "${BASH_SOURCE[0]}")/../lib/old-names.sh"

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
GH_REPO="${EIDOLON_GH_REPO:-TupaMem/EidolonProject}"
WORK="${EIDOLON_WORK:-./eidolon-live-work}"
SSH_PUBKEY="${SSH_PUBKEY:-$HOME/.ssh/id_ed25519.pub}"
ALARM_KEY=68B3537F39A313B3E574D06777193F152BDBE6A6
PC_ADDR=172.16.42.2
PHONE_ADDR=172.16.42.1
PHONE_NET=172.16.42.0/24
WAIT_SSH="${EIDOLON_WAIT_SSH:-900}"
# Port for the root on this PC (packed into the boot image). Without
# EIDOLON_PORT the first free one of PORTS is taken.
PORT="${EIDOLON_PORT:-}"
PORTS="8000 8765 18000 28000 38000"
case "$PORT" in *[!0-9]*) echo "[!] EIDOLON_PORT must be a number." >&2; exit 1 ;; esac

say() { echo "[*] $*" >&2; }
die() { echo "[!] $*" >&2; exit 1; }

TARBALL=""; RUN_ID=""
case "${1:-}" in
    "") ;;
    *[!0-9]*) TARBALL="$1"; RUN_ID="${2:-}" ;;
    *) RUN_ID="$1" ;;
esac
if [ -n "$TARBALL" ]; then
    [ -f "$TARBALL" ] || die "No tarball $TARBALL"
    [ -f "$TARBALL.sig" ] || die "No $TARBALL.sig next to the tarball (download it from the same place)."
fi
case "$RUN_ID" in *[!0-9]*) die "RUN_ID must be a number." ;; esac
# --- This repository up to date ---------------------------------------------
# A changed script starts again from the new copy (once).
if [ -z "${EIDOLON_NO_PULL:-}" ] && [ -z "${EIDOLON_PULLED:-}" ] && [ -d "$REPO/.git" ]; then
    before="$(sha256sum "$0" | cut -d' ' -f1)"
    say "git pull"
    git -C "$REPO" pull --ff-only || die "git pull failed; fix the checkout, or run with EIDOLON_NO_PULL=1."
    if [ "$(sha256sum "$0" | cut -d' ' -f1)" != "$before" ]; then
        say "the script changed; starting the new one"
        EIDOLON_PULLED=1 exec bash "$0" "$@"
    fi
fi

# --- Tools ----------------------------------------------------------------------
# tool:Arch package:Debian/Ubuntu package
TOOLS="gh:github-cli:gh gpg:gnupg:gnupg python3:python:python3 fastboot:android-tools:fastboot
    adb:android-tools:adb sha256sum:coreutils:coreutils ip:iproute2:iproute2 ss:iproute2:iproute2
    fakeroot:fakeroot:fakeroot mkfs.erofs:erofs-utils:erofs-utils fsck.erofs:erofs-utils:erofs-utils
    debugfs:e2fsprogs:e2fsprogs lz4:lz4:lz4 zstd:zstd:zstd ssh:openssh:openssh-client tar:tar:tar
    mcopy:mtools:mtools"
missing=""; arch_pkgs=""; deb_pkgs=""
for e in $TOOLS; do
    t="${e%%:*}"; r="${e#*:}"; a="${r%%:*}"; d="${r#*:}"
    command -v "$t" >/dev/null && continue
    missing="$missing $t"
    case " $arch_pkgs " in *" $a "*) ;; *) arch_pkgs="$arch_pkgs $a" ;; esac
    case " $deb_pkgs " in *" $d "*) ;; *) deb_pkgs="$deb_pkgs $d" ;; esac
done
if [ -n "$missing" ]; then
    say "missing:$missing"
    if command -v pacman >/dev/null; then
        say "installing with: sudo pacman -S --needed$arch_pkgs"
        # shellcheck disable=SC2086
        sudo pacman -S --needed $arch_pkgs || die "Install failed."
    else
        die "Install them first, for example: sudo apt install$deb_pkgs"
    fi
    for e in $TOOLS; do command -v "${e%%:*}" >/dev/null || die "Still missing ${e%%:*}."; done
fi
[ -f "$SSH_PUBKEY" ] || die "No SSH public key $SSH_PUBKEY (make one with ssh-keygen -t ed25519, or set SSH_PUBKEY)."

# --- Arch Linux ARM signature (a tarball you gave) ----------------------------
if [ -n "$TARBALL" ]; then
    say "checking the Arch Linux ARM signature"
    gpg --list-keys "$ALARM_KEY" >/dev/null 2>&1 ||
        gpg --keyserver hkps://keyserver.ubuntu.com --recv-keys "$ALARM_KEY" >/dev/null 2>&1 ||
        die "Could not get the Arch Linux ARM build key $ALARM_KEY."
    status="$(gpg --status-fd 1 --verify "$TARBALL.sig" "$TARBALL" 2>/dev/null || true)"
    echo "$status" | grep -q "^\[GNUPG:\] GOODSIG " &&
        echo "$status" | grep -Eq "^\[GNUPG:\] VALIDSIG .*$ALARM_KEY" ||
        die "$TARBALL is not signed by the Arch Linux ARM build key; not using it."
    TARBALL="$(readlink -f "$TARBALL")"
fi

mkdir -p "$WORK"
WORK="$(cd "$WORK" && pwd)"

# --- Live image artifact --------------------------------------------------------
if [ -z "$RUN_ID" ]; then
    RUN_ID="$(gh api "repos/$GH_REPO/actions/workflows/live-lineage.yml/runs?status=success&per_page=1" \
        --jq '.workflow_runs[0].id')"
    [ -n "$RUN_ID" ] && [ "$RUN_ID" != null ] || die "No successful live-lineage run found."
fi
ART="$(gh api "repos/$GH_REPO/actions/runs/$RUN_ID/artifacts" \
    --jq '[.artifacts[] | select(.name | startswith("eidolon-live-lineage-"))][0].name')"
if [ -z "$ART" ] || [ "$ART" = null ]; then
    gh api "repos/$GH_REPO/actions/runs/$RUN_ID/artifacts" --jq '.artifacts[].name' 2>/dev/null |
        grep -q "^$(old_name eidolon-live-lineage-)" &&
        die "Run $RUN_ID was built before the rename to Eidolon: run live-lineage.yml once, or give a newer RUN_ID."
    die "Run $RUN_ID has no eidolon-live-lineage artifact (they expire after 14 days)."
fi
LIVE="$WORK/$ART"
if [ ! -f "$LIVE/SHA256SUMS" ]; then
    say "downloading $ART (run $RUN_ID)"
    gh run download "$RUN_ID" -R "$GH_REPO" -n "$ART" -D "$LIVE"
fi
(cd "$LIVE" && sha256sum --quiet -c SHA256SUMS) || die "$ART does not match its SHA256SUMS."
# The run's Arch base (checked with SHA256SUMS above) unless you gave a tarball.
if [ -z "$TARBALL" ]; then
    [ -f "$LIVE/eidolon-arch-base.tar.gz" ] ||
        die "Run $RUN_ID has no eidolon-arch-base.tar.gz (older build): give the Arch Linux ARM tarball as the first argument."
    TARBALL="$LIVE/eidolon-arch-base.tar.gz"
    say "Arch root: the run's base with NetworkManager ($(sed -n 's/^built=//p' "$LIVE/eidolon-arch-base.txt" 2>/dev/null))"
else
    say "Arch root: your tarball (no NetworkManager: Wi-Fi only by hand)"
fi
ARCH_SHA="$(sha256sum "$TARBALL" | cut -d' ' -f1)"
LINEAGE_FILE="$(sed -n 's/^lineage_file=//p' "$LIVE/BUILD_INFO.txt")"
case "$LINEAGE_FILE" in lineage-*-dodge-signed.zip) ;; *) die "No LineageOS file name in $LIVE/BUILD_INFO.txt" ;; esac

# --- LineageOS parts ------------------------------------------------------------
# The LineageOS build carries its own modem and bluetooth partitions, one
# modem for every OnePlus 13 model; their files go into the root in RAM
# (--modem-files). A folder from before that (no -m) is taken out again.
# -mo: the odm partition's firmware (Wi-Fi ini and board files) is taken too.
STOCK="$WORK/lineage-${LINEAGE_FILE%.zip}-mo"
[ -d "$WORK/lineage-${LINEAGE_FILE%.zip}-m" ] &&
    say "$WORK/lineage-${LINEAGE_FILE%.zip}-m is from an older extract and no longer used; you can delete it"
if [ ! -f "$STOCK/MANIFEST.txt" ]; then
    if [ ! -f "$WORK/lineage-zip/$LINEAGE_FILE" ]; then
        say "downloading $LINEAGE_FILE (about 3 GB) from LineageOS"
        python3 "$REPO/scripts/lineage/fetch_lineage.py" "$WORK/lineage-zip" --file "$LINEAGE_FILE" >/dev/null
    fi
    say "taking the kernel, modules and firmware out of it"
    rm -rf -- "$STOCK.part"
    python3 "$REPO/scripts/lineage/lineage_extract.py" --modem-files "$WORK/lineage-zip/$LINEAGE_FILE" "$STOCK.part"
    mv -- "$STOCK.part" "$STOCK"
fi

# --- Firmware from the official OTA (optional) -------------------------------
# EIDOLON_FIRMWARE_ZIP: an official OxygenOS or ColorOS full OTA for the OnePlus
# 13, downloaded by you, only if LineageOS lacks a file. Its /vendor/firmware
# fills gaps and its modem files come first, so pick the OTA for your model
# (an official modem is per model). Nothing is written to the phone.
FW=""; FWTAG=""
if [ -n "${EIDOLON_FIRMWARE_ZIP:-}" ]; then
    [ -f "$EIDOLON_FIRMWARE_ZIP" ] || die "EIDOLON_FIRMWARE_ZIP not found: $EIDOLON_FIRMWARE_ZIP"
    fwname="$(basename "$EIDOLON_FIRMWARE_ZIP" .zip)"
    case "$fwname" in *[!A-Za-z0-9._+-]*) fwname="ota-$(sha256sum "$EIDOLON_FIRMWARE_ZIP" | cut -c1-12)" ;; esac
    FW="$WORK/firmware-$fwname"
    if [ ! -f "$FW/MANIFEST.txt" ]; then
        say "taking the firmware out of $(basename "$EIDOLON_FIRMWARE_ZIP")"
        rm -rf -- "$FW.part"
        python3 "$REPO/scripts/lineage/lineage_extract.py" --modem-files "$EIDOLON_FIRMWARE_ZIP" "$FW.part"
        mv -- "$FW.part" "$FW"
    fi
    FWTAG="-fw$(sha256sum "$FW/SHA256SUMS" | cut -c1-8)"
fi

# --- Kernel: LineageOS's own, or the rebuilt one -------------------------------
# EIDOLON_KERNEL=lineage: the official kernel and modules; busybox runs
# the Arch root, since that kernel has no FHANDLE or DEVTMPFS.
# EIDOLON_KERNEL=rebuilt (default: newest successful linux-kernel-build run) or a run id:
# the same LineageOS kernel rebuilt with those options and its modules built
# from source. The installer runs first under busybox and systemd takes over
# PID 1 when the install is done (EIDOLON_INIT=systemd: systemd at once). The
# module lists stay LineageOS's.
KERNEL_MODE="${EIDOLON_KERNEL:-rebuilt}"
KERNEL_ARGS=(--stock-boot "$STOCK/images/boot.img"); MODS="$STOCK/modules"; INIT=busybox; KTAG=""
case "$KERNEL_MODE" in
    lineage) ;;
    rebuilt|[1-9]*)
        case "$KERNEL_MODE" in rebuilt) ;; *[!0-9]*) die "EIDOLON_KERNEL must be lineage, rebuilt or a run id." ;; esac
        KRUN="$KERNEL_MODE"
        if [ "$KRUN" = rebuilt ]; then
            KRUN="$(gh api "repos/$GH_REPO/actions/workflows/linux-kernel-build.yml/runs?status=success&per_page=1" \
                --jq '.workflow_runs[0].id')"
            case "$KRUN" in ''|null|*[!0-9]*) die "No successful linux-kernel-build run found." ;; esac
        fi
        KDIR="$WORK/kernel-$KRUN"
        if [ ! -f "$KDIR/SHA256SUMS" ]; then
            # A run from before the rename to Eidolon names it with the old prefix;
            # the kernel inside is the same.
            KART="$(gh api "repos/$GH_REPO/actions/runs/$KRUN/artifacts" \
                --jq "[.artifacts[] | select(.name | startswith(\"eidolon-linux-kernel-\") or startswith(\"$(old_name eidolon-linux-kernel-)\")) | select(.expired | not)][0].name")"
            [ -n "$KART" ] && [ "$KART" != null ] || die "Kernel run $KRUN has no eidolon-linux-kernel artifact (they expire after 90 days)."
            say "downloading the rebuilt kernel $KART (run $KRUN)"
            rm -rf -- "$KDIR.part"
            gh run download "$KRUN" -R "$GH_REPO" -n "$KART" -D "$KDIR.part"
            mv -- "$KDIR.part" "$KDIR"
        fi
        (cd "$KDIR" && sha256sum --quiet -c SHA256SUMS) || die "The kernel artifact in $KDIR does not match its SHA256SUMS."
        KREL="$(cat "$KDIR/kernel-release")"
        case "$KREL" in ''|*[!A-Za-z0-9._+-]*) die "Odd kernel release in $KDIR." ;; esac
        MODS="$WORK/modules-$KRUN-${LINEAGE_FILE%.zip}"
        if [ ! -d "$MODS" ]; then
            say "putting the rebuilt modules ($KREL) in LineageOS's lists"
            rm -rf -- "$MODS.part"; mkdir -p "$MODS.part/tree"
            tar -xzf "$KDIR/modules.tar.gz" -C "$MODS.part/tree"
            declare -A OURS=()
            while IFS= read -r f; do OURS["${f##*/}"]="$f"; done < <(find "$MODS.part/tree" -name '*.ko')
            : > "$MODS.part/missing.txt"
            for part in vendor_boot system_dlkm vendor_dlkm; do
                [ -d "$STOCK/modules/$part" ] || continue
                mkdir -p "$MODS.part/$part"
                for f in "$STOCK/modules/$part"/modules.*; do [ -f "$f" ] && cp -- "$f" "$MODS.part/$part/"; done
                while IFS= read -r f; do
                    n="${f##*/}"
                    if [ -n "${OURS[$n]:-}" ]; then cp -- "${OURS[$n]}" "$MODS.part/$part/$n"
                    else echo "$part/$n" >> "$MODS.part/missing.txt"; fi
                done < <(find "$STOCK/modules/$part" -name '*.ko')
            done
            rm -rf -- "$MODS.part/tree"
            mv -- "$MODS.part" "$MODS"
        fi
        nmiss="$(grep -c . "$MODS/missing.txt" || true)"
        [ "$nmiss" = 0 ] || say "$nmiss LineageOS modules have no rebuilt twin and are left out (list: $MODS/missing.txt)"
        # handover (default): busybox and the installer first, systemd takes
        # over once the install is done; systemd: systemd at once, no installer.
        INIT="${EIDOLON_INIT:-handover}"
        case "$INIT" in handover|systemd) ;; *) die "EIDOLON_INIT must be handover or systemd." ;; esac
        KERNEL_ARGS=(--kernel "$KDIR/Image"); KTAG="-k$KRUN"
        if [ "$INIT" = handover ]; then say "kernel: rebuilt $KREL (run $KRUN), the installer first, then systemd takes over"
        else say "kernel: rebuilt $KREL (run $KRUN), systemd runs the Arch root"; fi ;;
    *) die "EIDOLON_KERNEL must be lineage, rebuilt or a run id." ;;
esac

# --- Arch root and boot image ---------------------------------------------------
# The root is built again when make_live_rootfs.sh changes (its hash is in the name).
# Everything the root builder puts in: its own script, scripts/arch and the
# sources of our packages (the phone builds them itself, eidolon-build). A
# change to any of them rebuilds the root.
RS_SHA="$(cd "$REPO" && { find -L scripts/live/make_live_rootfs.sh scripts/arch -type f
        find -L profiles -type f
        find -L packages -path 'packages/eidolon-*' -type f ! -path '*/src/*' ! -path '*/pkg/*' ! -name '*.pkg.tar.*'; } |
    LC_ALL=C sort | while IFS= read -r f; do printf '%s\n' "$f"; cat -- "$f"; done | sha256sum | cut -c1-8)"
# qrtr, pd-mapper, rmtfs, tqftpserv: built by the same live-lineage run.
QCOM_TOOLS=""; QTAG=""
if [ -f "$LIVE/eidolon-qcom-tools.tar.gz" ]; then
    QCOM_TOOLS="$LIVE/eidolon-qcom-tools.tar.gz"
    QTAG="-q$(sha256sum "$QCOM_TOOLS" | cut -c1-8)"
else
    say "this live run has no qcom tools (older build): no pd-mapper or rmtfs on the phone"
fi
# The screen (eidolon-ui), built on this PC when it has an aarch64 cross
# compiler: it goes into the root (/usr/lib/eidolon/eidolon-ui), which the phone
# prefers to the boot image's copy, so a change to the screen needs only
# this root rebuild and no CI run. EIDOLON_UI=0: the boot image's copy;
# EIDOLON_UI=FILE: that static aarch64 binary.
UI_BIN=""; UTAG=""
case "${EIDOLON_UI:-auto}" in
    0) ;;
    auto)
        if command -v aarch64-linux-gnu-gcc >/dev/null; then
            UI_SRC="$REPO/ci/live/tools/eidolon-ui"
            ui_sha="$(cat "$UI_SRC/eidolon-ui.c" "$UI_SRC/lv_conf.h" "$UI_SRC/build.sh" | sha256sum | cut -c1-8)"
            UI_BIN="$WORK/eidolon-ui-$ui_sha"
            if [ ! -f "$UI_BIN" ]; then
                say "building the screen (eidolon-ui) for the phone"
                if CROSS_COMPILE=aarch64-linux-gnu- bash "$UI_SRC/build.sh" "$UI_BIN.part" "$WORK/eidolon-ui-work" >&2; then
                    command -v aarch64-linux-gnu-strip >/dev/null && aarch64-linux-gnu-strip "$UI_BIN.part"
                    mv -- "$UI_BIN.part.licenses" "$UI_BIN.licenses"
                    mv -- "$UI_BIN.part" "$UI_BIN"
                else
                    say "eidolon-ui did not build here: the phone uses the boot image's copy"
                    UI_BIN=""
                fi
            fi
        else
            say "no aarch64-linux-gnu-gcc: the screen comes from the boot image (with it, the screen updates without CI)"
        fi ;;
    *) [ -f "$EIDOLON_UI" ] || die "EIDOLON_UI: no such file: $EIDOLON_UI"
       UI_BIN="$(cd "$(dirname "$EIDOLON_UI")" && pwd)/$(basename "$EIDOLON_UI")" ;;
esac
[ -n "$UI_BIN" ] && UTAG="-u$(sha256sum "$UI_BIN" | cut -c1-8)"
# Packages built on the phone (eidolon-phone-makepkg.sh copies each one here):
# the installer offers them, for example the GPU driver in the base set.
LOCAL_PKGS="${EIDOLON_PKGS:-$HOME/.cache/eidolon/pkgs}"; PTAG=""
if ls "$LOCAL_PKGS"/*.pkg.tar.* >/dev/null 2>&1; then
    PTAG="-p$(cd "$LOCAL_PKGS" && ls -l -- *.pkg.tar.* | sha256sum | cut -c1-8)"
    say "phone-built packages in the root: $(cd "$LOCAL_PKGS" && ls -- *.pkg.tar.* | tr '\n' ' ')"
else
    LOCAL_PKGS=""
fi
ROOT="$WORK/eidolon-live-root-${ARCH_SHA:0:12}-$RS_SHA-${LINEAGE_FILE%.zip}$KTAG$FWTAG$QTAG$UTAG$PTAG.erofs"
if [ ! -f "$ROOT" ]; then
    say "building the Arch root (fakeroot, no sudo)"
    rm -f -- "$ROOT.part"
    ARCH_TARBALL="$TARBALL" ARCH_TARBALL_SHA256="$ARCH_SHA" STOCK_DIR="$STOCK" MODULES_DIR="$MODS" FIRMWARE_DIR="$FW" \
        QCOM_TOOLS="$QCOM_TOOLS" EIDOLON_UI_BIN="$UI_BIN" EIDOLON_LOCAL_PKGS="$LOCAL_PKGS" SSH_PUBKEY="$SSH_PUBKEY" OUT="$ROOT.part" bash "$REPO/scripts/live/make_live_rootfs.sh"
    mv -- "$ROOT.part" "$ROOT"
fi
ROOT_SHA="$(sha256sum "$ROOT" | cut -d' ' -f1)"
# Only a listener on all addresses or on the USB link's address gets in the
# way (one on 127.0.0.1 does not).
port_taken() {
    command -v ss >/dev/null || return 1
    ss -Hltn "sport = :$1" 2>/dev/null | awk '{print $4}' |
        grep -Eq "^(0\.0\.0\.0|\*|\[::\]|$PC_ADDR):$1\$"
}
if [ -z "$PORT" ]; then
    for p in $PORTS; do port_taken "$p" || { PORT="$p"; break; }; done
    [ -n "$PORT" ] || die "Ports $PORTS are all in use; pick one with EIDOLON_PORT=..."
elif port_taken "$PORT"; then
    ss -ltnp "sport = :$PORT" >&2 2>/dev/null || true
    free=""; for p in $PORTS; do port_taken "$p" || { free="$p"; break; }; done
    die "Port $PORT is already in use on this PC.${free:+ Port $free is free: run again with EIDOLON_PORT=$free, or without EIDOLON_PORT.}"
fi
say "serving the root on port $PORT"
# EIDOLON_BOOT: direct (default since 2026-12-18): the LineageOS kernel starts
# our ramdisk itself (docs/DIRECT_BOOT.md). kexec: the older stage 1 path.
BOOT_MODE="${EIDOLON_BOOT:-direct}"
case "$BOOT_MODE" in kexec|direct) ;; *) die "EIDOLON_BOOT must be kexec or direct." ;; esac
IMG="$WORK/eidolon-live-$RUN_ID.img"
[ "$BOOT_MODE" = direct ] && IMG="$WORK/eidolon-live-$RUN_ID-direct.img"
IMG_MONO="$WORK/eidolon-live-$RUN_ID-direct-mono.img"
# Made here from the template each time (the root checksum may change).
rm -f -- "$IMG" "$IMG_MONO"
# EIDOLON_SMMU=hold: leave the apps SMMU unbound, the order of build 30, in case
# binding it first (the default) stops the phone before USB comes up.
SMMU_MODE="${EIDOLON_SMMU:-early}"
case "$SMMU_MODE" in early|hold) ;; *) die "EIDOLON_SMMU must be early or hold." ;; esac
# EIDOLON_EFS=1 (default): eidolon-modem-start may read the modem's EFS partitions
# from this phone (UFS driver by hand, every disk read-only, copies in RAM),
# and eidolon-modem-auto starts the modem at boot, so Wi-Fi gets its MAC with no
# PC. EIDOLON_EFS=0: no storage driver at all, the modem only by hand.
EFS_ARGS=()
case "${EIDOLON_EFS:-1}" in
    1) EFS_ARGS=(--efs); say "EFS mode: eidolon-modem-start can read the modem EFS read-only" ;;
    0) ;;
    *) die "EIDOLON_EFS must be 0 or 1." ;;
esac
# EIDOLON_COPROC=0 (direct boot): eidolon-coproc does not start at boot, so the
# DSPs can be started by hand one at a time.
COPROC_MODE="${EIDOLON_COPROC:-1}"
case "$COPROC_MODE" in 0|1) ;; *) die "EIDOLON_COPROC must be 0 or 1." ;; esac
# EIDOLON_ROOT_IN_IMAGE (direct boot): the root inside the boot image itself,
# one image with everything, so the phone needs no PC to start Arch.
#   0 (default)     always over USB from this PC
#   auto            packed in when the image fits the bootloader's download
#                   buffer (fastboot getvar max-download-size), else over USB
#   1               packed in, or stop if it does not fit
# The OnePlus 13's bootloader takes a 455 MiB image with the root inside and
# then stays in fastboot (2026-12-18 and 2026-12-20), so 0 is the default
# until a smaller root or another phone shows the packed image starts.
ROOT_IN_IMAGE="${EIDOLON_ROOT_IN_IMAGE:-0}"
case "$ROOT_IN_IMAGE" in 0|1|auto) ;; *) die "EIDOLON_ROOT_IN_IMAGE must be 0, 1 or auto." ;; esac
if [ "$BOOT_MODE" = kexec ]; then
    { [ "$COPROC_MODE" = 0 ] || [ "$ROOT_IN_IMAGE" = 1 ]; } &&
        die "EIDOLON_COPROC=0 and EIDOLON_ROOT_IN_IMAGE=1 need EIDOLON_BOOT=direct."
    ROOT_IN_IMAGE=0
fi
MONO=0
# EIDOLON_BOOT=direct: no stage 1 and no kexec. A header v3 image that the
# bootloader starts with the phone's own vendor_boot ramdisk and ours on top
# (docs/DIRECT_BOOT.md; SSH over it on a phone since 2026-12-18).
# build_image OUT WITH_ROOT (0|1): the boot image for this boot mode.
build_image() {
case "$BOOT_MODE" in
    kexec)
        python3 "$REPO/scripts/live/eidolon_live_patch.py" patch --template "$LIVE/eidolon-live-template.img" \
            "${KERNEL_ARGS[@]}" --first-stage-modules "$MODS/vendor_boot" --init "$INIT" --smmu "$SMMU_MODE" "${EFS_ARGS[@]}" \
            --root-sha256 "$ROOT_SHA" --root-url "http://$PC_ADDR:$PORT/eidolon-live-root.erofs" -o "$1"
        ;;
    direct)
        [ -f "$LIVE/eidolon-direct-base.cpio" ] || die "build $RUN_ID has no eidolon-direct-base.cpio; use a newer live build or EIDOLON_BOOT=kexec."
        DIRECT_KERNEL=()
        [ "${KERNEL_ARGS[0]}" = --kernel ] && DIRECT_KERNEL=("${KERNEL_ARGS[@]}")
        # This checkout's stage 2 replaces the build's (a change there needs
        # no new CI build); the commit goes into /etc/eidolon-release.
        DIRECT_EXTRA=(--stage2 "$REPO/ci/live/stage2/init")
        commit="$(git -C "$REPO" rev-parse --short=12 HEAD 2>/dev/null || true)"
        if [ -n "$commit" ]; then
            git -C "$REPO" diff --quiet HEAD 2>/dev/null || commit="$commit-dirty"
            DIRECT_EXTRA+=(--commit "$commit")
        fi
        [ "$COPROC_MODE" = 0 ] && DIRECT_EXTRA+=(--no-coproc)
        [ "$2" = 1 ] && DIRECT_EXTRA+=(--root "$ROOT")
        python3 "$REPO/scripts/live/eidolon_live_patch.py" direct --base "$LIVE/eidolon-direct-base.cpio" \
            --stock-boot "$STOCK/images/boot.img" "${DIRECT_KERNEL[@]}" --first-stage-modules "$MODS/vendor_boot" \
            --init "$INIT" --smmu "$SMMU_MODE" "${EFS_ARGS[@]}" "${DIRECT_EXTRA[@]}" \
            --root-sha256 "$ROOT_SHA" --root-url "http://$PC_ADDR:$PORT/eidolon-live-root.erofs" -o "$1"
        ;;
    *) die "EIDOLON_BOOT must be kexec or direct." ;;
esac
}
build_image "$IMG" 0
say "boot image $IMG (root $ROOT_SHA, served over USB)"

# EIDOLON_BUILD_ONLY=1 (CI, scripts/ci/image-check.sh): stop here with both
# images built, the one with the root inside too; no phone, no server. What
# was built goes to $WORK/build-only.env (KEY=VALUE, read as data).
if [ "${EIDOLON_BUILD_ONLY:-0}" = 1 ]; then
    build_image "$IMG_MONO" 1
    if [ "${KERNEL_ARGS[0]}" = --kernel ]; then ksrc="KERNEL_IMAGE=${KERNEL_ARGS[1]}"
    else ksrc="STOCK_BOOT=${KERNEL_ARGS[1]}"; fi
    printf '%s\n' "RUN_ID=$RUN_ID" "IMG=$IMG" "IMG_MONO=$IMG_MONO" "ROOT=$ROOT" "ROOT_SHA=$ROOT_SHA" \
        "STOCK=$STOCK" "VENDOR_BOOT=$STOCK/images/vendor_boot.img" "$ksrc" "KERNEL_MODE=$KERNEL_MODE" \
        "INIT=$INIT" "LINEAGE_FILE=$LINEAGE_FILE" > "$WORK/build-only.env"
    say "EIDOLON_BUILD_ONLY: $IMG and $IMG_MONO built, nothing booted"
    exit 0
fi

# still_in_fastboot: true if the phone is in fastboot 10 s after a boot.
still_in_fastboot() {
    sleep "${EIDOLON_FASTBOOT_SETTLE:-10}"
    fastboot devices 2>/dev/null | grep -q .
}
# fresh_bootloader: restart the bootloader and wait for fastboot again. After
# a boot it took but did not start, its next `fastboot boot` fails with
# "Failed to load/authenticate boot image: Load Error" (2026-12-20), so the
# second try needs a bootloader that starts clean.
fresh_bootloader() {
    local i=0
    say "restarting the bootloader before the next try (fastboot reboot bootloader)"
    fastboot reboot bootloader >/dev/null 2>&1 || fastboot reboot-bootloader >/dev/null 2>&1 || true
    sleep 3
    until fastboot devices 2>/dev/null | grep -q fastboot; do
        i=$((i + 1)); [ "$i" -le 90 ] || die "the phone did not come back to fastboot after 90 s; hold Power + Volume down and run again"
        sleep 1
    done
}

# --- Boot ---------------------------------------------------------------------
LOG="$WORK/serve-$(date +%Y%m%d-%H%M%S).log"
HTTP_PORT="$PORT" bash "$REPO/scripts/live/serve_live.sh" "$ROOT" > "$LOG" 2>&1 &
SERVE=$!
trap 'pkill -P "$SERVE" 2>/dev/null || true; kill "$SERVE" 2>/dev/null || true' EXIT

live_running() {
    local d
    for d in /sys/bus/usb/devices/*; do
        [ -f "$d/idVendor" ] || continue
        [ "$(cat "$d/idVendor"):$(cat "$d/idProduct")" = 1d6b:0104 ] && return 0
    done
    return 1
}
# The phone's USB network adapter: the live gadget is 1d6b:0104.
live_iface() {
    local n d
    for n in /sys/class/net/*; do
        d="$(readlink -f "$n/device" 2>/dev/null)" || continue
        while [ -n "$d" ] && [ "$d" != / ]; do
            if [ -f "$d/idVendor" ]; then
                [ "$(cat "$d/idVendor"):$(cat "$d/idProduct")" = 1d6b:0104 ] && { echo "${n##*/}"; return 0; }
                break
            fi
            d="${d%/*}"
        done
    done
    return 1
}
iface_up() {
    ip -o link show dev "$1" 2>/dev/null |
        sed -n 's/.*<\([^>]*\)>.*/\1/p' | tr ',' '\n' | grep -qx UP
}
# Since build 31 the live gadget's serial number names the build and the
# root (eidolon-live-RUNID-ROOTSHA12). If the phone already runs this very
# image and its SSH answers, there is nothing to boot.
WANT_TAG="eidolon-live-$RUN_ID-${ROOT_SHA:0:12}"
[ "$SMMU_MODE" = hold ] && WANT_TAG="$WANT_TAG-hold"
[ "${EIDOLON_EFS:-1}" = 1 ] && WANT_TAG="$WANT_TAG-efs"
[ "$BOOT_MODE" = direct ] && WANT_TAG="$WANT_TAG-direct"
live_serial() {
    local d
    for d in /sys/bus/usb/devices/*; do
        [ -f "$d/idVendor" ] || continue
        [ "$(cat "$d/idVendor"):$(cat "$d/idProduct")" = 1d6b:0104 ] || continue
        cat "$d/serial" 2>/dev/null; return 0
    done
    return 1
}
SKIP_BOOT=0
if live_running; then
    have="$(live_serial)"
    say "the phone is in a live boot: ${have:-no serial number}"
    if [ "$have" = "$WANT_TAG" ] && iface="$(live_iface)"; then
        ip -4 -o addr show dev "$iface" | grep -q " $PC_ADDR/" || sudo ip addr add "$PC_ADDR/24" dev "$iface"
        iface_up "$iface" || sudo ip link set "$iface" up
        for _ in 1 2 3 4 5; do
            (exec 3<>"/dev/tcp/$PHONE_ADDR/22") 2>/dev/null && { SKIP_BOOT=1; break; }
            sleep 2
        done
        iface=""
    fi
fi
if [ "$SKIP_BOOT" = 1 ]; then
    say "it already runs this build and root ($WANT_TAG); no restart"
elif ! fastboot devices 2>/dev/null | grep -q fastboot; then
    if live_running; then
        # Still in a live boot: ask its shell on the USB serial port to
        # restart. If the PMIC drops the "bootloader" reason and Android
        # starts instead, adb takes it to the bootloader.
        say "the phone is still in a live boot; restarting it from its serial shell"
        tty="$(ls /dev/ttyACM* 2>/dev/null | head -n 1)"
        [ -n "$tty" ] || die "No /dev/ttyACM* for the live shell; hold Power + Volume down instead."
        sudo sh -c "stty -F '$tty' raw -echo 115200; printf '\neidolon-reboot bootloader\n' > '$tty'"
    elif command -v adb >/dev/null && adb get-state >/dev/null 2>&1; then
        say "rebooting the phone into the bootloader"
        adb reboot bootloader
    else
        say "put the phone into the bootloader: power off, then hold Power + Volume down"
    fi
    i=0; asked=0
    until fastboot devices 2>/dev/null | grep -q fastboot; do
        i=$((i + 1)); [ "$i" -le 240 ] || die "No phone in fastboot after 240 s."
        if [ "$asked" = 0 ] && command -v adb >/dev/null && adb get-state >/dev/null 2>&1; then
            say "the phone started Android; sending it to the bootloader"
            adb reboot bootloader; asked=1
        fi
        sleep 1
    done
fi
if [ "$SKIP_BOOT" = 0 ]; then
    if [ "$ROOT_IN_IMAGE" != 0 ]; then
        max="$(fastboot getvar max-download-size 2>&1 | sed -n 's/^max-download-size: *//p' | head -n 1)"
        case "$max" in 0x[0-9a-fA-F]*) max=$((max)) ;; esac
        case "$max" in *[!0-9]*) max="" ;; esac
        build_image "$IMG_MONO" 1
        size="$(stat -c %s "$IMG_MONO")"
        say "one image with the root: $((size / 1048576)) MiB; bootloader buffer: ${max:+$((max / 1048576)) MiB}${max:-unknown}"
        if [ -n "$max" ] && [ "$size" -le "$max" ]; then
            IMG_USB="$IMG"; IMG="$IMG_MONO"; MONO=1
        elif [ "$ROOT_IN_IMAGE" = 1 ]; then
            die "the image with the root does not fit the bootloader (${max:-unknown} bytes); run with EIDOLON_ROOT_IN_IMAGE=0"
        else
            say "it does not fit (or the size is unknown); the root goes over USB as before"
            rm -f -- "$IMG_MONO"
        fi
    fi
    say "fastboot boot $IMG (booted from RAM, never flashed)"
    # A bootloader left over from an earlier try that did not start can
    # refuse with "Load Error"; one restart of it, then once more.
    if ! fastboot boot "$IMG"; then
        fresh_bootloader
        fastboot boot "$IMG" || die "fastboot boot failed twice; hold Power + Volume down for the bootloader and run again"
    fi
    # The bootloader can take the image and still stay in fastboot (it did
    # with the root inside, 2026-12-18). Then the root goes over USB instead,
    # or the run stops here rather than wait for a phone that never booted.
    if still_in_fastboot; then
        if [ "$MONO" = 1 ]; then
            say "the phone is still in fastboot: the bootloader did not start the image with the root inside; booting the one without it (root over USB)"
            IMG="$IMG_USB"
            MONO=0
            fresh_bootloader
            fastboot boot "$IMG" || die "fastboot boot of the image without the root failed too; run again with EIDOLON_ROOT_IN_IMAGE=0"
            still_in_fastboot && die "the phone is still in fastboot after fastboot boot; nothing was booted (screen shows the fastboot logo?)"
        else
            die "the phone is still in fastboot after fastboot boot; nothing was booted (screen shows the fastboot logo?)"
        fi
    fi
fi

# One status line, every 5 s: time since the boot, what the PC sees, and how
# much of the root has gone out over the cable.
ROOT_SIZE="$(stat -c %s "$ROOT")"
last_shown=-5
show_progress() {
    local now el state="no USB network yet" tx got
    now="$(date +%s)"; el=$((now - start))
    [ $((el - last_shown)) -ge 5 ] || return 0
    last_shown=$el
    if [ -n "$iface" ] && [ "$MONO" = 1 ]; then
        state="USB network up on $iface; the root came inside the image, waiting for SSH"
    elif [ -n "$iface" ] && [ -r "/sys/class/net/$iface/statistics/tx_bytes" ]; then
        tx="$(cat "/sys/class/net/$iface/statistics/tx_bytes")"
        got=$(( tx * 100 / ROOT_SIZE )); [ "$got" -le 100 ] || got=100
        if [ "$got" -ge 98 ]; then
            state="root sent ($((tx / 1048576)) MiB); the phone checks it and starts Arch, waiting for SSH"
        elif grep -q '"GET /eidolon-live-root.erofs' "$LOG" 2>/dev/null; then
            state="sending the root: $((tx / 1048576)) of $((ROOT_SIZE / 1048576)) MiB (${got}%)"
        else
            state="USB network up on $iface; waiting for the phone to ask for the root"
            if [ $((now - ${iface_at:-now})) -ge 40 ]; then
                state="$state (nothing yet: a firewall on this PC may block port $PORT)"
                # the rule may be gone since: ask again, once
                [ ! -e "$UFW_MARK" ] || { rm -f "$UFW_MARK"; open_firewall; }
            fi
        fi
    fi
    say "+${el}s: $state"
}
# A firewall on this PC drops the phone's request for the root. UFW gets one
# narrow rule (from the phone's cable network, to this address and port) after a
# yes, and keeps it. Reading UFW's rules needs root, so a file remembers it: no
# question and no password the next time. For firewalld the command is printed.
UFW_MARK="$HOME/.cache/eidolon/ufw-$PORT"
open_firewall() {
    if command -v ufw >/dev/null && systemctl is-active --quiet ufw 2>/dev/null; then
        local ans="" rule="allow from $PHONE_NET to $PC_ADDR port $PORT proto tcp"
        [ ! -e "$UFW_MARK" ] || { say "UFW: port $PORT is open for the phone (sudo ufw delete $rule closes it)"; return 0; }
        echo "[?] UFW is on and blocks the phone. Allow TCP port $PORT for the phone's cable network ($PHONE_NET), from now on? Asked once. [Y/n]" >&2
        read -r ans < /dev/tty || ans=n
        case "$ans" in [nN]*) say "not changed; the phone cannot fetch the root until port $PORT is allowed from $PHONE_NET" ;; *)
            # shellcheck disable=SC2086
            if sudo ufw $rule >/dev/null; then
                mkdir -p "${UFW_MARK%/*}"; : > "$UFW_MARK"
                say "UFW: $rule"
            fi ;;
        esac
    elif command -v firewall-cmd >/dev/null && systemctl is-active --quiet firewalld 2>/dev/null; then
        say "firewalld is on; if the phone never asks for the root: sudo firewall-cmd --zone=trusted --add-interface=$iface"
    fi
}
# This PC's internet for the phone (pacman), after a yes: forwarding on, one
# masquerade rule for the phone's subnet, the phone's route, DNS and clock.
# All of it on the PC is put back on exit.
NAT_TOOL=""; NAT_UP=""; OLD_FWD=""; UFW_ROUTE=""
SSH_OPTS="-o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR"
share_internet() {
    local ans="" up
    up="$(ip -4 route show default | awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i + 1); exit}}')"
    [ -n "$up" ] || { say "this PC has no default route; the phone gets no internet"; return 0; }
    echo "[?] Share this PC's internet ($up) with the phone until this script ends, so pacman works there? [y/N]" >&2
    read -r ans < /dev/tty || ans=n
    case "$ans" in [yY]*) ;; *) say "no internet for the phone"; return 0 ;; esac
    OLD_FWD="$(cat /proc/sys/net/ipv4/ip_forward)"
    sudo sysctl -qw net.ipv4.ip_forward=1
    # The way the phone's packets actually leave (asked once forwarding is on):
    # with a VPN and policy routing that is the tunnel (tun0), not the main
    # table's default route, and the rules below must name it.
    local via
    via="$(ip -4 route get 1.1.1.1 from "$PHONE_ADDR" iif "$iface" 2>/dev/null |
        awk '{for (i = 1; i < NF; i++) if ($i == "dev") {print $(i + 1); exit}}')"
    if [ -n "$via" ] && [ "$via" != "$up" ]; then
        say "the phone's traffic leaves through $via (not $up)"; up="$via"
    fi
    if command -v nft >/dev/null; then
        sudo nft add table ip eidolonlive &&
        sudo nft add chain ip eidolonlive post '{ type nat hook postrouting priority 100 ; }' &&
        sudo nft add rule ip eidolonlive post ip saddr "$PHONE_NET" oifname "$up" masquerade &&
        NAT_TOOL=nft
    elif command -v iptables >/dev/null; then
        sudo iptables -t nat -A POSTROUTING -s "$PHONE_NET" -o "$up" -j MASQUERADE && NAT_TOOL=iptables
    fi
    [ -n "$NAT_TOOL" ] || { say "neither nft nor iptables worked; no internet for the phone"; return 0; }
    NAT_UP="$up"
    if command -v ufw >/dev/null && systemctl is-active --quiet ufw 2>/dev/null; then
        UFW_ROUTE="route allow in on $iface out on $up"
        # shellcheck disable=SC2086
        sudo ufw $UFW_ROUTE >/dev/null
    fi
    # shellcheck disable=SC2086
    ssh $SSH_OPTS "root@$PHONE_ADDR" "ip route replace default via $PC_ADDR &&
        rm -f /etc/resolv.conf && echo 'nameserver 1.1.1.1' > /etc/resolv.conf &&
        date -u -s @$(date -u +%s) >/dev/null" &&
        say "the phone has this PC's internet (via $up)" ||
        { say "the PC side is ready, but the phone's route was not set"; return 0; }
    # pacman on the phone: DNS, a mirror that resolves, keyring, package lists.
    # shellcheck disable=SC2086
    # eidolon-firstboot does it by itself once the route is there; --now runs
    # it in this window. Older roots: eidolon-pacman-init.
    ssh $SSH_OPTS "root@$PHONE_ADDR" 'if command -v eidolon-firstboot >/dev/null; then eidolon-firstboot --now; elif command -v eidolon-pacman-init >/dev/null; then eidolon-pacman-init; else echo "[*] this image has no eidolon-pacman-init"; fi' ||
        say "pacman setup failed on the phone; eidolon-firstboot --status there shows why"
}
# Logs from the phone (eidolon-logs) to $WORK/logs: every 5 minutes while it
# runs and once more at the end, so a restart of the phone loses at most
# the last few minutes. Only the newest pull and the last good one are kept.
LOGS="$WORK/logs"
PULLER=""
pull_logs() {
    command -v ssh >/dev/null || return 0
    mkdir -p "$LOGS"
    # shellcheck disable=SC2086
    if timeout 60 ssh $SSH_OPTS -o ConnectTimeout=5 "root@$PHONE_ADDR" \
            'command -v eidolon-logs >/dev/null && eidolon-logs -' > "$LOGS/.pull.tar.gz" 2>/dev/null &&
            [ -s "$LOGS/.pull.tar.gz" ]; then
        mv -f "$LOGS/latest.tar.gz" "$LOGS/previous.tar.gz" 2>/dev/null || true
        mv -f "$LOGS/.pull.tar.gz" "$LOGS/latest.tar.gz"
        return 0
    fi
    rm -f "$LOGS/.pull.tar.gz"; return 1
}
# Packages the phone built itself (eidolon-build, during the install) come
# to this PC's cache too, so the next root carries them and the phone does
# not build them again. Only files the cache lacks are copied; an older
# build of the same package goes.
PKG_CACHE="${EIDOLON_PKGS:-$HOME/.cache/eidolon/pkgs}"
pull_pkgs() {
    local list f name
    # shellcheck disable=SC2086
    list="$(timeout 30 ssh $SSH_OPTS -o ConnectTimeout=5 "root@$PHONE_ADDR" \
        'cd /usr/lib/eidolon/pkgs 2>/dev/null && ls -1 -- *.pkg.tar.* 2>/dev/null' 2>/dev/null)" || return 0
    mkdir -p "$PKG_CACHE"
    for f in $list; do
        case "$f" in *.sig|*[!A-Za-z0-9@._+:-]*) continue ;; esac
        [ -f "$PKG_CACHE/$f" ] && continue
        # NAME-VERSION-RELEASE-ARCH.pkg.tar.EXT
        name="$(printf '%s\n' "$f" | sed -E 's/-[^-]+-[^-]+-[^-]+\.pkg\.tar\.[a-z0-9]+$//')"
        [ -n "$name" ] && [ "$name" != "$f" ] || continue
        # shellcheck disable=SC2086
        timeout 600 ssh $SSH_OPTS -o ConnectTimeout=5 "root@$PHONE_ADDR" "cat -- '/usr/lib/eidolon/pkgs/$f'" \
            > "$PKG_CACHE/.$f.part" 2>/dev/null && [ -s "$PKG_CACHE/.$f.part" ] || { rm -f "$PKG_CACHE/.$f.part"; continue; }
        find "$PKG_CACHE" -maxdepth 1 -name "$name-[0-9]*.pkg.tar.*" -delete
        mv -f "$PKG_CACHE/.$f.part" "$PKG_CACHE/$f"
        say "built on the phone, kept on this PC: $PKG_CACHE/$f"
    done
}
start_log_puller() {
    ( while sleep 300; do pull_logs || true; pull_pkgs || true; done ) &
    PULLER=$!
}
cleanup() {
    [ -z "$PULLER" ] || kill "$PULLER" 2>/dev/null || true
    pull_pkgs || true
    if pull_logs; then
        stamp_="$(date +%Y%m%d-%H%M%S)"
        cp -f "$LOGS/latest.tar.gz" "$LOGS/eidolon-logs-$stamp_.tar.gz" && say "phone logs: $LOGS/eidolon-logs-$stamp_.tar.gz"
    elif [ -f "$LOGS/latest.tar.gz" ]; then
        say "the phone did not answer; its last logs are in $LOGS/latest.tar.gz"
    fi
    pkill -P "$SERVE" 2>/dev/null || true; kill "$SERVE" 2>/dev/null || true
    # shellcheck disable=SC2086
    [ -z "$UFW_ROUTE" ] || sudo ufw delete $UFW_ROUTE >/dev/null 2>&1 || true
    case "$NAT_TOOL" in
        nft) sudo nft delete table ip eidolonlive 2>/dev/null || true ;;
        iptables) sudo iptables -t nat -D POSTROUTING -s "$PHONE_NET" -o "$NAT_UP" -j MASQUERADE 2>/dev/null || true ;;
    esac
    [ -z "$OLD_FWD" ] || sudo sysctl -qw "net.ipv4.ip_forward=$OLD_FWD" 2>/dev/null || true
}
trap cleanup EXIT
say "waiting for the phone's USB network (it comes up about a minute after the boot)"
start="$(date +%s)"; iface=""
while :; do
    if [ $(( $(date +%s) - start )) -ge "$WAIT_SSH" ]; then
        [ "$MONO" = 1 ] && say "the root was inside the image; if the bootloader did not take it whole, try EIDOLON_ROOT_IN_IMAGE=0"
        die "No SSH after $WAIT_SSH s. Serial shell: sudo picocom -b 115200 /dev/ttyACM0; server log: $LOG"
    fi
    if [ -z "$iface" ] && cand="$(live_iface)"; then
        # NetworkManager's profile for the USB adapter assigns the address
        # asynchronously; give it a moment before falling back to sudo.
        ip -4 -o addr show dev "$cand" 2>/dev/null | grep -q " $PC_ADDR/" || sleep 3
        iface="$cand"
        say "phone's adapter: $iface"
        iface_at="$(date +%s)"
        ip -4 -o addr show dev "$iface" 2>/dev/null | grep -q " $PC_ADDR/" ||
            sudo ip addr add "$PC_ADDR/24" dev "$iface"
        iface_up "$iface" || sudo ip link set "$iface" up
        [ "$SKIP_BOOT" = 1 ] || [ "$MONO" = 1 ] || open_firewall
    fi
    kill -0 "$SERVE" 2>/dev/null || die "The root server stopped; see $LOG"
    show_progress
    if [ -n "$iface" ] && (exec 3<>"/dev/tcp/$PHONE_ADDR/22") 2>/dev/null; then
        break
    fi
    sleep 2
done
say "the live system is up; everything you change stays in RAM"
# The phone starts its DSPs by itself now (eidolon-coproc); the ADSP start makes
# the USB gadget reconnect once, and the adapter comes back without this PC's
# address. Wait for eidolon-coproc, putting the address back when it goes.
keep_addr() {
    local i
    i="$(live_iface)" || return 0
    iface="$i"
    ip -4 -o addr show dev "$iface" | grep -q " $PC_ADDR/" && return 0
    say "$iface came back without $PC_ADDR (the ADSP start); adding it again"
    sudo ip addr add "$PC_ADDR/24" dev "$iface" && sudo ip link set "$iface" up
}
cstart="$(date +%s)"; said=0
[ "$COPROC_MODE" = 0 ] && { say "EIDOLON_COPROC=0: DSPs not started; eidolon-coproc by hand when ready"; cstart=0; }
while [ $(( $(date +%s) - cstart )) -lt 240 ]; do
    keep_addr
    # shellcheck disable=SC2086
    if ssh $SSH_OPTS -o ConnectTimeout=5 "root@$PHONE_ADDR" '[ -e /run/eidolon-live/coproc.done ] || ! [ -x /usr/local/bin/eidolon-coproc ]' 2>/dev/null; then
        break
    fi
    [ "$said" = 1 ] || { say "waiting for the DSPs to start (eidolon-coproc, up to 4 min)"; said=1; }
    sleep 5
done
keep_addr
# shellcheck disable=SC2086
ssh $SSH_OPTS -o ConnectTimeout=5 "root@$PHONE_ADDR" 'dmesg | grep -o "eidolon-coproc: .*" | tail -n 12' 2>/dev/null || true
say "another window: bash scripts/live/eidolon-ssh.sh (plain ssh warns that the host key changed)"
share_internet
# Android for the container, so the install needs no step by hand: the images
# this PC has, else built from the LineageOS zip. EIDOLON_ANDROID=0 skips it.
android_images() {
    local d zip
    for d in "${EIDOLON_ANDROID_IMAGES_DIR:-$WORK/android-images}" "$HOME/.cache/eidolon/android-images"; do
        [ ! -f "$d/SHA256SUMS" ] || break
    done
    if [ ! -f "$d/SHA256SUMS" ]; then
        d="${EIDOLON_ANDROID_IMAGES_DIR:-$WORK/android-images}"
        zip="${EIDOLON_LINEAGE_ZIP:-$(ls -t "$WORK"/lineage-zip/lineage-*-dodge-signed.zip 2>/dev/null | head -n 1)}"
        [ -f "$zip" ] || { say "no LineageOS zip for the Android images"; return 1; }
        say "Android images from $(basename "$zip") (a few minutes)"
        bash "$REPO/scripts/host/eidolon-android-images.sh" "$zip" "$d" || return 1
    fi
    # shellcheck disable=SC2086
    put_android_images "$d" ssh $SSH_OPTS "root@$PHONE_ADDR" || return 1
    # A phone that is installed already (a second run): its container starts now.
    # shellcheck disable=SC2086
    ssh $SSH_OPTS "root@$PHONE_ADDR" '! systemctl cat eidolon-android-mini >/dev/null 2>&1 || systemctl start --no-block eidolon-android-mini' || true
}
if [ "${EIDOLON_ANDROID:-1}" != 0 ]; then
    source "$REPO/scripts/lib/android-images.sh"
    android_images || say "no Android images on the phone: apps, sound and Bluetooth stay off (docs/ANDROID_APPS.md)"
fi
start_log_puller
# shellcheck disable=SC2086
ssh $SSH_OPTS "root@$PHONE_ADDR"
