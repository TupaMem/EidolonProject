#!/usr/bin/env bash
# Puts this branch's Android container on the phone, starts it, shows its
# picture in the desktop for half a minute and brings one log file back:
#
#   bash scripts/host/eidolon-android-try.sh [--no-update]
#
# The phone is in the live boot with the desktop running, and on the USB
# cable. The binaries and packages come from this branch's CI runs (needs
# gh); --no-update tries what is on the phone already.
#
# The phone went down in this check on 2026-12-22, and its own logs do not
# outlive a restart. So the check goes step by step, sound last, says in the
# kernel log what comes next and waits 2 s before it does it; the kernel's and
# Android's logs come to this PC line by line while it runs; and a fault in
# the kernel ends the process that hit it instead of the phone (panic_on_oops
# and the like, put back at the end). If the phone goes down all the same, the
# log ends with the last step and what the kernel said by then.
#
# Nothing is written to the phone's partitions: they are mounted read-only,
# and the container's own files are in RAM. The log is a text file; serial
# numbers, network names and addresses are left out of it.
set -Eeuo pipefail
source "$(dirname "${BASH_SOURCE[0]}")/../lib/old-names.sh"
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
SSH=(bash "$HERE/scripts/live/eidolon-ssh.sh")
REPO="${EIDOLON_GH_REPO:-TupaMem/EidolonProject}"
STAMP="$(date +%Y%m%d-%H%M%S)"
LOG="$PWD/eidolon-android-${STAMP%??}.txt"
update=1; [ "${1:-}" = --no-update ] && update=0
say() { echo "[*] $*" >&2; }
die() { echo "[!] $*" >&2; exit 1; }
tmp="$(mktemp -d)"
images="${EIDOLON_ANDROID_IMAGES_DIR:-$HOME/.cache/eidolon/android-images}"
PARTS="${LOG%.txt}.parts"   # what has come so far; joined into $LOG at the end, also after Ctrl-C
bg=()
finish() {
    trap '' INT TERM
    if [ -d "$PARTS" ]; then
        rm -f "$PARTS/live"
        for p in "${bg[@]}"; do   # the loop first, then the ssh under it
            kids="$(pgrep -P "$p" || true)"
            # shellcheck disable=SC2086
            kill "$p" $kids 2>/dev/null || true
        done
        join
        rm -rf -- "$PARTS"
        echo "[+] the log: $LOG ($(wc -l < "$LOG") lines)"
    fi
    rm -rf -- "$tmp"
}
trap finish EXIT
trap 'exit 130' INT TERM
# Serial numbers, network names and addresses stay out of the log.
hide() {
    sed -u -E -e 's/(serialno|imei|meid|btmacaddr|wifimacaddr|cid|cpuid)([^ ]*=)[^ ]*/\1\2.../Ig' \
        -e 's/(ssid[^ ]*[:= ] *)("[^"]*"|[^ ,]+)/\1.../Ig' \
        -e 's/([0-9a-f]{2}:){5}[0-9a-f]{2}/xx:xx:xx:xx:xx:xx/Ig'
}
kernel_log() {  # /dev/kmsg records as dmesg shows them, once each, from this check's first line on
    awk -v from="eidolon: check $STAMP" '
        !/^[0-9]+,[0-9]+,[0-9]+,[^;]*;/ { next }
        { split($0, h, ","); if (h[2] in seen) next; seen[h[2]] = 1
          msg = substr($0, index($0, ";") + 1); if (msg == from) on = 1
          if (on) printf "[%5d.%06d] <%d> %s\n", h[3] / 1000000, h[3] % 1000000, h[1] % 8, msg }' "$PARTS/kernel"
}
join() {
    {
        cat "$PARTS/main"
        echo; echo "######## kernel log, as it came"
        kernel_log | hide | tail -n 20000
        echo; echo "######## Android log, as it came"
        hide < "$PARTS/android" | grep -v -E 'auditd|avc:' | tail -n 6000
    } > "$LOG" || true
}

boot_id() { "${SSH[@]}" cat /proc/sys/kernel/random/boot_id < /dev/null 2>/dev/null || true; }
stream() {  # PART COMMAND: its output comes here line by line, again after a lost link
    while [ -e "$PARTS/live" ]; do
        EIDOLON_SSH_NOFIX=1 "${SSH[@]}" "$2" < /dev/null >> "$PARTS/$1" 2>/dev/null || true
        sleep 1
    done
}
watch() {  # from here on the phone's logs come to this PC as they are written
    mkdir -p "$PARTS"; : > "$PARTS/live"
    for f in main kernel android; do : > "$PARTS/$f"; done
    BOOT="$(boot_id)"
    # First of all: a crash of a DSP, which stopping an older container could
    # already cause, is to restart that DSP and not to panic the kernel.
    "${SSH[@]}" 'echo "eidolon: check '"$STAMP"'" > /dev/kmsg
        for r in /sys/class/remoteproc/remoteproc*/recovery; do
            [ -w "$r" ] && echo "$r was $(cat "$r")" && echo enabled > "$r"
        done; true' < /dev/null >> "$PARTS/main" 2>&1 || true
    # cat ends when the kernel's buffer overran it; the next one starts at the
    # oldest line. Each echo ends the loop once nobody listens any more.
    stream kernel 'while cat /dev/kmsg; echo; do sleep 0.2; done' & bg+=($!)
    stream android 'M=/usr/lib/eidolon/eidolon-android-mini
        until [ "$("$M" exec /system/bin/getprop init.svc.logd 2>/dev/null)" = running ]; do echo || exit; sleep 1; done
        exec "$M" exec /system/bin/logcat -b all -v threadtime' & bg+=($!)
}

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
    # Our own Android, not the installed one: built here once from the LineageOS
    # zip and kept on the phone (in RAM on a live boot).
    if [ ! -f "$images/SHA256SUMS" ]; then
        zip="${EIDOLON_LINEAGE_ZIP:-$(ls -t "$HERE"/lineage-zip/lineage-*-dodge-signed.zip "$HOME"/.cache/eidolon/lineage-zip/lineage-*-dodge-signed.zip 2>/dev/null | head -n 1 || true)}"
        [ -f "$zip" ] || die "no LineageOS zip: python3 scripts/lineage/fetch_lineage.py lineage-zip"
        say "Android images from $(basename "$zip") (a few minutes)"
        bash "$HERE/scripts/host/eidolon-android-images.sh" "$zip" "$images"
    fi
    watch
    say "to the phone"
    # The container that runs now is stopped by the version that started it.
    tar -C "$tmp/send" -cf - . | "${SSH[@]}" 'set -e
        rm -rf /var/tmp/eidolon-android-try; mkdir -p /var/tmp/eidolon-android-try; cd /var/tmp/eidolon-android-try; tar -xf -
        if [ -x /usr/lib/eidolon/eidolon-android-mini ]; then
            echo "eidolon: step: stop the container of before" > /dev/kmsg; sleep 1
            /usr/lib/eidolon/eidolon-android-mini stop || true
            /usr/lib/eidolon/eidolon-android-mounts stop || true
        fi
        pacman -U --noconfirm --overwrite "/usr/lib/eidolon/*,/usr/bin/eidolon-*" ./*.pkg.tar.* >/dev/null
        install -d /usr/lib/eidolon/android
        for f in $(cut -d" " -f3 tools.lock); do
            install -m 0755 "$f" "/usr/lib/eidolon/android/$f"
        done' || die "could not install on the phone"
else
    watch
fi

if [ -f "${images:-}/SHA256SUMS" ] &&
    ! "${SSH[@]}" cat /var/lib/eidolon/android/images/SHA256SUMS < /dev/null 2>/dev/null | cmp -s - "$images/SHA256SUMS"; then
    say "Android images to the phone (about 2 GB)"
    # Renamed into place: an image that is still mounted keeps its old file.
    tar -C "$images" -cf - . | "${SSH[@]}" 'set -e; d=/var/lib/eidolon/android/images
        rm -rf "$d.new"; mkdir -p "$d.new"; tar -C "$d.new" -xf -; (cd "$d.new" && sha256sum --quiet -c SHA256SUMS)
        rm -rf "$d"; mv "$d.new" "$d"' || die "could not put the images on the phone"
fi

say "starting Android on the phone step by step (about 3 minutes); look at its screen: a window with the boot animation should open"
echo "commit $(git -C "$HERE" rev-parse HEAD) update=$update" >> "$PARTS/main"
"${SSH[@]}" 'bash -s' <<'PHONE' 2>&1 | hide | tee -a "$PARTS/main" | grep --line-buffered -E '^(######## step|rc=|eidolon-android-(mini|window):)' >&2 || true
export LC_ALL=C PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin
trap '' HUP   # goes on if the cable's link drops; the PC fetches /run/eidolon-android-try.log then
export EIDOLON_ANDROID_PAUSE=2 EIDOLON_ANDROID_HOLD=1
# A function, with no stdin: a command that read it would swallow the rest of this script.
main() {
M=/usr/lib/eidolon/eidolon-android-mini
R=/run/eidolon/android/rootfs
sec() { echo; echo "######## $*"; }
a() { timeout 20 "$M" exec "$@"; }
step() { sec "step: $*"; echo "eidolon: step: $*" > /dev/kmsg; sleep 2; }
timed() { t0=$(date +%s%N); timeout 300 "$@"; echo "rc=$? in $(( ($(date +%s%N) - t0) / 1000000 )) ms"; vitals; }
vitals() {
    for r in /sys/class/remoteproc/remoteproc*; do
        [ -e "$r/state" ] && printf '%s=%s,%s ' "$(cat "$r/name")" "$(cat "$r/state")" "$(cat "$r/recovery")"
    done
    awk '/MemAvailable/ { printf "available=%dMiB ", $2 / 1024 }' /proc/meminfo
    echo "load=$(cut -d' ' -f1 /proc/loadavg)"
}
sec phone
uname -a; cat /proc/1/comm; pacman -Q eidolon-android eidolon-android-window eidolon-lp hyprland 2>&1; free -m; uptime
(cd /usr/lib/eidolon/android && sha256sum eidolon-*)
vitals
# An oops is to end the process that hit it, not the phone, so that its trace gets here.
old=""
for k in panic_on_oops panic_on_warn panic_on_rcu_stall softlockup_panic hardlockup_panic hung_task_panic; do
    f=/proc/sys/kernel/$k
    [ -w "$f" ] || continue
    v="$(cat "$f")"; echo "$k=$v"
    [ "$v" = 0 ] || { echo 0 > "$f" && old="$old $k=$v"; }
done

step stop what runs
"$M" stop
/usr/lib/eidolon/eidolon-android-mounts stop
step mounts
timed /usr/lib/eidolon/eidolon-android-mounts start
step container
timed "$M" start
"$M" status
echo "-- android-mini.log"; tail -n 40 /var/log/eidolon/android-mini.log
step graphics
timed "$M" graphics
a /system/bin/dumpsys SurfaceFlinger --displays 2>&1 | head -n 40

step window
sock="$(ls -d /run/user/*/wayland-[0-9] 2>/dev/null | head -n 1)"
if [ -n "$sock" ]; then
    run="${sock%/*}"; user="$(stat -c %U "$run")"
    echo "session $sock of $user"
    pkill -x eidolon-android 2>/dev/null; sleep 0.3
    runuser -u "$user" -- env XDG_RUNTIME_DIR="$run" WAYLAND_DISPLAY="${sock##*/}" EIDOLON_WINDOW_THUMB=5 \
        timeout 30 eidolon-android-window > /tmp/eidolon-android-window.log 2>&1 &
    w=$!
    sleep 2
    step boot animation
    # Without the framework nothing else draws: Android's boot animation is the test picture.
    a /system/bin/setprop service.bootanim.exit 0
    timeout 24 "$M" exec /system/bin/env ANDROID_ROOT=/system ANDROID_DATA=/data /system/bin/bootanimation > /tmp/eidolon-bootanim.log 2>&1
    wait "$w"
    cat /tmp/eidolon-android-window.log; head -n 20 /tmp/eidolon-bootanim.log
    vitals
else
    echo "no Wayland session on the phone"
fi

step keys
# Android's key storage on the software KeyMint: what the framework needs before it can start.
timed "$M" keys

step sound
timed "$M" services
sleep 5; vitals

sec properties
a /system/bin/getprop | grep -E 'eidolon|init\.svc\.|ro\.(build\.version|lineage|zygote|vndk|board\.platform|hardware|apex|vendor\.api_level|product\.cpu)|gralloc|ro\.crypto|persist\.sys\.dalvik' | grep -v -i serial
sec services
a /system/bin/service list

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
for k in $old; do echo "${k#*=}" > "/proc/sys/kernel/${k%%=*}"; done
echo; echo "######## end"
}
main < /dev/null 2>&1 | tee -p /run/eidolon-android-try.log
PHONE

ended() { grep -q '^######## end$' "$PARTS/main"; }
if ! ended; then
    say "the phone stopped answering; waiting for it for a minute"
    now=""
    for _ in 1 2 3 4 5 6; do now="$(boot_id)"; [ -z "$now" ] || break; sleep 5; done
    if [ -n "$now" ] && [ "$now" = "$BOOT" ]; then
        say "it is up, only the link was gone; the check goes on there"
        cp "$PARTS/main" "$PARTS/before"
        for _ in $(seq 60); do
            { cat "$PARTS/before"; echo; echo "######## the link was gone for a while; the whole of it again:"; "${SSH[@]}" cat /run/eidolon-android-try.log < /dev/null 2>/dev/null | hide; } > "$PARTS/again" || true
            mv "$PARTS/again" "$PARTS/main"
            ! ended || break
            sleep 5
        done
    fi
fi
if ! ended; then
    last="$(kernel_log | sed -n 's/.*eidolon: \(step\|next\): //p' | tail -n 1)"
    { echo; echo "######## the phone went down"; echo "last step: ${last:-unknown}"; } >> "$PARTS/main"
    say "the phone went down; the last step: ${last:-unknown}"
fi
