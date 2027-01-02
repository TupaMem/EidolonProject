#!/usr/bin/env bash
# eidolon-power: what Android's thermal engine and power manager do for heat
# and battery life, for Arch on the phone's kernel (docs/POWER.md).
#
#   eidolon-power daemon         limits by temperature and while the screen is off; in the dark
#                                it freezes apps (partial sleep) and USB keeps working
#   eidolon-power status         temperatures, limits and what keeps the phone awake
#   eidolon-power thaw           as the desktop's user: the apps that sleep behind the lock
#                                screen run again at once, without waiting for the daemon
#   eidolon-power alarm NAME TIME [CMD...]  run CMD at TIME, asleep or not ("off" takes it
#                                back); TIME as in systemd.time: 07:30, 2026-12-26 07:30:00
#   eidolon-power report [HOURS]  the sleeps of the last HOURS (12) in the dark: how long, how
#                                deep, what woke the phone and what that cost, the modem's state
#   eidolon-power measure [SEC]  read-only: average load, clocks, heat and battery draw
#   eidolon-power trial [SEC [LEVEL...]]  on battery, screen dark: measure without the
#                                daemon, with it (at each dark LEVEL), without, SEC seconds each
#   eidolon-power suspend-test STAGE  one step of the kernel's own suspend test:
#                                freezer, devices, platform, processors, core, or real
#                                (asleep for 30 s)
#   eidolon-power suspend-trial  all of them in turn with the cable pulled, up to the
#                                first that fails; scripts/host/eidolon-suspend-try.sh
#   eidolon-power sleep-trial [MIN]  asleep for MIN minutes with the cable pulled: what the
#                                battery lost, how deep the chip slept, what woke it
#   eidolon-power modem-trial [MIN [PHASE...]]  for a night, cable out, screen off: asleep for MIN
#                                minutes (10) with one thing about the modem changed at a time, to
#                                see what keeps it awake; "modem-trial undo" puts all of it back
#
# It only ever asks for less than the kernel allows. The CPU limit is
# scaling_max_freq and the GPU's is max_pwrlevel: for both the kernel takes the
# stricter of ours and its own thermal limit, so neither can loosen it. Cooling
# devices, trip points and charging are never written.
#
# All facts about the chip and the phone come from the profiles
# (profiles/soc, profiles/device; [power] and [power.cap], the phone's own
# values first), in /usr/lib/eidolon/profile on the phone. Without a profile
# nothing is limited.
set -u
LC_ALL=C; export LC_ALL

SYS="${EIDOLON_POWER_SYS:-/sys}"
PROC="${EIDOLON_POWER_PROC:-/proc}"
RUN="${EIDOLON_POWER_RUN:-/run/eidolon/power}"
PROFILE="${EIDOLON_POWER_PROFILE:-/usr/lib/eidolon/profile}"
KMSG="${EIDOLON_POWER_KMSG:-/dev/kmsg}"
PACMAN_LOCK="${EIDOLON_POWER_PACMAN_LOCK:-/var/lib/pacman/db.lck}"
USERS="${EIDOLON_POWER_USERS:-/run/user}"
APPS="${EIDOLON_POWER_APPS:-/run/eidolon-apps}"   # for "thaw", which runs as the user: /run/eidolon is root's

ANDROID="${EIDOLON_POWER_ANDROID:-/usr/lib/eidolon/eidolon-android-mini}"
ACG="${EIDOLON_ANDROID_CGROUP:-/sys/fs/cgroup/eidolon-android}"
APPS_UP="${EIDOLON_ANDROID_BASE:-/run/eidolon/android}/mini/apps"   # there while its apps level is

say() { echo "eidolon-power: $*"; { echo "eidolon-power: $*" > "$KMSG"; } 2>/dev/null || true; }
die() { echo "eidolon-power: $*" >&2; exit 1; }

rd() {  # FILE: its first line in $V, without a fork; empty if it cannot be read
    V=""
    { IFS= read -r V < "$1"; } 2>/dev/null || [ -n "$V" ]
}
int() { case "$1" in ''|-|*[!0-9-]*|?*-*) return 1 ;; esac; }
put() {  # FILE VALUE: never blocks for long (a cpufreq write hung build 35)
    timeout 10 sh -c 'echo "$2" > "$1"' sh "$1" "$2" 2>/dev/null || { say "could not write $2 to $1"; return 1; }
}

prof() {  # SECTION KEY DEFAULT: a number, a string or a one-line list from the profiles
    local f out
    for f in "$PROFILE/device.toml" "$PROFILE/soc.toml"; do
        [ -r "$f" ] || continue
        out="$(awk -v s="[$1]" -v k="$2" '
            /^[ \t]*\[/ { sub(/[ \t]*(#.*)?$/, ""); on = ($0 == s); next }
            on && index($0, "=") {
                key = $0; sub(/[ \t]*=.*/, "", key); sub(/^[ \t]*/, "", key)
                if (key != k) next
                v = $0; sub(/^[^=]*=[ \t]*/, "", v); sub(/[ \t]*#.*$/, "", v)
                gsub(/[][",]/, " ", v); gsub(/[ \t]+/, " ", v); sub(/^ /, "", v); sub(/ $/, "", v)
                print v; exit
            }' "$f")"
        [ -z "$out" ] || { echo "$out"; return; }
    done
    echo "$3"
}

settings() {
    GPU="$SYS/class/kgsl/$(prof power gpu none)"
    WIFI="$(prof wifi interface "")"
    CPU_HOT="$(prof power cpu_hot 0)"; CPU_COOL="$(prof power cpu_cool 0)"
    BATT_HOT="$(prof power battery_hot 0)"; BATT_COOL="$(prof power battery_cool 0)"
    DARK_LEVEL="${EIDOLON_POWER_DARK_LEVEL:-$(prof power dark_level 0)}"; DARK_AFTER="$(prof power dark_after 10)"
    ANDROID_AFTER="${EIDOLON_POWER_ANDROID_AFTER:-$(prof power android_after 0)}"
    SUSPEND="$(prof power suspend off)"
    [ "${EIDOLON_POWER_NO_SUSPEND:-0}" != 1 ] || SUSPEND=off
    SUSPEND_AFTER="$(prof power suspend_after 60)"
    SUSPEND_WIFI="$(prof power suspend_wifi off)"
    SUSPEND_PUSH="$(prof power suspend_push off)"; read -ra PUSH_FROM <<< "$(prof power suspend_push_from "")"
    WIFI_FILTER="$(prof power wifi_filter off)"
    # Power save of the Wi-Fi chip with the screen on: KiB and packets a second that end it, and for how long.
    WIFI_LIT="$(prof power wifi_save_lit off)"; read -r BUSY_KIB BUSY_PACKETS _ <<< "$(prof power wifi_busy "64 40")"
    WIFI_FULL="$(prof power wifi_full 30)"
    SUSPEND_STATE="$(prof power suspend_state s2idle)"
    # Seconds awake after a wakeup: somebody may want the phone, nobody does.
    WAKE_STAY="$(prof power wake_stay 20)"; WAKE_STRAY="$(prof power wake_stray 3)"
    # Globs of the interrupts' names, and the modem's number on the QRTR bus.
    read -ra WAKE_KEY <<< "$(prof power.wake key "")"; read -ra WAKE_ALARM <<< "$(prof power.wake alarm "")"
    read -ra WAKE_WIFI <<< "$(prof power.wake wifi "")"; read -ra WAKE_DATA <<< "$(prof power.wake data "")"
    MODEM_NODE="$(prof power.wake modem_node 0)"
    # The chip's own counters of sleep: folder in debugfs, ticks a second, files.
    STATS="$SYS/kernel/debug/$(prof power.stats dir none)"; STATS_HZ="$(prof power.stats hz 1)"
    STATS_MODEM="$(prof power.stats modem "")"; STATS_CHIP="$(prof power.stats chip "")"; STATS_CX="$(prof power.stats cx "")"
    PARTIAL_AFTER="$(prof power partial_sleep 0)"
    # Mobile data off after so many seconds in the dark with Wi-Fi up; the modem without IMS.
    DATA_REST="$(prof power mobile_data_rest 0)"; MODEM_IMS="$(prof power modem_ims keep)"
    MODEM_VOICE="$(prof power modem_voice keep)"
    # The kernel's switch (under /sys) that keeps idle cores from sleeping deeply.
    CPU_SLEEP="$(prof power cpu_sleep off)"; CPU_SLEEP_SWITCH="$(prof power cpu_sleep_switch "")"
    CPU_SLEEP_AFTER="$(prof power cpu_sleep_after 180)"
    # Globs of scopes that partial sleep leaves running: who rings and who tells of a message.
    read -ra PARTIAL_KEEP <<< "$(prof power partial_keep "eidolon-org.gnome.Calls* eidolon-sm.puri.Chatty*")"
    # Globs of thermal zone types.
    ZONE_GLOBS="$(prof power zones "")"
    GPU_CAPS="$(prof power.cap gpu "0")"
    local v
    ANDROID_UNLOAD="${EIDOLON_POWER_ANDROID_UNLOAD:-$(prof power android_unload 600)}"
    int "$ANDROID_UNLOAD" || die "[power] android_unload in $PROFILE is not a number"
    for v in "$CPU_HOT" "$CPU_COOL" "$BATT_HOT" "$BATT_COOL" "$DARK_LEVEL" "$DARK_AFTER" "$SUSPEND_AFTER" "$ANDROID_AFTER" "$PARTIAL_AFTER" "$DATA_REST" "$WAKE_STAY" "$WAKE_STRAY" "$MODEM_NODE" "$STATS_HZ" "$CPU_SLEEP_AFTER" "$BUSY_KIB" "$BUSY_PACKETS" "$WIFI_FULL" "${PUSH_FROM[@]}"; do
        int "$v" || die "profile: '$v' in [power] is not a number"
    done
    [ "$CPU_COOL" -le "$CPU_HOT" ] && [ "$BATT_COOL" -le "$BATT_HOT" ] || die "profile: a cool value is above its hot one"
    [ "$STATS_HZ" -ge 1 ] || STATS_HZ=1
    MAX_LEVEL=0
    ZONES=(); POLICIES=(); CAPS=()
    local z g p c n
    set -f; local globs=($ZONE_GLOBS); set +f
    for z in "$SYS"/class/thermal/thermal_zone*; do
        rd "$z/type" || continue
        for g in "${globs[@]}"; do
            # shellcheck disable=SC2053
            if [[ "$V" == $g ]]; then ZONES+=("$z/temp"); break; fi
        done
    done
    for p in "$SYS"/devices/system/cpu/cpufreq/policy*; do
        [ -e "$p/scaling_max_freq" ] || continue
        c="$(prof power.cap "${p##*/}" "")"
        [ -n "$c" ] || continue
        for n in $c; do int "$n" && [ "$n" -ge 10 ] && [ "$n" -le 100 ] || die "profile: '$n' in [power.cap] is not 10 to 100 percent"; done
        for n in $GPU_CAPS; do int "$n" && [ "$n" -ge 0 ] || die "profile: '$n' in [power.cap] gpu is not a number of steps"; done
        POLICIES+=("$p"); CAPS+=("$c")
        set -- $c; [ $(($# - 1)) -le "$MAX_LEVEL" ] || MAX_LEVEL=$(($# - 1))
    done
}

hottest() {  # the hottest of the profile's zones in whole degrees, in $T; 0 if none reads
    local f; T=0
    for f in "${ZONES[@]}"; do
        rd "$f" && int "$V" || continue
        V=$((V / 1000))
        [ "$V" -gt "$T" ] && [ "$V" -lt 150 ] && T=$V
    done
}
battery() {  # the battery's folder in $B
    local s; B=""
    for s in "$SYS"/class/power_supply/*; do
        rd "$s/type" && [ "$V" = Battery ] && [ -e "$s/capacity" ] && { B="$s"; return 0; }
    done
    return 1
}
battery_temp() {  # in whole degrees, in $T; 0 if there is none
    T=0; battery && rd "$B/temp" && int "$V" && T=$((V / 10))
    [ "$T" -lt 100 ] || T=0
}
external() {  # power from outside: a charger, a PC or a wireless pad
    local s
    for s in "$SYS"/class/power_supply/*; do
        rd "$s/type" || continue
        [ "$V" != Battery ] && rd "$s/online" && [ "$V" = 1 ] && return 0
    done
    return 1
}
# The port's driver changes "online" after its last uevent: UPower, and the shell with it,
# stayed "on a charger" with the cable out (2026-12-27). An event makes UPower read again.
replug() {
    local s now=0
    ! external || now=1
    [ "$now" != "$PLUG" ] || return 0
    PLUG=$now
    for s in "$SYS"/class/power_supply/*/uevent; do { echo change > "$s"; } 2>/dev/null || true; done
}
dark() {  # every backlight at 0: how the screen is switched off here, never DPMS
    local b some=1
    for b in "$SYS"/class/backlight/*; do
        rd "$b/brightness" || continue
        [ "$V" = 0 ] || return 1
        some=0
    done
    return $some
}
uptime_s() { rd "$PROC/uptime"; NOW="${V%%.*}"; int "$NOW" || NOW=0; }

pick() {  # LEVEL VALUES...: the value for this level, the last one if there are fewer
    local l="$1"; shift
    [ "$l" -lt $# ] || l=$(($# - 1))
    shift "$l"; PICK="$1"
}

gpu_base() {  # the GPU's own top level, kept over a restart of the daemon
    if ! rd "$RUN/gpu-base" || ! int "$V"; then
        rd "$GPU/max_pwrlevel" && int "$V" || return 1
        echo "$V" > "$RUN/gpu-base"
    fi
    GPU_BASE="$V"
}

apply() {  # LEVEL: 0 is no limit
    local i f n
    for i in "${!POLICIES[@]}"; do
        # shellcheck disable=SC2086
        pick "$1" ${CAPS[$i]}
        rd "${POLICIES[$i]}/cpuinfo_max_freq" && int "$V" || continue
        f=$((V / 100 * PICK))
        [ "$PICK" != 100 ] || f=$V
        put "${POLICIES[$i]}/scaling_max_freq" "$f"
    done
    if [ -e "$GPU/max_pwrlevel" ] && gpu_base; then
        # shellcheck disable=SC2086
        pick "$1" $GPU_CAPS
        n=$((GPU_BASE + PICK))
        rd "$GPU/num_pwrlevels" && int "$V" && [ "$n" -ge "$V" ] && n=$((V - 1))
        put "$GPU/max_pwrlevel" "$n"
    fi
    LEVEL="$1"
    echo "$1" > "$RUN/level"
}

WIFI_PS=""   # what the daemon asked for last; empty: somebody else may have changed it
wifi_save() {  # on|off
    WIFI_PS="$1"
    [ -n "$WIFI" ] && [ -d "$SYS/class/net/$WIFI" ] && command -v iw > /dev/null || return 0
    timeout 10 iw dev "$WIFI" set power_save "$1" 2>/dev/null || true
}

wifi_state() {  # for a person
    [ -n "$WIFI" ] && [ -d "$SYS/class/net/$WIFI" ] && command -v iw > /dev/null || return 0
    local l; l="$(timeout 10 iw dev "$WIFI" get power_save 2>/dev/null)" && [ -n "$l" ] || return 0
    echo "Wi-Fi power save now: ${l##*: }"
}
# With the screen on the chip saves power while little goes over Wi-Fi: the driver's counters are read, which
# are plain numbers in memory (hdd_get_stats), so a look costs no radio and no fork (docs/POWER.md).
WIFI_LOOK=3   # s
LINK="" LOOK_AT=0 LOOK_B=0 LOOK_P=0 FULL_TO=0 WATCH=0
wifi_link() {  # a new connection since the last look. NetworkManager switches power save off for each (wifi.powersave = 2).
    [ -n "$WIFI" ] && rd "$SYS/class/net/$WIFI/carrier_changes" && [ "$V" != "$LINK" ] || return 1
    LINK="$V"
}
wifi_busy() {  # more than a little went over Wi-Fi since the last look, at least 2 s ago
    local d="$SYS/class/net/$WIFI/statistics" f b=0 p=0 s old_b=$LOOK_B old_p=$LOOK_P
    s=$((NOW - LOOK_AT)); [ "$s" -ge 2 ] && wifi_up || return 1
    for f in rx_bytes tx_bytes; do rd "$d/$f" && int "$V" && b=$((b + V)); done
    for f in rx_packets tx_packets; do rd "$d/$f" && int "$V" && p=$((p + V)); done
    LOOK_AT=$NOW; LOOK_B=$b; LOOK_P=$p
    # A counter that went back: the driver was loaded anew.
    [ $(((b - old_b) / 1024)) -ge $((BUSY_KIB * s)) ] || [ $((p - old_p)) -ge $((BUSY_PACKETS * s)) ]
}
wifi_wanted() {  # full speed is due whatever the counters say
    external || [ -e "$PACMAN_LOCK" ] || { rd "$RUN/wifi-full" && int "$V" && [ -d "$PROC/$V" ]; }   # the PID of who asks (eidolon-pacman-init)
}
wifi_follow() {  # the screen is on, or on external power
    WATCH=0
    [ "$WIFI_LIT" = on ] && [ -n "$WIFI" ] || return 0
    ! wifi_link || { WIFI_PS=""; FULL_TO=$((NOW + WIFI_FULL)); }   # its first packets, DHCP among them
    if wifi_busy || wifi_wanted; then FULL_TO=$((NOW + WIFI_FULL)); fi
    if [ "$NOW" -lt "$FULL_TO" ]; then [ "$WIFI_PS" = off ] || wifi_save off
    else [ "$WIFI_PS" = on ] || wifi_save on; WATCH=1; fi
}

# Its signal reports wake a suspended phone. 100 dB asks our ModemManager for
# none (packages/eidolon-modemmanager); calls and messages are not reports.
modem_quiet() {  # on|off
    local db=0
    [ "$1" != on ] || db=100
    command -v mmcli > /dev/null || return 0
    timeout 5 mmcli -m any --signal-setup-thresholds="rssi-threshold=$db" > /dev/null 2>&1 || true
}
# Mobile data beside Wi-Fi costs the modem sleep for nothing: it was asleep 20 % of the time with it, 37 %
# without (docs/POWER.md). So it may rest in the dark (mobile_data_rest). The modem stays registered:
# calls and messages come. Only ModemManager's own link goes, never the IPA interface under it.
DATA_OFF="" DATA_TRY=0 DATA_TRIES=0 DATA_AT=0 DATA_NOTE="$RUN/mobile-data"
wifi_up() { [ -n "$WIFI" ] && rd "$SYS/class/net/$WIFI/operstate" && [ "$V" = up ]; }
data_state() { timeout 10 nmcli -t -f UUID,TYPE,STATE connection show --active 2>/dev/null | sed -n 's/:gsm:/ /p' | head -n 1; }  # "UUID activated", or nothing
data_rest() {  # once for each time in the dark
    [ "$DATA_AT" != done ] || return 0
    local id
    DATA_AT=done
    # Wi-Fi without the internet behind it is no replacement.
    timeout 10 nmcli -t -f GENERAL.IP4-CONNECTIVITY,GENERAL.IP6-CONNECTIVITY device show "$WIFI" 2>/dev/null | grep -q ':4 ' || return 0
    id="$(data_state)"
    case "$id" in *" activated") id="${id% *}" ;; *) return 0 ;; esac
    # Noted first, for a daemon that starts after this one was killed.
    echo "$id" > "$DATA_NOTE" || return 0
    DATA_OFF="$id"; DATA_TRY=0; DATA_TRIES=0
    if timeout 30 nmcli connection down uuid "$id" > /dev/null 2>&1; then say "mobile data rests, Wi-Fi is up"
    else say "mobile data: could not disconnect"; fi
}
data_back() {  # a try every 15 s until it is up; NetworkManager works on it meanwhile
    [ -n "$DATA_OFF" ] || return 0
    [ "$NOW" -ge "$DATA_TRY" ] || return 0
    DATA_TRY=$((NOW + 15))
    case "$(data_state)" in
        "$DATA_OFF activated") say "mobile data is back"; DATA_OFF=""; rm -f "$DATA_NOTE"; return ;;
        "$DATA_OFF "*) return ;;
    esac
    # Its first try also gives the connection back to NetworkManager, which then goes on by itself.
    if [ "$DATA_TRIES" -ge 20 ]; then say "mobile data did not come back; NetworkManager goes on"; DATA_OFF=""; rm -f "$DATA_NOTE"; return; fi
    DATA_TRIES=$((DATA_TRIES + 1))
    timeout 10 nmcli --wait 0 connection up uuid "$DATA_OFF" > /dev/null 2>&1 || true
}

# IMS (calls and messages over LTE) in the modem, by QMI: service 0x12, "Get" 0x90 and "Set IMS Services
# Enabled Setting" 0x8f, as libqmi's qmi-service-ims.json has them; its qmicli can only read them.
# Android has programs that serve the modem's IMS, here nobody does (docs/POWER.md).
IMS_NOTE="$RUN/ims-was-on"; IMS_OFF=0; IMS_TRY=0; IMS_TRIES=0
ims() {  # on|off; fails if the modem refuses, 3: it was that way already
    timeout 20 python3 -I - "$1" "$MODEM_NODE" << 'PY'
import socket, struct, sys
want, node = sys.argv[1] == "on", int(sys.argv[2])
s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
s.settimeout(5)
s.sendto(struct.pack("<5I", 10, 0x12, 0, 0, 0), (s.getsockname()[0], 0xfffffffe))   # QRTR_TYPE_NEW_LOOKUP
port = None
while True:
    data, _ = s.recvfrom(4096)
    kind, _, _, at, number = struct.unpack("<5I", data[:20])
    if kind == 4 and at == node and number:          # QRTR_TYPE_NEW_SERVER
        port = number if port is None else port
    elif kind == 4 and not at and not number:        # the end of the list
        break
if port is None:
    sys.exit("the modem has no IMS service")
def ask(txn, message, tlvs=b""):
    s.sendto(struct.pack("<BHHH", 0, txn, message, len(tlvs)) + tlvs, (node, port))
    while True:
        data, source = s.recvfrom(4096)
        if source != (node, port) or struct.unpack("<BHH", data[:5]) != (2, txn, message):
            continue                                 # an indication
        out, i = {}, 7
        while i + 3 <= len(data):
            kind, size = struct.unpack_from("<BH", data, i)
            out[kind] = data[i + 3:i + 3 + size]
            i += 3 + size
        result, error = struct.unpack("<HH", out[2])
        if result:
            sys.exit(f"QMI error {error}")
        return out
now = ask(1, 0x90).get(0x19)                         # IMS Registration Service Enabled
if not now:
    sys.exit("the modem does not say whether IMS is on")
if bool(now[0]) == want:
    sys.exit(3)
ask(2, 0x8f, struct.pack("<BHB", 0x18, 1, want))     # IMS Service Enabled
if bool(ask(3, 0x90).get(0x19, now)[0]) != want:
    sys.exit("the modem kept it as it was")
PY
}
ims_follow() {  # the modem as the profile wants it; it may still be starting
    if [ "$MODEM_IMS" = off ]; then [ "$IMS_OFF" = 0 ] || return 0; else [ -e "$IMS_NOTE" ] || return 0; fi
    [ "$NOW" -ge "$IMS_TRY" ] && [ "$IMS_TRIES" -lt 10 ] || return 0
    IMS_TRY=$((NOW + 60)); IMS_TRIES=$((IMS_TRIES + 1))
    if [ "$MODEM_IMS" != off ]; then ims_back; return; fi
    local out rc old=0
    [ ! -e "$IMS_NOTE" ] || old=1
    : > "$IMS_NOTE"   # before the change: a killed daemon must not forget it
    out="$(ims off 2>&1)"; rc=$?
    case "$rc" in
        0) IMS_OFF=1; say "IMS in the modem: off" ;;
        3) IMS_OFF=1; [ "$old" = 1 ] || rm -f "$IMS_NOTE"; say "IMS in the modem: off already" ;;
        *) say "IMS in the modem: ${out##*$'\n'}" ;;
    esac
}
ims_back() {  # on again, only if it was us who switched it off
    [ -e "$IMS_NOTE" ] || return 0
    ims on > /dev/null 2>&1
    case $? in 0|3) rm -f "$IMS_NOTE"; IMS_OFF=0; say "IMS in the modem: on again" ;; *) say "IMS in the modem: could not switch it on again; a restart of the phone does"; return 1 ;; esac
}
# Calls over the old network only ("CS only"): the modem stays on LTE and sleeps as under
# Android (docs/POWER.md). The note holds what it had before.
VOICE_NOTE="$RUN/voice-was"; VOICE_DONE=0; VOICE_TRY=0; VOICE_TRIES=0
voice_follow() {  # the modem as the profile wants it; it may still be starting
    if [ "$MODEM_VOICE" = cs ]; then [ "$VOICE_DONE" = 0 ] || return 0; else [ -e "$VOICE_NOTE" ] || return 0; fi
    [ "$NOW" -ge "$VOICE_TRY" ] && [ "$VOICE_TRIES" -lt 10 ] || return 0
    if phone_call; then VOICE_TRY=$((NOW + 60)); return; fi   # not under a call
    VOICE_TRY=$((NOW + 60)); VOICE_TRIES=$((VOICE_TRIES + 1))
    if [ "$MODEM_VOICE" != cs ]; then voice_back; return; fi
    local old out
    old="$(nas_pref voice 2>&1)" || { say "calls in the modem: ${old##*$'\n'}"; return; }
    [ "$old" != 0 ] || { VOICE_DONE=1; say "calls in the modem: not over LTE already"; return; }
    [ -e "$VOICE_NOTE" ] || echo "$old" > "$VOICE_NOTE"   # before the change: a killed daemon must not forget it
    if out="$(nas_pref voice 0 2>&1)"; then VOICE_DONE=1; say "calls in the modem: not over LTE"; else say "calls in the modem: ${out##*$'\n'}"; fi
}
voice_back() {  # only what we changed
    [ -e "$VOICE_NOTE" ] && rd "$VOICE_NOTE" || return 0
    if phone_call; then say "calls in the modem: a call is on, so they stay as they are"; return 1; fi   # the note is for the next start
    if nas_pref voice "$V" > /dev/null 2>&1; then rm -f "$VOICE_NOTE"; VOICE_DONE=0; say "calls in the modem: as before"
    else say "calls in the modem: could not set them back; a restart of the phone does"; return 1; fi
}
wifi_stay() {  # Wi-Fi keeps its connection asleep. Without a wake trigger the kernel leaves the
    # network on the way to sleep, and the driver's wake locks for that call the sleep off.
    # The driver only looks at whether there is a trigger. Set before each sleep: a restart of the driver forgets it.
    [ -n "$WIFI" ] && command -v iw > /dev/null && rd "$SYS/class/net/$WIFI/phy80211/name" && [ -n "$V" ] || return 1
    timeout 10 iw phy "$V" wowlan enable any 2>/dev/null || timeout 10 iw phy "$V" wowlan enable magic-packet 2>/dev/null
}

# suspend_wifi: sleep that a magic packet ends, also with a cable in (docs/POWER.md).
# Without a connection nothing but the power key would wake it: then as before.
wifi_wake() {
    [ "$SUSPEND_WIFI" = on ] && [ -n "$WIFI" ] && command -v iw > /dev/null &&
        rd "$SYS/class/net/$WIFI/operstate" && [ "$V" = up ] &&
        rd "$SYS/class/net/$WIFI/phy80211/name" && [ -n "$V" ]
}
usb_host() {  # something is plugged into the phone: taking the port away would drop it
    local r
    for r in "$SYS"/class/usb_role/*/role; do rd "$r" && [ "$V" = host ] && return 0; done
    return 1
}

usb_pc() {  # a PC talks to the phone over USB
    local f
    for f in "$SYS"/class/udc/*/state; do rd "$f" && [ "$V" = configured ] && return 0; done
    return 1
}
inhibited() {
    [ -d /run/systemd/system ] && command -v systemd-inhibit > /dev/null &&
        systemd-inhibit --list --no-legend --no-pager 2>/dev/null | awk '/sleep/ && $NF == "block" { f = 1 } END { exit !f }'
}

# Playing or recording, by the sound card or PipeWire (Bluetooth has no card).
# The one rule: while this holds, nothing is suspended, frozen, stopped or unloaded.
# It counts for a minute more: a gap between two songs would freeze the player.
SOUND_AT=""
sound() {
    local s on=0
    if grep -qs RUNNING "$PROC"/asound/card*/pcm*/sub*/status; then on=1
    elif command -v pactl > /dev/null; then
        for s in "$USERS"/*/pulse/native; do
            [ -e "$s" ] || continue
            if { PULSE_SERVER="unix:$s" timeout 3 pactl list short sinks; PULSE_SERVER="unix:$s" timeout 3 pactl list short sources; } 2>/dev/null |
                grep -q RUNNING; then on=1; break; fi
        done
    fi
    [ "$on" = 0 ] || SOUND_AT=$NOW
    [ -n "$SOUND_AT" ] && [ $((NOW - SOUND_AT)) -lt 60 ]
}
phone_call() {  # ringing counts
    command -v mmcli > /dev/null &&
        timeout 5 mmcli -m any --voice-list-calls 2>/dev/null | grep '/Call/' | grep -qv terminated
}
in_use() {  # a dark screen, but somebody needs the apps: why, in $WHY
    if inhibited; then WHY="a program holds a sleep inhibitor"
    elif phone_call; then WHY="a phone call"
    elif sound; then WHY="sound is playing or recorded"
    else WHY=""; return 1; fi
}

# Partial sleep: apps stop, everything that serves them or wakes the phone runs on
# (compositor, shell, power key, network, modem, SSH, Android's system_server and HALs).
# Frozen: programs started in their own scope (eidolon-app) and the units of background.slice.
# Not Android's apps: frozen, their push connections die and no notification comes. Not the slice itself: systemd --user hangs for good starting
# a unit into a frozen one, and the desktop could not start again. What in_use finds keeps them running.
# shortcut: apps the shell starts inside the compositor's unit keep running.
FROZEN=() ASLEEP="$APPS/asleep" LOOK="$APPS/look"
# Behind a lock screen that lights up nobody can use an app, so they sleep on until it is opened.
# The shell says that it covers them: its PID in this file. To let them run it empties the file
# first and calls "thaw" second. No file, or a shell that died: light alone wakes them.
covered() {
    local f
    for f in "$USERS"/*/eidolon-apps-covered; do
        [ -f "$f" ] && rd "$f" && int "$V" && [ "$V" -gt 0 ] && [ -d "$PROC/$V" ] && return 0
    done
    return 1
}
# A download holds its unfinished file open: that program goes on.
downloading() {  # CGROUP
    local p
    while read -r p; do
        ls -l "$PROC/$p/fd" 2>/dev/null | grep -qE '\.(part|crdownload)$' && return 0
    done 2>/dev/null < "$1/cgroup.procs"
    return 1
}
like() {  # NAME GLOB...
    local n="$1" k; shift
    for k in "$@"; do
        # shellcheck disable=SC2053
        [[ $n == $k ]] && return 0
    done
    return 1
}
kept() { like "${1##*/}" "${PARTIAL_KEEP[@]}"; }  # CGROUP: partial_keep names it
partial_in() {
    local g WHY u="$SYS/fs/cgroup/user.slice/user-*.slice/user@*.service"
    if in_use; then partial_out; return; fi
    for g in $u/background.slice/*.service $u/background.slice/*.scope $u/app.slice/*.scope; do
        rd "$g/cgroup.freeze" && [ "$V" = 0 ] && ! kept "$g" && ! downloading "$g" || continue
        # Noted first: "thaw" goes by this list, and so does a daemon that follows a killed one.
        FROZEN+=("$g/cgroup.freeze"); echo "$g/cgroup.freeze" >> "$ASLEEP"
        put "$g/cgroup.freeze" 1
    done
    # Opened while this was at work: "thaw" may have come before the last of them.
    dark || covered || partial_out
}
partial_out() {
    local f
    [ "${#FROZEN[@]}" -gt 0 ] || return 0
    for f in "${FROZEN[@]}"; do [ ! -e "$f" ] || put "$f" 0; done
    FROZEN=(); rm -f "$ASLEEP"
}
thaw() {  # not root: systemd gives the user the scopes and services of their own
    local f
    { while IFS= read -r f; do [ ! -w "$f" ] || echo 0 > "$f"; done < "$ASLEEP"; } 2>/dev/null
    # The daemon looks now, for all the rest that waited for the unlock. Nobody reads: a second at most.
    [ ! -p "$LOOK" ] || timeout 1 sh -c 'echo look > "$1"' sh "$LOOK" 2>/dev/null || true
}

# What a sleep changes, put back by undo_sleep (also when the daemon is stopped).
UNDO=()
undo_sleep() {
    local i n
    for ((i = ${#UNDO[@]} - 1; i >= 0; i--)); do
        for n in 1 2 3 4 5; do eval "${UNDO[$i]}" && break; sleep 1; done
    done
    UNDO=()
}
change() {  # FILE OLD NEW: write NEW now, OLD on the way back (noted first: a stop may come in between)
    UNDO+=("put $(printf '%q %q' "$1" "$2")")
    put "$1" "$3" || { unset 'UNDO[-1]'; return 1; }
}

# The filter in the Wi-Fi chip (eidolon-apf), only for the sleep: fewer frames wake the
# phone. No sleep depends on it: without the tool, the chip's support or an address,
# the phone sleeps as it does without a filter.
FILTER="$RUN/wifi-filter" FILTER_FAILS=0
filter_on() {
    [ "$WIFI_FILTER" = on ] && command -v eidolon-apf > /dev/null || return 0
    # IPv6 is off for the sleep (below): a server whose connection it cut sends again and
    # again, and nobody here can answer (YouTube, every 4 to 25 s, 2026-12-28).
    local a=(--no-ipv6) p out
    [ "$SUSPEND_PUSH" != on ] || for p in "${PUSH_FROM[@]}"; do a+=(--tcp-from "$p"); done
    echo "$WIFI" > "$FILTER"   # first: a daemon that dies here still finds it
    if out="$(timeout 10 eidolon-apf --interface "$WIFI" "${a[@]}" on 2>&1)"; then
        FILTER_FAILS=0; UNDO+=("filter_off"); return 0
    fi
    # Half loaded is possible; an "off" that fails too found nothing to remove.
    timeout 10 eidolon-apf --interface "$WIFI" off > /dev/null 2>&1
    rm -f "$FILTER"
    out="${out##*$'\n'}"
    [ "$out" = "${FILTER_SAID:-}" ] || say "no Wi-Fi filter for this sleep: $out"
    FILTER_SAID="$out"
}
filter_off() {  # the daemon calls it again while the file is there
    local w="" n
    rd "$FILTER" && [ -n "$V" ] || return 0
    w="$V"
    # The driver takes a filter only while it is connected.
    rd "$SYS/class/net/$w/operstate" && [ "$V" = up ] || return 0
    n="$(timeout 10 eidolon-apf --interface "$w" count 2>/dev/null)" && say "Wi-Fi filter: $n"
    if timeout 10 eidolon-apf --interface "$w" off > /dev/null 2>&1; then FILTER_FAILS=0; rm -f "$FILTER"; return 0; fi
    FILTER_FAILS=$((FILTER_FAILS + 1))
    [ "$FILTER_FAILS" -lt 5 ] || { say "the Wi-Fi filter does not come out: eidolon-apf off"; FILTER_FAILS=0; rm -f "$FILTER"; }
    return 0
}

# What a sleep needs, until undo_sleep.
nas_pref() {  # voice|usage [VALUE]: the modem's own preference; prints it, or sets it (the modem keeps it in its storage, a copy in RAM here)
    timeout 20 python3 -I - "$MODEM_NODE" "$@" << 'PY'
import socket, struct, sys, time
node, name = int(sys.argv[1]), sys.argv[2]
# NAS "System Selection Preference" as libqmi documents it: the TLV to set and the one that is read
put, got = {"voice": (0x23, 0x20), "usage": (0x21, 0x1f)}[name]
s = socket.socket(socket.AF_QIPCRTR, socket.SOCK_DGRAM)
s.settimeout(5)
s.sendto(struct.pack("<5I", 10, 3, 0, 0, 0), (s.getsockname()[0], 0xfffffffe))   # QRTR_TYPE_NEW_LOOKUP of NAS
port = None
while True:
    data, _ = s.recvfrom(4096)
    kind, _, _, at, number = struct.unpack("<5I", data[:20])
    if kind == 4 and at == node and number:          # QRTR_TYPE_NEW_SERVER
        port = number if port is None else port
    elif kind == 4 and not at and not number:        # the end of the list
        break
if port is None:
    sys.exit("the modem has no network service")
def ask(txn, message, tlvs=b""):
    s.sendto(struct.pack("<BHHH", 0, txn, message, len(tlvs)) + tlvs, (node, port))
    while True:
        data, source = s.recvfrom(4096)
        if source != (node, port) or struct.unpack("<BHH", data[:5]) != (2, txn, message):
            continue                                 # an indication
        out, i = {}, 7
        while i + 3 <= len(data):
            kind, size = struct.unpack_from("<BH", data, i)
            out[kind] = data[i + 3:i + 3 + size]
            i += 3 + size
        result, error = struct.unpack("<HH", out[2])
        if result:
            sys.exit(f"QMI error {error}")
        return out
def read(txn):
    value = ask(txn, 0x34).get(got)
    if not value:
        sys.exit("the modem does not say")
    return struct.unpack("<I", value)[0]
now = read(1)
if len(sys.argv) == 3:
    print(now)
else:
    want = int(sys.argv[3])
    ask(2, 0x33, struct.pack("<BHI", put, 4, want))   # no "change duration": with "power cycle" this modem kept the old value
    # the modem answers before it has changed: ask again for up to 10 s
    for txn in range(3, 23):
        if read(txn) == want:
            break
        time.sleep(0.5)
    else:
        sys.exit("the modem kept it as it was")
PY
}
sleep_prepare() {
    local f v mem v6="$PROC/sys/net/ipv6/conf/$WIFI/disable_ipv6"
    # One state for every sleep, the one Android uses on this chip: the modem and the Wi-Fi
    # chip are known to wake the phone from s2idle, and Wi-Fi is known not to from deep.
    if rd "$SYS/power/mem_sleep"; then
        mem="${V#*[}"; mem="${mem%%]*}"
        [ "$mem" = "$SUSPEND_STATE" ] || change "$SYS/power/mem_sleep" "$mem" "$SUSPEND_STATE"
    fi
    wifi_wake || { wifi_stay || true; return 0; }
    # suspend_push: TCP for this phone wakes it too, a push or a server that wants an
    # answer. Off by default: every chatty connection wakes it then.
    # The pattern is an Ethernet frame for our MAC with IPv4 and TCP; broadcasts do not match.
    local push=()
    if [ "$SUSPEND_PUSH" = on ] && rd "$SYS/class/net/$WIFI/address" && [ -n "$V" ]; then push=(patterns "$V:-:-:-:-:-:-:08:00:-:-:-:-:-:-:-:-:-:06"); fi
    rd "$SYS/class/net/$WIFI/phy80211/name"
    if ! timeout 10 iw phy "$V" wowlan enable magic-packet "${push[@]}" 2>/dev/null &&
        ! timeout 10 iw phy "$V" wowlan enable magic-packet 2>/dev/null; then
        say "no wake by Wi-Fi: not sleeping"; return 1
    fi
    filter_on
    # USB: as a PC's device the controller refuses to suspend (dwc3, -16). The
    # gadget goes first and comes back last.
    for f in "$SYS"/kernel/config/usb_gadget/*/UDC; do
        rd "$f" && [ -n "$V" ] || continue
        v="$V"; change "$f" "$v" ""
    done
    for f in "$SYS"/class/usb_role/*/role; do
        rd "$f" && [ "$V" = device ] && change "$f" device none
    done
    # Multicast of the network (mDNS, IPv6) woke it every few seconds. With the filter too:
    # that it drops all of it is not shown, by the driver's source or on the phone.
    rd "$v6" && [ "$V" = 0 ] && change "$v6" 0 1
    if rd "$SYS/class/net/$WIFI/flags" && (((V & 0x1000) != 0)) && command -v ip > /dev/null; then
        timeout 10 ip link set "$WIFI" multicast off && UNDO+=("ip link set $(printf %q "$WIFI") multicast on")
    fi
    return 0
}

# What woke the phone, in $REASON, and for how many seconds it stays up, in $STAY
# (docs/POWER.md, "After a wakeup"). QUICK: it may sleep on just as it is.
# The kernel's last_resume_reason names an interrupt only if its driver armed it as a wake
# source. The modem's and the Wi-Fi chip's are not, so those two are read from its log.
because() {  # WHAT SECONDS [quick]
    REASON="${REASON:+$REASON, }$1"
    [ "$2" -le "$STAY" ] || STAY=$2
    [ "${3:-}" = quick ] || QUICK=0
}
woke() {
    local irqs log kind a b n
    for n in 1 2 3; do
        irqs=""; { irqs="$(< "$SYS/kernel/wakeup_reasons/last_resume_reason")"; } 2>/dev/null
        # "modem NODE SERVICE", "wifi REASON" and "link CHANNEL", each at most once.
        log="$(dmesg 2>/dev/null | tail -n 3000 | awk '
            /PM: suspend entry/ { m = w = l = "" }
            m == "" && match($0, /qrtr_print_wakeup_reason: src\[0x[0-9a-f]+:/) {
                m = substr($0, RSTART, RLENGTH); sub(/.*0x/, "", m); sub(/:$/, "", m)
                v = $0; sub(/.*service\[0x/, "", v); sub(/\].*/, "", v); m = "modem " m " " v }
            /[^-]WLAN triggered wakeup: / { w = $0; sub(/.*WLAN triggered wakeup: /, "", w); sub(/ .*/, "", w); w = "wifi " w }
            w == "" && /wake interrupt received on irq/ { w = "wifi ?" }
            l == "" && /: wakeup packet/ { l = $0; sub(/\[[-0-9]+:[-0-9]+\] [a-z_]+: wakeup packet.*/, "", l); sub(/.*[] ]/, "", l); l = "link " l }
            END { if (m) print m; if (w) print w; if (l) print l }')"
        [ -z "$irqs$log" ] || break
        sleep 0.3   # the drivers log theirs while they wake
    done
    REASON=""; STAY=0; QUICK=1
    while read -r a b; do
        if [ -z "$b" ]; then continue
        elif like "$b" "${WAKE_KEY[@]}"; then because "power key" 10
        elif like "$b" "${WAKE_ALARM[@]}"; then because "alarm" 10
        elif like "$b" "${WAKE_DATA[@]}"; then because "mobile data" "$WAKE_STAY"
        elif like "$b" "${WAKE_WIFI[@]}"; then [[ $log == *"wifi "* ]] || because "Wi-Fi" "$WAKE_STAY"
        elif [ "$a" = "-1" ] || [ "$a" = "Abort:" ]; then because "$b" "$WAKE_STAY"
        else because "$b" "$WAKE_STRAY"; fi
    done <<< "$irqs"
    while read -r kind a b; do
        case "$kind" in
            modem)
                if [ $((16#$a)) != "$MODEM_NODE" ]; then because "coprocessor $((16#$a))" "$WAKE_STRAY"
                else case "$b" in   # numbers of QMI services
                    9) because "modem: call" "$WAKE_STAY" ;;
                    5) because "modem: SMS" "$WAKE_STAY" ;;
                    3) because "modem: network report" "$WAKE_STRAY" quick ;;
                    ffffffff) because "modem" "$WAKE_STAY" ;;
                    *) because "modem: service 0x$b" "$WAKE_STAY" ;;
                esac; fi ;;
            wifi)
                case "$a" in
                    RECV_MAGIC_PATTERN) because "Wi-Fi: magic packet" "$WAKE_STAY" ;;
                    PATTERN_MATCH_FOUND|PACKET_FILTER_MATCH|BPF_ALLOW|RA_MATCH)
                        if [ "$SUSPEND_PUSH" = on ]; then because "Wi-Fi: $a" "$WAKE_STAY"
                        else because "Wi-Fi: $a" "$WAKE_STRAY" quick; fi ;;
                    '?') because "Wi-Fi" "$WAKE_STAY" ;;
                    *) because "Wi-Fi: $a" "$WAKE_STAY" ;;   # the network was lost, a key is due
                esac ;;
            link) because "$a" "$WAKE_STRAY" ;;
        esac
    done <<< "$log"
    [ -n "$REASON" ] || because "unknown" "$WAKE_STAY"
}
modem_packets() {  # how often a packet from a coprocessor held the phone awake, in $PACKED
    local i; PACKED=0
    for i in "$SYS"/class/wakeup/*; do
        rd "$i/name" && [ "$V" = qrtr_ws ] && rd "$i/event_count" && int "$V" && PACKED=$((PACKED + V))
    done
    return 0
}
ssh_session() {  # port 22 (0016) on this side, established (01) or about to be (03)
    awk '$2 ~ /:0016$/ && $4 ~ /^0[13]$/ { found = 1 } END { exit !found }' "$PROC/net/tcp" "$PROC/net/tcp6" 2>/dev/null
}
# The command of "eidolon-power alarm" is at work. After 10 minutes it no longer counts.
ALARM="" ALARM_AT=0
alarm_runs() {
    local g
    for g in "$SYS"/fs/cgroup/system.slice/eidolon-alarm-*.service "$SYS"/fs/cgroup/user.slice/user-*.slice/user@*.service/app.slice/eidolon-alarm-*.service; do
        [ -e "$g/cgroup.procs" ] || continue
        [ "$g" = "$ALARM" ] || { ALARM="$g"; ALARM_AT=$NOW; }
        [ $((NOW - ALARM_AT)) -ge 600 ] || return 0
    done
    return 1
}

awake_reason() {  # why the phone must not sleep now, in $WHY; fails if nothing speaks against it
    WHY=""
    if wifi_wake; then
        if usb_host; then WHY="a USB device is attached"; return 0; fi
        # The sleep takes the USB gadget away: partial sleep only.
        if [ "$PARTIAL_AFTER" -gt 0 ] && usb_pc; then WHY="a PC on USB"; return 0; fi
    elif external; then WHY="external power"; return 0; fi
    if [ -e "$PACMAN_LOCK" ]; then WHY="pacman is running"; return 0; fi
    if ssh_session; then WHY="an SSH session"; return 0; fi
    if alarm_runs; then WHY="an alarm's command is running"; return 0; fi
    in_use
}

# The journal: a line for each try to sleep, in RAM. Tabs between, "-" for what cannot be read:
# clock, uptime the screen went dark at, uptime before and after (1/100 s), asleep meanwhile
# (ticks: modem, chip, cx), charge counter before and after, reason, how often the modem slept.
debugfs() { [ -d "$STATS" ] || [ "$STATS" = "$SYS/kernel/debug/none" ] || mount -t debugfs debugfs "$SYS/kernel/debug" 2>/dev/null; }
ticks() {  # FILE in $STATS: how long that part has slept since the start of the phone, in $V, and how often, in $N
    local l; V="-"; N="-"
    [ -n "$1" ] || return 0
    while IFS= read -r l; do case "$l" in
        "Accumulated Duration: "*) V="${l##* }"; int "$V" || V="-" ;;
        "Count: "*) N="${l##* }"; int "$N" || N="-" ;;
    esac; done 2>/dev/null < "$STATS/$1"
    return 0
}
counters() {  # now, in $COUNT: uptime, modem, chip, cx, charge, and how often the modem slept
    local up m c x n N
    rd "$PROC/uptime"; up="${V%% *}"; up="${up/./}"; int "$up" || up=0
    ticks "$STATS_MODEM"; m=$V; n=$N; ticks "$STATS_CHIP"; c=$V; ticks "$STATS_CX"; x=$V
    if ! battery || ! rd "$B/charge_counter" || ! int "$V"; then V="-"; fi
    COUNT="$up $m $c $x $V $n"
}
since() { if [ "$1" = - ] || [ "$2" = - ]; then V="-"; else V=$(($2 - $1)); fi; }  # BEFORE AFTER
JOURNAL="$RUN/sleep.log"
journal() {  # BEFORE AFTER REASON
    local out i; local -a a b
    read -ra a <<< "$1"; read -ra b <<< "$2"
    printf -v out '%(%s)T\t%s\t%s\t%s' -1 "$DARK_AT" "${a[0]}" "${b[0]}"
    for i in 1 2 3; do since "${a[$i]}" "${b[$i]}"; out+=$'\t'$V; done
    since "${a[5]:--}" "${b[5]:--}"
    printf '%s\t%s\t%s\t%s\t%s\n' "$out" "${a[4]}" "${b[4]}" "$3" "$V" >> "$JOURNAL"
}
journal_trim() {  # a night of stray wakeups is about 5000 lines, 500 kB
    [ -e "$JOURNAL" ] && [ "$(wc -l < "$JOURNAL")" -gt 12000 ] || return 0
    tail -n 8000 "$JOURNAL" > "$JOURNAL.new" && mv "$JOURNAL.new" "$JOURNAL"
}

# Asleep until something needs the phone. How long it has to stay up then is in $STAY.
# Always by /sys/power/state. Not "systemctl suspend": ModemManager answers logind's signal by
# removing the modem until the wake, so nobody is left to tell of the call that woke the phone.
# It also returns before the sleep, and what sleep_prepare did must hold until the wake.
sleep_now() {
    local tries=0 strays=0 wait=2 before cable=0 count
    say "suspend"
    STAY=30; REASON=""
    sleep_prepare || { undo_sleep; return; }
    debugfs; journal_trim
    ! external || cable=1
    while :; do
        modem_packets; before=$PACKED
        # The light, a call or a message was faster.
        hold "$wait" && dark || break
        if [ "$strays" -gt 0 ]; then
            uptime_s
            ! awake_reason || break
            [ -z "$DATA_OFF" ] || wifi_up || break   # mobile data is needed again
            if external; then [ "$cable" = 1 ] || break; else [ "$cable" = 0 ] || break; fi
        fi
        modem_packets
        # No wakeup_count: a cable holds a wake lock ("wired wakelock"), and reading the count waits for it.
        # A packet on the way in calls the sleep off; a few seconds later it goes through.
        counters; count=$COUNT
        if [ "$PACKED" = "$before" ] && { echo mem > "$SYS/power/state"; } 2>/dev/null; then
            counters; set -- "$COUNT"
            woke
            journal "$count" "$1" "$REASON"
            tries=0; strays=$((strays + 1))
            # Nobody wants the phone: on with the sleep, all it needs is still in place.
            [ "$QUICK" = 1 ] && [ "$STAY" -le "$WAKE_STRAY" ] && [ "$strays" -lt 20 ] || break
            say "woken: $REASON"
            wait=$WAKE_STRAY
        else
            tries=$((tries + 1)); wait=2
            if [ "$PACKED" != "$before" ]; then say "a packet of the modem came first"
            else say "the kernel did not suspend"; counters; journal "$count" "$COUNT" "refused"; fi
            [ "$tries" -lt 5 ] || { STAY=30; REASON=""; break; }
        fi
    done
    undo_sleep
    say "awake${REASON:+: $REASON}"
}

# Waiting: a change of a backlight ends it at once (the limit must be gone when the
# screen comes on), and so does a call or a message, without looking every second.
EV=""; EVPID=""; HEARD=0
watch_events() {
    [ "${EIDOLON_POWER_NO_UDEV:-0}" != 1 ] && command -v udevadm > /dev/null || return 0
    rm -f "$LOOK"; mkfifo -m 0622 "$LOOK" 2>/dev/null || true
    exec {EV}< <(
        u="" g="" t=""
        trap 'kill $u $g $t 2>/dev/null' EXIT; trap 'exit 0' TERM
        # Opened for writing too: no end when a writer goes.
        if [ -p "$LOOK" ]; then cat 0<> "$LOOK" & t=$!; fi
        if command -v gdbus > /dev/null; then
            gdbus monitor --system --dest org.freedesktop.ModemManager1 2>/dev/null \
                > >(exec grep --line-buffered -E 'Modem\.(Voice\.CallAdded|Messaging\.Added) ') & g=$!
        fi
        udevadm monitor --kernel --subsystem-match=backlight 2>/dev/null & u=$!
        wait "$u")
    EVPID=$!
}
heard() { case "$1" in *Modem.Voice.CallAdded*|*Modem.Messaging.Added*) HEARD=1 ;; esac; }  # LINE
hold() {  # SECONDS; fails at once if an event comes
    local l
    if [ -n "$EV" ]; then
        if IFS= read -r -t "$1" -u "$EV" l; then heard "$l"; return 1
        elif [ $? -gt 128 ]; then return 0; fi
    fi
    sleep "$1"
}
# The loop below may nap for many seconds: a cable is reported as it happens. "online" lags
# behind the event, so look for a few seconds after each one.
PWPID=""
watch_power() {
    [ "${EIDOLON_POWER_NO_UDEV:-0}" != 1 ] && command -v udevadm > /dev/null || return 0
    while IFS= read -r _; do
        for _ in 1 2 3 4 5 6 7 8 9 10 11 12; do sleep 0.5; replug; done
        while IFS= read -r -t 0.01 _; do :; done   # replug's own events among them
    done < <(exec udevadm monitor --kernel --subsystem-match=power_supply 2>/dev/null) &
    PWPID=$!
}
nap() {  # SECONDS
    local i=0 l
    if [ -n "${EIDOLON_POWER_TICK:-}" ]; then sleep "$EIDOLON_POWER_TICK"; return; fi   # tests
    if [ -n "$EV" ]; then
        local left=$1 step rc
        while :; do
            # While Wi-Fi saves power, a download is not to wait for the end of the nap.
            step=$left; [ "$WATCH" = 0 ] || [ "$step" -le "$WIFI_LOOK" ] || step=$WIFI_LOOK
            if IFS= read -r -t "$step" -u "$EV" l; then
                heard "$l"
                # A slider sends many: take what is there already.
                while [ "$i" -lt 200 ] && IFS= read -r -t 0.01 -u "$EV" l; do heard "$l"; i=$((i + 1)); done
                return 0
            else rc=$?; fi
            [ "$rc" -gt 128 ] || break
            left=$((left - step)); [ "$left" -gt 0 ] || return 0
            uptime_s
            if wifi_busy; then WATCH=0; FULL_TO=$((NOW + WIFI_FULL)); wifi_save off; fi
        done
        say "no backlight events; looking every 3 s"
        exec {EV}<&-; EV=""
    fi
    [ "$1" -le 3 ] || set -- 3
    sleep "$1"
}

android_window() { pgrep -f '(^|/)eidolon-android-window( |$)' > /dev/null; }
android_frozen() { [ -e "${APPS_UP%/*}/frozen" ]; }
# Android's own power saving (Doze) starts only once it knows the screen is off.
# Asked once at each change: an Android that was still booting then stays lit.
ATOLD=0 SPID=""
android_screen() {  # $1: nobody sees Android, the screen is dark or locked
    [ "$1" != "$ATOLD" ] && ! android_frozen || return 0
    [ -z "$SPID" ] || ! kill -0 "$SPID" 2>/dev/null || return 0   # one at a time, in order
    ATOLD=$1
    local to=on
    [ "$1" = 0 ] || to=off
    { timeout 30 "$ANDROID" screen "$to" > /dev/null 2>&1; } &
    SPID=$!
}
# Is an Android window on a workspace somebody looks at?
android_shown() {
    android_window || return 1
    local d out
    for d in "$USERS"/*; do
        [ -d "$d/hypr" ] || continue
        out="$(for q in monitors clients; do XDG_RUNTIME_DIR="$d" timeout 3 hyprctl --instance 0 "$q"; done 2>/dev/null)"
        [[ $out == *"active workspace:"* ]] || return 0   # no answer: keep it awake
        awk '/(active|special) workspace:/ { on[$3] = 1 }
            $1 == "workspace:" { w = $2 }
            $1 == "class:" && $2 ~ /^eidolon-android-/ && (w in on) { f = 1 }
            END { exit !f }' <<< "$out" && return 0
    done
    return 1
}
# Data for a sleeping Android (a push, or a server that wants an answer), seen
# by the counting rule eidolon-android-mini sets for its network.
PACKETS=""
pushed() {
    local n r=1
    n="$(iptables-legacy -w 2 -t mangle -L FORWARD -vnx 2>/dev/null | awk '/eidolon0/ && /length 80:/ { print $1; exit }')"
    [ -z "$n" ] || [ -z "$PACKETS" ] || [ "$n" = "$PACKETS" ] || r=0
    PACKETS=$n
    return $r
}
# The small Android sleeps when nobody can see it: the screen is dark or none of
# its windows is on screen, for ANDROID_AFTER seconds (0: never). Sound, the
# microphone and Bluetooth run on. Data from the network wakes it for a few
# seconds. $1: the screen is dark or locked.
android_sleep() {
    if [ "$ANDROID_AFTER" = 0 ] || { [ "$1" = 0 ] && android_shown; } || sound; then
        AIDLE=""
        ! android_frozen || { timeout 30 "$ANDROID" thaw > /dev/null 2>&1 && say "Android awake"; }
        return 0
    fi
    if pushed && android_frozen; then
        timeout 30 "$ANDROID" thaw > /dev/null 2>&1 && say "Android awake for the network"
        AIDLE=$((NOW - ANDROID_AFTER + 8))
        return 0
    fi
    [ -n "$AIDLE" ] || AIDLE=$NOW
    [ $((NOW - AIDLE)) -ge "$ANDROID_AFTER" ] && ! android_frozen || return 0
    # Its first sleep takes half a minute: not in the way of the limits.
    [ -z "$APID" ] || ! kill -0 "$APID" 2>/dev/null || return 0
    # It refuses while still booting or at work (exec, install): again next time.
    { timeout 90 "$ANDROID" freeze > /dev/null 2>&1 && say "Android asleep"; } &
    APID=$!
}

# Android's apps leave RAM after ANDROID_UNLOAD seconds (0: never) without their
# window. Its drivers and sound server stay, so Bluetooth and sound do not hold it.
# A dark screen alone keeps it: the app in the window would be lost.
android_unload() {
    local V=""
    # pgrep costs 20 ms of the phone: every 30 s of the default 600 is enough.
    [ $((NOW - UCHECK)) -ge $((ANDROID_UNLOAD / 20)) ] || return 0
    UCHECK=$NOW
    if [ "$ANDROID_UNLOAD" = 0 ] || android_window || [ ! -e "$APPS_UP" ] || sound; then
        UIDLE=""
        return 0
    fi
    [ -n "$UIDLE" ] || UIDLE=$NOW
    [ $((NOW - UIDLE)) -ge "$ANDROID_UNLOAD" ] || return 0
    UIDLE=""   # refused (apps in RAM, still booting): asked again after as long
    [ -z "$UPID" ] || ! kill -0 "$UPID" 2>/dev/null || return 0
    { timeout 120 "$ANDROID" unload > /dev/null 2>&1 && say "Android's apps unloaded"; } &
    UPID=$!
}

# Compressed swap in RAM: the live root is RAM too, and with Android's framework on top the
# kernel killed the shell, and the session with it (2026-12-26).
zram() {
    local z="$SYS/block/zram0" kb
    [ -e "$z" ] || modprobe zram 2>/dev/null
    [ -e "$z/disksize" ] && [ "$(cat "$z/disksize")" = 0 ] || return 0
    kb="$(awk '/^MemTotal:/ { print int($2 / 2) }' /proc/meminfo)"
    echo zstd > "$z/comp_algorithm" 2>/dev/null
    echo "${kb}K" > "$z/disksize" && mkswap /dev/zram0 > /dev/null && swapon -p 100 /dev/zram0 ||
        say "no zram swap"
}

PLUG="" DARK_AT=0
# Idle cores may lose their power (docs/POWER.md). Not in the first minutes: if the phone
# hangs of it at every start, there is time to log in and turn it off.
CORES=0
cores_sleep() {
    [ "$CPU_SLEEP" = on ] && [ "$CORES" = 0 ] && [ "$NOW" -ge "$CPU_SLEEP_AFTER" ] || return 0
    CORES=1   # one try
    local f="$SYS/$CPU_SLEEP_SWITCH"
    if [ -z "$CPU_SLEEP_SWITCH" ] || ! rd "$f" || [ -z "$V" ]; then say "deep sleep of the cores: this kernel has no switch"; return 0; fi
    [ "$V" != 0 ] || { say "deep sleep of the cores: on already"; return 0; }
    change "$f" "$V" 0 || return 0
    RT_UNDO+=("${UNDO[@]}"); UNDO=()
    say "deep sleep of the cores: on"
}

daemon() {
    zram
    settings
    [ "${#POLICIES[@]}" -gt 0 ] || die "no [power.cap] for this phone's CPUs in $PROFILE"
    mkdir -p "$RUN" || die "cannot make $RUN"
    mkdir -p "$APPS" && chmod 0755 "$APPS"
    [ ! -s "$ASLEEP" ] || mapfile -t FROZEN < "$ASLEEP"   # of a daemon that was killed
    LEVEL=-1 RT_UNDO=()
    AIDLE="" APID="" UIDLE="" UPID="" UCHECK=0
    local cpu_level=0 batt_level=0 batt_at=0 want is_dark=0 dark_at=0 was unseen=0 unseen_at=0 apps_at=0 sleep_at=0 saving=0 cpu batt last_why="" pause i
    trap 'exit 0' TERM INT HUP
    release() {
        local IFS=$' \t\n'   # the signal can come inside nap's "IFS= read"
        [ -z "$EVPID" ] || kill "$EVPID" 2>/dev/null
        [ -z "$PWPID" ] || kill "$PWPID" 2>/dev/null
        undo_sleep
        partial_out
        UNDO=("${RT_UNDO[@]}"); undo_sleep
        apply 0
        [ "$saving" = 0 ] || modem_quiet off
        [ "$WIFI_PS" != on ] || wifi_save off
        [ -z "$DATA_OFF" ] || timeout 10 nmcli --wait 0 connection up uuid "$DATA_OFF" > /dev/null 2>&1 || true
        ims_back || true
        voice_back || true
        [ -z "$APID" ] || kill "$APID" 2>/dev/null
        ! android_frozen || timeout 30 "$ANDROID" thaw > /dev/null 2>&1 || true
        [ "$ATOLD" = 0 ] || timeout 30 "$ANDROID" screen on > /dev/null 2>&1 || true
        say "stopped, no limits"
    }
    trap release EXIT
    # The kernel runs every real-time thread (display, GPU) at the top clock
    # unless told otherwise; Android sets this to 0 too (docs/POWER.md).
    local rt="$PROC/sys/kernel/sched_util_clamp_min_rt_default"
    if rd "$rt" && [ "$V" != 0 ]; then change "$rt" "$V" 0; fi
    # The kernel boots with a "boost" floor at the top clock on the memory and
    # cache buses, so they never slow down, and at the top of the memory's
    # priority levels (docs/POWER.md).
    local bus old
    for bus in "$SYS"/devices/system/cpu/bus_dcvs/{DDR,LLCC,DDRQOS}; do
        rd "$bus/boost_freq" || continue
        old="$V"
        if rd "$bus/hw_min_freq" && [ "$V" != "$old" ]; then change "$bus/boost_freq" "$old" "$V"; fi
    done
    RT_UNDO=("${UNDO[@]}"); UNDO=()
    # Not before the boot's own governor switch (20 s after SSH): writing to
    # cpufreq before USB was up hung build 35.
    for ((i = 0; i < ${EIDOLON_POWER_WAIT:-120}; i++)); do
        rd "${POLICIES[0]}/scaling_governor"; [ "$V" = performance ] || break
        sleep 1
    done
    watch_events
    watch_power
    ! rd "$DATA_NOTE" || DATA_OFF="$V"   # of a daemon that ended
    say "limits from CPU/GPU $CPU_HOT C and battery $BATT_HOT C, dark level $DARK_LEVEL, suspend $SUSPEND, ${#ZONES[@]} zones"
    while :; do
        uptime_s
        hottest; cpu=$T; battery_temp; batt=$T
        replug
        cores_sleep
        ims_follow
        voice_follow
        filter_off   # one left behind: no Wi-Fi on waking, or a killed daemon
        # The chip heats and cools in seconds: one step each time.
        if [ "$CPU_HOT" -gt 0 ] && [ "$cpu" -ge "$CPU_HOT" ]; then [ "$cpu_level" -ge "$MAX_LEVEL" ] || cpu_level=$((cpu_level + 1))
        elif [ "$cpu" -le "$CPU_COOL" ] && [ "$cpu_level" -gt 0 ]; then cpu_level=$((cpu_level - 1)); fi
        # The battery stands for the case and takes minutes: one step a minute.
        if [ $((NOW - batt_at)) -ge 60 ]; then
            if [ "$BATT_HOT" -gt 0 ] && [ "$batt" -ge "$BATT_HOT" ]; then
                [ "$batt_level" -ge "$MAX_LEVEL" ] || batt_level=$((batt_level + 1)); batt_at=$NOW
            elif [ "$batt" -le "$BATT_COOL" ] && [ "$batt_level" -gt 0 ]; then batt_level=$((batt_level - 1)); batt_at=$NOW; fi
        fi
        was=$is_dark
        if dark; then is_dark=1; else is_dark=0; fi
        # Unseen: the apps, by a dark screen or by the lock screen over them.
        if [ "$is_dark" = 0 ] && ! covered; then unseen=0
        elif [ "$unseen" = 0 ]; then unseen=1; unseen_at=$NOW; DATA_AT=$((NOW + DATA_REST)); fi
        if [ "$is_dark" = 1 ] && [ "$was" = 0 ]; then
            dark_at=$NOW; DARK_AT=$NOW; last_why=""
            sleep_at=$((NOW + SUSPEND_AFTER))
            # Only a look at the lock screen: the wait goes on where it was, 10 s at least.
            if [ "$unseen_at" -lt "$NOW" ] && [ "$SUSPEND_AFTER" -gt 10 ]; then
                sleep_at=$((unseen_at + SUSPEND_AFTER))
                [ "$sleep_at" -ge $((NOW + 10)) ] || sleep_at=$((NOW + 10))
            fi
        fi
        # A call or a message: time for whoever tells of it.
        if [ "$HEARD" = 1 ]; then
            HEARD=0; apps_at=0
            [ "$sleep_at" -ge $((NOW + WAKE_STAY)) ] || sleep_at=$((NOW + WAKE_STAY))
            # A picture message is fetched over mobile data.
            [ -z "$DATA_OFF" ] || { DATA_AT=$((NOW + DATA_REST)); DATA_TRY=0; }
        fi
        if [ "$unseen" = 1 ] && [ "$DATA_REST" -gt 0 ] && wifi_up; then
            if [ "$DATA_AT" = done ]; then :
            elif [ -n "$DATA_OFF" ]; then data_back   # after a message
            elif [ "$NOW" -ge "$DATA_AT" ]; then data_rest; fi
        elif [ -n "$DATA_OFF" ]; then
            # Not asleep again before the network had a chance.
            [ "$DATA_TRIES" -gt 0 ] || [ "$sleep_at" -ge $((NOW + 30)) ] || sleep_at=$((NOW + 30))
            data_back
        fi
        if [ "$unseen" = 0 ]; then partial_out; apps_at=0
        elif [ "$PARTIAL_AFTER" -gt 0 ] && [ $((NOW - unseen_at)) -ge "$PARTIAL_AFTER" ]; then
            # Lit, a slider or the light sensor wakes this loop all the time.
            if [ "$is_dark" = 1 ] || [ "$NOW" -ge "$apps_at" ]; then apps_at=$((NOW + 5)); partial_in; fi
        else sound || true; fi   # only to remember it: the first look may fall into a gap

        want=$cpu_level
        [ "$batt_level" -le "$want" ] || want=$batt_level
        pause=10
        if [ "$is_dark" = 1 ] && [ $((NOW - dark_at)) -ge "$DARK_AFTER" ] && { ! external || usb_pc; }; then
            [ "$want" -ge "$DARK_LEVEL" ] || want=$DARK_LEVEL
            [ "$saving" = 1 ] || { saving=1; wifi_save on; modem_quiet on; }
            WATCH=0
            ! wifi_link || wifi_save on
            pause=30
        else
            [ "$saving" = 0 ] || { saving=0; wifi_save off; modem_quiet off; FULL_TO=$((NOW + WIFI_FULL)); }
            wifi_follow
        fi
        if [ "$want" != "$LEVEL" ]; then
            say "level $want (CPU/GPU ${cpu} C, battery ${batt} C, screen $([ "$is_dark" = 1 ] && echo off || echo on))"
            apply "$want"
        fi
        if [ "$is_dark" = 1 ] && [ "$SUSPEND" = on ] && { [ "$saving" = 1 ] || wifi_wake; }; then
            if [ "$NOW" -lt "$sleep_at" ]; then :
            elif awake_reason; then
                [ "$WHY" = "$last_why" ] || say "staying awake: $WHY"
                last_why="$WHY"
            else
                sleep_now
                uptime_s; sleep_at=$((NOW + STAY))
            fi
            # Not a second longer than it has to.
            [ "$NOW" -ge "$sleep_at" ] || [ $((sleep_at - NOW)) -ge "$pause" ] || pause=$((sleep_at - NOW))
        fi
        # Close to a limit, or limited by heat: look often.
        if [ "$cpu_level" -gt 0 ] || { [ "$CPU_HOT" -gt 0 ] && [ "$cpu" -ge $((CPU_HOT - 10)) ]; }; then pause=2; fi
        if [ "$is_dark" = 1 ] && [ "$saving" = 0 ]; then [ "$pause" -le 5 ] || pause=5; fi
        if [ -x "$ANDROID" ] && [ -e "$ACG/cgroup.freeze" ]; then
            android_screen "$unseen"
            android_sleep "$unseen"
            android_unload
            if [ "$ANDROID_AFTER" -gt 0 ]; then
                # A window that opens sends no event: look often while the screen is on.
                [ "$is_dark" = 1 ] || [ "$pause" -le 2 ] || pause=2
                # Data for it arrives without an event too.
                ! android_frozen || [ "$pause" -le 2 ] || pause=2
                # Asleep behind another workspace: awake within a second of its return.
                if [ "$unseen" = 0 ] && android_frozen && android_window; then pause=1; fi
            fi
        fi
        nap "$pause"
    done
}

status() {
    settings
    local p
    hottest; echo "CPU/GPU: $T C (limits from $CPU_HOT, off at $CPU_COOL; ${#ZONES[@]} zones)"
    battery_temp; echo "battery: $T C (limits from $BATT_HOT, off at $BATT_COOL)"
    if rd "$RUN/level"; then echo "level: $V of $MAX_LEVEL"; else echo "level: the daemon is not running"; fi
    for p in "${POLICIES[@]}"; do
        rd "$p/scaling_cur_freq"; printf '%s: %s kHz' "${p##*/}" "$V"
        rd "$p/scaling_max_freq"; printf ', at most %s' "$V"
        rd "$p/cpuinfo_max_freq"; echo " of $V"
    done
    cores; wifi_state
    if dark; then echo "screen: off"; else echo "screen: on"; fi
    if covered; then echo "lock screen: on, the apps sleep until it is opened"; fi
    ! [ -s "$ASLEEP" ] || echo "apps asleep: $(sed 's|/cgroup.freeze$||; s|.*/||' "$ASLEEP" | paste -sd ' ')"
    uptime_s
    if awake_reason; then echo "awake: $WHY"; else echo "awake: nothing would stop a suspend (suspend is $SUSPEND in the profile)"; fi
}

# How often the modem falls asleep tells what keeps it awake: hundreds of short looks at the network
# are paging, a few long stretches a connection or a search (docs/POWER.md).
rhythm() {  # ASLEEP COUNT SECONDS, the first in ticks
    awk -v a="$1" -v n="$2" -v s="$3" -v hz="$STATS_HZ" 'BEGIN {
        a /= hz; if (s <= 0) exit
        if (a > s) a = s
        printf "modem: asleep %d %% of %d s", 100 * a / s + 0.5, s
        if (n > 0) printf ", %.1f times a minute: %.2f s asleep, %.2f s awake each time", 60 * n / s, a / n, (s - a) / n
        print "" }'
}
modem_says() {  # only read, a few words; nothing about the person, the SIM or the cell
    command -v qmicli > /dev/null || return 0
    local l
    l="$(timeout 10 qmicli -d "qrtr://$MODEM_NODE" --imsa-get-ims-registration-status 2>/dev/null | sed -n "s/^[[:space:]]*Status: '\(.*\)'.*/\1/p" | head -n 1)"
    echo "modem, IMS: ${l:-no answer}"
    l="$(timeout 10 qmicli -d "qrtr://$MODEM_NODE" --uim-get-slot-status 2>/dev/null | awk '
        /Physical slot [0-9]+:/ { n = $3; sub(/:/, "", n) }
        /Card status:/ { c = $3 }
        /Slot status:/ { out = out (out ? ", " : "") n ": SIM " c ", " $3 }
        END { print out }')"
    echo "modem, slots: ${l:-no answer}"
    command -v mmcli > /dev/null || return 0
    l="$(mm_network)"; [ "$l" != ", " ] || l="no answer"
    echo "modem, network: $l"
}

report() {  # HOURS
    local hours="${1:-12}" l a b c
    int "$hours" && [ "$hours" -ge 1 ] || die "report: hours"
    settings
    [ -s "$JOURNAL" ] || { echo "no sleep since the start of the phone"; return; }
    awk -F'\t' -v from=$(($(date +%s) - hours * 3600)) -v hz="$STATS_HZ" -v hours="$hours" '
        function t(s) { s = int(s + 0.5); return s < 100 ? s " s" : s < 6000 ? int(s / 60) " min " s % 60 " s" : int(s / 3600) " h " int(s % 3600 / 60) " min" }
        # A part of the sleep; only sleeps in which it could be read count.
        function part(name, i) { if (of[i] > 0) printf "%s asleep: %d %% of that\n", name, 100 * got[i] / hz / of[i] + 0.5 }
        $1 < from { next }
        {
            # The time from the wakeup to the next sleep, while the screen stayed dark, is what the wakeup cost.
            if (n && $2 == dark) { cost[why] += ($3 - up) / 100; span += ($3 - up) / 100 }
            slept = ($4 - $3) / 100; span += slept
            if (!first) first = $1 - slept
            last = $1; dark = $2; up = $4; why = $10; n++
            if (why == "refused") refused++
            else {
                sleeps++; asleep += slept
                for (i = 5; i <= 7; i++) if ($i != "-") { got[i] += $i; of[i] += slept }
                if (NF > 10 && $11 != "-" && $5 != "-") { looks += $11; m_got += $5; m_of += slept }
            }
            if (!(why in times)) order[++kinds] = why
            times[why]++
            if ($2 != q_dark || q0 == "-") { if (q_dark != "") used(); q_dark = $2; q0 = $8; q_from = $3 }
            q1 = $9; q_to = $4
        }
        function used() {
            if (q0 == "-" || q1 == "-") return
            if (q1 > q0) { charged = 1; return }
            uah += (q0 - q1) * (q0 < 100000 ? 1000 : 1); q_time += (q_to - q_from) / 100
        }
        END {
            if (!n) { print "no sleep in the last " hours " h"; exit }
            used()
            print "FROM", int(first), int(last)
            printf "in the dark: %s, asleep %s (%d %%) in %d sleeps, %d refused\n", t(span), t(asleep), span ? 100 * asleep / span + 0.5 : 0, sleeps, refused
            part("modem", 5); if (looks) printf "RHYTHM %d %d %d\n", m_got, looks, m_of
            part("whole chip", 6); part("cx rail", 7)
            if (q_time > 0) printf "battery: %.0f mAh in %s, %.0f mA on average\n", uah / 1000, t(q_time), uah / 1000 / (q_time / 3600)
            if (charged) print "(the time on a charger is not in the battery figure)"
            print "woken by, times, awake after it:"
            for (i = 1; i <= kinds; i++) for (k = i + 1; k <= kinds; k++) if (cost[order[k]] > cost[order[i]]) { x = order[i]; order[i] = order[k]; order[k] = x }
            for (i = 1; i <= kinds; i++) printf "  %-32s %5d  %s\n", order[i], times[order[i]], t(cost[order[i]])
        }' "$JOURNAL" | while IFS= read -r l; do
        case "$l" in
            "FROM "*) read -r _ a b <<< "$l"; printf 'from %(%F %H:%M)T to %(%F %H:%M)T\n' "$a" "$b" ;;
            "RHYTHM "*) read -r _ a b c <<< "$l"; l="$(rhythm "$a" "$b" "$c")"; echo "  ${l#*, }" ;;
            *) echo "$l" ;;
        esac
    done
    modem_says
}

alarm() {  # NAME TIME|off [CMD...]
    local name="${1:-}" time="${2:-}" ctl=(systemctl) run=(systemd-run)
    case "$name" in ''|*[!A-Za-z0-9_]*) die "alarm: a name of letters, digits and _" ;; esac
    [ -n "$time" ] && { [ "$time" = off ] || [ $# -gt 2 ]; } || die "alarm: NAME TIME CMD..., or NAME off"
    shift 2
    # A user's own manager may set the clock's alarm too (CAP_WAKE_ALARM, since systemd 254).
    [ "$(id -u)" = 0 ] || { ctl+=(--user); run+=(--user); }
    "${ctl[@]}" stop "eidolon-alarm-$name-*.timer" 2>/dev/null
    [ "$time" != off ] || return 0
    # A new unit each time: the old one may still be at work, and be who asks.
    "${run[@]}" --quiet --collect --expand-environment=no --unit="eidolon-alarm-$name-$$" --on-calendar="$time" \
        --timer-property=WakeSystem=yes --timer-property=AccuracySec=100ms -- "$@"
}

cpu_time() { local u n s i w q sq st; read -r _ u n s i w q sq st _ < "$PROC/stat"; BUSY=$((u + n + s + q + sq + st)); ALL=$((BUSY + i + w)); }
milli() { # VALUE LIMIT: some drivers give mA and mV, most give uA and uV
    M=${1#-}; [ "$M" -lt "$2" ] || M=$((M / 1000)); }

# By folder: several sources can have one name (qrtr_ws).
wakeups() { local i p; for i in "$SYS"/class/wakeup/*; do rd "$i/name" || continue; p="${V// /_}"; rd "$i/event_count" && echo "${i##*/} $p $V"; done | sort; }
new_wakeups() { join "$1" "$2" 2>/dev/null | awk '$5 > $3 { print "  " $5 - $3, $2 " (" $1 ")" }' | sort -rn; }  # BEFORE AFTER

idle_states() {  # a line for each core and idle state: its name, microseconds, entries
    local d n t u
    for d in "$SYS"/devices/system/cpu/cpu[0-9]*/cpuidle/state[0-9]*; do
        rd "$d/name" && [ -n "$V" ] || continue
        n="${V// /_}"; rd "$d/time"; t="${V:-0}"; rd "$d/usage"; u="${V:-0}"
        echo "$d $n $t $u"
    done
}
new_idle() {  # BEFORE AFTER SECONDS: the states' share of the cores that have them
    awk -v s="$3" '
        NR == FNR { t[$1] = $3; u[$1] = $4; next }
        $1 in t { if (!($2 in c)) names[++n] = $2; c[$2]++; dt[$2] += $3 - t[$1]; du[$2] += $4 - u[$1]; all += $4 - u[$1] }
        END { for (i = 1; i <= n; i++) { k = names[i]
            printf "  %s, %d cores: %.1f %% of the time, %d times a second\n", k, c[k], dt[k] / 1e4 / s / c[k], du[k] / s + 0.5 }
            if (n) printf "  all cores together woke %d times a second\n", all / s + 0.5 }' "$1" "$2"
}
sound_says() {  # how big the blocks of sound are, in the words of eidolon-sound-rest (docs/SOUND.md)
    local f
    for f in "$USERS"/*/eidolon-sound-rest; do [ -f "$f" ] && [ ! -L "$f" ] && rd "$f" && echo "sound: $V"; done
}
cores() {  # is the deep sleep of the cores allowed
    local g=""
    rd "$SYS/devices/system/cpu/cpuidle/current_governor" && g=" (governor $V)"
    if [ -z "$CPU_SLEEP_SWITCH" ] || ! rd "$SYS/$CPU_SLEEP_SWITCH"; then echo "cores asleep: no switch in this kernel$g"
    elif [ "$V" = 0 ]; then echo "cores asleep: deep sleep allowed$g"
    else echo "cores asleep: deep sleep off$g"; fi
}

measure() {  # SECONDS [NAME]
    local secs="${1:-60}" name="${2:-now}" p f n=0 t_sum=0 t_max=0 p_n=0 p_sum=0 b0 a0 s0 s1 w end i
    int "$secs" && [ "$secs" -ge 1 ] || die "measure: seconds"
    [ "${ZONES+set}" ] || settings
    local -a fsum=(); w="$(mktemp -d)" || return 1
    local pol=("$SYS"/devices/system/cpu/cpufreq/policy*)
    wakeups > "$w/a"; idle_states > "$w/ia"
    local m0 n0 N; ticks "$STATS_MODEM"; m0=$V; n0=$N
    s0=0; rd "$SYS/power/suspend_stats/success" && s0="$V"
    cpu_time; b0=$BUSY; a0=$ALL
    uptime_s; local began=$NOW; end=$((NOW + secs))
    while :; do
        for i in "${!pol[@]}"; do rd "${pol[$i]}/scaling_cur_freq" && int "$V" && fsum[$i]=$((${fsum[$i]:-0} + V / 1000)); done
        hottest; t_sum=$((t_sum + T)); [ "$T" -le "$t_max" ] || t_max=$T
        if battery && rd "$B/current_now" && int "$V"; then
            milli "$V" 20000; f=$M
            if rd "$B/voltage_now" && int "$V"; then milli "$V" 20000; p_sum=$((p_sum + f * M / 1000)); p_n=$((p_n + 1)); fi
        fi
        n=$((n + 1)); uptime_s; [ "$NOW" -lt "$end" ] || break
        sleep "$([ "$secs" -ge 20 ] && echo 5 || echo 1)"
    done
    cpu_time
    s1=0; rd "$SYS/power/suspend_stats/success" && s1="$V"
    wakeups > "$w/b"; idle_states > "$w/ib"
    ticks "$STATS_MODEM"; if [ "$V" = - ] || [ "$m0" = - ]; then m0=""; else m0=$((V - m0)); n0=$((N - n0)); fi
    uptime_s; [ "$NOW" -gt "$began" ] || NOW=$((began + 1))
    echo "== $name: $secs s, $n samples"
    echo "screen: $(dark && echo off || echo on); power: $(external && echo 'external (the battery draw below says nothing)' || echo battery)"
    [ "$ALL" -gt "$a0" ] && echo "CPU load: $(((BUSY - b0) * 1000 / (ALL - a0)))/1000"
    for i in "${!pol[@]}"; do
        rd "${pol[$i]}/scaling_governor"; p="$V"; rd "${pol[$i]}/scaling_max_freq"
        echo "${pol[$i]##*/}: average $((${fsum[$i]:-0} / n)) MHz, at most $((V / 1000)), $p"
    done
    cores; new_idle "$w/ia" "$w/ib" "$((NOW - began))"
    sound_says
    echo "CPU/GPU: average $((t_sum / n)) C, highest $t_max C"
    battery_temp; echo "battery: $T C"
    if [ "$p_n" -gt 0 ]; then echo "battery draw: average $((p_sum / p_n)) mW"; else echo "battery draw: no reading"; fi
    echo "suspends: $((s1 - s0))"
    wifi_state
    [ -z "$m0" ] || rhythm "$m0" "$n0" "$((NOW - began))"
    modem_says
    echo "most wakeup events:"
    new_wakeups "$w/a" "$w/b" | head -n 5
    rm -rf -- "$w"
}

trial() {  # SECONDS
    local secs="${1:-120}" b i l
    child=""; was=0; levels=()   # not local: back() runs after this function has ended
    int "$secs" && [ "$secs" -ge 1 ] || die "trial: seconds"
    settings
    [ $# -gt 1 ] && shift || set -- "$DARK_LEVEL"
    for l in "$@"; do int "$l" && [ "$l" -ge 0 ] && [ "$l" -le "$MAX_LEVEL" ] || die "trial: levels are 0 to $MAX_LEVEL"; done
    [ "${#POLICIES[@]}" -gt 0 ] || die "no [power.cap] for this phone's CPUs in $PROFILE"
    if [ -d /run/systemd/system ] && systemctl -q is-active eidolon-power.service; then was=1; systemctl stop eidolon-power.service; fi
    back() {
        local i IFS=$' \t\n'
        [ -z "$child" ] || { kill "$child" 2>/dev/null; wait "$child" 2>/dev/null; }
        for i in "${levels[@]}"; do put "${i%%=*}" "${i#*=}"; done
        [ "$was" = 0 ] || systemctl start eidolon-power.service
        echo "trial: done"
    }
    trap back EXIT; trap 'exit 1' TERM INT HUP
    echo "trial: waiting up to 5 minutes for the cable to be pulled"
    for ((i = 0; i < ${EIDOLON_POWER_UNPLUG:-300}; i++)); do external || break; sleep 1; done
    ! external || { echo "trial: still on external power, nothing measured"; return 1; }
    for b in "$SYS"/class/backlight/*; do
        rd "$b/brightness" && [ "$V" != 0 ] && { levels+=("$b/brightness=$V"); put "$b/brightness" 0; }
    done
    sleep "${EIDOLON_POWER_SETTLE:-20}"
    measure "$secs" "without the daemon"
    for l in "$@"; do
        # Never a suspend here: the trial is about the limits, and must end by itself.
        EIDOLON_POWER_NO_SUSPEND=1 EIDOLON_POWER_DARK_LEVEL="$l" bash "$SELF" daemon & child=$!
        sleep $((${EIDOLON_POWER_SETTLE:-20} + DARK_AFTER))
        measure "$secs" "with the daemon, dark level $l"
        kill "$child" 2>/dev/null; wait "$child" 2>/dev/null; child=""
    done
    sleep "${EIDOLON_POWER_SETTLE:-20}"
    measure "$secs" "without the daemon again"
}

suspend_test() {  # STAGE: the kernel's pm_test stops there and comes back after 5 s
    local stage="${1:-}" p="$SYS/power" rtc="" r ok0 ok1 t0 rc=0 f w
    settings
    [ -w "$p/state" ] || die "suspend-test: this kernel has no $p/state"
    if [ -s "${EIDOLON_ANDROID_BASE:-/run/eidolon/android}/mini/pid" ]; then die "suspend-test: stop the Android container first (eidolon-android-mini stop)"; fi
    rd "$p/mem_sleep"; echo "mem_sleep: $V"
    ok0=0; rd "$p/suspend_stats/success" && ok0="$V"
    case "$stage" in
        freezer|devices|platform|processors|core)
            rd "$p/pm_test" && case " $V " in *"$stage"*) ;; *) die "suspend-test: this kernel has no pm_test $stage" ;; esac
            rd "$p/mem_sleep"
            case "$stage:$V" in processors:*"[s2idle]"*|core:*"[s2idle]"*) echo "suspend-test: $stage is not part of s2idle, skipped"; return 0 ;; esac
            trap 'echo none > "$SYS/power/pm_test"' EXIT
            echo "$stage" > "$p/pm_test" || die "suspend-test: cannot set pm_test"
            ;;
        real)
            for r in "$SYS"/class/rtc/rtc*; do [ -w "$r/wakealarm" ] && rtc="$r" && break; done
            [ -n "$rtc" ] || die "suspend-test: no clock that can wake the phone, not trying"
            rd "$p/pm_test" && case "$V" in *"[none]"*) ;; *) die "suspend-test: pm_test is still set" ;; esac
            echo 0 > "$rtc/wakealarm"; echo "+${EIDOLON_POWER_SLEEP:-30}" > "$rtc/wakealarm" || die "suspend-test: cannot set the alarm of ${rtc##*/}"
            rd "$rtc/wakealarm" && [ -n "$V" ] || die "suspend-test: ${rtc##*/} did not take the alarm, not trying"
            ;;
        *) die "suspend-test: freezer, devices, platform, processors, core or real" ;;
    esac
    wifi_stay && echo "Wi-Fi: stays connected asleep" || echo "Wi-Fi: no wake trigger set"
    put "$p/pm_debug_messages" 1   # the kernel then names what called a sleep off
    w="$(mktemp -d)" || return 1
    say "suspend-test $stage: begin"
    sync
    wakeups > "$w/a"
    uptime_s; t0=$NOW
    { echo mem > "$p/state"; } 2>/dev/null || rc=1
    [ "$stage" != real ] || echo 0 > "$rtc/wakealarm" 2>/dev/null
    uptime_s; ok1=0
    wakeups > "$w/b"; put "$p/pm_debug_messages" 0
    if rd "$p/suspend_stats/success"; then
        ok1="$V"
        # A wakeup at the last moment can end a sleep that never was.
        [ "$stage" != real ] || [ "$ok1" -gt "$ok0" ] || rc=1
    fi
    say "suspend-test $stage: back after $((NOW - t0)) s, $([ "$rc" = 0 ] && echo ok || echo refused), successes $ok0 -> $ok1"
    [ "$rc" = 0 ] || { echo "wakeup events meanwhile:"; new_wakeups "$w/a" "$w/b" | head -n 12; echo "failures since the start of the phone (last_failed_dev can be an old one):"; }
    rm -rf -- "$w"
    for f in failed_freeze failed_prepare failed_suspend failed_suspend_late failed_suspend_noirq failed_resume failed_resume_early failed_resume_noirq last_failed_dev last_failed_errno last_failed_step last_hw_sleep; do
        rd "$p/suspend_stats/$f" && [ -n "$V" ] && [ "$V" != 0 ] && echo "$f: $V"
    done
    return "$rc"
}

blink() {  # N: the only sign of the step that outlives a hang, as the cable is out
    local b i v n=0
    for b in "$SYS"/class/backlight/*; do rd "$b/brightness" && v="$V" && n=1 && break; done
    [ "$n" = 1 ] || return 0
    [ "$v" != 0 ] || { rd "$b/max_brightness" && v=$((V / 3)); }
    for ((i = 0; i < $1; i++)); do
        put "$b/brightness" 0; sleep "${EIDOLON_POWER_BLINK:-0.5}"
        put "$b/brightness" "$v"; sleep "${EIDOLON_POWER_BLINK:-0.5}"
    done
}
ended() {  # dark for 4 s, then as before: the trial is over, however it went
    local b v
    for b in "$SYS"/class/backlight/*; do
        rd "$b/brightness" && [ "$V" != 0 ] || continue
        v="$V"; put "$b/brightness" 0; sleep "${EIDOLON_POWER_ENDED:-4}"; put "$b/brightness" "$v"; return 0
    done
}
alive() {  # what a sleep could have broken
    local d
    for d in "$SYS"/class/remoteproc/remoteproc*; do rd "$d/name" || continue; printf '%s ' "$V"; rd "$d/state"; printf '%s; ' "$V"; done
    [ -z "$WIFI" ] || { rd "$SYS/class/net/$WIFI/operstate"; printf '%s %s; ' "$WIFI" "${V:-gone}"; }
    battery && rd "$B/capacity" && printf 'battery %s%%' "$V"
    echo
}
usb_idle() {  # the USB controllers sleep; awake as a PC's device they refuse every suspend
    local f
    for f in "$SYS"/bus/platform/devices/*.dwc3/power/runtime_status "$SYS"/bus/platform/devices/*.usb/power/runtime_status; do
        rd "$f" || continue
        [ "$V" != active ] || return 1
    done
}
suspend_trial() {
    local n=0 stage try ok
    radio=0   # not local: the trap runs after this function
    settings
    trap '[ "$radio" = 0 ] || timeout 20 nmcli radio wifi on; ended; echo "trial: done"' EXIT; trap 'exit 1' TERM INT HUP
    unplugged || return 1
    echo "before: $(alive)"
    for stage in freezer devices platform processors core real; do
        n=$((n + 1))
        echo "######## $n $stage"
        blink "$n"
        sleep "${EIDOLON_POWER_STEP:-3}"
        # A chance wakeup can call one try off. The third is without Wi-Fi, to see if that is what refuses.
        ok=0
        for try in 1 2 3; do
            if [ "$try" = 3 ] && [ "$radio" = 0 ]; then
                command -v nmcli > /dev/null && timeout 20 nmcli radio wifi off || break
                radio=1; echo "trial: Wi-Fi is off from here on"; sleep "${EIDOLON_POWER_STEP:-3}"
            fi
            echo "-- $stage, try $try"
            bash "$SELF" suspend-test "$stage" && ok=1 && break
            sleep "${EIDOLON_POWER_STEP:-3}"
        done
        [ "$ok" = 1 ] || { echo "trial: $stage failed, stopping here"; n=0; }
        sleep "${EIDOLON_POWER_STEP:-3}"
        echo "after: $(alive)"
        echo "-- kernel log"
        # Without the lines of the Wi-Fi firmware's log and the charger, which repeat for ever.
        dmesg 2>/dev/null | awk -v m="suspend-test $stage: begin" 'index($0, m) { on = 1 } on && !/nl_srv_bcast|OPLUS_CHG|wcd_usbss_is_in_reset/ { out = out $0 "\n" } END { printf "%s", out }' | tail -n 600
        [ "$n" != 0 ] || return 1
    done
    echo "trial: the phone slept and came back"
}

unplugged() {  # wait for the cable to be pulled and USB to sleep
    local i tries="${EIDOLON_POWER_UNPLUG:-300}"
    echo "trial: waiting up to 5 minutes for the cable to be pulled"
    for ((i = 0; i < tries; i++)); do external || break; sleep 1; done
    ! external || { echo "trial: still on external power, nothing tried"; return 1; }
    for ((i = 0; i < 60 && i < tries; i++)); do usb_idle && break; sleep 1; done
    usb_idle || { echo "trial: USB stays awake without the cable, nothing tried"; grep -H . "$SYS"/bus/platform/devices/*.dwc3/power/runtime_status; return 1; }
}
deep() {  # the chip's own count of its sleep states (cxsd, aosd: the whole chip; ddr: the memory)
    local f d="$SYS/kernel/debug"
    [ -d "$d/qcom_stats" ] || mount -t debugfs debugfs "$d" 2>/dev/null
    for f in "$d"/qcom_stats/{cxsd,aosd,ddr,adsp,cdsp,modem,soccp,apss}; do [ -r "$f" ] && { echo "[${f##*/}]"; cat "$f"; }; done
}
sleep_trial() {  # MINUTES
    local mins="${1:-15}" r b end start t0 left n=0 ok=0 asleep=0 s0 q0="" q1="" uv=0 w i
    levels=(); p="$SYS/power"; rtc=""   # not local: back() runs after this function
    int "$mins" && [ "$mins" -ge 1 ] || die "sleep-trial: minutes"
    settings
    back() {
        local i IFS=$' \t\n'
        put "$p/pm_debug_messages" 0; echo 0 > "$rtc/wakealarm" 2>/dev/null
        for i in "${levels[@]}"; do put "${i%%=*}" "${i#*=}"; done
        ended; echo "trial: done"
    }
    if [ -s "${EIDOLON_ANDROID_BASE:-/run/eidolon/android}/mini/pid" ]; then die "sleep-trial: stop the Android container first (eidolon-android-mini stop)"; fi
    for r in "$SYS"/class/rtc/rtc*; do [ -w "$r/wakealarm" ] && rtc="$r" && break; done
    [ -n "$rtc" ] || die "sleep-trial: no clock that can wake the phone"
    trap back EXIT; trap 'exit 1' TERM INT HUP
    unplugged || return 1
    for b in "$SYS"/class/backlight/*; do rd "$b/brightness" && [ "$V" != 0 ] && { levels+=("$b/brightness=$V"); put "$b/brightness" 0; }; done
    sleep "${EIDOLON_POWER_SETTLE:-20}"
    wifi_stay && echo "Wi-Fi: stays connected asleep" || echo "Wi-Fi: no wake trigger set"
    put "$p/pm_debug_messages" 1
    w="$(mktemp -d)" || return 1
    echo "before: $(alive)"; echo "-- sleep states before"; deep
    wakeups > "$w/a"
    battery && { rd "$B/charge_counter" && int "$V" && q0="$V"; rd "$B/voltage_now" && int "$V" && milli "$V" 20000 && uv=$M; }
    uptime_s; start=$NOW; end=$((NOW + mins * 60))
    for ((i = 0; i < ${EIDOLON_POWER_TRIES:-300}; i++)); do
        uptime_s; left=$((end - NOW))
        [ "$left" -ge 10 ] || break
        if external; then echo "trial: the cable is back, stopping early"; break; fi
        n=$((n + 1)); t0=$NOW; s0=0; rd "$p/suspend_stats/success" && s0="$V"
        echo 0 > "$rtc/wakealarm"; echo "+$left" > "$rtc/wakealarm" || { echo "trial: cannot set the alarm"; break; }
        { echo mem > "$p/state"; } 2>/dev/null
        uptime_s
        if rd "$p/suspend_stats/success" && [ "$V" -gt "$s0" ]; then ok=$((ok + 1)); asleep=$((asleep + NOW - t0)); echo "sleep $n: $((NOW - t0)) s"
        else echo "sleep $n: called off"; fi
        dmesg 2>/dev/null | grep -E 'PM: suspend entry|Resume cause|Abort: |pm_system_irq_wakeup|failed to suspend|[Ww][Oo][Ww].*[Rr]eason|wake.*reason' | awk '/PM: suspend entry/ { out = ""; next } { out = out "  " $0 "\n" } END { printf "%s", out }' | cut -c1-220 | head -n 8
        sleep "${EIDOLON_POWER_STEP:-2}"
    done
    uptime_s
    echo "== asleep $asleep of $((NOW - start)) s, $ok sleeps of $n tries"
    battery && { rd "$B/charge_counter" && int "$V" && q1="$V"; }
    if [ -n "$q0" ] && [ -n "$q1" ]; then
        echo "battery charge: $q0 -> $q1, $uv mV"
        # uAh, or mAh from some drivers. uAh * mV * 3600 / s / 1e6 = mW
        [ "$q0" -ge 100000 ] || { q0=$((q0 * 1000)); q1=$((q1 * 1000)); }
        [ "$NOW" -le "$start" ] || echo "battery draw: average $(((q0 - q1) * uv / 1000 * 3600 / (NOW - start) / 1000)) mW"
    else echo "battery draw: no charge counter"; fi
    wakeups > "$w/b"; echo "wakeup events:"; new_wakeups "$w/a" "$w/b" | head -n 15; rm -rf -- "$w"
    echo "-- sleep states after"; deep
    echo "after: $(alive)"
}

# What keeps the modem awake (docs/POWER.md, "One night for the modem"). Each phase changes one
# thing and takes it back. How to take it back is in a file before the change is made, so that
# "modem-trial undo" can do it after a crash; systemd runs that when the test ends, however it does.
TRIAL_LOG="$RUN/modem-trial.txt" TRIAL_UNDO="$RUN/modem-trial.undo"
later() { echo "$*" >> "$TRIAL_UNDO"; }  # COMMAND
undo_to() {  # LINES to leave in the file; the last one first
    local n l i IFS=$' \t\n'
    [ -e "$TRIAL_UNDO" ] || return 0
    while n="$(wc -l < "$TRIAL_UNDO")"; [ "$n" -gt "$1" ]; do
        l="$(tail -n 1 "$TRIAL_UNDO")"
        for i in 1 2 3 4 5; do
            eval "$l" > /dev/null 2>&1 && break
            if [ "$i" = 5 ]; then echo "trial: could not undo: $l"; else sleep "${EIDOLON_POWER_STEP:-3}"; fi
        done
        head -n $((n - 1)) "$TRIAL_UNDO" > "$TRIAL_UNDO.new"; mv "$TRIAL_UNDO.new" "$TRIAL_UNDO"
    done
}
call_over() {  # until no call is on, an hour at most: the modem is not to change how it calls under one
    local i
    for ((i = 0; i < 720; i++)); do phone_call || return 0; sleep "${EIDOLON_POWER_STEP:-5}"; done
}
mm_get() { timeout 10 mmcli -m any -K 2>/dev/null | sed -n "s/^$1 *: //p"; }  # KEY (a pattern)
mm_modes() {  # "allowed: 2g, 3g; preferred: none"
    local a="${1#allowed: }" p="${1##*preferred: }"
    a="${a%%;*}"; set -- "--set-allowed-modes=${a//, /|}"
    [ "$p" = none ] || set -- "$@" "--set-preferred-mode=$p"
    timeout 60 mmcli -m any "$@"
}
mm_mode_for() {  # ALLOWED...: the first of these sets that the modem offers, in $V
    local a all; all="$(mm_get 'modem.generic.supported-modes.value\[[0-9]*\]')"
    for a in "$@"; do V="$(grep -m 1 "^allowed: $a; " <<< "$all")" && return 0; done
    return 1
}
mm_network() { echo "$(mm_get modem.generic.state), $(mm_get 'modem.generic.access-technologies.value\[[0-9]*\]' | paste -sd+)"; }
mm_wait() {  # STATE: until the modem has a network again, 90 s at most
    local i
    for ((i = 0; i < ${EIDOLON_POWER_NET:-30}; i++)); do
        case "$(mm_get modem.generic.state)" in connected) break ;; registered) [ "$1" = connected ] || break ;; esac
        sleep 3
    done
    sleep "${EIDOLON_POWER_SETTLE:-20}"
}
# The kernel can tell the modem before each sleep that no data is wanted (QMI WDA powersave,
# qmi_rmnet.c). Android's netmgrd switches that on with this netlink message.
wda() {  # on|off
    local dev base
    base="$(prof modem.data device rmnet_ipa0)"
    for dev in "$SYS"/class/net/qmapmux*; do [ -e "$dev" ] && break; dev=""; done
    [ -n "$dev" ] || { [ "$1" = off ]; return; }   # with the link the kernel forgot it
    python3 -I - "$1" "${dev##*/}" "$base" << 'PY'
import socket, struct, sys
def attr(kind, data):
    return struct.pack("HH", 4 + len(data), kind) + data + bytes(-len(data) % 4)
message = 4 if sys.argv[1] == "on" else 5              # NLMSG_CLIENT_SETUP, NLMSG_CLIENT_DELETE
dev, base = map(socket.if_nametoindex, sys.argv[2:4])
# A struct tcmsg: message, flags (powersave alone), instance, interface 1, endpoint type 4 (embedded).
tcm = struct.pack("BBHiIII", message, 0, 0, 0x10, 0, 1, 4)
info = attr(1, b"rmnet\0") + attr(2, attr(3, tcm))     # IFLA_INFO_KIND, IFLA_INFO_DATA, IFLA_RMNET_DFC_QOS
# IFLA_LINK has to be there: the driver reads it without looking.
body = struct.pack("BBHiII", 0, 0, 0, dev, 0, 0) + attr(5, struct.pack("I", base)) + attr(18, info)
s = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW, 0)
s.settimeout(30)
s.send(struct.pack("IHHII", 16 + len(body), 16, 5, 1, 0) + body)   # RTM_NEWLINK, a request with an answer
sys.exit(struct.unpack_from("i", s.recv(4096), 16)[0] != 0)
PY
}
modem_snapshot() {  # what the modem says about itself, only read. Without numbers of the person, the SIM, the phone or the cell.
    local q
    command -v qmicli > /dev/null || { echo "no qmicli (package libqmi)"; return; }
    for q in imsa-get-ims-registration-status imsa-get-ims-services-status ims-get-ims-services-enabled-setting \
        nas-get-system-selection-preference nas-get-system-info uim-get-card-status pdc-list-configs=software; do
        echo "-- $q"; timeout 15 qmicli -d "qrtr://$MODEM_NODE" "--$q" 2>&1
    done | sed -E '/IMEI|IMSI|ICCID|MSISDN|MEID|phone number|cell id|area code|scrambling|base station|latitude|longitude/Id; s/[0-9]{10,}/(number)/g'
}
trial_phase() {  # NAME: asleep for $mins minutes; adds its line to $rows; fails if the test has to end
    local end left before net modem chip="-" up slept=0 n=0 refused=0 other="" t0; local -a a b
    net="$(mm_network)"
    echo "######## $1: $net"
    counters; before=$COUNT; uptime_s; end=$((NOW + mins * 60))
    while uptime_s; left=$((end - NOW)); [ "$left" -ge 5 ]; do
        dark || { stop="the screen came on"; break; }
        ! external || { stop="the cable is back"; break; }
        if in_use; then echo "waiting: $WHY"; other=" (disturbed)"; sleep 5; continue; fi
        # The clock of the phone counts on in its sleep; a script's "sleep" does not.
        echo 0 > "$rtc/wakealarm"; echo "+$left" > "$rtc/wakealarm" || { stop="the clock's alarm cannot be set"; break; }
        t0=$NOW
        if { echo mem > "$SYS/power/state"; } 2>/dev/null; then
            uptime_s; slept=$((slept + NOW - t0)); refused=0
            [ $((end - NOW)) -ge 5 ] || break
            n=$((n + 1)); woke; echo "woken after $((NOW - t0)) s: $REASON"
            # Unknown reasons do not get the daemon's long stay: a call shows by then.
            case "$REASON" in *"modem: "[!n]*|*alarm*|*"power key"*) sleep "$STAY" ;; *) sleep "$WAKE_STRAY" ;; esac
        else
            refused=$((refused + 1)); sleep "${EIDOLON_POWER_STEP:-3}"
            [ "$refused" -lt 30 ] || { stop="the kernel refuses to suspend"; break; }
        fi
    done
    counters
    echo 0 > "$rtc/wakealarm" 2>/dev/null
    read -ra a <<< "$before"; read -ra b <<< "$COUNT"
    up=$(((b[0] - a[0]) / 100))
    [ "$up" -gt 0 ] || return 1
    since "${a[1]}" "${b[1]}"; modem=$V; [ "$V" = - ] || modem="$((V / STATS_HZ)) s, $((V / STATS_HZ * 100 / up)) %"
    since "${a[2]}" "${b[2]}"; [ "$V" = - ] || [ "$slept" = 0 ] || chip="$((V / STATS_HZ * 100 / slept)) %"
    printf -v net '%-9s %-22s %-13s %-6s %-14s %s' "$1" "$net" "$modem" "$chip" "$slept of $up s" "$n$other"
    rows+=("$net"); echo "$net"
    [ -z "$stop" ]
}
modem_trial() {  # [MIN [PHASE...]], or undo
    if [ "${1:-}" = undo ]; then
        if [ -d /run/systemd/system ] && systemctl -q is-active eidolon-modem-trial.service; then systemctl stop eidolon-modem-trial.service; return; fi
        settings; undo_to 0; return
    fi
    local r i p keep modes data want
    mins="${1:-10}"; rows=(); stop=""; rtc=""   # not local: back() runs after this function
    [ $# -eq 0 ] || shift
    [ $# -gt 0 ] || set -- as-is lte 3g no-data reports as-is
    int "$mins" && [ "$mins" -ge 1 ] || die "modem-trial: minutes"
    for p in "$@"; do case "$p" in as-is|lte|3g|no-data|reports|ims|sim2|csvoice|datacentric|wda) ;; *) die "modem-trial: phases are as-is, lte, 3g, no-data, reports, ims, sim2, csvoice, datacentric and wda" ;; esac; done
    [ -w "$SYS/power/state" ] || die "modem-trial: only as root (sudo)"
    command -v mmcli > /dev/null || die "modem-trial: no mmcli (package modemmanager)"
    settings; mkdir -p "$RUN"
    # On its own, so that neither a closed terminal nor the end of SSH stops it.
    if [ -d /run/systemd/system ] && [ "${EIDOLON_POWER_TRIAL:-}" != here ]; then
        ! systemctl -q is-active eidolon-modem-trial.service || die "modem-trial: one is running already"
        rm -f "$TRIAL_LOG"   # "append": systemd would empty a "truncate" file again for the undo at the end
        systemd-run --quiet --collect --unit=eidolon-modem-trial --setenv=EIDOLON_POWER_TRIAL=here --setenv=EIDOLON_POWER_PROFILE="$PROFILE" --setenv=EIDOLON_POWER_UNPLUG="${EIDOLON_POWER_UNPLUG:-1800}" \
            -p StandardOutput="append:$TRIAL_LOG" -p TimeoutStopSec=300 -p ExecStopPost="/usr/bin/bash $SELF modem-trial undo" \
            /usr/bin/bash "$SELF" modem-trial "$mins" "$@" || die "modem-trial: not started"
        echo "Pull the cable and switch the screen off with the power key within $((${EIDOLON_POWER_UNPLUG:-1800} / 60)) minutes; the test then takes about $(($# * (mins + 2))) minutes."
        echo "It ends when the screen comes on. The log: $TRIAL_LOG (in RAM)"
        return
    fi
    for r in "$SYS"/class/rtc/rtc*; do [ -w "$r/wakealarm" ] && rtc="$r" && break; done
    [ -n "$rtc" ] || die "modem-trial: no clock that can wake the phone"
    undo_to 0   # of a test that was cut off
    modes="$(mm_get modem.generic.current-modes)"
    [ -n "$modes" ] || die "modem-trial: ModemManager shows no modem"
    : > "$TRIAL_UNDO"
    back() {
        trap '' TERM INT HUP
        undo_to 0
        if [ "${#rows[@]}" -gt 0 ]; then
            printf '\n%-9s %-22s %-13s %-6s %-14s %s\n' phase network "modem asleep" chip asleep woken
            printf '%s\n' "${rows[@]}"
            echo "chip: how much of the phone's sleep the whole chip slept too"
        fi
        echo "trial: done${stop:+, early: $stop}"
    }
    trap back EXIT; trap 'stop="it was stopped"; exit 1' TERM INT HUP
    echo "the modem's modes now: $modes"
    modem_snapshot
    echo "trial: waiting up to $((${EIDOLON_POWER_UNPLUG:-1800} / 60)) minutes for the cable to be pulled and the screen to be switched off"
    for ((i = 0; i < ${EIDOLON_POWER_UNPLUG:-1800}; i++)); do ! external && dark && break; sleep 1; done
    if external || ! dark; then stop="the cable is in or the screen is on"; return 1; fi
    if [ -d /run/systemd/system ] && systemctl -q is-active eidolon-power.service; then
        later "systemctl start eidolon-power.service"; systemctl stop eidolon-power.service
    fi
    # As the daemon has it in the dark.
    later "wifi_save off"; wifi_save on
    later "modem_quiet off"; modem_quiet on
    debugfs
    sleep_prepare || stop="Wi-Fi cannot wake the phone"
    for p in "${UNDO[@]}"; do later "$p"; done; UNDO=()
    [ -z "$stop" ] || return 1
    data="$(timeout 10 nmcli -t -f UUID,TYPE connection show --active 2>/dev/null | sed -n 's/:gsm$//p' | head -n 1)"
    want=registered; [ -z "$data" ] || want=connected
    sleep "${EIDOLON_POWER_SETTLE:-20}"
    for p in "$@"; do
        keep="$(wc -l < "$TRIAL_UNDO")"; i=$want
        case "$p" in
            lte|3g)
                if [ "$p" = lte ]; then mm_mode_for 4g; else mm_mode_for "2g, 3g" 3g 2g; fi || { echo "$p: the modem does not offer it, skipped"; continue; }
                later "mm_modes $(printf %q "$modes")"
                mm_modes "$V" > /dev/null || { echo "$p: refused, skipped"; undo_to "$keep"; continue; } ;;
            no-data)
                [ -n "$data" ] || { echo "no-data: mobile data is not connected anyway, skipped"; continue; }
                later "timeout 90 nmcli connection up uuid $data"; timeout 60 nmcli connection down uuid "$data" > /dev/null; i=registered ;;
            reports) later "modem_quiet on"; modem_quiet off ;;
            ims)
                later "ims on || [ \$? = 3 ]"
                ims off || { echo "ims: off already, or the modem refused; skipped"; undo_to "$keep"; continue; }
                sleep "${EIDOLON_POWER_SETTLE:-20}" ;;
            sim2)   # the empty second SIM slot, which the modem counts as active
                later "qmicli -d qrtr://$MODEM_NODE --uim-sim-power-on=2"
                timeout 15 qmicli -d "qrtr://$MODEM_NODE" --uim-sim-power-off=2 || { echo "sim2: the modem refused; skipped"; undo_to "$keep"; continue; }
                sleep "${EIDOLON_POWER_SETTLE:-20}" ;;
            csvoice|datacentric)   # no calls over LTE (CS only), or data before voice
                if [ "$p" = csvoice ]; then set -- voice 0; else set -- usage 2; fi
                V="$(nas_pref "$1")" && [ "$V" != "$2" ] || { echo "$p: the modem does not say, or is that way already; skipped"; continue; }
                later "call_over; nas_pref $1 $V"   # a call ends the test, and this runs while it still rings
                nas_pref "$@" || { echo "$p: the modem refused; skipped"; undo_to "$keep"; continue; } ;;
            wda)
                later "wda off"
                wda on || { echo "wda: the kernel refused, skipped"; undo_to "$keep"; continue; }
                sleep "${EIDOLON_POWER_STEP:-3}"; dmesg | grep 'WDA Service' | tail -n 1 ;;
        esac
        case "$p" in lte|3g|no-data|csvoice|datacentric) mm_wait "$i" ;; esac
        trial_phase "$p" || return 1
        undo_to "$keep"
        case "$p" in lte|3g|no-data|csvoice|datacentric) mm_wait "$want" ;; esac
    done
}

SELF="$(readlink -f "$0" 2>/dev/null || echo "$0")"
case "${1:-}" in
    daemon) daemon ;;
    status) status ;;
    thaw) thaw ;;
    alarm) shift; alarm "$@" ;;
    report) report "${2:-12}" ;;
    measure) measure "${2:-60}" ;;
    trial) shift; trial "$@" ;;
    suspend-test) suspend_test "${2:-}" ;;
    suspend-trial) suspend_trial ;;
    sleep-trial) sleep_trial "${2:-15}" ;;
    modem-trial) shift; modem_trial "$@" ;;
    *) echo "usage: eidolon-power daemon|status|thaw|alarm NAME TIME|off [CMD...]|report [HOURS]|measure [SEC]|trial [SEC [LEVEL...]]|suspend-test STAGE|suspend-trial|sleep-trial [MIN]|modem-trial [MIN [PHASE...]]|modem-trial undo" >&2; exit 2 ;;
esac
