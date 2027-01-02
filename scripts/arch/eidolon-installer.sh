#!/usr/bin/env bash
# eidolon-installer: the back end of the on-screen installer (eidolon-ui), and the
# same steps by hand over SSH or the USB serial shell. Generic: the phone's
# own parts (interface name, package sets) are profile values below.
#
#   eidolon-installer state            KEY=VALUE lines: modem, Wi-Fi, addresses,
#                                   install progress, SSH password on or off
#   eidolon-installer scan             networks in range: SSID<TAB>SIGNAL<TAB>SECURITY
#   eidolon-installer join SSID [SEC]  connect; the password comes on stdin (one
#                                   line; nothing for an open network)
#   eidolon-installer profiles         package sets: ID<TAB>DEFAULT<TAB>TITLE
#                                   <TAB>SCREEN: "pkgs" (the screen of
#                                   package sets, any number) or "desktop"
#                                   (the next screen, at most one)
#   eidolon-installer search WORDS     packages in the repositories for the
#                                   picker of extra packages: a group of that
#                                   name first, then NAME<TAB>REPO<TAB>VERSION
#                                   <TAB>INSTALLED(0/1)<TAB>DESCRIPTION, best
#                                   matches first, at most 40 ("#more N" when
#                                   there are more)
#   eidolon-installer check PKG...     your own packages (as archinstall's
#                                   "additional packages"), looked up in the
#                                   repositories: NAME<TAB>STATUS<TAB>INFO,
#                                   STATUS ok, group, provided or missing
#   eidolon-installer install [ID...] [-- PKG...]
#                                   start the install in the background:
#                                   pacman keyring and mirror, then a full
#                                   pacman -Syu with the chosen sets and your
#                                   own packages; your user (eidolon-installer
#                                   user) comes first, EIDOLON_NO_USER=1: without
#   eidolon-installer user NAME        your own account: the password comes on
#                                   stdin (one line). Member of wheel, sudo
#                                   with its password (sudo is added to the
#                                   install), the PC's SSH key, SSH login by
#                                   password or key. root keeps key login only.
#   eidolon-installer password         root password for SSH from stdin (one
#                                   line); turns password login on for root
#   eidolon-installer zones            time zones: ZONE<TAB>OFFSET now, after a
#                                   first line #current<TAB>ZONE<TAB>OFFSET
#   eidolon-installer timezone ZONE    sets /etc/localtime (Asia/Vladivostok)
#   eidolon-installer handover         systemd takes over PID 1 on this root
#                                   (rebuilt kernel; done by itself after a
#                                   successful install)
#   eidolon-installer log              the install log
#
# EIDOLON_LANG=en (set by eidolon-ui) gives the screen's texts in English, else
# they are in Russian. Errors (die) are always English; the screen translates
# the ones it knows.
#
# "Install" means into the running system, which lives in RAM: the phone
# downloads the current Arch Linux ARM packages itself and replaces the ones
# the image brought. Nothing is written to the phone's storage. The Wi-Fi
# password goes to NetworkManager's connection file in RAM
# (/etc/NetworkManager/system-connections), as nmcli would keep it.
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:${PATH:-}"
set -Euo pipefail

# profile: the Wi-Fi interface and the package sets
WIFI_IF="${EIDOLON_WIFI_IF:-wlan0}"
PROFILES="${EIDOLON_INSTALL_PROFILES:-/usr/lib/eidolon/install.profiles}"
USB_ADDR=172.16.42.1
NMDIR="${EIDOLON_NM_DIR:-/etc/NetworkManager/system-connections}"

# profile: daemons the running modem and DSPs need, started again at once
# when systemd takes over (eidolon-installer handover)
KEEP_DAEMONS="${EIDOLON_KEEP_DAEMONS:-rmtfs tqftpserv pd-mapper qrtr-ns}"
LIVE="${EIDOLON_LIVE_RUN:-/run/eidolon-live}"
# profile: packages built on the phone that the image carries
# (eidolon-phone-makepkg.sh), offered as the local repository [eidolon]
LOCAL_PKGS="${EIDOLON_LOCAL_PKGS:-/usr/lib/eidolon/pkgs}"
# profile: the sources of our packages the image carries (packages/ of the
# repository); eidolon-build makes a package from them on the phone itself
PKG_SRC="${EIDOLON_PKG_SRC:-/usr/share/eidolon/packages}"
LOCAL_REPO="${EIDOLON_LOCAL_REPO:-/var/lib/eidolon/repo}"
PACMAN_CONF="${EIDOLON_PACMAN_CONF:-/etc/pacman.conf}"
# profile: sets that still set something up once their packages are in:
# SET:TOOL, space separated; the installer runs "TOOL setup SET"
SET_SETUP="${EIDOLON_SET_SETUP:-desktop:eidolon-desktop hyprland:eidolon-desktop screen:eidolon-desktop base:eidolon-android-fetch}"

RUN=/run/eidolon
ST="$RUN/install.state"
LOG=/var/log/eidolon/install.log
CACHE=/var/cache/pacman/pkg

die() {
    echo "eidolon-installer: $*" >&2
    # In the background install the screen reads the state file, not stderr.
    if [ "${IN_BG:-0}" = 1 ]; then
        logv "error: $*"
        put error 0 "$*"
    fi
    exit 1
}
# L RUSSIAN ENGLISH: a text for the screen in its language.
L() { if [ "${EIDOLON_LANG:-ru}" = en ]; then printf '%s' "$2"; else printf '%s' "$1"; fi; }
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
    # eidolon-modem-auto writes RUSSIAN<TAB>ENGLISH lines.
    [ -s /run/eidolon-live/modem-auto.msg ] && kv modem_msg "$(tail -n 1 /run/eidolon-live/modem-auto.msg |
        awk -F '\t' -v en="$([ "${EIDOLON_LANG:-ru}" = en ] && echo 1)" '{ print (en && NF > 1) ? $2 : $1 }')"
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
    if [ -e /etc/eidolon/ssh-password ]; then kv sshpw on; else kv sshpw off; fi
    kv user "$(head -n 1 /etc/eidolon/user 2>/dev/null)"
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
    [ -n "$ssid" ] || die "usage: eidolon-installer join SSID [SECURITY] < password"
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
    f="$NMDIR/eidolon-$uuid.nmconnection"
    mkdir -p "$NMDIR"
    # An earlier try for the same network goes first.
    for old in "$NMDIR"/eidolon-*.nmconnection; do
        [ -e "$old" ] || continue
        if grep -qxF "id=eidolon $(kf_escape "$ssid")" "$old"; then
            nmcli connection delete uuid "$(sed -n 's/^uuid=//p' "$old")" >/dev/null 2>&1 || true
            rm -f -- "$old"
        fi
    done
    (
        umask 077
        {
            echo "[connection]"
            echo "id=eidolon $(kf_escape "$ssid")"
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

# A set that names one of our own packages (eidolon-*) is there only when the
# image carries that package (built on the phone, see LOCAL_PKGS) or its
# sources, so the phone can build it during the install (eidolon-build).
set_available() {
    local p
    for p in $1; do
        case "$p" in eidolon-*)
            [ -f "$PKG_SRC/$p/PKGBUILD" ] && continue
            ls "$LOCAL_PKGS/$p"-[0-9]*.pkg.tar.* >/dev/null 2>&1 || return 1 ;;
        esac
    done
}

# Of the packages given, ours (eidolon-*) that the phone still has to build:
# their sources are here and no package of that version is built yet
# (eidolon-build list).
to_build() {
    local p built
    built="$(EIDOLON_PKG_SRC="$PKG_SRC" EIDOLON_LOCAL_PKGS="$LOCAL_PKGS" eidolon-build list 2>/dev/null || true)"
    for p in "$@"; do
        case "$p" in eidolon-*) ;; *) continue ;; esac
        printf '%s\n' "$built" | awk -F '\t' -v n="$p" '$1 == n && $3 == 0 { f = 1 } END { exit !f }' &&
            printf '%s\n' "$p"
    done
    return 0
}

profiles() {
    [ -r "$PROFILES" ] || die "no package sets ($PROFILES)"
    local id def title pk en grp
    # The fifth column is the English title, the sixth the screen (both
    # optional; no screen: pkgs).
    while IFS=$'\t' read -r id def title pk en grp; do
        case "$id" in ''|'#'*) continue ;; esac
        [ -n "$pk" ] && set_available "$pk" || continue
        [ "${EIDOLON_LANG:-ru}" = en ] && [ -n "$en" ] && title="$en"
        [ "$grp" = desktop ] || grp=pkgs
        printf '%s\t%s\t%s\t%s\n' "$id" "$def" "$title" "$grp"
    done < "$PROFILES"
}

# The phone-built packages as the repository [eidolon] (pacman -Syy reads it).
local_repo() {
    ls "$LOCAL_PKGS"/*.pkg.tar.* >/dev/null 2>&1 || return 0
    command -v repo-add >/dev/null || { echo "no repo-add" >&2; return 1; }
    rm -rf "$LOCAL_REPO"; mkdir -p "$LOCAL_REPO"
    ln -s "$LOCAL_PKGS"/*.pkg.tar.* "$LOCAL_REPO/"
    repo-add -q "$LOCAL_REPO/eidolon.db.tar.gz" "$LOCAL_REPO"/*.pkg.tar.* || return 1
    grep -q '^\[eidolon\]' "$PACMAN_CONF" ||
        printf '\n[eidolon]\nSigLevel = Optional TrustAll\nServer = file://%s\n' "$LOCAL_REPO" >> "$PACMAN_CONF"
}

# What the chosen sets still set up (SET_SETUP); a failure is logged and
# reported, the install itself stays.
set_setup() {
    local id e cmd rc=0 t_stage
    for id in "$@"; do
        for e in $SET_SETUP; do
            [ "${e%%:*}" = "$id" ] || continue
            cmd="${e#*:}"
            t_stage="$(date +%s)"
            if "$cmd" setup "$id" >> "$LOG" 2>&1; then
                logv "setup $id: $(( $(date +%s) - t_stage ))s"
            else
                echo "setup of $id failed" >> "$LOG"
                logv "setup $id failed: $(( $(date +%s) - t_stage ))s"
                rc=1
            fi
        done
    done
    return "$rc"
}

packages_of() {
    awk -F '\t' -v id="$1" '!/^#/ && $1 == id { print $4 }' "$PROFILES"
}

put() { printf '%s\t%s\t%s\n' "$1" "$2" "$3" > "$ST.new" && mv -f "$ST.new" "$ST"; }
# A line in the install log with UTC time: stages, elapsed, download speed.
logv() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" >> "$LOG"; }

# The packages of the chosen sets, or an error for a set that does not exist.
packages_for() {
    local id p pkgs="" de=""
    for id in "$@"; do
        case "$id" in *[!a-z0-9-]*|"") die "bad set name: $id" ;; esac
        # One desktop at a time (the second screen offers them as a choice).
        if [ "$(awk -F '\t' -v id="$id" '!/^#/ && $1 == id { print $6 }' "$PROFILES")" = desktop ]; then
            [ -z "$de" ] || die "one desktop at a time: $de or $id"
            de="$id"
        fi
        p="$(packages_of "$id")"
        [ -n "$p" ] || die "no package set $id"
        set_available "$p" || die "package set $id needs a package this image does not carry"
        pkgs="$pkgs $p"
    done
    # Added here, not in the set: the set shows also where the image lacks them.
    # Stevia is hyprphone's keyboard, with its dictionaries for word suggestions;
    # hyprphone builds a keyboard of its own and uses that one without Stevia.
    case " $pkgs " in *" hyprland "*)
        ! set_available eidolon-aquamarine || pkgs="$pkgs eidolon-aquamarine"
        ! set_available eidolon-stevia || pkgs="$pkgs eidolon-stevia hunspell-en_us hunspell-ru" ;;
    esac
    printf '%s\n' "${pkgs# }"
}

# Your own package names: what pacman accepts as a name, nothing that could
# pass for an option, at most 16 of them.
own_names() {
    local p n=0
    for p in "$@"; do
        case "$p" in -*|.*|*[!a-z0-9@._+-]*|"") die "bad package name: $p" ;; esac
        [ "${#p}" -le 64 ] || die "package name too long: $p"
        n=$((n + 1))
    done
    [ "$n" -le 16 ] || die "at most 16 own packages"
}

# Package lists not older than 10 minutes, or fetched now (eidolon-pacman-init:
# DNS, mirror, keyring, pacman -Syy).
fresh_lists() {
    local d="${EIDOLON_PACMAN_SYNC:-/var/lib/pacman/sync}"
    [ -n "$(find "$d" -maxdepth 1 -name 'core.db' -mmin -10 2>/dev/null)" ] && return 0
    eidolon-pacman-init >> "$LOG" 2>&1 || die "no package lists: $(tail -n 1 "$LOG")"
}

# One line per name: a package, a group (base-devel), something another
# package provides (sh), or nothing, with up to three close names.
check_one() {
    local p="$1" info repo ver desc n prov near
    if info="$(LC_ALL=C pacman -Si -- "$p" 2>/dev/null)" && [ -n "$info" ]; then
        repo="$(printf '%s\n' "$info" | sed -n 's/^Repository *: //p' | head -n 1)"
        ver="$(printf '%s\n' "$info" | sed -n 's/^Version *: //p' | head -n 1)"
        desc="$(printf '%s\n' "$info" | sed -n 's/^Description *: //p' | head -n 1)"
        printf '%s\tok\t%s %s: %s\n' "$p" "$repo" "$ver" "$desc"
    elif n="$(LC_ALL=C pacman -Sgq -- "$p" 2>/dev/null | grep -c .)" && [ "$n" -gt 0 ]; then
        printf '%s\tgroup\t%s\n' "$p" "$n"
    elif prov="$(LC_ALL=C pacman -Sp --noconfirm --print-format '%n' -- "$p" 2>/dev/null | tail -n 1)" && [ -n "$prov" ]; then
        printf '%s\tprovided\t%s\n' "$p" "$prov"
    else
        near="$(LC_ALL=C pacman -Ssq -- "$p" 2>/dev/null | head -n 3 | tr '\n' ' ')"
        printf '%s\tmissing\t%s\n' "$p" "${near% }"
    fi
}

check() {
    [ "$#" -gt 0 ] || die "no package names"
    own_names "$@"
    fresh_lists
    local p
    for p in "$@"; do check_one "$p"; done
}

# The picker of extra packages: pacman -Ss over names and descriptions (all
# words must match), a group of that exact name first, then the exact name,
# names that start with the first word, names that have it, the rest.
search() {
    local words=() w re=() n
    read -ra words <<< "$(printf '%s' "$*" | tr 'A-Z' 'a-z')"
    [ "${#words[@]}" -ge 1 ] && [ "${#words[@]}" -le 4 ] || die "search: 1 to 4 words"
    for w in "${words[@]}"; do
        case "$w" in -*|*[!a-z0-9@._+-]*) die "search: letters, digits and @._+- only" ;; esac
        [ "${#w}" -le 64 ] || die "search: word too long"
        re+=("$(printf '%s' "$w" | sed 's/[.+]/\\&/g')")
    done
    fresh_lists
    if [ "${#words[@]}" = 1 ] && n="$(LC_ALL=C pacman -Sgq -- "${words[0]}" 2>/dev/null | grep -c .)" &&
        [ "$n" -gt 0 ]; then
        printf '%s\tgroup\t%s\t0\t\n' "${words[0]}" "$n"
    fi
    LC_ALL=C pacman -Ss -- "${re[@]}" 2>/dev/null | awk -v q="${words[0]}" '
        /^[^ ]/ { split($1, a, "/"); repo = a[1]; name = a[2]; ver = $2
                  inst = ($0 ~ /\[installed/) ? 1 : 0; next }
        /^ / { d = $0; sub(/^ +/, "", d); gsub(/\t/, " ", d)
               r = (name == q) ? 0 : (index(name, q) == 1) ? 1 : (index(name, q) > 0) ? 2 : 3
               printf "%d\t%04d\t%s\t%s\t%s\t%d\t%s\n", r, length(name), name, repo, ver, inst, d }' |
        sort -t "$(printf '\t')" -k1,1n -k2,2n -k3,3 | cut -f3- |
        awk 'NR <= 40 { print } END { if (NR > 40) print "#more\t" NR - 40 }'
    return 0  # pacman -Ss finding nothing is no error
}

install_bg() {
    local pkgs total base dl now n done_n line ids=() own=() p missing="" build="" built_files=""
    local p_dl=80 p_inst=99 i nb
    local t_start t_stage now_t rate log_t log_dl dl_now elapsed avg
    IN_BG=1
    while [ "$#" -gt 0 ] && [ "$1" != -- ]; do ids+=("$1"); shift; done
    [ "${1:-}" = -- ] && shift
    own=("$@")
    pkgs="$(packages_for "${ids[@]}")" || exit 1
    : > "$LOG"
    t_start="$(date +%s)"
    # Every stage and its elapsed time go to the log; the screen reads only
    # the state file.
    logv "install: start sets=${ids[*]:-none} extra=${#own[@]}"
    # Your own account comes first (eidolon-installer user NAME): the desktop
    # runs as it, and root logs in with the PC's key only.
    if [ ! -s /etc/eidolon/user ] && [ "${EIDOLON_NO_USER:-0}" != 1 ]; then
        logv "error: no user account"
        put error 0 "$(L 'Сначала создайте пользователя' 'Create your user first')"; return 1
    fi
    t_stage="$(date +%s)"
    if ! local_repo >> "$LOG" 2>&1; then
        line="$(tail -n 1 "$LOG")"
        logv "error: local repository: $line"
        put error 0 "$(L 'Локальный репозиторий' 'Local repository'): $line"; return 1
    fi
    logv "stage local-repo: $(( $(date +%s) - t_stage ))s"
    t_stage="$(date +%s)"
    put running 1 "$(L 'Ключи pacman и зеркало' 'pacman keys and mirror')"
    if ! eidolon-pacman-init >> "$LOG" 2>&1; then
        line="$(tail -n 1 "$LOG")"
        logv "error: pacman keys or mirror: $line"
        put error 0 "$(L 'Ключи или зеркало' 'Keys or mirror'): $line"; return 1
    fi
    logv "stage pacman-init: $(( $(date +%s) - t_stage ))s"
    if [ "${#own[@]}" -gt 0 ]; then
        t_stage="$(date +%s)"
        put running 2 "$(L 'Проверяю дополнительные пакеты' 'Checking extra packages')"
        for p in "${own[@]}"; do
            case "$(check_one "$p" | cut -f2)" in missing) missing="$missing $p" ;; esac
        done
        [ -z "$missing" ] || {
            logv "error: not in repositories:$missing"
            put error 0 "$(L 'Нет в репозиториях' 'Not in the repositories'):$missing"; return 1
        }
        pkgs="${pkgs:+$pkgs }${own[*]}"
        logv "stage extra-packages: $(( $(date +%s) - t_stage ))s"
    fi
    # Your own account (eidolon-installer user) uses sudo.
    [ -s /etc/eidolon/user ] && pkgs="${pkgs:+$pkgs }sudo"
    # Our packages that are not built yet wait for the system to be up to
    # date, then the phone downloads the CI build of each or builds it
    # (eidolon-build; it adds base-devel only when it has to build).
    # shellcheck disable=SC2086
    build="$(to_build $pkgs | tr '\n' ' ')"; build="${build% }"
    if [ -n "$build" ]; then
        logv "to build on the phone: $build"
        line=""
        for p in $pkgs; do case " $build " in *" $p "*) ;; *) line="$line $p" ;; esac; done
        pkgs="${line# }"
        p_dl=60; p_inst=75
    fi
    put running 3 "$(L 'Считаю, что скачать' 'Working out what to download')"
    t_stage="$(date +%s)"
    extra="$(grep -v '^#' /usr/lib/eidolon/firstboot.pkgs 2>/dev/null | tr -s ' \n' ' ')"
    # shellcheck disable=SC2086
    total="$(pacman -Sup --needed --noconfirm --print-format '%s' $extra $pkgs 2>>"$LOG" | awk '{ s += $1 } END { print s + 0 }')"
    # shellcheck disable=SC2086
    n="$(pacman -Sup --needed --noconfirm --print-format '%n' $extra $pkgs 2>>"$LOG" | grep -c . || true)"
    [ "${n:-0}" -gt 0 ] || n=1
    [ "${total:-0}" -gt 0 ] || total=1
    logv "packages: $n, download $((total / 1048576)) MiB, size check $(( $(date +%s) - t_stage ))s"
    put running 5 "$(L "Пакетов: $n, $((total / 1048576)) МиБ" "Packages: $n, $((total / 1048576)) MiB")"
    base="$(du -sb "$CACHE" 2>/dev/null | cut -f1)"
    t_stage="$(date +%s)"
    # shellcheck disable=SC2086
    EIDOLON_SKIP_INIT=1 EIDOLON_EXTRA_PKGS="$pkgs" eidolon-firstboot --now >> "$LOG" 2>&1 &
    fb=$!
    log_t="$(date +%s)"; log_dl=0; dl=0; done_n=0
    while kill -0 "$fb" 2>/dev/null; do
        sleep 1
        now="$(du -sb "$CACHE" 2>/dev/null | cut -f1)"
        dl_now=$(( ${now:-0} - ${base:-0} )); [ "$dl_now" -ge 0 ] || dl_now=0
        [ "$dl_now" -le "$total" ] || dl_now=$total
        dl="$dl_now"
        # Without a terminal pacman prints one line per package it installs.
        done_n="$(grep -cE '^(\( *[0-9]+/[0-9]+\) )?(installing|upgrading|reinstalling|downgrading) ' "$LOG" || true)"
        if [ "${done_n:-0}" -gt 0 ]; then
            [ "$done_n" -le "$n" ] || n=$done_n
            put running $((p_dl + done_n * (p_inst - p_dl) / n)) "$(L "Устанавливаю $done_n из $n" "Installing $done_n of $n")"
        else
            put running $((5 + dl * (p_dl - 5) / total)) "$(L "Скачано $((dl / 1048576)) из $((total / 1048576)) МиБ" "Downloaded $((dl / 1048576)) of $((total / 1048576)) MiB")"
        fi
        now_t="$(date +%s)"
        if [ $((now_t - log_t)) -ge 10 ]; then
            elapsed=$((now_t - t_stage)); [ "$elapsed" -gt 0 ] || elapsed=1
            rate=$(( (dl - log_dl) / (now_t - log_t) ))
            [ "$rate" -ge 0 ] || rate=0
            avg=$((dl / elapsed))
            logv "progress: $((dl / 1048576))/$((total / 1048576)) MiB, installed ${done_n:-0}/$n, ${rate} B/s now, ${avg} B/s avg, elapsed ${elapsed}s"
            log_t="$now_t"; log_dl="$dl"
        fi
    done
    logv "stage pacman: $(( $(date +%s) - t_stage ))s"
    if wait "$fb"; then
        if [ -n "$build" ]; then
            # Each of our packages is built here (eidolon-build: makepkg as a
            # build user), then installed with what it needs.
            set -- $build; nb=$#; i=0
            for p in $build; do
                t_stage="$(date +%s)"
                put running $((p_inst + i * 20 / nb)) "$(L "Скачиваю или собираю на телефоне: $p ($((i + 1)) из $nb)" "Downloading or building on the phone: $p ($((i + 1)) of $nb)")"
                if ! line="$(EIDOLON_PKG_SRC="$PKG_SRC" EIDOLON_LOCAL_PKGS="$LOCAL_PKGS" eidolon-build "$p" 2>>"$LOG")"; then
                    logv "error: build of $p failed"
                    put error 0 "$(L "Сборка $p не удалась, смотрите eidolon-installer log" "Building $p failed; see eidolon-installer log")"
                    return 1
                fi
                built_files="$built_files $line"
                logv "stage build $p: $(( $(date +%s) - t_stage ))s"
                i=$((i + 1))
            done
            t_stage="$(date +%s)"
            put running 96 "$(L 'Ставлю собранные пакеты' 'Installing the packages built here')"
            # shellcheck disable=SC2086
            if ! pacman -U --needed --noconfirm $built_files >> "$LOG" 2>&1; then
                logv "error: installing the built packages failed"
                put error 0 "$(L 'Собранные пакеты не встали, смотрите eidolon-installer log' 'The packages built here did not install; see eidolon-installer log')"
                return 1
            fi
            local_repo >> "$LOG" 2>&1 || logv "local repository not updated: $(tail -n 1 "$LOG")"
            logv "stage install-built: $(( $(date +%s) - t_stage ))s"
        fi
        t_stage="$(date +%s)"
        put running 99 "$(L 'Настраиваю выбранные наборы' 'Setting up the chosen sets')"
        if ! set_setup "${ids[@]}"; then
            logv "error: post-install setup failed"
            put error 0 "$(L 'Настройка после установки не удалась, смотрите eidolon-installer log' 'Post-install setup failed; see eidolon-installer log')"
            return 1
        fi
        logv "stage setup: $(( $(date +%s) - t_stage ))s"
        # Under a systemd that already runs, a new unit waits for a boot, and this root
        # is gone after one: start the container now.
        if [ -d /run/systemd/system ] && systemctl cat eidolon-android-mini >/dev/null 2>&1; then
            systemctl daemon-reload && systemctl start --no-block eidolon-android-mini || logv "the Android container did not start"
        fi
        logv "install: done in $(( $(date +%s) - t_start ))s"
        # No systemd to come (busybox stays PID 1): the chosen desktop takes
        # the screen now. The screen ends, screen-run starts again and finds
        # it (eidolon-desktop session).
        if ! { [ -e "$LIVE/handover.ready" ] && [ "${EIDOLON_NO_HANDOVER:-0}" != 1 ]; } &&
            grep -q '^AUTOSTART=1' /etc/eidolon/desktop 2>/dev/null; then
            put done 100 "$(L 'Запускаю рабочий стол' 'Starting the desktop')"
            logv "desktop: starting it in place of the installer's screen"
            sleep 3
            rm -f /run/eidolon-desktop.tries
            pkill -x eidolon-ui 2>/dev/null || true
            return 0
        fi
        if [ -e "$LIVE/handover.ready" ] && [ "${EIDOLON_NO_HANDOVER:-0}" != 1 ]; then
            put done 100 "$(L 'Запускаю systemd, SSH вернётся через минуту' 'Starting systemd, SSH is back in a minute')"
            sleep 3
            # What the screen shows again under systemd.
            put done 100 "$(L 'Система работает в памяти, SSH запущен' 'The system runs in memory, SSH is on')"
            handover
            return 0
        fi
        put done 100 "$(L 'Система работает в памяти, SSH запущен' 'The system runs in memory, SSH is on')"
    else
        line="$(grep -E 'error|failed|ошибка' "$LOG" | tail -n 1)"
        logv "error: pacman stage failed: ${line:-see log}"
        logv "install: failed in $(( $(date +%s) - t_start ))s"
        put error 0 "${line:-pacman stopped; log: eidolon-installer log}"
        return 1
    fi
}

# Systemd takes over PID 1 from busybox init on this same root (a boot with
# the rebuilt kernel and INIT=handover; stage 2 leaves handover.ready). The
# daemons in KEEP_DAEMONS are stopped with everything else, so their command
# lines go to handover.keep first and PID 1 starts them again before
# systemd. SSH and the screen come back under systemd.
handover() {
    local n p k="$LIVE/handover.keep"
    [ -e "$LIVE/handover.ready" ] || die "handover: this boot cannot hand over to systemd (stock kernel, or not INIT=handover)"
    [ ! -e "$LIVE/handover.done" ] || die "handover: systemd already runs"
    rm -rf "$k"; mkdir -p "$k"
    for n in $KEEP_DAEMONS; do
        p="$(pidof "$n" 2>/dev/null | awk '{ print $1 }')"
        [ -n "$p" ] && [ -r "/proc/$p/cmdline" ] && cp "/proc/$p/cmdline" "$k/$n.cmd"
    done
    echo "eidolon-installer: handing over to systemd (kept: $(ls "$k" | sed 's/\.cmd$//' | tr '\n' ' '))" | tee -a "$LOG" >&2
    sync
    kill -QUIT 1
}

# profile: the groups of your own account (wheel: sudo).
USER_GROUPS=wheel
user() {
    local name="${1:-}" pw home uid
    case "$name" in
        "") die "user: a name" ;;
        *[!a-z0-9_-]*|[!a-z_]*) die "user: name in small latin letters, digits, _ and -" ;;
    esac
    [ "${#name}" -le 32 ] || die "user: name too long"
    case "$name" in root|bin|daemon|mail|ftp|http|nobody|dbus|systemd-*|alpm|polkitd|sshd)
        die "user: name is taken" ;; esac
    IFS= read -r pw || true
    # Any password but an empty one (Isaac, 2026-12-18: no limits); chpasswd
    # takes everything after the first ':' as the password.
    [ -n "$pw" ] || die "a password"
    if uid="$(id -u "$name" 2>/dev/null)"; then
        # An account of the image (alarm) or of an earlier try: taken over.
        [ "$uid" -ge 1000 ] || die "user: name is taken"
        usermod -a -G "$USER_GROUPS" "$name" || die "usermod failed"
    else
        useradd -m -G "$USER_GROUPS" -s /bin/bash "$name" || die "useradd failed"
    fi
    printf '%s:%s\n' "$name" "$pw" | chpasswd || die "chpasswd failed"
    pw=""
    home="$(getent passwd "$name" | cut -d: -f6)"
    if [ -s /root/.ssh/authorized_keys ] && [ -n "$home" ]; then
        install -d -m 0700 -o "$name" -g "$(id -g "$name")" "$home/.ssh"
        install -m 0600 -o "$name" -g "$(id -g "$name")" /root/.ssh/authorized_keys "$home/.ssh/authorized_keys"
    fi
    # sudo comes with the install; its rule for wheel is here already.
    install -d -m 0750 /etc/sudoers.d
    printf '%%wheel ALL=(ALL:ALL) ALL\n' > /etc/sudoers.d/10-eidolon-wheel
    chmod 0440 /etc/sudoers.d/10-eidolon-wheel
    mkdir -p /etc/eidolon
    printf '%s\n' "$name" > /etc/eidolon/user
    : > /etc/eidolon/ssh-password
    # The SSH server restarts and lets this account in (busybox init respawns it).
    pkill -f '^(sshd: )?/usr/bin/sshd -D' 2>/dev/null || true
    echo "user $name: password and key login, sudo"
}

# zones: every zone of zone1970.tab and UTC, with its offset now, sorted;
# first "#current<TAB>ZONE<TAB>OFFSET" for the zone /etc/localtime has.
ZI=/usr/share/zoneinfo
zones() {
    local tab=$ZI/zone1970.tab cur z
    [ -r "$tab" ] || tab=$ZI/zone.tab
    [ -r "$tab" ] || die "no time zone data ($ZI)"
    cur="$(readlink /etc/localtime 2>/dev/null | sed -n 's|.*zoneinfo/||p')"
    [ -n "$cur" ] && [ -e "$ZI/$cur" ] || cur=UTC
    printf '#current\t%s\t%s\n' "$cur" "$(TZ=":$cur" date +%:z)"
    { echo UTC; echo "$cur"; grep -v '^#' "$tab" | cut -f3; } | sort -u | while IFS= read -r z; do
        [ -n "$z" ] && [ -e "$ZI/$z" ] || continue
        printf '%s\t%s\n' "$z" "$(TZ=":$z" date +%:z)"
    done
}

# timezone ZONE: /etc/localtime for the system in RAM (and what is
# installed later keeps it).
timezone() {
    local z="${1:-}"
    case "$z" in
        ""|*..*|/*|*[!A-Za-z0-9_/+-]*) die "timezone: a zone like Asia/Vladivostok" ;;
    esac
    [ -f "$ZI/$z" ] || die "timezone: no such zone: $z"
    ln -sfn "../usr/share/zoneinfo/$z" /etc/localtime || die "timezone: cannot set /etc/localtime"
    mkdir -p /etc/eidolon
    printf '%s\n' "$z" > /etc/eidolon/timezone
    echo "time zone $z ($(date +%Z%:z))"
}

password() {
    local pw
    IFS= read -r pw || true
    # Any password but an empty one (Isaac, 2026-12-18: no limits); chpasswd
    # takes everything after the first ':' as the password.
    [ -n "$pw" ] || die "a password"
    printf 'root:%s\n' "$pw" | chpasswd || die "chpasswd failed"
    pw=""
    mkdir -p /etc/eidolon
    : > /etc/eidolon/ssh-password
    : > /etc/eidolon/root-password
    # The SSH server restarts with password login (busybox init respawns it).
    pkill -f '^(sshd: )?/usr/bin/sshd -D' 2>/dev/null || true
    echo "password login on for root"
}

# The power menu: off, restart (back to Android in live mode), or the
# bootloader (fastboot). eidolon-reboot is the live mode's own (stage 2 puts it
# in /usr/local/bin): busybox's reboot cannot pass "bootloader".
power() {
    case "${1:-}" in
        off) set -- poweroff ;;
        reboot) set -- ;;
        bootloader) ;;
        *) die "usage: eidolon-installer power off|reboot|bootloader" ;;
    esac
    command -v eidolon-reboot >/dev/null 2>&1 || die "power: no eidolon-reboot"
    sync
    exec eidolon-reboot "$@"
}

# EIDOLON_INSTALLER_LIB=1: only the functions above (for tests).
[ "${EIDOLON_INSTALLER_LIB:-0}" = 1 ] && return 0 2>/dev/null

[ "$(id -u)" = 0 ] || die "run as root"
mkdir -p "$RUN" /var/log/eidolon
chmod 0700 "$RUN"
case "${1:-}" in
    state) state ;;
    scan) scan ;;
    join) shift; join "$@" ;;
    profiles) profiles ;;
    check) shift; check "$@" ;;
    search) shift; search "$@" ;;
    install)
        shift
        if [ -r "$ST" ] && [ "$(cut -f1 "$ST")" = running ]; then die "an install is running"; fi
        sets=(); while [ "$#" -gt 0 ] && [ "$1" != -- ]; do sets+=("$1"); shift; done
        packages_for "${sets[@]}" > /dev/null || exit 1
        [ "${1:-}" = -- ] && { shift; own_names "$@"; set -- "${sets[@]}" -- "$@"; } || set -- "${sets[@]}"
        put running 0 "$(L 'Начинаю' 'Starting')"
        setsid bash "$0" --install-fg "$@" < /dev/null > /dev/null 2>&1 &
        echo "started; progress: eidolon-installer state" ;;
    --install-fg) shift; install_bg "$@" ;;
    user) shift; user "$@" ;;
    password) password ;;
    zones) zones ;;
    timezone) shift; timezone "$@" ;;
    power) shift; power "$@" ;;
    handover) handover ;;
    log) cat "$LOG" 2>/dev/null ;;
    *) echo "usage: eidolon-installer state|scan|join SSID [SEC]|profiles|check PKG...|search WORDS|install [ID...] [-- PKG...]|user NAME|password|zones|timezone ZONE|power off|reboot|bootloader|handover|log" >&2; exit 2 ;;
esac
