#!/usr/bin/env bash
# Build only libhwc2_compat_layer.so, with this project's libhybris patch,
# from a trimmed Halium 16 tree (same pins as ci/halium/gsi/pins.env). The
# library replaces the one in the LuneOS GSI inside the Android container, so
# no own GSI is needed. Made to fit a free GitHub runner: shallow sync, the
# projects in trim.txt left out, one build target.
#
#   EIDOLON_AOSP_TREE   where the Android tree goes (required)
#   EIDOLON_LIB_OUT     where the library and BUILD_INFO go (required)
#   OUT_DIR          Android build output (default: EIDOLON_AOSP_TREE/out)
#   EIDOLON_TRIM_KEEP   space-separated path prefixes to keep despite trim.txt
#   EIDOLON_DROP_GIT=1  delete the git objects after patching (about 20 GB)
#   JOBS             parallel jobs (default: nproc)
set -euo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"
PROJECT="$(cd "$HERE/../../.." && pwd)"
# shellcheck source=/dev/null
source "$PROJECT/ci/halium/gsi/pins.env"
TREE="${EIDOLON_AOSP_TREE:?set EIDOLON_AOSP_TREE}"
LIBOUT="${EIDOLON_LIB_OUT:?set EIDOLON_LIB_OUT}"
JOBS="${JOBS:-$(nproc)}"
die() { echo "[!] $*" >&2; exit 1; }
log() { echo "[*] $(date -u +%H:%M:%S) $*"; }
space() { df -h "$TREE" "${OUT_DIR:-$TREE}" | sed 's/^/    /'; }

for t in repo git python3 patch readelf; do
    command -v "$t" >/dev/null || die "missing $t"
done
[ "$(uname -m)" = x86_64 ] || die "Android builds only on x86_64 Linux"
mkdir -p "$TREE" "$LIBOUT"
cd "$TREE"
[ -d .repo ] && die "$TREE already holds a tree; this script starts from an empty directory"

export GIT_AUTHOR_NAME=eidolon-build GIT_AUTHOR_EMAIL=eidolon-build@localhost
export GIT_COMMITTER_NAME=eidolon-build GIT_COMMITTER_EMAIL=eidolon-build@localhost

log "repo init (shallow)"
repo init -q -u "$MANIFEST_URL" -b "$MANIFEST_BRANCH" --depth=1 -g default,-darwin,-mips --git-lfs
git -C .repo/manifests fetch -q origin "$MANIFEST_BRANCH"
git -C .repo/manifests checkout -q "$MANIFEST_COMMIT"
mkdir -p .repo/local_manifests
cat > .repo/local_manifests/eidolon.xml <<XML
<?xml version="1.0" encoding="UTF-8"?>
<manifest>
  <remote name="eidolon-github" fetch="https://github.com" />
  <project path="device/halium/halium_arm64" name="$DEVICE_REPO" remote="eidolon-github"
           revision="$DEVICE_COMMIT" upstream="$DEVICE_BRANCH" clone-depth="50" />
</manifest>
XML

# Projects the hybris-patches change must stay: their directory names.
hp="$(mktemp -d)"
git clone -q --depth 1 -b "$MANIFEST_BRANCH" https://github.com/Halium/hybris-patches.git "$hp"
patched="$(cd "$hp" && find . -name '*.patch' -printf '%h\n' | sed 's|^\./||' | sort -u | tr '\n' ' ')"
rm -rf "$hp"
repo manifest > "$TREE/.repo/merged.xml"
python3 "$HERE/trim_manifest.py" "$TREE/.repo/merged.xml" "$HERE/trim.txt" \
    --keep "${EIDOLON_TRIM_KEEP:-}" --patched "$patched" > .repo/local_manifests/eidolon-trim.xml

log "repo sync"
repo sync -q -c -j"$JOBS" --force-sync --no-clone-bundle --no-tags --optimized-fetch --no-manifest-update
[ "$(git -C device/halium/halium_arm64 rev-parse HEAD)" = "$DEVICE_COMMIT" ] || die "device tree not at $DEVICE_COMMIT"
log "synced"; space
du -sh -- */ 2>/dev/null | sort -rh | head -n 15 | sed 's/^/    /'
du -sh .repo prebuilts/* external 2>/dev/null | sort -rh | head -n 12 | sed 's/^/    /'

log "hybris-patches"
hybris-patches/apply-patches.sh
for p in "$PROJECT"/ci/halium/patches/libhybris-*.patch; do
    log "patch $(basename "$p")"
    patch -d vendor/halium/libhybris -p1 --forward < "$p"
done

{
    echo "manifest=$MANIFEST_URL@$MANIFEST_COMMIT (projects at their branch heads on $(date -u +%F))"
    echo "device=$DEVICE_REPO@$DEVICE_COMMIT"
    echo "lunch=$LUNCH_PRODUCT-$LUNCH_RELEASE-$LUNCH_VARIANT"
    echo "libhybris=$(git -C vendor/halium/libhybris rev-parse HEAD)"
    echo "hybris-patches=$(git -C hybris-patches rev-parse HEAD)"
    echo "frameworks/native=$(git -C frameworks/native rev-parse HEAD)"
    echo "project=$(git -C "$PROJECT" rev-parse HEAD)"
    for p in "$PROJECT"/ci/halium/patches/libhybris-*.patch; do
        echo "patch=$(basename "$p") $(sha256sum "$p" | cut -d' ' -f1)"
    done
    echo "trim_keep=${EIDOLON_TRIM_KEEP:-}"
} > "$LIBOUT/BUILD_INFO"

if [ "${EIDOLON_DROP_GIT:-0}" = 1 ]; then
    # Projects synced back on a failed build get fresh objects of their own.
    log "dropping git objects of the synced projects"
    rm -rf .repo/project-objects .repo/projects
    space
fi

log "build libhwc2_compat_layer ($LUNCH_PRODUCT $LUNCH_RELEASE $LUNCH_VARIANT)"
set +u
# shellcheck source=/dev/null
source build/envsetup.sh
export TARGET_PRODUCT="$LUNCH_PRODUCT" TARGET_RELEASE="$LUNCH_RELEASE" TARGET_BUILD_VARIANT="$LUNCH_VARIANT"
# Modules of left-out projects only fail when something being built needs them.
export ALLOW_MISSING_DEPENDENCIES=true
# When the build stops on a file of a left-out project (a Soong namespace, an
# imported Android.bp, a makefile), sync that project and try again. The
# projects added this way are listed in BUILD_INFO for trim.txt.
buildlog="$LIBOUT/build-attempt.log"
added=""
for attempt in $(seq 1 "${EIDOLON_RETRIES:-25}"); do
    if m -j"$JOBS" libhwc2_compat_layer 2>&1 | tee "$buildlog"; then
        break
    fi
    want="$(python3 "$HERE/missing_projects.py" "$buildlog" .repo/merged.xml \
        .repo/local_manifests/eidolon-trim.xml --top "$TREE")"
    [ -n "$want" ] || { set -u; die "build failed and asked for no left-out project (attempt $attempt)"; }
    for name in $want; do
        log "attempt $attempt asks for $name: syncing it"
        grep -vF "name=\"$name\"" .repo/local_manifests/eidolon-trim.xml > .repo/eidolon-trim.new
        mv .repo/eidolon-trim.new .repo/local_manifests/eidolon-trim.xml
        added="$added $name"
    done
    # shellcheck disable=SC2086
    repo sync -q -c -j"$JOBS" --force-sync --no-clone-bundle --no-tags --no-manifest-update $want
    echo "kept_on_retry=$want" >> "$LIBOUT/BUILD_INFO"
    space
    [ "$attempt" -lt "${EIDOLON_RETRIES:-25}" ] || { set -u; die "still failing after $attempt attempts"; }
done
set -u
rm -f "$buildlog"
[ -n "$added" ] && log "projects synced on request:$added"
log "built"; space

out="${OUT_DIR:-$TREE/out}/target/product/halium_arm64"
lib="$out/system/lib64/libhwc2_compat_layer.so"
[ -f "$lib" ] || lib="$(find "$out" -path '*/lib64/libhwc2_compat_layer.so' -not -path '*/symbols/*' | head -n 1)"
[ -f "$lib" ] || die "libhwc2_compat_layer.so not found under $out"
cp "$lib" "$LIBOUT/"
sym="$out/symbols/system/lib64/libhwc2_compat_layer.so"
[ -f "$sym" ] && cp "$sym" "$LIBOUT/libhwc2_compat_layer.unstripped.so"
for f in hwc2_compat_display_get_configs hwc2_compat_display_set_active_config; do
    readelf -W --dyn-syms "$LIBOUT/libhwc2_compat_layer.so" | grep -qw "$f" || die "$f not exported"
done
(cd "$LIBOUT" && sha256sum libhwc2_compat_layer.so >> BUILD_INFO)
log "done: $LIBOUT/libhwc2_compat_layer.so exports get_configs and set_active_config"
