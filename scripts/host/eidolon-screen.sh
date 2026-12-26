#!/usr/bin/env bash
# The phone\x27s screen on your PC, through SSH (the installer\x27s set "remote"):
#
#   bash scripts/host/eidolon-screen.sh [PHONE_ADDR]          mouse and keyboard
#                                       (noVNC in Chromium, wayvnc on the phone)
#   bash scripts/host/eidolon-screen.sh --view [PHONE_ADDR]   smooth, view only
#                                       (H.264 from wf-recorder in ffplay)
#
# PHONE_ADDR is 172.16.42.1 (the USB cable) by default. The first control run
# downloads noVNC and websockify into ~/.local/share/eidolon-novnc.
set -euo pipefail
die() { echo "eidolon-screen: $*" >&2; exit 1; }
view=0
[ "${1:-}" != --view ] || { view=1; shift; }
addr="${1:-172.16.42.1}"
# A live boot makes a new host key every time (eidolon-ssh.sh).
ssh_=(ssh -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null -o LogLevel=ERROR -o ConnectTimeout=10 "root@$addr")
# The desktop user\x27s Wayland session on the phone, for the command after it.
session=\x27u=$(head -n1 /etc/eidolon/user); d=/run/user/$(id -u "$u")
w=$(cd "$d" && ls -d wayland-[0-9] | head -n1)
exec runuser -u "$u" -- env XDG_RUNTIME_DIR="$d" WAYLAND_DISPLAY="$w"\x27
have() {  # TOOL: on the phone, else installed now
    echo "command -v $1 >/dev/null || pacman -S --noconfirm --needed $1 >/dev/null || exit 1"
}

if [ "$view" = 1 ]; then
    command -v ffplay >/dev/null || die "install ffmpeg on this PC"
    trap \x27"${ssh_[@]}" pkill -INT -x wf-recorder </dev/null || true\x27 EXIT
    "${ssh_[@]}" "$(have wf-recorder)
$session wf-recorder -y -r 60 -c libx264 -x yuv420p -p preset=ultrafast -p tune=zerolatency -p crf=26 -p g=60 \\
    -m mpegts -F scale=720:1584 -f pipe:1 2>/dev/null" </dev/null |
        ffplay -hide_banner -loglevel error -window_title Eidolon -x 450 -y 1000 -fflags nobuffer -flags low_delay \\
            -framedrop -probesize 500000 -analyzeduration 0 -sync ext -i pipe:
    exit
fi

browser="$(command -v chromium || command -v google-chrome-stable || command -v brave)" || die "install chromium on this PC"
novnc="${XDG_DATA_HOME:-$HOME/.local/share}/eidolon-novnc"
if [ ! -x "$novnc/venv/bin/websockify" ] || [ ! -f "$novnc/vnc.html" ]; then
    mkdir -p "$novnc"
    curl -fsSL -o "$novnc/novnc.tar.gz" https://github.com/novnc/noVNC/archive/refs/tags/v1.6.0.tar.gz
    echo "5066103959ef4e9b10f37e5a148627360dd8414e4cf8a7db92bdbd022e728aaa  $novnc/novnc.tar.gz" | sha256sum -c --quiet || die "noVNC: not the expected download"
    tar -xzf "$novnc/novnc.tar.gz" -C "$novnc" --strip-components=1
    python3 -m venv "$novnc/venv"
    "$novnc/venv/bin/pip" install -q "websockify==0.13.0"
fi
# Random ports: wayvnc asks no password, a web page must not find it.
port=$((20000 + RANDOM % 20000)) web=$((port + 1))
log="$(mktemp)"
# -tt: wayvnc on the phone ends when this connection does.
"${ssh_[@]}" -tt -L "$port:127.0.0.1:5900" -o ExitOnForwardFailure=yes "$(have wayvnc)
pkill -x wayvnc; sleep 0.3
$session wayvnc --max-fps=60 127.0.0.1 5900" </dev/null >"$log" 2>&1 &
tunnel=$!
"$novnc/venv/bin/websockify" --web "$novnc" "127.0.0.1:$web" "127.0.0.1:$port" >/dev/null 2>&1 &
http=$!
trap \x27kill $tunnel $http 2>/dev/null; "${ssh_[@]}" pkill -x wayvnc </dev/null || true\x27 EXIT
for _ in $(seq 100); do
    if (exec 3<>"/dev/tcp/127.0.0.1/$port" && head -c3 <&3 | grep -q RFB) 2>/dev/null; then
        [ -z "${EIDOLON_SCREEN_CHECK:-}" ] || { echo "wayvnc answers"; rm -f "$log"; exit 0; }
        # Its own profile: Chromium then stays until the window is closed.
        "$browser" --user-data-dir="${XDG_CACHE_HOME:-$HOME/.cache}/eidolon-screen" --no-first-run --window-size=460,1000 \\
            --app="http://127.0.0.1:$web/vnc.html?autoconnect=1&resize=scale&quality=3&compression=1" 2>/dev/null
        rm -f "$log"
        exit
    fi
    kill -0 $tunnel 2>/dev/null || break
    sleep 0.3
done
die "no VNC server on the phone; see $log"
