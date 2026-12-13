# OnePlus 13 / SM8750: Arch Linux ARM on slot B

> **Experimental, nothing has run on a phone yet.** The only boot image is a
> RAM-only test image for `fastboot boot`; there is no installer. Do not flash
> anything from here. Current
> state and open problems: [`PROJECT_STATUS.md`](PROJECT_STATUS.md).

## Goal

- Android stays on slot A with its data, encryption and recovery intact.
- Arch Linux ARM (AArch64) boots from slot B.
- GPU acceleration on the Adreno GPU.
- No repartitioning: only existing partitions are used.

Plan, boot flow and the safe test ladder:
[`docs/ARCH_SLOT_B_PLAN.md`](docs/ARCH_SLOT_B_PLAN.md).

## Target ROM

The reference ROM is **LineageOS 23.2** for the OnePlus 13 (`dodge`). Its kernel,
vendor modules and device trees are pinned in
[`ci/kleaf/manifest.xml`](ci/kleaf/manifest.xml) (kernel `0c7e7eb`, Linux 6.6).
Change the pins, and re-run the checks below, if you target another ROM.

## What is in the repository

| Path | What it is |
| --- | --- |
| `ci/mainline/`, `.github/workflows/mainline-test-image.yml` | Manual build of `op13-ramboot.img`: the community OnePlus 13 port on mainline 7.x, no UFS driver, two-stage kexec chain for `fastboot boot`. Untested on a phone. See [`docs/MAINLINE_RAM_BOOT.md`](docs/MAINLINE_RAM_BOOT.md). |
| `scripts/host/` | PC side of the RAM test: build the Arch root image, serve it over USB (NBD), copy the GPU zap shader read-only over adb. |
| `ci/linux/`, `.github/workflows/linux-kernel-build.yml` | Manual build of the slot-B kernel from the pinned LineageOS 23.2 tree with the ROM's configs plus `op13-linux.config` (systemd options). Image and in-tree modules, not flashable. |
| `ci/kleaf/`, `.github/workflows/kernel-build.yml` | Older manual Kleaf build of the common GKI `Image`, ABI-gated. Not the ROM's kernel base. See [`docs/KLEAF_ACTIONS_BUILD.md`](docs/KLEAF_ACTIONS_BUILD.md). |
| `scripts/check_module_kmi.py` | Offline CRC check of ROM vendor modules against a GKI build's symvers. |
| `scripts/android_preflight.sh` | Read-only inventory of the phone: slots, bootloader/AVB state, encryption, partitions, kernel config. |
| `scripts/arch_chroot.sh` | Arch Linux ARM in a chroot under rooted Android, in a private mount namespace. No boot or partition change. Untested on a phone. |
| `module-src/`, `modules/*.zip`, `scripts/package_module.py` | Fail-closed KernelSU/Magisk preview module. It only reports status; every write, slot or reboot command is disabled. |
| `tests/` | Host tests: CI scripts, Kconfig and KMI checkers, preflight, chroot script, module package. |

## Host tests

```bash
bash tests/run_tests.sh
```

They run on a Linux host and validate scripts and metadata only, not the phone.

## First step on the phone: read-only inventory

```bash
adb push scripts/android_preflight.sh /data/local/tmp/
adb shell su -c 'sh /data/local/tmp/android_preflight.sh'
```

The script only reads. It reports no serial numbers, keys or credentials.
Review the output before sharing it.

## License

No license is specified yet. Public visibility does not grant reuse rights.
