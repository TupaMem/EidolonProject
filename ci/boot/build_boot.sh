#!/usr/bin/env bash
# Build boot, init_boot and vendor_boot for the full OS. NOT TESTED ON A PHONE.
#
#   LINEAGE_DIR=... KERNEL_DIR=... SEED_SHA256=... OUT=... WORKSPACE=... bash ci/boot/build_boot.sh
#
#   LINEAGE_DIR  output of scripts/lineage/lineage_extract.py (images/boot.img,
#                init_boot.img, vendor_boot.img of the pinned LineageOS build)
#   KERNEL_DIR   artifact of linux-kernel-build.yml (Image, modules.tar.gz,
#                kernel-release)
#   SEED_SHA256  eidolon-seed.sha256 from seed-image.yml ("SHA256 SIZE")
#
#   boot.img         LineageOS's boot header with the rebuilt kernel
#   vendor_boot.img  LineageOS's vendor_boot (device tree, command line,
#                    ramdisk) with every first-stage module swapped for the
#                    rebuilt one of the same name
#   init_boot.img    our early-boot ramdisk: ci/boot/init, static busybox,
#                    eidolon-lp, installer/eidolon-restore.sh, the seed checksum
#
# Runs on the PC or in CI; works only in WORKSPACE.
set -Eeuo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PROJECT_ROOT="$(cd "$HERE/../.." && pwd)"
# shellcheck source=../pins.env
source "$PROJECT_ROOT/ci/pins.env"
CROSS_COMPILE="${CROSS_COMPILE:-aarch64-linux-gnu-}"
JOBS="${JOBS:-$(nproc)}"

die() { echo "[!] $*" >&2; exit 1; }
for v in LINEAGE_DIR KERNEL_DIR SEED_SHA256 OUT WORKSPACE; do
    [ -n "${!v:-}" ] || die "$v is not set"
done
for f in "$LINEAGE_DIR/images/boot.img" "$LINEAGE_DIR/images/init_boot.img" "$LINEAGE_DIR/images/vendor_boot.img" \
         "$KERNEL_DIR/Image" "$KERNEL_DIR/modules.tar.gz" "$KERNEL_DIR/kernel-release" "$SEED_SHA256"; do
    [ -r "$f" ] || die "missing $f"
done
grep -qE '^[0-9a-f]{64} [0-9]+$' "$SEED_SHA256" || die "$SEED_SHA256 is not 'SHA256 SIZE'"
[ ! -e "$WORKSPACE" ] || [ -z "$(ls -A "$WORKSPACE")" ] || die "WORKSPACE $WORKSPACE is not empty"
case "$WORKSPACE" in "$PROJECT_ROOT"|"$PROJECT_ROOT"/*) die "WORKSPACE must be outside the project" ;; esac
mkdir -p "$WORKSPACE" "$OUT"
RELEASE="$(cat "$KERNEL_DIR/kernel-release")"
W="$WORKSPACE"

fetch_pinned() {
    local url="$1" commit="$2" dir="$3"
    echo "[*] $url @ $commit"
    mkdir -p "$dir"
    git -C "$dir" init -q
    git -C "$dir" remote add origin "$url"
    git -C "$dir" fetch -q --depth=1 origin "$commit"
    git -C "$dir" checkout -q --detach FETCH_HEAD
    [ "$(git -C "$dir" rev-parse HEAD)" = "$commit" ] || die "revision mismatch in $dir"
}
fetch_pinned "$MKBOOTIMG_URL" "$MKBOOTIMG_COMMIT" "$W/mkbootimg"
fetch_pinned "$BUSYBOX_URL" "$BUSYBOX_COMMIT" "$W/busybox"

echo "[*] Static aarch64 tools"
(
    cd "$W/busybox"
    make -s ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE" defconfig
    sed -i -e 's/^# CONFIG_STATIC is not set$/CONFIG_STATIC=y/' \
        -e 's/^CONFIG_TC=y$/# CONFIG_TC is not set/' \
        -e 's/^CONFIG_FEATURE_TC_INGRESS=y$/# CONFIG_FEATURE_TC_INGRESS is not set/' .config
    make -s ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE" oldconfig </dev/null >/dev/null
    for opt in STATIC INSMOD LOSETUP SWITCH_ROOT SHA256SUM MOUNT FEATURE_MOUNT_LOOP SEQ TR GREP SED HEAD; do
        grep -q "^CONFIG_$opt=y$" .config || die "busybox lacks CONFIG_$opt"
    done
    make -s ARCH=arm64 CROSS_COMPILE="$CROSS_COMPILE" -j"$JOBS" busybox 2>/dev/null
)
"${CROSS_COMPILE}gcc" -static -Os -Wall -Wextra -Werror -o "$W/eidolon-lp" "$HERE/eidolon-lp.c"
"${CROSS_COMPILE}strip" "$W/eidolon-lp" "$W/busybox/busybox"

unpack() {  # IMAGE DIR -> mkbootimg arguments, one per line, in DIR/args
    python3 "$W/mkbootimg/unpack_bootimg.py" --boot_img "$1" --out "$2" --format=mkbootimg -0 > "$2.args0"
    tr '\0' '\n' < "$2.args0" > "$2/args"
}
mkboot() {  # DIR OUTPUT-OPTION OUTPUT
    local -a args
    mapfile -t args < "$1/args"
    python3 "$W/mkbootimg/mkbootimg.py" "${args[@]}" "$2" "$3"
}
compression() {
    case "$(head -c 4 "$1" | od -An -tx1 | tr -d ' \n')" in
        02214c18) echo lz4 ;;
        1f8b*) echo gzip ;;
        *) echo none ;;
    esac
}

echo "[*] boot.img: rebuilt kernel $RELEASE"
mkdir -p "$W/boot"
unpack "$LINEAGE_DIR/images/boot.img" "$W/boot"
grep -qx -- '--kernel' "$W/boot/args" || die "LineageOS boot.img has no kernel"
cp "$KERNEL_DIR/Image" "$W/boot/kernel"
mkboot "$W/boot" --output "$OUT/boot.img"

echo "[*] vendor_boot.img: rebuilt first-stage modules"
mkdir -p "$W/vb" "$W/modules"
tar -C "$W/modules" -xzf "$KERNEL_DIR/modules.tar.gz"
unpack "$LINEAGE_DIR/images/vendor_boot.img" "$W/vb"
swapped=0
for frag in "$W"/vb/vendor_ramdisk*; do
    [ -f "$frag" ] || continue
    kind="$(compression "$frag")"
    case "$kind" in
        lz4) lz4 -dc "$frag" > "$frag.cpio" ;;
        gzip) gzip -dc "$frag" > "$frag.cpio" ;;
        none) cp "$frag" "$frag.cpio" ;;
    esac
    if python3 "$HERE/ramdisk.py" has-modules "$frag.cpio"; then
        python3 "$HERE/ramdisk.py" swap-modules "$frag.cpio" "$frag.new" "$W/modules/lib/modules/$RELEASE"
        case "$kind" in
            lz4) lz4 -l -12 --favor-decSpeed -c "$frag.new" > "$frag" ;;
            gzip) gzip -9 -n -c "$frag.new" > "$frag" ;;
            none) cp "$frag.new" "$frag" ;;
        esac
        swapped=$((swapped + 1))
    fi
    rm -f "$frag.cpio" "$frag.new"
done
[ "$swapped" -ge 1 ] || die "no vendor_boot ramdisk holds modules"
mkboot "$W/vb" --vendor_boot "$OUT/vendor_boot.img"

echo "[*] init_boot.img: early-boot ramdisk"
mkdir -p "$W/ib"
unpack "$LINEAGE_DIR/images/init_boot.img" "$W/ib"
grep -qx -- '--ramdisk' "$W/ib/args" || die "LineageOS init_boot.img has no ramdisk"
cat > "$W/init_boot.spec" <<EOF
dir bin 0755
dir dev 0755
dir proc 0755
dir sys 0755
dir tmp 0755
dir mnt 0755
dir newroot 0755
dir eidolon 0755
file init $HERE/init 0755
file bin/busybox $W/busybox/busybox 0755
link bin/sh busybox
file bin/eidolon-lp $W/eidolon-lp 0755
file eidolon/eidolon-restore.sh $PROJECT_ROOT/installer/eidolon-restore.sh 0755
file eidolon/seed.sha256 $SEED_SHA256 0644
EOF
python3 "$HERE/ramdisk.py" pack "$W/init_boot.cpio" "$W/init_boot.spec"
lz4 -l -12 --favor-decSpeed -c "$W/init_boot.cpio" > "$W/ib/ramdisk"
mkboot "$W/ib" --output "$OUT/init_boot.img"

echo "[*] Checks"
for name in boot init_boot vendor_boot; do
    new="$(stat -c %s "$OUT/$name.img")"
    limit="$(stat -c %s "$LINEAGE_DIR/images/$name.img")"
    echo "    $name.img: $new bytes (partition $limit)"
    [ "$new" -le "$limit" ] || die "$name.img is larger than its partition"
done
python3 "$HERE/check_boot.py" --mkbootimg "$W/mkbootimg" --release "$RELEASE" \
    --image "$KERNEL_DIR/Image" --lineage-vendor-boot "$LINEAGE_DIR/images/vendor_boot.img" \
    --seed-sha256 "$SEED_SHA256" "$OUT" | tee "$OUT/boot-check.txt"

{
    echo "kernel_release=$RELEASE"
    echo "lineage=$(sed -n 's/^zip=//p' "$LINEAGE_DIR/MANIFEST.txt" 2>/dev/null)"
    echo "seed=$(cat "$SEED_SHA256")"
    echo "mkbootimg_commit=$MKBOOTIMG_COMMIT"
    echo "busybox_commit=$BUSYBOX_COMMIT"
    echo "flashable=untested"
    echo "device_tested=no"
} > "$OUT/BUILD_INFO.txt"
(cd "$OUT" && sha256sum ./*.img > SHA256SUMS)
echo "[+] $OUT: boot.img, init_boot.img, vendor_boot.img"
