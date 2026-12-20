#!/usr/bin/env bash
# Builds linux-msm's qrtr (libqrtr, qrtr-lookup), pd-mapper, rmtfs and
# tqftpserv for the live Arch root, natively on an arm64 runner, from the
# commits in ci/live/qcom-tools.env. Output: eidolon-qcom-tools.tar.gz with
# usr/local/{bin,lib} and each project's licence; make_live_rootfs.sh unpacks
# it into the root. The binaries find libqrtr in /usr/local/lib by RUNPATH and
# need only libraries every Arch Linux ARM root has (glibc, libudev, liblzma,
# libzstd). No service starts by itself: eidolon-coproc and eidolon-modem-start
# start them.
set -Eeuo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "$HERE/qcom-tools.env"
WS="${TOOLS_WORKSPACE:?Set TOOLS_WORKSPACE to an empty folder}"
OUT="${ARTIFACT_DIR:?Set ARTIFACT_DIR}"
[ "$(uname -m)" = aarch64 ] || { echo "[!] Run this on an arm64 machine." >&2; exit 2; }
mkdir -p "$WS" "$OUT"
STAGE="$WS/stage"
P=/usr/local

fetch_pinned() {
    local name="$1" commit="$2" dir="$WS/$1"
    echo "[*] linux-msm/$name @ $commit"
    git init -q "$dir"
    git -C "$dir" fetch -q --depth=1 "https://github.com/linux-msm/$name.git" "$commit"
    git -C "$dir" checkout -q --detach FETCH_HEAD
    [ "$(git -C "$dir" rev-parse HEAD)" = "$commit" ] || { echo "[!] $name is not at $commit" >&2; exit 1; }
    install -D -m 0644 "$dir/LICENSE" "$STAGE$P/share/licenses/$name/LICENSE"
}
fetch_pinned qrtr "$QRTR_COMMIT"
fetch_pinned pd-mapper "$PD_MAPPER_COMMIT"
fetch_pinned rmtfs "$RMTFS_COMMIT"
fetch_pinned tqftpserv "$TQFTPSERV_COMMIT"

# libqrtr and qrtr-lookup (no qrtr-ns: the kernel has its own name service).
meson setup "$WS/qrtr/build" "$WS/qrtr" --prefix="$P" --libdir=lib \
    -Dqrtr-ns=disabled -Dsystemd-service=disabled
ninja -C "$WS/qrtr/build"
DESTDIR="$STAGE" meson install -C "$WS/qrtr/build" --no-rebuild
QCFLAGS="-Wall -O2 -I$STAGE$P/include"
QLDFLAGS="-L$STAGE$P/lib"

# Make builds: keep the checked-in generated QMI sources newer than their
# .qmi, so make never asks for qmic.
for d in pd-mapper rmtfs; do find "$WS/$d" -name '*.c' -exec touch {} +; done
make -C "$WS/pd-mapper" CFLAGS="$QCFLAGS" LDFLAGS="$QLDFLAGS -lqrtr -llzma" pd-mapper
make -C "$WS/rmtfs" CFLAGS="$QCFLAGS" LDFLAGS="$QLDFLAGS -lqrtr -ludev -lpthread" rmtfs
install -D -m 0755 "$WS/pd-mapper/pd-mapper" "$STAGE$P/bin/pd-mapper"
install -D -m 0755 "$WS/rmtfs/rmtfs" "$STAGE$P/bin/rmtfs"

PKG_CONFIG_SYSROOT_DIR="$STAGE" PKG_CONFIG_PATH="$STAGE$P/lib/pkgconfig" meson setup "$WS/tqftpserv/build" "$WS/tqftpserv" \
    --prefix="$P" -Dc_args="-I$STAGE$P/include" -Dc_link_args="-L$STAGE$P/lib"
ninja -C "$WS/tqftpserv/build"
install -D -m 0755 "$WS/tqftpserv/build/tqftpserv" "$STAGE$P/bin/tqftpserv"

# The libqrtr.pc and headers are not needed in the root.
rm -rf -- "$STAGE$P/include" "$STAGE$P/lib/pkgconfig"
ALLOWED="libqrtr.so.1 libudev.so.1 liblzma.so.5 libzstd.so.1 libc.so.6 libpthread.so.0 ld-linux-aarch64.so.1"
for f in "$STAGE$P"/bin/*; do
    case "$(head -c 4 "$f" | od -An -c | tr -d ' ')" in *ELF*) ;; *) continue ;; esac
    patchelf --set-rpath "$P/lib" "$f"
    strip "$f"
    for n in $(readelf -d "$f" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p'); do
        case " $ALLOWED " in *" $n "*) ;; *) echo "[!] ${f##*/} needs $n, which an Arch root may lack" >&2; exit 1 ;; esac
    done
    readelf -d "$f" | grep -q "RUNPATH.*\[$P/lib\]" || { echo "[!] ${f##*/} has no RUNPATH" >&2; exit 1; }
    echo "[+] ${f##*/}: $(readelf -d "$f" | sed -n 's/.*(NEEDED).*\[\(.*\)\]/\1/p' | tr '\n' ' ')"
done
strip "$STAGE$P"/lib/libqrtr.so.*.*
for b in pd-mapper rmtfs tqftpserv qrtr-lookup; do
    [ -x "$STAGE$P/bin/$b" ] || { echo "[!] $b was not built" >&2; exit 1; }
done
{
    echo "qrtr=$QRTR_COMMIT"
    echo "pd-mapper=$PD_MAPPER_COMMIT"
    echo "rmtfs=$RMTFS_COMMIT"
    echo "tqftpserv=$TQFTPSERV_COMMIT"
    echo "built_on=$(. /etc/os-release && echo "$PRETTY_NAME") $(ldd --version | head -n 1)"
} > "$STAGE$P/share/licenses/eidolon-qcom-tools.txt"
tar -C "$STAGE" --owner=0 --group=0 --numeric-owner -czf "$OUT/eidolon-qcom-tools.tar.gz" usr
tar -tzvf "$OUT/eidolon-qcom-tools.tar.gz"
