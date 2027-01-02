# The container's Android images: made on this PC, and from there to the phone (its
# root is in RAM, so every boot needs them again). Sourced by eidolon-live-arch.sh,
# eidolon-android-try.sh and eidolon-android-images.sh.
#
# They come with Google's Play services and Store, as scripts/host/gapps.list has
# them; EIDOLON_GAPPS=0 (./install.sh --no-gapps): without. The file GAPPS beside
# the images says what they were made with: the release's mark, "none", or
# "none MARK" when that release is not for this Android.
GAPPS_LIST="$(cd "$(dirname "${BASH_SOURCE[0]}")/../host" && pwd)/gapps.list"

gapps_mark() {  # what new images are to have: "none", or the release and the choice of files as one word
    if [ "${EIDOLON_GAPPS:-1}" = 0 ]; then echo none; return; fi
    grep -v -e '^#' -e '^url ' -e '^$' "$GAPPS_LIST" | sha256sum | cut -c1-16
}

gapps_zip() {  # the path of the release, checked; downloaded once (EIDOLON_GAPPS=FILE: that file)
    local url sum zip="${EIDOLON_GAPPS:-1}" rc=0
    url="$(sed -n 's/^url //p' "$GAPPS_LIST")"; sum="$(sed -n 's/^sha256 //p' "$GAPPS_LIST")"
    command -v unzip >/dev/null || { echo "[!] Google's services need unzip on this PC" >&2; return 1; }
    if [ "$zip" != 1 ]; then
        echo "$sum  $zip" | sha256sum -c --status 2>/dev/null || { echo "[!] $zip is not the release gapps.list names" >&2; return 1; }
        realpath -- "$zip"; return
    fi
    zip="${XDG_CACHE_HOME:-$HOME/.cache}/eidolon/gapps/${url##*/}"
    if ! echo "$sum  $zip" | sha256sum -c --status 2>/dev/null; then
        echo "[*] Google's Play services and Store from MindTheGapps (0.5 GB, once)" >&2
        mkdir -p "${zip%/*}" || return 1
        curl -fL --retry 3 --connect-timeout 20 --speed-limit 1000 --speed-time 60 -C - -o "$zip.part" "$url" || rc=$?
        if ! echo "$sum  $zip.part" | sha256sum -c --status 2>/dev/null; then
            # A download cut off goes on next time; one the server will not go on with, or a wrong one, starts anew.
            case "$rc" in 0|22|33) rm -f -- "$zip.part" ;; esac
            echo "[!] could not download the release gapps.list names" >&2
            return 1
        fi
        mv -- "$zip.part" "$zip" || return 1
    fi
    printf '%s\n' "$zip"
}

# Images in DIR with what gapps_mark says: those there if they fit, else made anew
# from LINEAGE_ZIP. What cannot be had of Google's never costs the phone its Android
# (sound and Bluetooth run in it): then it stays as it was, or comes without, and
# this says so and tries again the next time. Fails only if DIR has no images at the end.
make_android_images() {  # DIR LINEAGE_ZIP
    local dir="$1" zip="$2" want have="" gapps=0
    want="$(gapps_mark)"
    if [ -f "$dir/SHA256SUMS" ]; then
        have="$(cat "$dir/GAPPS" 2>/dev/null)" || have=unknown
        case "$have" in
            "$want"|"$want "*) return 0 ;;
            "none $want") echo "[!] Android comes without Google's services: the release in gapps.list is not for its version (docs/ANDROID_APPS.md)" >&2; return 0 ;;
        esac
        # A folder that was named may hold images made some other way: not ours to replace.
        if [ "$have" = unknown ] && [ "$dir" = "${EIDOLON_ANDROID_IMAGES_DIR:-}" ]; then
            echo "[!] $dir (EIDOLON_ANDROID_IMAGES_DIR) does not say whether it has Google's services; taken as it is. Remove the folder to have it made anew" >&2
            return 0
        fi
    fi
    if [ ! -f "$zip" ]; then
        echo "[!] no LineageOS zip to make the Android images from (scripts/lineage/fetch_lineage.py)" >&2
        [ -n "$have" ] || return 1
        echo "[!] $dir stays as it is, made with other Google services than asked for now, or none" >&2
        return 0
    fi
    if [ "$want" != none ] && ! gapps="$(gapps_zip)"; then
        echo "[!] no Google services this time; the next run tries again (./install.sh --no-gapps: without them)" >&2
        [ -z "$have" ] || return 0
        gapps=0
    fi
    [ "$gapps" = 0 ] && want="without Google's services" || want="with Google's services (./install.sh --no-gapps: without)"
    echo "[*] Android images from $(basename "$zip"), $want: a few minutes" >&2
    EIDOLON_GAPPS="$gapps" bash "${GAPPS_LIST%/*}/eidolon-android-images.sh" "$zip" "$dir" && return 0
    [ -f "$dir/SHA256SUMS" ] || return 1
    echo "[!] the Android images could not be made anew; those of before are taken" >&2
}

put_android_images() {  # DIR SSH...: nothing to do if the phone has these
    local dir="$1"; shift
    ! "$@" cat /var/lib/eidolon/android/images/SHA256SUMS < /dev/null 2>/dev/null | cmp -s - "$dir/SHA256SUMS" || return 0
    echo "[*] Android images to the phone (about 2 GB)" >&2
    # Renamed into place: an image that is still mounted keeps its old file.
    tar -C "$dir" -cf - . | "$@" 'set -e; d=/var/lib/eidolon/android/images
        rm -rf "$d.new"; mkdir -p "$d.new"; tar -C "$d.new" -xf -; (cd "$d.new" && sha256sum --quiet -c SHA256SUMS)
        rm -rf "$d"; mv "$d.new" "$d"
        ! systemctl is-active -q eidolon-android-mini 2>/dev/null ||
            echo "[!] Android runs on from its old images, which stay in RAM until: systemctl restart eidolon-android-mini (sound and Bluetooth stop for that time, apps installed in it are gone)"'
}
