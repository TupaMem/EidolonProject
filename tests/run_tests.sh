#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

python3 -m unittest discover -s "$ROOT/tests" -p 'test_*.py' -v

for script in "$ROOT"/installer/*.sh "$ROOT"/ci/kleaf/*.sh "$ROOT"/ci/linux/*.sh "$ROOT"/ci/seed/*.sh "$ROOT"/ci/boot/*.sh "$ROOT"/ci/halium/gsi/*.sh "$ROOT"/ci/halium/hwc2/*.sh "$ROOT"/ci/mainline/*.sh "$ROOT"/scripts/host/*.sh \
              "$ROOT"/ci/live/*.sh "$ROOT"/scripts/live/*.sh; do
    bash -n "$script"
done
sh -n "$ROOT/installer/firmware_check.sh"
sh -n "$ROOT/installer/op13-restore.sh"
sh -n "$ROOT/ci/seed/qemu/init"
sh -n "$ROOT/ci/seed/apply-caps"
for s in "$ROOT"/packages/op13-modules/op13-load-modules "$ROOT"/packages/op13-android/op13-android-*; do sh -n "$s"; done
sh -n "$ROOT/scripts/android_preflight.sh"
sh -n "$ROOT/scripts/arch_chroot.sh"
sh -n "$ROOT/ci/mainline/chain/init"
sh -n "$ROOT/ci/mainline/initramfs/init"
sh -n "$ROOT/ci/live/stage1/init"
sh -n "$ROOT/ci/live/stage2/init"
sh -n "$ROOT/ci/boot/init"
