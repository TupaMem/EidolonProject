# Plan: Arch Linux ARM on slot B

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

Two kernels can run Linux userspace on slot B:

1. **The ROM's own kernel** (LineageOS 23.2 `boot_a` `Image`, copied unchanged).
   Its vendor modules match by construction, which removes the KMI problem. Its
   config is the stock GKI config: no `CONFIG_FHANDLE` (systemd will not start)
   and no PID namespaces. A first boot test can use a non-systemd init.
2. **The CI-built common GKI `Image`** (`ci/kleaf`). Lets us add options such as
   `CONFIG_USER_NS` and `CONFIG_FHANDLE`, but only if the ABI gate passes and the
   ROM's vendor modules match its CRCs. The last check did not match.

Start with option 1 for bring-up; move to option 2 once the KMI check passes
against LineageOS 23.2 modules.

## Rootfs location (undecided)

| Option | Repartitioning | Problem |
| --- | --- | --- |
| USB-C SSD or flash drive | None | Needs USB host mode in early boot; simplest for testing. |
| Image file on Android `/data` | None | `/data` is FBE-encrypted; Linux cannot read it without Android's vold/KeyMint unlock flow. |
| Free space in `super` | Yes (metadata) | Breaks the "no repartitioning" constraint and conflicts with Virtual A/B OTA. |

Use the USB drive for all early tests.

## Proposed boot flow

```text
ABL boots slot B
  → boot_b: kernel Image (ROM kernel first, CI GKI later)
  → vendor_boot_b: DTB + vendor first-stage modules
  → small custom initramfs: load storage/USB/display modules from the ROM's
    vendor_dlkm, find the rootfs (USB first), switch_root
  → Arch Linux ARM userspace, headless (SSH over USB network)
  → GPU/display only after the hardware gate below
```

Android's encrypted `/data` is not touched. The old idea of unlocking it through
the Android lock screen before handing off to Linux is not pursued for now.

## GPU and display

The phone's display and GPU are driven by Qualcomm vendor modules (`msm_drm`
display, `msm_kgsl` GPU), not by mainline `drm/msm`. The plausible path is:

- load the ROM's display and KGSL modules and firmware in Linux;
- check that the display appears as a DRM/KMS device;
- use Mesa's Turnip Vulkan driver with its KGSL backend, and Zink for OpenGL.

Whether current Mesa supports the Adreno 830 is unverified. Android vendor
libraries depend on Bionic and are not loaded into glibc userspace.

## OTA

Android A/B OTA installs into the inactive slot. While slot B holds Linux, OTA on
slot A must stay off, and any Android update is a manual procedure that restores
slot B afterwards. A read-only block flag is not protection.

## Safe test ladder

Each step needs the previous one. None writes slot A or user data.

0. **Read-only facts.** Run `scripts/android_preflight.sh`. Confirm SKU, ROM
   build, `ro.boot.flash.locked=0`, slot layout, `super` sizes and the running
   kernel's config.
1. **Arch in a chroot under Android.** Unpack Arch Linux ARM into a directory
   and enter it with root. No boot chain change at all. Tests packages,
   userspace and, with the KGSL device node, whether Turnip runs.
2. **RAM boot, no flashing.** `fastboot boot` a test `boot.img` (ROM kernel plus
   the custom initramfs) with the rootfs on USB. Nothing is written; a normal
   reboot returns to Android on slot A. Whether the OnePlus 13 ABL accepts
   `fastboot boot`, and how it combines the image with `vendor_boot`, must be
   checked first.
3. **Write slot B only.** Only after step 2 works, and with explicit approval:
   back up `boot_b`, `init_boot_b`, `vendor_boot_b`, `dtbo_b`, `vbmeta_b`,
   write the tested images to them, and switch slots with fastboot. Return path:
   `fastboot --set-active=a`. This changes the active slot and must be planned
   separately.
4. **Graphics, then daily use.** DRM/KMS, touch, Wayland; then OTA handling and
   recovery tests.
