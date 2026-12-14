# OnePlus 13 / SM8750: Arch Linux ARM on the Android base

> **Experimental, nothing has run on a phone yet.** Do not flash anything from
> here. The only thing meant for the phone today is the live (RAM-only) boot,
> started with `fastboot boot`, which writes nothing. Current state and open
> problems: [`PROJECT_STATUS.md`](PROJECT_STATUS.md).

## Goal

- One package, installed from recovery in place of the Android system.
- Take the kernel, vendor modules and vendor HALs from the official
  LineageOS build for the OnePlus 13 (`dodge`), shipped inside the package,
  so the result is the same on every phone whatever it had installed.
- Leave the low-level OnePlus firmware partitions (modem, DSP, Wi-Fi/BT,
  TrustZone, bootloaders) alone: they are already on the phone, and nothing
  here writes them. The installer only reads them to warn when they are not
  the firmware that LineageOS build expects.
- Arch Linux ARM (AArch64) as the real OS on top, Halium style.
- GPU acceleration on the Adreno 830 (Turnip on KGSL).

Design: [`docs/FULL_OS_ARCHITECTURE.md`](docs/FULL_OS_ARCHITECTURE.md).
Test without touching the phone's storage: [`docs/LIVE_MODE.md`](docs/LIVE_MODE.md).
Step-by-step trial run and log collection (in Russian): [`docs/TRIAL_RUN.md`](docs/TRIAL_RUN.md).

## Target ROM

The Android base is the **official LineageOS build for `dodge`** (Linux 6.6
GKI), downloaded from LineageOS and checked against its published SHA-256
(`scripts/lineage/fetch_lineage.py`). LineageOS for this phone expects the
Android 16 firmware (OxygenOS 16, or ColorOS 16 on the China PJZ110) underneath. The kernel source used for rebuilds
is pinned in [`ci/kleaf/manifest.xml`](ci/kleaf/manifest.xml).

## What is in the repository

### Current path

| Path | What it is |
| --- | --- |
| `scripts/lineage/` | Download the official LineageOS build, take its OS parts (kernel, vendor_boot, dtbo, modules, vendor firmware), list its firmware partitions without extracting them. |
| `ci/live/`, `.github/workflows/live-boot-template.yml`, `live-lineage.yml` | Live mode: a tiny stage-1 kernel that kexecs the LineageOS kernel, a stage 2 that keeps everything in RAM, and a QEMU test of the whole chain. `live-lineage.yml` builds a ready shell-only image from the LineageOS build. Untested on a phone. See [`docs/LIVE_MODE.md`](docs/LIVE_MODE.md). |
| `scripts/live/` | PC side of live mode: patch the template, build and serve the Arch root. |
| `installer/install.sh`, `make_package.sh` | The full-OS installer, run on the PC: checks the package, the phone (serial from the backup, read-only firmware check) and fastbootd, shows the plan, and writes only the active slot after you type `yes`. `--dry-run` writes nothing. Not tested on a phone; tested against fake adb/fastboot. |
| `installer/firmware_check.sh`, `op13-restore.sh` | The installer's read-only firmware check, and the early-boot step that unpacks the Arch base image into an empty userdata. |
| `ci/seed/`, `seed-image.yml` | The `op13_seed` base Arch image (signed Arch Linux ARM tarball, our packages, no kernel or firmware), and a QEMU check that early boot unpacks it into an empty disk and starts systemd. |
| `ci/boot/`, `boot-images.yml` | The full OS's boot images: rebuilt kernel in LineageOS's boot header, vendor_boot with rebuilt first-stage modules, and our init_boot (early-boot init, super table reader, seed restore). Not tested on a phone. |
| `ci/halium/`, `halium-gsi.yml` | Checks the pinned LuneOS Halium GSI against the LineageOS vendor: arm64, Android version, VNDK, and every library and symbol version the vendor needs from the system. |
| `packages/` | Our Arch packages, built into `op13_seed` by CI: kernel-module loading in LineageOS order, the `super` reader, the Android container (untested), the refresh-rate daemon (untested). |
| `scripts/host/backup_partitions.sh` | Read-only backup of every partition except userdata, with SHA-256 and restore notes. Run it before any installation. |
| `scripts/android_preflight.sh` | Read-only inventory of the phone: slots, bootloader/AVB state, encryption, partitions, kernel config. |
| `scripts/arch_chroot.sh` | Arch Linux ARM in a chroot under rooted Android, for early GPU tests. No boot or partition change. Untested on a phone. |
| `ci/linux/`, `linux-kernel-build.yml` | The LineageOS 24.0 dodge kernel rebuilt from the same commits with the options systemd and Halium need, plus every vendor module LineageOS builds (from `android_kernel_oneplus_sm8750-modules`) and the device trees. The kernel of the installed OS (decision 3 in the architecture document). Not boot-tested. |
| `tests/` | Host tests. |

### Parked (kept for reference, workflows run only by hand)

| Path | What it was |
| --- | --- |
| `docs/ARCH_SLOT_B_PLAN.md`, `ci/kleaf/`, `kernel-build.yml` | Dual boot on slot B. Set aside. |
| `ci/mainline/`, `mainline-test-image.yml`, `scripts/host/{make_rootfs_image,serve_rootfs,pull_firmware}.sh`, [`docs/MAINLINE_RAM_BOOT.md`](docs/MAINLINE_RAM_BOOT.md) | Mainline 7.x RAM boot (community port). Kept as an experiment. |
| `module-src/`, `modules/*.zip`, `scripts/package_module.py`, `scripts/check_module_kmi.py` | Fail-closed dual-boot manager preview module and the old KMI check. |

## Host tests

```bash
bash tests/run_tests.sh
```

They run on a Linux host and check scripts and metadata only, not the phone.

## License

No license is specified yet. Public visibility does not grant reuse rights.
Third-party projects this work builds on are credited in
[`docs/FULL_OS_ARCHITECTURE.md`](docs/FULL_OS_ARCHITECTURE.md); none of their
code is copied here.
