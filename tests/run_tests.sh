#!/usr/bin/env bash
set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

python3 -m unittest discover -s "$ROOT/tests" -p 'test_*.py' -v

for script in "$ROOT"/installer/*.sh "$ROOT"/ci/linux/*.sh "$ROOT"/ci/seed/*.sh "$ROOT"/ci/boot/*.sh "$ROOT"/ci/halium/gsi/*.sh "$ROOT"/ci/halium/hwc2/*.sh "$ROOT"/scripts/host/*.sh \
              "$ROOT"/ci/live/*.sh "$ROOT"/ci/packages/*.sh "$ROOT"/scripts/live/*.sh "$ROOT"/ci/android/*.sh; do
    bash -n "$script"
done
sh -n "$ROOT/installer/firmware_check.sh"
sh -n "$ROOT/installer/eidolon-restore.sh"
sh -n "$ROOT/ci/seed/qemu/init"
sh -n "$ROOT/ci/seed/apply-caps"
bash -n "$ROOT/packages/eidolon-rmnet/eidolon-rmnet.sh"
bash -n "$ROOT/packages/eidolon-modemmanager/modem-crash.sh"
for s in "$ROOT"/packages/eidolon-modules/eidolon-load-modules "$ROOT"/packages/eidolon-android/eidolon-android-* "$ROOT"/packages/eidolon-android/eidolon-wait "$ROOT"/packages/eidolon-update/eidolon-update-ctl; do
    case "$(head -n 1 "$s")" in *python*) continue ;; esac
    case "$s" in *.c) continue ;; esac
    sh -n "$s"
done
sh -n "$ROOT/ci/live/stage1/init"
sh -n "$ROOT/ci/live/stage2/init"
sh -n "$ROOT/ci/boot/init"
