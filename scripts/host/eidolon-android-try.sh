#!/usr/bin/env bash
# Puts this branch's Android container on the phone, starts it, shows its
# picture in the desktop for half a minute and brings one log file back:
#
#   bash scripts/host/eidolon-android-try.sh [--no-update]
#
# The phone is in the live boot with the desktop running, and on the USB
# cable. The binaries and packages come from this branch's CI runs (needs
# gh); --no-update tries what is on the phone already. Nothing is written
# to the phone's partitions: they are mounted read-only, and the container's
# own files are in RAM. The log is a text file; serial numbers and addresses
# are left out of it.
set -Eeuo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../lib/old-names.sh"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SSH=(bash "$HERE/scripts/live/eidolon-ssh.sh")
REPO="${EIDOLON_GH_REPO:-TupaMem/EidolonProject}"
LOG="$PWD/eidolon-android-$(date +%Y%m%d-%H%M).txt"
update=1; [ "${1:-}" = --no-update ] && update=0
say() { echo "[*] $*" >&2; }
die() { echo "[!] $*" >&2; exit 1; }
tmp="$(mktemp -d)"; trap 'rm -rf -- "$tmp"' EXIT

"${SSH[@]}" true || die "no SSH to the phone (is the live boot up, the cable in?)"

if [ "$update" = 1 ]; then
    command -v gh >/dev/null || die "needs gh (GitHub's command line), or use --no-update"
    branch="$(git -C "$HERE" rev-parse --abbrev-ref HEAD)"
    fetch() {  # WORKFLOW ARTIFACT DIR: from the newest good run of this branch
        local run
        run="$(gh run list -R "$REPO" -w "$1" -b "$branch" -s success -L 1 --json databaseId --jq '.[0].databaseId')"
        [ -n "$run" ] && [ "$run" != null ] || die "no successful $1 run on $branch yet"
        say "$1: run $run"
        gh run download "$run" -R "$REPO" -n "$2" -D "$3"
    }
    fetch android-tools.yml eidolon-android-tools "$tmp/tools"
    fetch eidolon-packages.yml eidolon-packages "$tmp/pkgs"
    # The binaries must be the ones this branch's lock file names.
    sed -n 's/^sha256 \([0-9a-f]*\) /\1  /p' "$HERE/packages/eidolon-android/android-tools.lock" > "$tmp/tools/lock"
    (cd "$tmp/tools" && sha256sum --quiet -c lock) || die "the CI binaries are not the ones in android-tools.lock: git pull, or CI still builds this commit (a few minutes)"
    mkdir "$tmp/send"
    for f in $(awk '{ print $2 }' "$tmp/tools/lock"); do cp "$tmp/tools/$f" "$tmp/send/"; done
    cp "$tmp/tools/lock" "$tmp/send/tools.lock"
    for p in eidolon-lp eidolon-android eidolon-android-window; do
        v="$(sed -n 's/^pkgver=//p' "$HERE/packages/$p/PKGBUILD")-$(sed -n 's/^pkgrel=//p' "$HERE/packages/$p/PKGBUILD")"
        cp "$tmp/pkgs/$p-$v"-*.pkg.tar.* "$tmp/send/" || die "the CI run has no $p $v"
    done
    say "to the phone"
    # The container that runs now is stopped by the version that started it.
    tar -C "$tmp/send" -cf - . | "${SSH[@]}" 'set -e
        rm -rf /var/tmp/eidolon-android-try; mkdir -p /var/tmp/eidolon-android-try; cd /var/tmp/eidolon-android-try; tar -xf -
        if [ -x /usr/lib/eidolon/eidolon-android-mini ]; then
            /usr/lib/eidolon/eidolon-android-mini stop || true
            /usr/lib/eidolon/eidolon-android-mounts stop || true
        fi
        pacman -U --noconfirm --overwrite "/usr/lib/eidolon/*,/usr/bin/eidolon-*" ./*.pkg.tar.* >/dev/null
        install -d /usr/lib/eidolon/android
        for f in $(cut -d" " -f3 tools.lock); do
            install -m 0755 "$f" "/usr/lib/eidolon/android/$f"
        done' || die "could not install on the phone"
fi

say "starting Android on the phone; look at its screen: a window with the boot animation should open"
{
    echo "commit $(git -C "$HERE" rev-parse HEAD) update=$update"
    "${SSH[@]}" 'bash -s' <<'PHONE' 2>&1
export LC_ALL=C PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin
# A function, with no stdin: a command that read it would swallow the rest of this script.
main() {
M=/usr/lib/eidolon/eidolon-android-mini
R=/run/eidolon/android/rootfs
sec() { echo; echo "######## $*"; }
a() { timeout 20 "$M" exec "$@"; }
sec phone
uname -a; pacman -Q eidolon-android eidolon-android-window eidolon-lp hyprland 2>&1; free -m; uptime
(cd /usr/lib/eidolon/android && sha256sum eidolon-*)

sec start
"$M" stop
/usr/lib/eidolon/eidolon-android-mounts stop
/usr/lib/eidolon/eidolon-android-mounts start
t0=$(date +%s%N); timeout 200 "$M" start; echo "rc=$? in $(( ($(date +%s%N) - t0) / 1000000 )) ms"
t0=$(date +%s%N); timeout 200 "$M" graphics; echo "rc=$? in $(( ($(date +%s%N) - t0) / 1000000 )) ms"
"$M" status
echo "-- android-mini.log"; tail -n 40 /var/log/eidolon/android-mini.log

sec window
sock="$(ls -d /run/user/*/wayland-[0-9] 2>/dev/null | head -n 1)"
if [ -n "$sock" ]; then
    run="${sock%/*}"; user="$(stat -c %U "$run")"
    echo "session $sock of $user"
    pkill -x eidolon-android 2>/dev/null; sleep 0.3
    runuser -u "$user" -- env XDG_RUNTIME_DIR="$run" WAYLAND_DISPLAY="${sock##*/}" EIDOLON_WINDOW_THUMB=5 \
        timeout 30 eidolon-android-window > /tmp/eidolon-android-window.log 2>&1 &
    w=$!
    sleep 2
    # Without the framework nothing else draws: Android's boot animation is the test picture.
    a /system/bin/setprop service.bootanim.exit 0
    timeout 24 "$M" exec /system/bin/bootanimation > /tmp/eidolon-bootanim.log 2>&1
    wait "$w"
    cat /tmp/eidolon-android-window.log; head -n 20 /tmp/eidolon-bootanim.log
else
    echo "no Wayland session on the phone"
fi

sec keys
# Android's key storage on the software KeyMint: what the framework needs before it can start.
t0=$(date +%s%N); timeout 200 "$M" keys; echo "rc=$? in $(( ($(date +%s%N) - t0) / 1000000 )) ms"
sleep 3
a /system/bin/logcat -b all -d -v threadtime 2>&1 | grep -iE 'keystore|keymint|sharedsecret|vintf' | grep -v auditd | tail -n 80

sec SurfaceFlinger
a /system/bin/dumpsys SurfaceFlinger --displays 2>&1 | head -n 40
sec properties
a /system/bin/getprop | grep -E 'eidolon|init\.svc\.|ro\.(build\.version|lineage|zygote|vndk|board\.platform|hardware|apex|vendor\.api_level|product\.cpu)|gralloc|ro\.crypto|persist\.sys\.dalvik' | grep -v -i serial
sec services
a /system/bin/service list
sec logcat
a /system/bin/logcat -d -v threadtime 2>&1 | grep -v -E 'auditd|avc:' | tail -n 500
sec dmesg
dmesg | grep -E '\] (init|linkerconfig|apexd|logd|audit)[: ]|binder|servicemanager|selinux|SELinux' | tail -n 250

# What Android's framework finds here: names and settings only, to plan its start.
sec image
for d in system/etc/init system/etc/init/hw system_ext/etc/init product/etc/init vendor/etc/init odm/etc/init vendor/bin/hw odm/bin/hw \
         system/app system/priv-app product/app product/priv-app system_ext/app system_ext/priv-app system/apex system_ext/apex vendor/apex; do
    echo "-- /$d"; ls "$R/$d" 2>/dev/null | tr '\n' ' '; echo
done
for f in system/etc/init/hw/init.zygote64.rc system/etc/init/netd.rc system/etc/init/vold.rc system/etc/init/keystore2.rc system/etc/init/installd.rc; do
    echo "-- /$f"; cat "$R/$f" 2>/dev/null
done
sec HALs in the manifests
for f in "$R"/vendor/etc/vintf/manifest*.xml "$R"/vendor/etc/vintf/manifest/*.xml "$R"/odm/etc/vintf/manifest*.xml "$R"/odm/etc/vintf/manifest/*.xml "$R"/system/etc/vintf/manifest.xml; do
    [ -f "$f" ] || continue
    echo "-- ${f#"$R"}: $(grep -oE '<(name|fqname|instance)>[^<]*' "$f" | sed 's/<[a-z]*>//' | tr '\n' ' ')"
done
sec kernel
zcat /proc/config.gz 2>/dev/null | grep -E '^(# )?CONFIG_(ANDROID_BINDER|ANDROID_BINDERFS|BPF|BPF_SYSCALL|BPF_JIT|CGROUP|CGROUP_BPF|CGROUPS|MEMCG|CPUSETS|NAMESPACES|NET_NS|PID_NS|USER_NS|UTS_NS|IPC_NS|VETH|BRIDGE|SYSVIPC|USERFAULTFD|SECCOMP|SECCOMP_FILTER|SECURITY_SELINUX|DEFAULT_SECURITY|LSM|PSI|QUOTA|FUSE_FS|FUSE_BPF|OVERLAY_FS|INPUT_UINPUT|IP_NF|NETFILTER_XT_MATCH_BPF|NETFILTER_XT_MATCH_OWNER|UDMABUF|DMABUF_HEAPS|UCLAMP|TMPFS|TMPFS_XATTR|EXT4_FS|EXT4_FS_SECURITY|BLK_DEV_LOOP|DEVTMPFS|TASK_XACCT|TASKSTATS|INET_UDP_DIAG|INET_DIAG)[=_ ]'
cat /sys/kernel/security/lsm 2>/dev/null; echo; cat /proc/self/attr/current 2>/dev/null; echo
grep -E 'selinuxfs|bpf|fuse|overlay|cgroup' /proc/filesystems
grep -E 'cgroup|bpf|selinux' /proc/mounts
ls /dev | tr '\n' ' '; echo; ls -l /dev/uinput /dev/fuse /dev/kgsl-3d0 /dev/net/tun 2>&1
echo; echo "######## end"
}
main < /dev/null
PHONE
} | sed -E -e 's/(serialno|imei|meid|btmacaddr|wifimacaddr|cid|cpuid)([^ ]*=)[^ ]*/\1\2.../Ig' \
           -e 's/([0-9a-f]{2}:){5}[0-9a-f]{2}/xx:xx:xx:xx:xx:xx/Ig' > "$LOG" || true
grep -E '^(rc=|eidolon-android-(mini|window):)' "$LOG" >&2 || true
echo "[+] the log: $LOG ($(wc -l < "$LOG") lines)"
