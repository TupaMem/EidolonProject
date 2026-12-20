#!/usr/bin/env bash
# Build the Halium 16 GSI (halium_arm64) with this project's libhybris
# patches (ci/halium/patches/libhybris-*.patch). Meant for a self-hosted
# runner (setup_runner.sh): it needs a few hundred GB and hours on the first
# run. The source tree stays in EIDOLON_AOSP_TREE between runs, so later builds
# only sync and rebuild what changed. The image stays on this machine.
#
#   EIDOLON_AOSP_TREE  where the Android tree lives (required)
#   EIDOLON_GSI_OUT    where the packaged GSI goes (default: EIDOLON_AOSP_TREE/../eidolon-gsi)
#   JOBS            parallel jobs (default: nproc)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PROJECT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=/dev/null
source "$HERE/pins.env"
TREE="${EIDOLON_AOSP_TREE:?set EIDOLON_AOSP_TREE to the Android tree directory}"
OUT="${EIDOLON_GSI_OUT:-$(dirname "$TREE")/eidolon-gsi}"
JOBS="${JOBS:-$(nproc)}"
die() { echo "[!] $*" >&2; exit 1; }
log() { echo "[*] $*"; }

for t in repo git python3 simg2img debugfs file; do
    command -v "$t" >/dev/null || die "missing $t (see ci/halium/gsi/setup_runner.sh)"
done
[ "$(uname -m)" = x86_64 ] || die "Android builds only on x86_64 Linux"

mkdir -p "$TREE" "$OUT"
cd "$TREE"
first=1; [ -d .repo ] && first=0
need=$MIN_FREE_GIB_AGAIN; [ "$first" = 1 ] && need=$MIN_FREE_GIB_FIRST
free=$(( $(df -Pk . | awk 'NR==2 {print $4}') / 1024 / 1024 ))
[ "$free" -ge "$need" ] || die "$free GiB free in $TREE, need $need GiB"
log "tree $TREE ($free GiB free), $JOBS jobs"

export GIT_AUTHOR_NAME=eidolon-build GIT_AUTHOR_EMAIL=eidolon-build@localhost
export GIT_COMMITTER_NAME=eidolon-build GIT_COMMITTER_EMAIL=eidolon-build@localhost

if [ "$first" = 1 ]; then
    repo init -q -u "$MANIFEST_URL" -b "$MANIFEST_BRANCH" --git-lfs
else
    # Drop what the last run applied (hybris-patches, our patches).
    repo forall -c 'git reset -q --hard && git clean -qfd' || true
fi
git -C .repo/manifests fetch -q origin "$MANIFEST_BRANCH"
git -C .repo/manifests checkout -q "$MANIFEST_COMMIT"
mkdir -p .repo/local_manifests
cat > .repo/local_manifests/eidolon.xml <<XML
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="eidolon-github" fetch="https://github.com" />
  <project path="device/halium/halium_arm64" name="$DEVICE_REPO" remote="eidolon-github"
           revision="$DEVICE_COMMIT" upstream="$DEVICE_BRANCH" />
</manifest>
XML
log "repo sync"
repo sync -q -c -d -j"$JOBS" --force-sync --no-clone-bundle --no-tags --no-manifest-update
[ "$(git -C device/halium/halium_arm64 rev-parse HEAD)" = "$DEVICE_COMMIT" ] || die "device tree not at $DEVICE_COMMIT"

log "hybris-patches"
hybris-patches/apply-patches.sh --mb
for p in "$PROJECT"/ci/halium/patches/libhybris-*.patch; do
    log "patch $(basename "$p")"
    git -C vendor/halium/libhybris apply "$p"
done

log "build systemimage ($LUNCH_PRODUCT $LUNCH_RELEASE $LUNCH_VARIANT)"
set +u
# shellcheck source=/dev/null
source build/envsetup.sh
export TARGET_PRODUCT="$LUNCH_PRODUCT" TARGET_RELEASE="$LUNCH_RELEASE" TARGET_BUILD_VARIANT="$LUNCH_VARIANT"
m -j"$JOBS" systemimage
set -u

img="out/target/product/halium_arm64/system.img"
[ -f "$img" ] || die "no $img"
raw="$OUT/system.img"
if file "$img" | grep -q "Android sparse"; then simg2img "$img" "$raw"; else cp "$img" "$raw"; fi
lib=$(mktemp); trap 'rm -f "$lib"' EXIT
debugfs -R "dump /system/lib64/libhwc2_compat_layer.so $lib" "$raw" 2>/dev/null
for f in hwc2_compat_display_get_configs hwc2_compat_display_set_active_config; do
    grep -q "$f" "$lib" || die "$f missing from libhwc2_compat_layer.so"
done
log "libhwc2_compat_layer.so has get_configs and set_active_config"

stamp="$(date -u +%Y%m%d)"
name="eidolon-halium-16.0-$stamp-halium_arm64"
{
    echo "manifest=$MANIFEST_URL@$MANIFEST_COMMIT"
    echo "device=$DEVICE_REPO@$DEVICE_COMMIT"
    echo "lunch=$LUNCH_PRODUCT-$LUNCH_RELEASE-$LUNCH_VARIANT"
    echo "project=$(git -C "$PROJECT" rev-parse HEAD)"
    for p in "$PROJECT"/ci/halium/patches/libhybris-*.patch; do echo "patch=$(basename "$p") $(sha256sum "$p" | cut -d' ' -f1)"; done
} > "$OUT/BUILD_INFO"
tar -C "$OUT" -cjf "$OUT/$name.tar.bz2" system.img BUILD_INFO
rm -f "$raw"
(cd "$OUT" && sha256sum "$name.tar.bz2" > "$name.tar.bz2.sha256")
log "done: $OUT/$name.tar.bz2 ($(cut -d' ' -f1 "$OUT/$name.tar.bz2.sha256"))"
