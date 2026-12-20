#!/usr/bin/env bash
# Builds the boot images exactly as scripts/live/eidolon-live-arch.sh does for a
# phone (same script, EIDOLON_BUILD_ONLY=1), then checks them without a phone:
# scripts/ci/image_check.py (header, kernel, ramdisk, root) and
# scripts/ci/qemu_boot.py (the image with the root inside, booted in QEMU).
#
#   KERNEL=lineage|rebuilt|RUN_ID INITS="handover systemd" \
#   WORK=DIR OUT=DIR [LIVE_RUN=RUN_ID] [PROFILE=profiles/device/oneplus-dodge.toml] \
#   bash scripts/ci/image-check.sh
#
# KERNEL=lineage runs busybox only (that kernel has no devtmpfs/fhandle).
# The SSH key in the root is made here for this check and thrown away.
# Needs gh (GH_TOKEN), and the tools eidolon-live-arch.sh lists. Writes OUT/:
# summary.md, check-*.log, qemu-*.log. Exit status: 1 if any check failed.
set -Euo pipefail

REPO="$(cd "$(dirname "$0")/../.." && pwd)"
KERNEL="${KERNEL:-rebuilt}"
INITS="${INITS:-}"
WORK="${WORK:?Set WORK to a work folder}"
OUT="${OUT:?Set OUT to a report folder}"
PROFILE="${PROFILE:-$REPO/profiles/device/oneplus-dodge.toml}"
LIVE_RUN="${LIVE_RUN:-}"
case "$KERNEL" in lineage|rebuilt|[1-9]*) ;; *) echo "[!] KERNEL must be lineage, rebuilt or a run id" >&2; exit 2 ;; esac
case "$LIVE_RUN" in ""|[1-9]*) ;; *) echo "[!] LIVE_RUN must be a run id" >&2; exit 2 ;; esac
[ "$KERNEL" = lineage ] && INITS=busybox
[ -n "$INITS" ] || INITS="handover systemd"
mkdir -p "$WORK" "$OUT"
WORK="$(cd "$WORK" && pwd)"; OUT="$(cd "$OUT" && pwd)"
SUMMARY="$OUT/summary.md"

# One live-lineage run for every image of this check: the newest successful
# one that still has the artifact eidolon-live-arch.sh looks for (its name
# prefix is read from that script, so a rename there follows).
if [ -z "$LIVE_RUN" ]; then
    prefix="$(grep -o 'startswith("[A-Za-z0-9_-]*live-lineage-")' "$REPO/scripts/live/eidolon-live-arch.sh" | head -n 1 | cut -d'"' -f2)"
    repo="${EIDOLON_GH_REPO:-TupaMem/EidolonProject}"
    for id in $(gh api "repos/$repo/actions/workflows/live-lineage.yml/runs?status=success&per_page=10" --jq '.workflow_runs[].id'); do
        n="$(gh api "repos/$repo/actions/runs/$id/artifacts" \
            --jq "[.artifacts[] | select(.expired | not) | select(.name | startswith(\"$prefix\"))] | length")"
        if [ "${n:-0}" -gt 0 ]; then LIVE_RUN="$id"; break; fi
    done
    [ -n "$LIVE_RUN" ] || { echo "[!] no live-lineage run with a $prefix artifact" >&2; exit 1; }
    echo "[*] live-lineage run $LIVE_RUN (newest with a $prefix artifact)"
fi

KEY="$WORK/check-key"
[ -f "$KEY.pub" ] || ssh-keygen -q -t ed25519 -N '' -C image-check-throwaway -f "$KEY"

# KEY=VALUE from build-only.env, as data.
val() { sed -n "s/^$1=//p" "$WORK/build-only.env" | head -n 1; }

rc=0
for init in $INITS; do
    tag="$KERNEL-$init"
    echo "::group::build $tag"
    rm -f "$WORK/build-only.env"
    EIDOLON_NO_PULL=1 EIDOLON_BUILD_ONLY=1 EIDOLON_WORK="$WORK" EIDOLON_KERNEL="$KERNEL" EIDOLON_INIT="$init" \
        SSH_PUBKEY="$KEY.pub" bash "$REPO/scripts/live/eidolon-live-arch.sh" $LIVE_RUN 2>&1 | tee "$OUT/build-$tag.log"
    built=${PIPESTATUS[0]}
    echo "::endgroup::"
    if [ "$built" != 0 ] || [ ! -f "$WORK/build-only.env" ]; then
        printf '### %s\n\n❌ the image did not build (eidolon-live-arch.sh exit %s); see build-%s.log\n\n' \
            "$tag" "$built" "$tag" >> "$SUMMARY"
        rc=1; continue
    fi
    img="$(val IMG)"; mono="$(val IMG_MONO)"; root="$(val ROOT)"; vb="$(val VENDOR_BOOT)"
    ksrc=(); kb="$(val STOCK_BOOT)"; ki="$(val KERNEL_IMAGE)"
    [ -n "$kb" ] && ksrc=(--stock-boot "$kb")
    [ -n "$ki" ] && ksrc=(--kernel "$ki")
    echo "::group::static check $tag"
    python3 "$REPO/scripts/ci/image_check.py" --image "$img" --root "$root" "${ksrc[@]}" \
        --stage2 "$REPO/ci/live/stage2/init" --init "$init" --profile "$PROFILE" \
        --title "Static check: $tag, root over USB ($(basename "$img"))" --report "$SUMMARY" \
        --extract-dir "$WORK" 2>&1 | tee "$OUT/check-$tag.log"
    [ "${PIPESTATUS[0]}" = 0 ] || rc=1
    # The image with the root inside: over the buffer is not a failure on
    # the phone (eidolon-live-arch.sh then sends the root over USB).
    python3 "$REPO/scripts/ci/image_check.py" --image "$mono" "${ksrc[@]}" \
        --stage2 "$REPO/ci/live/stage2/init" --init "$init" --profile "$PROFILE" --size-warn \
        --title "Static check: $tag, root inside ($(basename "$mono"))" --report "$SUMMARY" \
        2>&1 | tee "$OUT/check-$tag-mono.log"
    [ "${PIPESTATUS[0]}" = 0 ] || rc=1
    echo "::endgroup::"
    echo "::group::QEMU $tag"
    vbargs=()
    [ -f "$vb" ] && vbargs=(--vendor-boot "$vb")
    python3 "$REPO/scripts/ci/qemu_boot.py" --image "$mono" --init "$init" "${vbargs[@]}" \
        --log "$OUT/qemu-$tag.log" --summary "$SUMMARY" --title "QEMU boot: $tag" 2>&1 | tee "$OUT/qemu-$tag.txt"
    [ "${PIPESTATUS[0]}" = 0 ] || rc=1
    echo "::endgroup::"
    # Room for the next one (the root stays: the next init reuses it).
    rm -f -- "$img" "$mono"
    [ -d "$WORK/root" ] && chmod -R u+rwX "$WORK/root"
    rm -rf -- "$WORK/root"
done
exit "$rc"
