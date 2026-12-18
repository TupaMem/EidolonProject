#!/usr/bin/env bash
# op13-installer: the back end of the on-screen installer (op13-ui), and the
# same steps by hand over SSH or the USB serial shell. Generic: the phone's
# own parts (interface name, package sets) are profile values below.
#
#   op13-installer state            KEY=VALUE lines: modem, Wi-Fi, addresses,
#                                   install progress, SSH password on or off
#   op13-installer scan             networks in range: SSID<TAB>SIGNAL<TAB>SECURITY
#   op13-installer join SSID [SEC]  connect; the password comes on stdin (one
#                                   line; nothing for an open network)
#   op13-installer profiles         package sets: ID<TAB>DEFAULT<TAB>TITLE
#   op13-installer install [ID...]  start the install in the background:
#                                   pacman keyring and mirror, then a full
#                                   pacman -Syu with the chosen sets
#   op13-installer password         root password for SSH from stdin (one
#                                   line); turns password login on
#   op13-installer log              the install log
#
# "Install" means into the running system, which lives in RAM: the phone
# downloads the current Arch Linux ARM packages itself and replaces the ones
# the image brought. Nothing is written to the phone's storage. The Wi-Fi
# password goes to NetworkManager's connection file in RAM
# (/etc/NetworkManager/system-connections), as nmcli would keep it.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}"
set -Euo pipefail

# profile: the Wi-Fi interface and the package sets
WIFI_IF="${OP13_WIFI_IF:-wlan0}"
PROFILES="${OP13_INSTALL_PROFILES:-/usr/lib/op13/install.profiles}"
USB_ADDR=172.16.42.1
NMDIR="${OP13_NM_DIR:-/etc/NetworkManager/system-connections}"

RUN=/run/op13
ST="$RUN/install.state"
LOG=/var/log/op13/install.log
CACHE=/var/cache/pacman/pkg

die() {
    echo "op13-installer: $*" >&2
    # In the background install the screen reads the state file, not stderr.
    [ "${IN_BG:-0}" = 1 ] && put error 0 "$*"
    exit 1
}
# One line per key, nothing that breaks KEY=VALUE.
kv() { printf '%s=%s\n' "$1" "$(printf '%s' "$2" | tr '\n\t=' '  :' | cut -c1-200)"; }

modem_state() {
    for r in /sys/class/remoteproc/remoteproc*; do
        [ -r "$r/name" ] || continue
        case "$(cat "$r/name")" in *mss*|*modem*|*mpss*) cat "$r/state"; return ;; esac
    done
    echo none
}

state() {
    kv modem "$(modem_state)"
    [ -s /run/op13-live/modem-auto.msg ] && kv modem_msg "$(tail -n 1 /run/op13-live/modem-auto.msg)"
    if [ -d "/sys/class/net/$WIFI_IF" ]; then kv wlan yes; else kv wlan no; fi
    if command -v nmcli >/dev/null && nmcli -t -f RUNNING general 2>/dev/null | grep -q running; then
        kv nm running
        kv wifi_state "$(nmcli -g GENERAL.STATE device show "$WIFI_IF" 2>/dev/null | head -n 1)"
        kv wifi_ssid "$(nmcli -g GENERAL.CONNECTION device show "$WIFI_IF" 2>/dev/null | head -n 1)"
    elif command -v NetworkManager >/dev/null; then
        kv nm starting
    else
        kv nm missing
    fi
    kv ip "$(ip -4 -o addr show dev "$WIFI_IF" 2>/dev/null | awk '{ sub("/.*", "", $4); print $4 }' | head -n 1)"
    if ip -4 -o addr 2>/dev/null | grep -q " $USB_ADDR/"; then kv usb "$USB_ADDR"; else kv usb ""; fi
    if ip -4 route show default 2>/dev/null | grep -q .; then kv online yes; else kv online no; fi
    if [ -r "$ST" ]; then
        # phase<TAB>percent<TAB>text, written by the install below
        IFS=$'\t' read -r phase pct text < "$ST" || true
        kv install "${phase:-idle}"; kv pct "${pct:-0}"; kv text "${text:-}"
    else
        kv install idle; kv pct 0; kv text ""
    fi
    if [ -e /etc/op13/ssh-password ]; then kv sshpw on; else kv sshpw off; fi
    # Battery for the screen's status bar: the first supply of type Battery.
    bat=""
    for b in "${PSY_DIR:-/sys/class/power_supply}"/*; do
        [ "$(cat "$b/type" 2>/dev/null)" = Battery ] && [ -r "$b/capacity" ] && { bat=$b; break; }
    done
    if [ -n "$bat" ]; then
        kv bat "$(cat "$bat/capacity" 2>/dev/null)"; kv bat_st "$(cat "$bat/status" 2>/dev/null)"
    else
        kv bat ""; kv bat_st ""
    fi
    # Open SSH sessions (established TCP on local port 22 = 0016): the
    # screen turns the panel off while there is at least one.
    n=$(cat "${PROC_NET:-/proc/net}"/tcp "${PROC_NET:-/proc/net}"/tcp6 2>/dev/null |
        awk '$4 == "01" && $2 ~ /:0016$/' | wc -l)
    kv ssh_clients "$n"
}

scan() {
    command -v nmcli >/dev/null || die "NetworkManager is not in this root"
    [ -d "/sys/class/net/$WIFI_IF" ] || die "no $WIFI_IF yet (its MAC comes from the modem)"
    nmcli device wifi rescan ifname "$WIFI_IF" >/dev/null 2>&1 || true
    sleep 3
    # -t splits on ':'; names with ':' come escaped as '\:'.
    nmcli -t -e yes -f SSID,SIGNAL,SECURITY device wifi list ifname "$WIFI_IF" 2>/dev/null |
        sed 's/\\:/\x01/g' | awk -F: 'length($1) > 0 && !seen[$1]++ { gsub("\001", ":"); print $1 "\t" $2 "\t" $3 }' |
        sed 's/\\\\/\\/g' | sort -t "$(printf '\t')" -k2,2nr
}

# A network name as its bytes ("104;111;109;101;"), as NetworkManager's key
# files take any SSID, whatever characters it has.
ssid_bytes() { printf '%s' "$1" | od -An -v -tu1 | tr -s ' \n' '  ' | sed -e 's/^ *//' -e 's/ *$//' -e 's/ /;/g' -e 's/$/;/'; }

# Escapes for a value in a GLib key file: backslash, and a space at the start.
kf_escape() { printf '%s' "$1" | sed -e 's/\\/\\\\/g' -e 's/^ /\\s/'; }

join() {
    local ssid="${1:-}" sec="${2:-}" pw="" km="" uuid f
    [ -n "$ssid" ] || die "usage: op13-installer join SSID [SECURITY] < password"
    [ "${#ssid}" -le 32 ] || die "a network name has at most 32 bytes"
    command -v nmcli >/dev/null || die "NetworkManager is not in this root"
    if [ -z "$sec" ]; then
        sec="$(scan | awk -F '\t' -v s="$ssid" '$1 == s { print $3; exit }')"
    fi
    case "$sec" in
        *802.1X*|*EAP*) die "networks with a user name (802.1X) are not supported here yet" ;;
        *WPA3*) case "$sec" in *WPA2*|*WPA1*) km=wpa-psk ;; *) km=sae ;; esac ;;
        *WPA*|*WEP*) km=wpa-psk ;;
        ""|--) km="" ;;
        *) km=wpa-psk ;;
    esac
    case "$sec" in *WEP*) die "WEP networks are not supported" ;; esac
    if [ -n "$km" ]; then
        IFS= read -r pw || true
        [ "${#pw}" -ge 8 ] && [ "${#pw}" -le 63 ] || die "a WPA password has 8 to 63 characters"
        case "$pw" in *[![:print:]]*) die "the password has characters a WPA password cannot have" ;; esac
    fi
    uuid="$(cat /proc/sys/kernel/random/uuid)"
    f="$NMDIR/op13-$uuid.nmconnection"
    mkdir -p "$NMDIR"
    # An earlier try for the same network goes first.
    for old in "$NMDIR"/op13-*.nmconnection; do
        [ -e "$old" ] || continue
        if grep -qxF "id=op13 $(kf_escape "$ssid")" "$old"; then
            nmcli connection delete uuid "$(sed -n 's/^uuid=//p' "$old")" >/dev/null 2>&1 || true
            rm -f -- "$old"
        fi
    done
    (
        umask 077
        {
            echo "[connection]"
            echo "id=op13 $(kf_escape "$ssid")"
            echo "uuid=$uuid"
            echo "type=wifi"
            echo "interface-name=$WIFI_IF"
            echo "autoconnect=true"
            echo
            echo "[wifi]"
            echo "mode=infrastructure"
            echo "ssid=$(ssid_bytes "$ssid")"
            if [ -n "$km" ]; then
                echo
                echo "[wifi-security]"
                echo "key-mgmt=$km"
                echo "psk=$(kf_escape "$pw")"
            fi
            echo
            echo "[ipv4]"
            echo "method=auto"
            echo
            echo "[ipv6]"
            echo "method=auto"
        } > "$f"
    )
    pw=""
    nmcli connection load "$f" >/dev/null 2>&1 || nmcli connection reload >/dev/null 2>&1 || true
    if ! out="$(nmcli -w 45 connection up uuid "$uuid" ifname "$WIFI_IF" 2>&1)"; then
        nmcli connection delete uuid "$uuid" >/dev/null 2>&1 || true
        rm -f -- "$f"
        case "$out" in
            *[Ss]ecrets*|*password*|*802-11-wireless-security*) die "the password was not accepted" ;;
            *) die "$(printf '%s' "$out" | tail -n 1)" ;;
        esac
    fi
    echo "connected to $ssid"
}

profiles() {
    [ -r "$PROFILES" ] || die "no package sets ($PROFILES)"
    awk -F '\t' '!/^#/ && NF >= 4 { print $1 "\t" $2 "\t" $3 }' "$PROFILES"
}

packages_of() {
    awk -F '\t' -v id="$1" '!/^#/ && $1 == id { print $4 }' "$PROFILES"
}

put() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" > "$ST.new" && mv -f "$ST.new" "$ST"; }

# The packages of the chosen sets, or an error for a set that does not exist.
packages_for() {
    local id p pkgs=""
    for id in "$@"; do
        case "$id" in *[!a-z0-9-]*|"") die "bad set name: $id" ;; esac
        p="$(packages_of "$id")"
        [ -n "$p" ] || die "no package set $id"
        pkgs="$pkgs $p"
    done
    printf '%s\n' "${pkgs# }"
}

install_bg() {
    local pkgs total base dl now n done_n line
    IN_BG=1
    pkgs="$(packages_for "$@")" || exit 1
    : > "$LOG"
    put running 1 "Ключи pacman и зеркало"
    if ! op13-pacman-init >> "$LOG" 2>&1; then
        put error 0 "Ключи или зеркало: $(tail -n 1 "$LOG")"; return 1
    fi
    put running 3 "Считаю, что скачать"
    extra="$(grep -v '^#' /usr/lib/op13/firstboot.pkgs 2>/dev/null | tr -s ' \n' ' ')"
    # shellcheck disable=SC2086
    total="$(pacman -Sup --needed --noconfirm --print-format '%s' $extra $pkgs 2>>"$LOG" | awk '{ s += $1 } END { print s + 0 }')"
    # shellcheck disable=SC2086
    n="$(pacman -Sup --needed --noconfirm --print-format '%n' $extra $pkgs 2>>"$LOG" | grep -c . || true)"
    [ "${n:-0}" -gt 0 ] || n=1
    [ "${total:-0}" -gt 0 ] || total=1
    put running 5 "Скачиваю $n пакетов, $((total / 1048576)) МиБ"
    base="$(du -sb "$CACHE" 2>/dev/null | cut -f1)"
    # shellcheck disable=SC2086
    OP13_SKIP_INIT=1 OP13_EXTRA_PKGS="$pkgs" op13-firstboot --now >> "$LOG" 2>&1 &
    fb=$!
    while kill -0 "$fb" 2>/dev/null; do
        sleep 1
        # Without a terminal pacman prints one line per package it installs.
        done_n="$(grep -cE '^(\( *[0-9]+/[0-9]+\) )?(installing|upgrading|reinstalling|downgrading) ' "$LOG" || true)"
        if [ "${done_n:-0}" -gt 0 ]; then
            [ "$done_n" -le "$n" ] || n=$done_n
            put running $((80 + done_n * 19 / n)) "Устанавливаю $done_n из $n"
        else
            now="$(du -sb "$CACHE" 2>/dev/null | cut -f1)"
            dl=$(( ${now:-0} - ${base:-0} )); [ "$dl" -ge 0 ] || dl=0
            [ "$dl" -le "$total" ] || dl=$total
            put running $((5 + dl * 75 / total)) "Скачано $((dl / 1048576)) из $((total / 1048576)) МиБ"
        fi
    done
    if wait "$fb"; then
        put done 100 "Система работает в памяти, SSH запущен"
    else
        line="$(grep -E 'error|failed|ошибка' "$LOG" | tail -n 1)"
        put error 0 "${line:-pacman stopped; log: op13-installer log}"
        return 1
    fi
}

password() {
    local pw
    IFS= read -r pw || true
    [ "${#pw}" -ge 6 ] || die "at least 6 characters"
    case "$pw" in *[![:print:]]*|*:*) die "letters, digits and signs only, no ':'" ;; esac
    printf 'root:%s\n' "$pw" | chpasswd || die "chpasswd failed"
    pw=""
    mkdir -p /etc/op13
    : > /etc/op13/ssh-password
    # The SSH server restarts with password login (busybox init respawns it).
    pkill -f '^/usr/bin/sshd -D' 2>/dev/null || true
    echo "password login on for root"
}

# OP13_INSTALLER_LIB=1: only the functions above (for tests).
[ "${OP13_INSTALLER_LIB:-0}" = 1 ] && return 0 2>/dev/null

[ "$(id -u)" = 0 ] || die "run as root"
mkdir -p "$RUN" /var/log/op13
chmod 0700 "$RUN"
case "${1:-}" in
    state) state ;;
    scan) scan ;;
    join) shift; join "$@" ;;
    profiles) profiles ;;
    install)
        shift
        if [ -r "$ST" ] && [ "$(cut -f1 "$ST")" = running ]; then die "an install is running"; fi
        packages_for "$@" > /dev/null || exit 1
        put running 0 "Начинаю"
        setsid bash "$0" --install-fg "$@" < /dev/null > /dev/null 2>&1 &
        echo "started; progress: op13-installer state" ;;
    --install-fg) shift; install_bg "$@" ;;
    password) password ;;
    log) cat "$LOG" 2>/dev/null ;;
    *) echo "usage: op13-installer state|scan|join SSID [SEC]|profiles|install [ID...]|password|log" >&2; exit 2 ;;
esac
