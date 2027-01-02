#!/usr/bin/env bash
# Stevia tried out as built, in the Arch Linux ARM chroot of build_eidolon_packages.sh
# (TRY=1), as root: with nothing but its declared dependencies installed it has to come up
# in a headless sway, which has no phoc protocol either, open for a text field, type
# English and Russian through the input method and offer words. Taps are a virtual
# pointer's clicks; the screen has the phone's size in logical pixels.
#
#   bash try_eidolon-stevia.sh PACKAGE     pictures go to the log, base64 between markers
set -Eeuo pipefail
if [ "${1:-}" != inner ]; then
    sb=""; pacman --help 2>&1 | grep -q -- --disable-sandbox && sb=--disable-sandbox
    get() { pacman -S --needed --noconfirm --noprogressbar $sb "$@" >/dev/null; }
    echo "stevia in Arch Linux ARM: $(pacman -Si stevia 2>/dev/null | sed -n 's/^Version *: //p' | head -n 1)"
    get hunspell-en_us hunspell-ru sway grim jq zenity ttf-dejavu wlr-protocols
    cat > /tmp/tap.c <<'C'
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>
#include <wayland-client.h>
#include "vp.h"
static struct wl_seat *seat;
static struct zwlr_virtual_pointer_manager_v1 *mgr;
static void add(void *d, struct wl_registry *r, uint32_t n, const char *i, uint32_t v) {
    if (!strcmp(i, "wl_seat")) seat = wl_registry_bind(r, n, &wl_seat_interface, 1);
    if (!strcmp(i, zwlr_virtual_pointer_manager_v1_interface.name)) mgr = wl_registry_bind(r, n, &zwlr_virtual_pointer_manager_v1_interface, 1);
}
static void gone(void *d, struct wl_registry *r, uint32_t n) {}
static const struct wl_registry_listener l = { add, gone };
/* tap W H, then "X Y" lines on stdin */
int main(int c, char **v) {
    struct wl_display *d = wl_display_connect(NULL);
    wl_registry_add_listener(wl_display_get_registry(d), &l, NULL);
    wl_display_roundtrip(d);
    if (!mgr || c < 3) return 1;
    struct zwlr_virtual_pointer_v1 *p = zwlr_virtual_pointer_manager_v1_create_virtual_pointer(mgr, seat);
    wl_display_roundtrip(d); usleep(300000);
    int x, y; uint32_t t = 1;
    while (scanf("%d %d", &x, &y) == 2) {
        zwlr_virtual_pointer_v1_motion_absolute(p, t += 20, x, y, atoi(v[1]), atoi(v[2])); zwlr_virtual_pointer_v1_frame(p);
        wl_display_roundtrip(d); usleep(60000);
        for (int s = 1; s >= 0; s--) {
            zwlr_virtual_pointer_v1_button(p, t += 20, 0x110, s); zwlr_virtual_pointer_v1_frame(p);
            wl_display_roundtrip(d); usleep(80000);
        }
        usleep(400000);
    }
    return 0;
}
C
    xml="$(find /usr/share/wlr-protocols -name 'wlr-virtual-pointer*.xml' | head -n 1)"
    (cd /tmp && wayland-scanner client-header "$xml" vp.h && wayland-scanner private-code "$xml" vp.c &&
        cc -o /usr/local/bin/tap tap.c vp.c -lwayland-client)
    # Away with what only the build needed, so that a dependency missing from the package shows
    pacman -U --noconfirm "$1" >/dev/null
    while o="$(pacman -Qdtq)"; do pacman -Rn --noconfirm $o >/dev/null; done
    if ldd /usr/bin/phosh-osk-stevia | grep 'not found'; then exit 1; fi
    echo "its libraries are all there; installed size: $(pacman -Qi eidolon-stevia | sed -n 's/^Installed Size *: //p')"
    install -d -m 0700 -o eidolonbuild /run/try
    mountpoint -q /dev/shm || mount -t tmpfs -o mode=1777 shm /dev/shm   # sway's buffers
    exec runuser -u eidolonbuild -- env HOME=/home/eidolonbuild XDG_RUNTIME_DIR=/run/try LANG=C.UTF-8 \
        timeout 240 dbus-run-session -- bash "$0" inner
fi

cd "$HOME"
W=480 H=1056 LOG="$HOME/stevia.log"
printf '%s\n' "output * mode --custom ${W}x$H@60Hz" "output * scale 1" "output * bg #202020 solid_color" "xwayland disable" "default_border none" > sway.conf
WLR_BACKENDS=headless WLR_RENDERER=pixman WLR_LIBINPUT_NO_DEVICES=1 sway -d -c sway.conf > sway.log 2>&1 & sway=$!
for _ in $(seq 50); do s="$(ls /run/try/wayland-[0-9] 2>/dev/null || true)"; [ -n "$s" ] && break; sleep 0.2; done
export WAYLAND_DISPLAY="${s##*/}" GDK_BACKEND=wayland
SWAYSOCK="$(ls /run/try/sway-ipc.*)"; export SWAYSOCK
shot() { grim -l 9 "$1.png"; echo "-----BEGIN $1.png-----"; base64 "$1.png"; echo "-----END $1.png-----"; }
visible() { busctl --user get-property sm.puri.OSK0 /sm/puri/OSK0 sm.puri.OSK0 Visible; }

# as scripts/hyprphone-osk.sh of hyprphone sets it up
gsettings set org.gnome.desktop.a11y.applications screen-keyboard-enabled true
gsettings set org.gnome.desktop.interface gtk-im-module ''
gsettings set mobi.phosh.osk completion-mode "['manual']"
# Taps on keys, "ROW COLUMN" in key widths from the left edge; "word" is the first suggestion,
# "enter" the key at the end of the last row. The keys fill the surface below the words.
keys() { # COLUMNS, then the keys on stdin
    read -r top h <<< "$(swaymsg -t get_outputs | jq -r '[.[0].layer_shell_surfaces[] | select(.namespace == "osk")][0].extent | "\(.y) \(.height)"')"
    awk -v c="$1" -v w=$W -v H=$H -v top="$top" -v h="$h" '
        BEGIN { kh = (h - 50) / 4 }
        $1 == "word" { print 60, int(top + 22); next }
        $1 == "enter" { print w - 20, int(H - kh / 2); next }
        { print int(($2 + 0.5) * w / c), int(H - (3.5 - $1) * kh) }' | tap $W $H
}
run() { # NAME LANGUAGES COLUMNS, then the keys on stdin
    gsettings set org.gnome.desktop.input-sources sources "$2"
    POS_DEBUG=force-completion G_MESSAGES_DEBUG="pos-app pos-input-surface pos-input-method pos-completer-manager pos-completer-hunspell" phosh-osk-stevia > "$LOG" 2>&1 & osk=$!
    for _ in $(seq 50); do busctl --user status sm.puri.OSK0 >/dev/null 2>&1 && break; sleep 0.2; done
    sleep 6   # longer than it waits for Wayland protocols before it gives up
    kill -0 $osk || { tail -n 30 "$LOG"; kill -0 $sway && echo "sway runs" || { wait $sway || echo "sway ended: $?"; }; tail -n 40 sway.log; exit 1; }
    echo "$1: up, before a text field: $(visible)"
    zenity --entry --text "$1" > "$1.txt" 2>/dev/null & z=$!
    sleep 3
    echo "$1: with a text field: $(visible)"
    swaymsg -t get_outputs | jq -c '.[0].layer_shell_surfaces'
    shot "$1-open"
    k="$(cat)"
    grep -v enter <<< "$k" | grep -v word | keys "$3"
    sleep 1
    shot "$1-typed"
    printf '%s\n' word enter | keys "$3"
    sleep 1
    echo "$1: the field got \"$(cat "$1.txt")\""
    grep -E 'affix|Looking up|ompleter' "$LOG" | sort | uniq -c | head -n 20 || true
    awk '/^VmRSS/ { print "memory: " $2 " " $3 }' /proc/$osk/status
    kill $z 2>/dev/null || true; sleep 2
    a="$(awk '/^voluntary/ { print $2 }' /proc/$osk/status)"; sleep 15
    echo "hidden for 15 s ($(visible)): woke $(( $(awk '/^voluntary/ { print $2 }' /proc/$osk/status) - a )) times"
    kill $osk; wait $osk || true
}
# how long one word takes, since it runs at every letter
for d in en_US:helo:wrold:keybo ru_RU:превет:клавиат:здраст; do
    IFS=: read -r l a b c <<< "$d"
    t0=$(date +%s%N); printf '%s\n' "$a" | hunspell -d "$l" -a >/dev/null; t1=$(date +%s%N)
    for _ in $(seq 10); do printf '%s\n%s\n%s\n' "$a" "$b" "$c"; done | hunspell -d "$l" -a > words; t2=$(date +%s%N)
    echo "$l: $(( ((t2 - t1) - (t1 - t0)) / 29000000 )) ms a word; $(sed -n '2p' words)"
done
run us "[('xkb', 'us'), ('xkb', 'ru')]" 10 <<< $'0 1\n0 3\n0 8\n1 8.5\n1 2.5'    # wrold
run ru "[('xkb', 'ru'), ('xkb', 'us')]" 11 <<< $'1 4\n1 5\n1 2\n2 5\n0 4\n2 6'  # првиет
