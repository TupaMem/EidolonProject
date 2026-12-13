# Plan: Arch Linux ARM on slot B

> **Parked.** Dual boot on slot B is set aside: the project now builds a full
> OS on the phone's own Android base ([`FULL_OS_ARCHITECTURE.md`](FULL_OS_ARCHITECTURE.md))
> and tests it with live mode ([`LIVE_MODE.md`](LIVE_MODE.md)). This plan and its
> CI (`ci/linux/`, `ci/kleaf/`) are kept for reference; their workflows run only
> by hand.

Design and test procedure only. Results and open problems are tracked in
[`../PROJECT_STATUS.md`](../PROJECT_STATUS.md). Nothing below has been run on a
phone.

## Constraints

- **Slot A stays Android.** Its partitions, user data and file-based encryption
  (FBE) are never written, formatted or mounted read-write from Linux.
- **No repartitioning.** No change to the GPT. Changing dynamic-partition
  (`super`) metadata counts as repartitioning here too.
- **No credential handling.** No PIN, password or key is captured, stored,
  logged or passed on a command line.
- **Every phone write is a separate, reviewed step** with a named partition, a
  backup and a tested way back to slot A. Nothing in this repository performs
  one today.
- **Bootloader must already be unlocked.** Unlocking wipes user data; it is not
  part of any step here.

## Slot B on a GKI device

On a GKI 2.0 device the bootable pieces of a slot are separate A/B partitions:

| Partition | Contents |
| --- | --- |
| `boot_b` | Kernel `Image` only (boot header v4). |
| `init_boot_b` | Generic ramdisk (Android first-stage init). |
| `vendor_boot_b` | Vendor ramdisk, DTB, vendor first-stage modules. |
| `dtbo_b`, `vbmeta_b` | Device tree overlays, AVB metadata. |
| `vendor_dlkm`, `system_dlkm` (in `super`) | Loadable kernel modules. |

The Android system and vendor images live in `super` as logical partitions.
With Virtual A/B, the `_b` logical partitions usually have **no space of their
own** after an OTA merges, so slot B cannot be assumed to have room for a rootfs.
The preflight's `mapper.*.size_bytes` lines show this on the real phone.

## Kernel options

LineageOS 23.2 does not use a Google GKI binary. Its device config builds
`Image` and every module from `kernel/oneplus/sm8750` with
`gki_defconfig vendor/sun_perf.config vendor/oplus/sun_perf.config`
(`BoardConfigCommon.mk` in `android_device_oneplus_sm8750-common`). That has two
consequences: the common-GKI build in `ci/kleaf` is not the ROM's kernel base,
and a slot-B kernel can be built from the same tree with extra options.

| Path | Kernel | GPU / display | State |
| --- | --- | --- | --- |
| A. Downstream | LineageOS 23.2 tree + `ci/linux/op13-linux.config` (`ci/linux/build_kernel.sh`) | Qualcomm vendor modules: `msm_kgsl` GPU, `msm_drm` display; Mesa Turnip/freedreno over KGSL | Config verified, Image build in CI. Vendor modules from `sm8750-modules` not built yet. |
| B. Mainline | Linux 7.x with the community OnePlus 13 port (`ci/mainline/pins.env`) | Upstream `drm/msm` (Adreno 830 landed in 2026) + upstream Mesa freedreno/Turnip | **Chosen on 2026-12-13.** RAM-only test image: `ci/mainline/`, see [MAINLINE_RAM_BOOT.md](MAINLINE_RAM_BOOT.md). Not booted here. |

Path A keeps the Android vendor stack and has to build and load ~30 external
vendor module trees; the ROM's own `vendor_dlkm` modules will not load into a
kernel with changed core options. Path B uses the normal Linux graphics stack
that Arch packages, but depends on a young device port.

The stock ROM kernel (unchanged) remains useful for one thing: a first boot
test with a non-systemd init, because it has no `CONFIG_FHANDLE`.

### Mainline status (checked 2026-12-13)

- **Adreno 830 in drm/msm:** posted by Akhil P Oommen on 2026-08-08 ("drm/msm:
  Support for Adreno 830 GPU"); the SM8750 device-tree patches were applied on
  2026-09-29. The cover letter says Mesa support and firmware are already
  upstream, with a chip-ID fix pending in Mesa.
- **OnePlus 13 (`dodge`) on mainline:** Martin Lund's bring-up on 7.3-rc6
  (review in `derekross/linux-omarchy-mobile` #115; tag `dodge-v3-20261101`
  in `mrlund/linux-omarchy-mobile`) reports display, touch, GPU, Wi-Fi,
  Bluetooth, audio, UFS and USB working on their phone, on OxygenOS. Its RAM
  boots use a two-stage kexec chain, because this bootloader ignores the
  ramdisk of an uploaded `boot.img` and keeps the flashed `vendor_boot` DTB. The `kpanuragh/oneplus13` repo has
  a separate DT and boot tooling, not yet booted on hardware.
- **Mesa on KGSL (path A):** community Turnip builds for Snapdragon 8 Elite
  (A830) exist and run on Android's KGSL; their notes say the A830 base entries
  are in Mesa main and the A8xx build is still experimental.

These are third-party claims, not tested here. They are the main reason path B
is worth evaluating before investing in path A's vendor modules.

## Rootfs location (undecided)

| Option | Repartitioning | Problem |
| --- | --- | --- |
| Image on the PC, served over the USB cable (NBD) | None | Test only: the phone needs the PC and the cable. Used by the RAM test boot. |
| USB-C SSD or flash drive | None | Needs USB host mode in early boot, which on this board comes from pmic_glink and the ADSP firmware. |
| Image file on Android `/data` | None | `/data` is FBE-encrypted; Linux cannot read it without Android's vold/KeyMint unlock flow. |
| Free space in `super` | Yes (metadata) | Breaks the "no repartitioning" constraint and conflicts with Virtual A/B OTA. |

The RAM test boot uses the PC-served image, because the USB gadget link works without any firmware. A USB drive stays the candidate for later.

## Proposed boot flow

```text
ABL boots slot B
  → boot_b: kernel Image (path A or path B above)
  → vendor_boot_b: DTB + vendor first-stage modules
  → small custom initramfs: load the storage/USB/display modules built with
    that kernel, find the rootfs (USB first), switch_root
  → Arch Linux ARM userspace, headless (SSH over USB network)
  → GPU/display only after the hardware gate below
```

Android's encrypted `/data` is not touched. The old idea of unlocking it through
the Android lock screen before handing off to Linux is not pursued for now.

## GPU and display

- **Path A:** load `msm_kgsl` and the display modules built from
  `sm8750-modules` together with the ROM's firmware; Mesa Turnip with its KGSL
  backend gives Vulkan, Zink gives OpenGL. Whether a Wayland compositor can drive
  the panel through the downstream `msm_drm` is unverified.
- **Path B:** upstream `drm/msm` exposes the GPU and display as a normal DRM
  device; Arch's own `mesa` package (freedreno, Turnip) applies once it includes
  the A830 chip-ID fix.
- **Chroot test (any path):** `scripts/arch_chroot.sh` binds `/dev/kgsl-3d0`
  into the chroot, so a Turnip build with the KGSL backend can be tried under
  Android with offscreen rendering (`vulkaninfo`, headless benchmarks).

Android vendor libraries depend on Bionic and are not loaded into glibc userspace.

## OTA

Android A/B OTA installs into the inactive slot. While slot B holds Linux, OTA on
slot A must stay off, and any Android update is a manual procedure that restores
slot B afterwards. A read-only block flag is not protection.

## Safe test ladder

Each step needs the previous one. None writes slot A or user data.

0. **Read-only facts.** Run `scripts/android_preflight.sh`. Confirm SKU, ROM
   build, `ro.boot.flash.locked=0`, slot layout, `super` sizes and the running
   kernel's config.
1. **Arch in a chroot under Android.** `scripts/arch_chroot.sh` (see below).
   No boot chain change at all. Tests packages, userspace and, with the KGSL
   device node, whether Turnip runs.
2. **RAM boot, no flashing.** `fastboot boot op13-ramboot.img` from
   `ci/mainline/`, with the root image served from the PC over the USB cable.
   The test kernel has no UFS driver, so nothing on the phone can be written;
   a restart returns to Android on slot A. Procedure and risks:
   [MAINLINE_RAM_BOOT.md](MAINLINE_RAM_BOOT.md). Not run on a phone yet.
3. **Write slot B only.** Only after step 2 works, and with explicit approval:
   back up `boot_b`, `init_boot_b`, `vendor_boot_b`, `dtbo_b`, `vbmeta_b`,
   write the tested images to them, and switch slots with fastboot. Return path:
   `fastboot --set-active=a`. This changes the active slot and must be planned
   separately.
4. **Graphics, then daily use.** DRM/KMS, touch, Wayland; then OTA handling and
   recovery tests.

Before any write in step 3, read about OnePlus anti-rollback: flashing images
older than the phone's rollback index can make it unbootable. Step 2 writes
nothing and is not affected.

## Step 1 in detail: Arch chroot

On a PC, download `ArchLinuxARM-aarch64-latest.tar.gz` and its `.sig` from
Arch Linux ARM, verify the signature with `gpg --verify` against the Arch Linux
ARM build key, and note `sha256sum` of the tarball. Then:

```sh
adb push ArchLinuxARM-aarch64-latest.tar.gz /data/local/tmp/
adb push scripts/arch_chroot.sh /data/local/tmp/
adb shell
su
ARCH_TARBALL=/data/local/tmp/ArchLinuxARM-aarch64-latest.tar.gz \
ARCH_TARBALL_SHA256=<the sha256 from your PC> \
sh /data/local/tmp/arch_chroot.sh install
sh /data/local/tmp/arch_chroot.sh enter
```

Inside Arch: `pacman-key --init && pacman-key --populate archlinuxarm`, then
`pacman -Syu`. If pacman complains about its download sandbox on this kernel,
set `DisableSandbox` in `/etc/pacman.conf`.

`enter` runs in a private mount namespace, so its mounts vanish when the shell
exits. Everything lives in `/data/local/arch` (about 2 GB after updates);
`rm -rf /data/local/arch` removes it. The script is untested on a phone.
