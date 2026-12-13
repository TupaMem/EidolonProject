# Project status

This is the single status file. Other documents describe design and procedures
and link here for results.

Last updated: 2026-12-13.

The ROM's `gki_defconfig` has `# CONFIG_FHANDLE is not set`, which systemd
needs; `ci/linux/op13-linux.config` adds it and the other systemd options for
the slot-B kernel without editing `gki_defconfig`.

## Summary

| Area | State |
| --- | --- |
| Target ROM | LineageOS 23.2, kernel `0c7e7eb` (Linux 6.6.144), pinned in `ci/kleaf/manifest.xml`. |
| Kernel build | Slot-B kernel from the LineageOS 23.2 tree with `ci/linux/op13-linux.config` (systemd options): Image and in-tree modules build in Actions (run `49053649455`). The older common-GKI build (`kernel-build.yml`) is kept but is not the ROM's kernel base. Nothing boot-tested. |
| Vendor module KMI | No longer a blocker for slot B: LineageOS builds its kernel from source, so slot B ships modules built with its own kernel. The old EvolutionX check (72 CRC mismatches) is kept below for reference. |
| Arch rootfs | `scripts/arch_chroot.sh` sets up Arch Linux ARM in a chroot under Android (untested on a phone). No bootable rootfs yet. |
| RAM test boot (mainline) | `ci/mainline/` builds `op13-ramboot.img` for `fastboot boot` in Actions (run `49060563637`): the community OnePlus 13 port on 7.3-rc6, no UFS driver, root image served from the PC over USB. Not run on a phone. See `docs/MAINLINE_RAM_BOOT.md`. |
| Boot integration (slot B) | Not started; design only, see `docs/ARCH_SLOT_B_PLAN.md`. |
| GPU / display | Adreno 830 is now supported by upstream drm/msm and Mesa; a community mainline port reports GPU and display working on the OnePlus 13. Not tested here. |
| Phone tests | None. The read-only preflight has not been run on the target yet. |
| Android-side module | Fail-closed status preview only. Not an installer, does not block OTA. |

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

1. **First RAM boot.** Path B (mainline) was chosen on 2026-12-13. Nobody
   has run `op13-ramboot.img` yet; stage 1 has only ever booted on OxygenOS's
   DTB in the community port, not on LineageOS's.
2. **Vendor modules for path A.** Only if path A is revived:
   `ci/linux/build_kernel.sh` builds in-tree modules only.
3. **Rootfs location without repartitioning.** The RAM test uses an image on
   the PC over USB. For daily use it is still undecided; options are in the plan.
4. **GPU.** Path A needs the vendor KGSL/display modules and a Turnip build
   with the KGSL backend; path B uses upstream drm/msm and Mesa. Neither tested.
5. **OTA.** Android A/B OTA writes the inactive slot. Nothing blocks it yet; OTA
   on slot A would overwrite slot B.
6. **Bootloader state.** Every slot-B path needs an unlocked bootloader.
   Unlocking wipes user data, so it must already be unlocked on a phone whose
   data must survive.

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
