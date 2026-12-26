# The container's Android images from this PC to the phone (its root is in RAM,
# so every boot needs them again). Sourced by eidolon-live-arch.sh and
# eidolon-android-try.sh.
put_android_images() {  # DIR SSH...: nothing to do if the phone has these
    local dir="$1"; shift
    ! "$@" cat /var/lib/eidolon/android/images/SHA256SUMS < /dev/null 2>/dev/null | cmp -s - "$dir/SHA256SUMS" || return 0
    echo "[*] Android images to the phone (about 2 GB)" >&2
    # Renamed into place: an image that is still mounted keeps its old file.
    tar -C "$dir" -cf - . | "$@" 'set -e; d=/var/lib/eidolon/android/images
        rm -rf "$d.new"; mkdir -p "$d.new"; tar -C "$d.new" -xf -; (cd "$d.new" && sha256sum --quiet -c SHA256SUMS)
        rm -rf "$d"; mv "$d.new" "$d"'
}
