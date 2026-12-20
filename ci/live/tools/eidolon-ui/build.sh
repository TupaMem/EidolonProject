#!/usr/bin/env bash
# Builds eidolon-ui, the on-screen installer: LVGL (pinned commit) + Roboto and
# Material Icons (embedded, pinned, checksummed) + eidolon-ui.c, one static binary.
#
#   build.sh OUT [WORKDIR]
#
# CC (default "${CROSS_COMPILE}gcc") picks the compiler: the live CI job sets
# CROSS_COMPILE=aarch64-linux-gnu-; a host gcc works too for a compile check.
# EIDOLON_UI_STATIC=0 links dynamically (host checks only).
# Licences of LVGL (MIT), Roboto and Material Icons (Apache 2.0) go next to
# OUT as OUT.licenses.
set -euo pipefail

LVGL_URL=https://github.com/lvgl/lvgl.git
LVGL_COMMIT=a57f5f6880774798fed780267f0c7f7ed28e4973   # v9.6.1
# Fonts, embedded: Roboto (text, Cyrillic) and Material Icons, both Apache 2.0.
ROBOTO_URL=https://github.com/googlefonts/roboto.git
ROBOTO_COMMIT=ab4876f650a4aeb9b661c83fee47f908c739bb70   # v2.138
ICONS_URL=https://github.com/google/material-design-icons.git
ICONS_COMMIT=10ecc14790612ca8fd164e3f4ffe9c16fc50d5b7
FONT_SHA256="56a45233d29f11b4dfb86d248e921939d115778f87325e7ae8cc108383d6664d  Roboto-Regular.ttf
2879a5ecb7fbfa13a7fc3e2cdd7fecbf73aa45e91b541dfdfa2c442eed0aac21  Roboto-Medium.ttf
c71d239df91726fc519c6eb72d318ec65820627232b2f796219e87dcf35d0ab4  LICENSE.roboto
ef149f08bdd2ff09a4e2c8573476b7b0f3fbb15b623954ade59899e7175bedda  MaterialIcons-Regular.ttf
58d1e17ffe5109a7ae296caafcadfdbe6a7d176f0bc4ab01e12a689b0499d8bd  LICENSE.icons"

out=${1:?usage: build.sh OUT [WORKDIR]}
here=$(cd "$(dirname "$0")" && pwd)
work=${2:-$(mktemp -d)}
mkdir -p "$work"
work=$(cd "$work" && pwd)
CC=${CC:-${CROSS_COMPILE:-}gcc}
static=${EIDOLON_UI_STATIC:-1}

lvgl=$work/lvgl
if [ ! -f "$lvgl/.eidolon-$LVGL_COMMIT" ]; then
    rm -rf "$lvgl"
    git init -q "$lvgl"
    git -C "$lvgl" fetch -q --depth 1 "$LVGL_URL" "$LVGL_COMMIT"
    git -C "$lvgl" checkout -q FETCH_HEAD
    [ "$(git -C "$lvgl" rev-parse HEAD)" = "$LVGL_COMMIT" ] || { echo "build.sh: wrong LVGL commit" >&2; exit 1; }
    touch "$lvgl/.eidolon-$LVGL_COMMIT"
fi

# One file at a time from a pinned commit, without the repositories' history.
fetch_files() {  # URL COMMIT DIR FILE...
    local url=$1 commit=$2 dir=$3
    shift 3
    if [ ! -f "$dir/.eidolon-$commit" ]; then
        rm -rf "$dir"
        git init -q "$dir"
        git -C "$dir" fetch -q --depth 1 --filter=blob:none "$url" "$commit"
        git -C "$dir" checkout -q FETCH_HEAD -- "$@"
        touch "$dir/.eidolon-$commit"
    fi
}
fontdir=$work/fonts
mkdir -p "$fontdir"
fetch_files "$ROBOTO_URL" "$ROBOTO_COMMIT" "$work/roboto" src/hinted/Roboto-Regular.ttf src/hinted/Roboto-Medium.ttf LICENSE
fetch_files "$ICONS_URL" "$ICONS_COMMIT" "$work/micons" font/MaterialIcons-Regular.ttf LICENSE
cp "$work/roboto/src/hinted/Roboto-Regular.ttf" "$work/roboto/src/hinted/Roboto-Medium.ttf" "$fontdir/"
cp "$work/roboto/LICENSE" "$fontdir/LICENSE.roboto"
cp "$work/micons/font/MaterialIcons-Regular.ttf" "$fontdir/"
cp "$work/micons/LICENSE" "$fontdir/LICENSE.icons"
(cd "$fontdir" && echo "$FONT_SHA256" | sha256sum -c --quiet -) || { echo "build.sh: font checksum mismatch" >&2; exit 1; }

gen=$work/gen
mkdir -p "$gen"
python3 -I - "$gen/eidolon_fonts.c" "$fontdir/Roboto-Regular.ttf:eidolon_roboto" \
    "$fontdir/Roboto-Medium.ttf:eidolon_roboto_medium" "$fontdir/MaterialIcons-Regular.ttf:eidolon_icons" <<'PY'
import sys
with open(sys.argv[1], "w") as f:
    f.write("/* Roboto 2.138 and Material Icons, Apache 2.0: see eidolon-ui.licenses */\n")
    for arg in sys.argv[2:]:
        path, name = arg.rsplit(":", 1)
        data = open(path, "rb").read()
        f.write("const unsigned int %s_len = %d;\n" % (name, len(data)))
        f.write("const unsigned char %s[] = {\n" % name)
        for i in range(0, len(data), 24):
            f.write(",".join(str(b) for b in data[i:i + 24]) + ",\n")
        f.write("};\n")
PY

cflags=(-O2 -std=gnu11 -ffunction-sections -fdata-sections -DLV_CONF_INCLUDE_SIMPLE
        -I"$here" -I"$lvgl" -I"$lvgl/include" -I"$lvgl/include/lvgl" -w)
# LVGL objects are kept per lv_conf.h and compiler: a change in eidolon-ui.c alone
# rebuilds only that file (seconds), so the screen is quick to iterate on.
objs=$work/obj-$(cat "$here/lv_conf.h" <("$CC" -dumpmachine) <(echo "${cflags[*]}") | sha256sum | cut -c1-12)
mkdir -p "$objs"
# All LVGL C sources: what lv_conf.h leaves off compiles to nothing.
mapfile -t srcs < <(cd "$lvgl" && find src -name '*.c' | sort)
pids=()
jobs=$(nproc 2>/dev/null || echo 4)
i=0
for s in "${srcs[@]}"; do
    o=$objs/$(echo "$s" | tr '/' '_').o
    [ -s "$o" ] && continue
    "$CC" "${cflags[@]}" -c "$lvgl/$s" -o "$o.part" && mv "$o.part" "$o" &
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
"$CC" -O2 -std=gnu11 -Wall -Wno-unused-function -DLV_CONF_INCLUDE_SIMPLE \
    -I"$here" -I"$lvgl" -I"$lvgl/include" -I"$lvgl/include/lvgl" \
    "$here/eidolon-ui.c" "$gen/eidolon_fonts.c" "$objs"/*.o -o "$out" "${ldflags[@]}"

{
    echo "eidolon-ui is built from LVGL $LVGL_COMMIT ($LVGL_URL), Roboto 2.138"
    echo "($ROBOTO_URL $ROBOTO_COMMIT) and Material Icons ($ICONS_URL $ICONS_COMMIT)."
    echo
    echo "===== LVGL licence ====="
    cat "$lvgl/LICENCE.txt"
    echo
    echo "===== Roboto licence ====="
    cat "$fontdir/LICENSE.roboto"
    echo
    echo "===== Material Icons licence ====="
    cat "$fontdir/LICENSE.icons"
} > "$out.licenses"
echo "build.sh: $out ($(wc -c < "$out") bytes)"
