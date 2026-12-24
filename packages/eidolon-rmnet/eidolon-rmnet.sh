#!/usr/bin/env bash
# eidolon-rmnet: the modem's data path on Qualcomm's downstream kernel, made
# ready for ModemManager (docs/MOBILE_DATA.md).
#
#   eidolon-rmnet setup    open the pipes between the phone and the modem, once
#   eidolon-rmnet status   what is open, and which data links exist
#   eidolon-rmnet clean    delete data links left by a ModemManager that is gone
#   eidolon-rmnet udev IFACE   for udev: what ModemManager must know of IFACE
#
# ModemManager supports Qualcomm's IPA as the upstream kernel has it: a driver
# named "ipa" that opens the pipes itself and describes them in sysfs. The
# phone's kernel has another driver, which leaves both to user space. This does
# the first and keeps a directory with upstream's file names for the second:
#
#   /run/eidolon/rmnet/modem/{tx,rx}_endpoint_id
#   /run/eidolon/rmnet/feature/{tx,rx}_offload   there once the pipes are open
#
# The pipes cannot be closed or opened in another format: a changed profile
# takes effect at the next boot.
#
# Facts about the chip come from [modem.data] of the profiles (profiles/soc,
# profiles/device; the phone's own values first), in /usr/lib/eidolon/profile on
# the phone. With no profile, no modem or no such interface, nothing is done.
set -u
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}"
LC_ALL=C; export LC_ALL

SYS="${EIDOLON_RMNET_SYS:-/sys}"
RUN="${EIDOLON_RMNET_RUN:-/run/eidolon/rmnet}"
PROFILE="${EIDOLON_RMNET_PROFILE:-/usr/lib/eidolon/profile}"
IPA="${EIDOLON_RMNET_IPA:-/usr/lib/eidolon/eidolon-rmnet-ipa}"
TRIES="${EIDOLON_RMNET_TRIES:-20}"   # s to wait for a modem that is restarting

say() { echo "eidolon-rmnet: $*"; }
die() { echo "eidolon-rmnet: $*" >&2; exit 1; }

rd() {  # FILE: its first line in $V, without a fork; empty if it cannot be read
    V=""
    { IFS= read -r V < "$1"; } 2>/dev/null || [ -n "$V" ]
}

prof() {  # KEY DEFAULT: a number or a string of [modem.data]
    local f out
    for f in "$PROFILE/device.toml" "$PROFILE/soc.toml"; do
        [ -r "$f" ] || continue
        out="$(awk -v k="$1" '
            /^[ \t]*\[/ { sub(/[ \t]*(#.*)?$/, ""); on = ($0 == "[modem.data]"); next }
            on && index($0, "=") {
                key = $0; sub(/[ \t]*=.*/, "", key); sub(/^[ \t]*/, "", key)
                if (key != k) next
                v = $0; sub(/^[^=]*=[ \t]*/, "", v); sub(/[ \t]*#.*$/, "", v); gsub(/"/, "", v)
                print v; exit
            }' "$f")"
        [ -z "$out" ] || { echo "$out"; return; }
    done
    echo "$2"
}

settings() {
    BACKEND="$(prof backend off)"
    [ "$BACKEND" = modemmanager ] || return 1
    DEV="$(prof device "")"
    [ -n "$DEV" ] || die "[modem.data] in $PROFILE has no device"
    NET="$SYS/class/net/$DEV"
}

is_up() {  # the interface is administratively up (IFF_UP, bit 0)
    rd "$NET/flags" && (( V & 1 ))
}

links() {  # the data links on top of $DEV, one a line
    local n index
    rd "$NET/ifindex" || return 0
    index="$V"
    for n in "$SYS"/class/net/*; do
        [ "$n" != "$NET" ] && rd "$n/iflink" && [ "$V" = "$index" ] && echo "${n##*/}"
    done
    return 0
}

put() { echo "$2" > "$RUN/$1.new" && mv -f "$RUN/$1.new" "$RUN/$1"; }

setup() {
    local index format dpm buffer aggregate offload checksum out rc i
    if ! settings; then
        say "mobile data is off in the profile"
        return 0
    fi
    if ! rd "$NET/ifindex"; then
        say "no $DEV: the modem's data driver is not loaded"
        return 0
    fi
    index="$V"
    format="$(prof format qmapv5)"
    dpm="$(prof dpm on)"
    buffer="$(prof rx_buffer 32768)"
    aggregate="$(prof rx_aggregate 16384)"
    case "$format" in
        qmapv5) offload=MAPv5; checksum=1 ;;
        qmap) offload=none; checksum=0 ;;
        *) die "[modem.data] format is '$format', not qmapv5 or qmap" ;;
    esac
    case "$dpm" in on|off) ;; *) die "[modem.data] dpm is '$dpm', not on or off" ;; esac

    mkdir -p "$RUN/modem" "$RUN/feature" || die "cannot write to $RUN"
    exec 9> "$RUN/lock"
    flock 9 || die "cannot lock $RUN/lock"

    # A modem that restarted comes back as a new interface with its pipes shut.
    if rd "$RUN/ifindex" && [ "$V" = "$index" ]; then
        # The driver turns NAPI on at every ndo_open and never off again, so
        # opening the same interface twice is a kernel BUG (rmnet_ipa.c).
        is_up || die "$DEV was opened and then taken down. Opening it again would crash this kernel; mobile data is back after a reboot. Nothing may take $DEV down: is it unmanaged in NetworkManager?"
        if rd "$RUN/feature/rx_offload"; then
            say "$DEV is ready"
            return 0
        fi
    else
        rm -f "$RUN/ifindex" "$RUN"/modem/* "$RUN"/feature/*
    fi

    i=0
    while :; do
        out="$("$IPA" open "$DEV" "$checksum" "$buffer" "$aggregate" 2>&1)"
        rc=$?
        if is_up; then put ifindex "$index"; fi
        if [ "$rc" != 3 ] || [ "$i" -ge "$TRIES" ]; then break; fi
        i=$((i + 1))
        sleep 1
    done
    [ "$rc" = 0 ] || die "the pipes of $DEV did not open: ${out//$'\n'/; } (dmesg | grep -i ipa)"

    # The endpoint numbers are for the modem's Data Port Mapper. Without them
    # ModemManager says so and goes on.
    if [ "$dpm" = on ]; then
        out="$("$IPA" endpoints "$DEV")" || die "no endpoint numbers for $DEV"
        put modem/tx_endpoint_id "$(sed -n 's/^tx_endpoint_id=//p' <<< "$out")"
        put modem/rx_endpoint_id "$(sed -n 's/^rx_endpoint_id=//p' <<< "$out")"
    fi
    # Last, since ModemManager takes the format from here. It also turns both
    # into flags for the data link, where this kernel's rmnet has one flag more
    # than upstream: what libqmi sends for tx MAPv5 is its "downlink MAPv5", so
    # both are needed although uplink packets carry no checksum header.
    put feature/tx_offload "$offload"
    put feature/rx_offload "$offload"
    say "$DEV is open: $format, buffers of $buffer bytes, aggregates of $aggregate"
}

status() {
    local n found=""
    settings || { echo "mobile data   off in the profile"; return 0; }
    if ! rd "$NET/ifindex"; then
        echo "interface     no $DEV (modem off, or its driver not loaded)"
        return 1
    fi
    if is_up; then echo "interface     $DEV up"; else echo "interface     $DEV down"; fi
    if rd "$RUN/ifindex" && [ "$V" = "$(cat "$NET/ifindex")" ] && rd "$RUN/feature/rx_offload"; then
        echo "pipes         open, downlink checksums: $V"
    else
        echo "pipes         not open (eidolon-rmnet setup)"
        return 1
    fi
    for n in $(links); do
        rd "$SYS/class/net/$n/statistics/rx_bytes"; found="$V"
        rd "$SYS/class/net/$n/statistics/tx_bytes"
        echo "data link     $n, $found bytes in, $V out"
    done
    [ -n "$found" ] || echo "data link     none (no connection)"
}

clean() {
    local n
    settings || return 0
    # libqmi finds old links by sysfs's lower_* entries, which this kernel's
    # rmnet driver does not make, so ModemManager cannot do this itself.
    for n in $(links); do
        ip link delete "$n" && say "deleted the old data link $n"
    done
    return 0
}

udev() {  # IFACE: KEY=VALUE lines for udev's IMPORT{program}
    settings || return 0
    if [ "$1" = "$DEV" ]; then
        # The interface has no parent device, so ModemManager can see neither
        # its driver nor which modem it belongs to (qcom-soc: the one on QRTR).
        printf '%s\n' ID_MM_QCOM_SOC=1 ID_MM_PHYSDEV_UID=qcom-soc ID_MM_NET_DRIVER=ipa \
            "ID_MM_IPA_DIR=$RUN" EIDOLON_RMNET=1
    elif links | grep -qxF -- "$1"; then
        printf '%s\n' ID_MM_QCOM_SOC=1 "ID_MM_NET_LOWER_DEVICE=$DEV"
    fi
}

case "$#:${1:-}" in
    1:setup) setup ;;
    1:status) status ;;
    1:clean) clean ;;
    2:udev) udev "$2" ;;
    *) { echo "usage:"; sed -n 's/^#   \(eidolon-rmnet .*\)/  \1/p' "$0"; } >&2; exit 2 ;;
esac
