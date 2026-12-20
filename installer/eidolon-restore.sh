#!/bin/sh
# Decide whether userdata holds the Arch root, and unpack it from the
# read-only base image (eidolon_seed) when userdata is empty.
#
# Runs in our initramfs (busybox sh) before switch_root, and in host tests.
# It only works on directories the caller mounted:
#
#   eidolon-restore.sh state  USERDATA_DIR
#       prints "arch"    Arch root present (USERDATA_DIR/eidolon/arch/etc/eidolon-arch)
#              "empty"   nothing but lost+found: a fresh install or a factory reset
#              "foreign" anything else; nothing is changed
#   eidolon-restore.sh unpack USERDATA_DIR SEED_DIR
#       copies SEED_DIR into USERDATA_DIR/eidolon/arch, only when the state is
#       "empty" and SEED_DIR carries the marker etc/eidolon-arch. The copy goes
#       to eidolon/arch.partial first and is renamed at the end, so an
#       interrupted unpack is never taken for a finished one.
#   eidolon-restore.sh verify SEED_DEVICE SHA256 SIZE
#       checks the first SIZE bytes of the seed device against SHA256.
#
# It never formats, never deletes outside USERDATA_DIR/eidolon/arch.partial and
# never touches a userdata that holds anything else.
set -eu

MARKER=etc/eidolon-arch

die() {
    echo "eidolon-restore: $*" >&2
    exit 1
}

state() {
    dir="$1"
    [ -d "$dir" ] || die "not a directory: $dir"
    if [ -f "$dir/eidolon/arch/$MARKER" ]; then
        echo arch
        return 0
    fi
    for entry in "$dir"/* "$dir"/.[!.]* "$dir"/..?*; do
        [ -e "$entry" ] || [ -L "$entry" ] || continue
        case "${entry##*/}" in
            lost+found) ;;
            *) echo foreign; return 0 ;;
        esac
    done
    echo empty
}

unpack() {
    dir="$1"
    seed="$2"
    [ -f "$seed/$MARKER" ] || die "the seed has no $MARKER; refusing to unpack it"
    now="$(state "$dir")"
    [ "$now" = empty ] || die "userdata is $now, not empty; nothing was changed"
    mkdir "$dir/eidolon"
    mkdir "$dir/eidolon/arch.partial"
    # cp -a keeps owners, modes, links and times. File capabilities are not
    # kept by busybox cp; the seed lists them in etc/eidolon-arch.caps and
    # eidolon-seed-caps.service puts them back on the first boot.
    (cd "$seed" && cp -a . "$dir/eidolon/arch.partial/")
    sync
    [ -f "$dir/eidolon/arch.partial/$MARKER" ] || die "copy is incomplete"
    mv "$dir/eidolon/arch.partial" "$dir/eidolon/arch"
    sync
    echo "eidolon-restore: Arch root unpacked into $dir/eidolon/arch"
}

verify() {
    dev="$1"
    want="$2"
    size="$3"
    case "$want" in
        *[!0-9a-f]*|"") die "bad SHA-256: $want" ;;
    esac
    [ "${#want}" -eq 64 ] || die "bad SHA-256: $want"
    case "$size" in
        *[!0-9]*|"") die "bad size: $size" ;;
    esac
    got="$(head -c "$size" "$dev" | sha256sum | cut -d' ' -f1)"
    [ "$got" = "$want" ] || die "seed checksum mismatch on $dev"
    echo "eidolon-restore: seed checksum ok"
}

case "${1:-}" in
    state) [ $# -eq 2 ] || die "usage: state USERDATA_DIR"; state "$2" ;;
    unpack) [ $# -eq 3 ] || die "usage: unpack USERDATA_DIR SEED_DIR"; unpack "$2" "$3" ;;
    verify) [ $# -eq 4 ] || die "usage: verify SEED_DEVICE SHA256 SIZE"; verify "$2" "$3" "$4" ;;
    *) die "usage: state|unpack|verify ..." ;;
esac
