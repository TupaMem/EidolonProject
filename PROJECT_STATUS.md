# Project status

This is the single status file. Other documents describe design and procedures
and link here for results.

Last updated: 2026-12-13.

The ROM's `gki_defconfig` has `# CONFIG_FHANDLE is not set`, which systemd
needs; `ci/linux/op13-linux.config` adds it and the other systemd options for
the slot-B kernel without editing `gki_defconfig`.

## Summary

Direction since 2026-12-13: a full OS installed from recovery in place of the
Android system, with the kernel, vendor modules and vendor HALs of the
official LineageOS build for dodge shipped in the package (not taken from the
phone) and Arch Linux ARM on top. The low-level OnePlus firmware partitions
stay on the phone and are never written (`docs/FULL_OS_ARCHITECTURE.md`). Tested first in live mode,
which writes nothing (`docs/LIVE_MODE.md`). Dual boot on slot B and the
mainline 7.x image are parked.

| Area | State |
| --- | --- |
| Android base | The official LineageOS build for dodge, downloaded by `scripts/lineage/fetch_lineage.py` (SHA-256 checked) and split by `scripts/lineage/lineage_extract.py` into OS parts and a firmware list. Needs the Android 16 firmware (OxygenOS 16, or ColorOS 16 on the China PJZ110) on the phone. Kernel source for rebuilds pinned in `ci/kleaf/manifest.xml`. |
| Live mode (current) | `ci/live/` builds `op13-live-template.img` in Actions (`live-boot-template.yml`); `live-lineage.yml` also puts the LineageOS kernel and first-stage modules in it (`op13-live-lineage-shell.img`). No copy from the phone; the device tree and bootconfig still come from the bootloader at boot. The whole chain passes in QEMU with a stand-in kernel, locally and in CI (run `49082091074`). Not run on a phone. |
| Firmware check | `installer/firmware_check.sh`: read-only comparison of the phone's firmware partitions with the LineageOS build's list, with version strings, plus the installed Android version and the model. On a PJZ110 with ColorOS firmware the hashes always differ (LineageOS's list is from the global CPH2653 firmware), so there it warns only when the OS is not Android 16. Warns, never writes. Host-tested only. |
| Full OS installer | Designed (`docs/FULL_OS_ARCHITECTURE.md`). Decision 1 settled: Arch on `userdata`, with a read-only base image in a logical partition `op13_seed` in `super` that early boot unpacks into an empty `userdata` (first boot, factory reset). Decision 4 settled: the test phone is a PJZ110 (China, ColorOS); LineageOS 24.0 accepts it (`OP5D0DL1`). Decisions 2 and 3 are open. Not built; it comes after live mode works on the phone. |
| Backup | `scripts/host/backup_partitions.sh`: read-only, every partition except userdata, SHA-256 checked. Not run on a phone. |
| Kernel for the full OS | The official LineageOS kernel lacks options systemd needs. `ci/linux/` builds the LineageOS 6.6 kernel with them (run `49053649455`); its vendor modules are not rebuilt yet. |
| Arch rootfs | `scripts/live/make_live_rootfs.sh` (erofs, for live mode) and `scripts/arch_chroot.sh` (chroot under Android). Neither run on a phone. |
| GPU | Planned: Turnip on KGSL with the community gen8 patches (Banners-Turnip A8xx Linux builds). Not tested. |
| Phone tests | None. |
| Parked | Slot-B dual boot (`docs/ARCH_SLOT_B_PLAN.md`, `ci/kleaf/`), mainline RAM image (`ci/mainline/`, run `49060563637`), the dual-boot manager preview module. Workflows run only by hand. |

## Kernel build results

Full procedure: [`docs/KLEAF_ACTIONS_BUILD.md`](docs/KLEAF_ACTIONS_BUILD.md).

| Run | Result |
| --- | --- |
| `41604285375` | Failed: missing device-tree workspace link. Fixed in `ced1409`. |
| `41609054119` | Failed: duplicate UFS query structs. Fixed in `eca0dd4`. |
| `41619891068` | Failed: UFS includes escaped the Bazel sandbox. Fixed in `6f01414`. |
| `41669250057` | Failed at vendor `modpost`: OPlus/QTI symbols missing, and `make_kuid`/`from_kuid_munged` not in the pinned KMI with `CONFIG_USER_NS=y`. |
| `41781537334` | Failed (commit `25c551f`): mixed-tree `//msm-kernel:sun_perf` has no `vmlinux` rule for an `Image`-only goal. |
| [`41832263687`](https://github.com/TupaMem/oneplus13-headless-linux-sm8750/actions/runs/41832263687) | **Passed** (commit `27d4536`). ABI gate passed, common GKI `Image` collected, SHA-256 `bc7e05a335cde38dafe232355d9ac26ce767ffad5f689b98ffec7056d9450d30`. |
| [`41966055592`](https://github.com/TupaMem/oneplus13-headless-linux-sm8750/actions/runs/41966055592) | **Passed** (commit `cf78b8d`). Same build plus `vmlinux.symvers` and `kernel_aarch64_Module.symvers` (artifact `op13-gki-base-image-8-1`). |
| [`49053649455`](https://github.com/TupaMem/oneplus13-headless-linux-sm8750/actions/runs/49053649455) | **Passed** (commit `0c69ae6`, `linux-kernel-build.yml`). Slot-B kernel from the LineageOS 23.2 tree: `6.6.144-4k-g0c7e7eb67745`, all 10 `op13-linux.config` options present, 427 in-tree modules (artifact `op13-linux-kernel-1-1`). Vendor modules (display, KGSL) not built. Not boot-tested. |
| [`49060563637`](https://github.com/TupaMem/oneplus13-headless-linux-sm8750/actions/runs/49060563637) | **Passed** (commit `5025c9d`, `mainline-test-image.yml`). RAM-only `op13-ramboot.img`, 43,999,232 bytes, on `7.3.0-rc6-g6cc4b65df980`; all 53 platform and 32 mainline options present in both stages; 1157 in-tree modules (artifact `op13-mainline-test-image-3-1`). Not run on a phone. |
| `49080554038` | Failed (commit `380ac62`, `live-boot-template.yml`): template built; QEMU check stopped because the runner has no PXE ROM for the emulated network card. Fixed in `6818ca5`. |
| [`49082091074`](https://github.com/TupaMem/oneplus13-headless-linux-sm8750/actions/runs/49082091074) | **Passed** (commit `6818ca5`, `live-boot-template.yml`). `op13-live-template.img`, 48,099,328 bytes, 32 MiB payload slot; all 37 stage-1 options present; QEMU chain test passed end to end (artifact `op13-live-template-2-1`). Not run on a phone. |
| `49086205538` | Failed (commit `151ca33`, `live-lineage.yml`): download of `lineage-24.0-20261208-nightly-dodge-signed.zip` and its SHA-256 check passed; the device check read post-build, which LineageOS fills with OnePlus's own fingerprint. Fixed in `39c5297`. |
| `49086464317` | Failed (commit `39c5297`): `pre-device` holds OnePlus's names `OP5D0DL1,OP5D55L1`, not `dodge`. Fixed in `0f2bf81`. |
| [`49086889666`](https://github.com/TupaMem/oneplus13-headless-linux-sm8750/actions/runs/49086889666) | **Passed** (commit `0f2bf81`, `live-lineage.yml`). From `lineage-24.0-20261208`: kernel `6.6.144-4k-g01ee97578159`, 399 first-stage, 498 vendor_dlkm and 95 system_dlkm modules, vendor `/firmware`; 30 firmware partitions listed, none extracted for writing. `op13-live-lineage-shell.img` 81,653,760 bytes (64 MiB slot; the boot partition is 96 MiB). QEMU chain test passed. Not run on a phone. |
| [`49087901780`](https://github.com/TupaMem/oneplus13-headless-linux-sm8750/actions/runs/49087901780) | **Passed** (commit `7bf64e7`). Same build; `firmware-reference.txt` now carries Qualcomm's version strings (for example xbl `BOOT.MXF.2.5.1-00265-PAKALA-1.104700.25`, tz `TZ.XF.5.29-00450-PAKALA-1.104700.16`). Artifact `op13-live-lineage-4-1`. Not run on a phone. |
| [`49090081470`](https://github.com/TupaMem/oneplus13-headless-linux-sm8750/actions/runs/49090081470) | **Passed** (commit `07404b8`). Adds `super-layout.txt`: group `oneplus_dynamic_partitions` limit 13,325,303,808 bytes, this build uses 7,216,775,168. |

Artifacts expire after 14 days and are not releases. None is flashable.

## Vendor module KMI check (run `41966055592`)

`scripts/check_module_kmi.py` compared 587 modules extracted from an
**EvolutionX** payload with the symvers above:

- 33,128 imports matched.
- 72 CRC mismatches, all on `devm_of_icc_get`, `icc_put`, `icc_set_bw`,
  `icc_set_tag` and `of_icc_get` (ROM→GKI: `d9261ec1→cc6ed93c`,
  `a5520429→c3da920e`, `912111d7→54401b7c`, `e96fdcf5→27eaa7a4`,
  `a5fa9ca9→b1cf4f18`).
- Eight `zram.ko` imports unresolved in the system-only comparison.

The mismatch means the pinned common commit is not the GKI the ROM's modules
were built against. Because the target ROM is now LineageOS 23.2, this check has
to be repeated with the `vendor_dlkm`/`system_dlkm` modules of the exact
LineageOS 23.2 build in use.

## Open problems

1. **Kexec into the stock kernel.** Omamobile showed mainline → mainline
   kexec on this phone; stock GKI 6.6 after a mainline stage 1 is untested
   (Gunyah, SMMU and GIC state). This is the first thing live mode answers.
2. **Vendor modules without Android's init.** Stage 2 loads the first-stage
   and dlkm modules in `modules.load` order with plain `insmod`, and has no
   ueventd. Some modules may need properties or user-space helpers.
3. **Kernel for the installed OS.** Stock kernel with a non-systemd init, or
   the LineageOS kernel rebuilt with Halium options and its vendor modules
   rebuilt with it (recommended). Owner's decision.
4. **Halium system.** LuneOS Halium 16 GSI first, or a minimal system built
   from LineageOS 23.2. Owner's decision.
5. **Installing erases Android data.** The recommended layout formats
   `userdata` for the Arch root. Owner's decision, and the first install
   belongs on a phone that can be wiped.
6. **GPU on Adreno 830** needs community Turnip patches until Mesa carries
   gen8 support for KGSL on this chip.

## Removed on 2026-12-13

- `scripts/import_and_patch_lineageos.sh`, `scripts/merge_kconfig.py`,
  `patches/` and `tests/verify_kernel_patches.py`: the patches did not apply to
  the real LineageOS tree, and editing `gki_defconfig` breaks the GKI KMI.
  The thermal-bypass patch is gone with them.
- `ci/kleaf/prepare_oplus_workspace.sh`, Kleaf patches `0003`–`0005`,
  `sun-perf-headless.config`: unused leftovers of the `sun_perf` build attempt.
- `scripts/enter_headless.sh`, `runtime/setup_micro_glibc.sh`,
  `tests/advanced_suite.c`: the earlier "glibc runtime inside Android" idea.

All of these remain available in Git history.
