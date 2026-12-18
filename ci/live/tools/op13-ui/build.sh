#!/usr/bin/env bash
# Builds op13-ui, the on-screen installer: LVGL (pinned commit) + DejaVu Sans
# (embedded, for Cyrillic) + op13-ui.c, one static binary.
#
#   build.sh OUT [WORKDIR]
#
# CC (default "${CROSS_COMPILE}gcc") picks the compiler: the live CI job sets
# CROSS_COMPILE=aarch64-linux-gnu-; a host gcc works too for a compile check.
# OP13_UI_STATIC=0 links dynamically (host checks only).
# Licences of LVGL (MIT) and DejaVu fonts go next to OUT as OUT.licenses.
set -euo pipefail

LVGL_URL=https://github.com/lvgl/lvgl.git
LVGL_COMMIT=a57f5f6880774798fed780267f0c7f7ed28e4973   # v9.6.1
FONT_URL=https://github.com/dejavu-fonts/dejavu-fonts/releases/download/version_2_37/dejavu-fonts-ttf-2.37.tar.bz2
FONT_SHA256=fa9ca4d13871dd122f61258a80d01751d603b4d3ee14095d65453b4e846e17d7

out=${1:?usage: build.sh OUT [WORKDIR]}
here=$(cd "$(dirname "$0")" && pwd)
work=${2:-$(mktemp -d)}
mkdir -p "$work"
work=$(cd "$work" && pwd)
CC=${CC:-${CROSS_COMPILE:-}gcc}
static=${OP13_UI_STATIC:-1}

lvgl=$work/lvgl
if [ ! -f "$lvgl/.op13-$LVGL_COMMIT" ]; then
    rm -rf "$lvgl"
    git init -q "$lvgl"
    git -C "$lvgl" fetch -q --depth 1 "$LVGL_URL" "$LVGL_COMMIT"
    git -C "$lvgl" checkout -q FETCH_HEAD
    [ "$(git -C "$lvgl" rev-parse HEAD)" = "$LVGL_COMMIT" ] || { echo "build.sh: wrong LVGL commit" >&2; exit 1; }
    touch "$lvgl/.op13-$LVGL_COMMIT"
fi

fontdir=$work/font
if [ ! -f "$fontdir/DejaVuSans.ttf" ]; then
    mkdir -p "$fontdir/dl"
    [ -f "$fontdir/dl/dejavu.tar.bz2" ] || curl -fsSL --retry 3 -o "$fontdir/dl/dejavu.tar.bz2" "$FONT_URL"
    echo "$FONT_SHA256  $fontdir/dl/dejavu.tar.bz2" | sha256sum -c - >/dev/null
    tar -xjf "$fontdir/dl/dejavu.tar.bz2" -C "$fontdir/dl" \
        dejavu-fonts-ttf-2.37/ttf/DejaVuSans.ttf dejavu-fonts-ttf-2.37/LICENSE
    cp "$fontdir/dl/dejavu-fonts-ttf-2.37/ttf/DejaVuSans.ttf" "$fontdir/dl/dejavu-fonts-ttf-2.37/LICENSE" "$fontdir/"
fi

gen=$work/gen
mkdir -p "$gen"
python3 -I - "$fontdir/DejaVuSans.ttf" "$gen/op13_font.c" <<'PY'
import sys
data = open(sys.argv[1], "rb").read()
with open(sys.argv[2], "w") as f:
    f.write("/* DejaVu Sans 2.37, see the DejaVu licence */\n")
    f.write("const unsigned int op13_font_ttf_len = %d;\n" % len(data))
    f.write("const unsigned char op13_font_ttf[] = {\n")
    for i in range(0, len(data), 16):
        f.write(",".join(str(b) for b in data[i:i + 16]) + ",\n")
    f.write("};\n")
PY

cflags=(-Os -std=gnu11 -ffunction-sections -fdata-sections -DLV_CONF_INCLUDE_SIMPLE
        -I"$here" -I"$lvgl" -I"$lvgl/include" -I"$lvgl/include/lvgl" -w)
objs=$work/obj
mkdir -p "$objs"
# All LVGL C sources: what lv_conf.h leaves off compiles to nothing.
mapfile -t srcs < <(cd "$lvgl" && find src -name '*.c' | sort)
pids=()
jobs=$(nproc 2>/dev/null || echo 4)
i=0
for s in "${srcs[@]}"; do
    o=$objs/$(echo "$s" | tr '/' '_').o
    "$CC" "${cflags[@]}" -c "$lvgl/$s" -o "$o" &
    pids+=($!)
    i=$((i + 1))
    if [ $((i % jobs)) -eq 0 ]; then
        for p in "${pids[@]}"; do wait "$p"; done
        pids=()
    fi
done
for p in "${pids[@]}"; do wait "$p"; done

ldflags=(-Wl,--gc-sections -pthread -lm)
[ "$static" = 1 ] && ldflags=(-static "${ldflags[@]}")
"$CC" -Os -std=gnu11 -Wall -Wno-unused-function -DLV_CONF_INCLUDE_SIMPLE \
    -I"$here" -I"$lvgl" -I"$lvgl/include" -I"$lvgl/include/lvgl" \
    "$here/op13-ui.c" "$gen/op13_font.c" "$objs"/*.o -o "$out" "${ldflags[@]}"

{
    echo "op13-ui is built from LVGL $LVGL_COMMIT ($LVGL_URL) and DejaVu Sans 2.37."
    echo
    echo "===== LVGL licence ====="
    cat "$lvgl/LICENCE.txt"
    echo
    echo "===== DejaVu fonts licence ====="
    cat "$fontdir/LICENSE"
} > "$out.licenses"
echo "build.sh: $out ($(wc -c < "$out") bytes)"
