# Full OS: Arch Linux ARM on top of the Android base

> **Design, not built yet.** The installer comes after live mode
> ([`LIVE_MODE.md`](LIVE_MODE.md)) works on the phone. Decisions that only the
> owner can make are marked **Decision**.

## Goal

One package, installed from recovery in place of the Android system, that
brings its own Android base, the kernel, vendor modules and vendor HALs of
the **official LineageOS build for `dodge`**, so modem, cameras, sensors and
GPU work as LineageOS drives them, the same on every phone whatever it had
installed, and runs Arch Linux ARM as the real operating system on top. This is the Halium approach used by
UBports, Droidian and others, with Arch as the distribution.

## What stays from Android, what goes

| On the phone, never written | Written from the package (LineageOS build) | Replaced | Erased |
| --- | --- | --- | --- |
| Low-level firmware partitions: `xbl`, `xbl_config`, `abl`, `tz`, `hyp`, `aop`, `devcfg`, `modem`, `dsp`, `bluetooth`, `keymaster`, … (every name in `firmware-reference.txt`), and the calibration data `persist`, `modemst1/2`, `fsg` | `vendor_boot`, `dtbo`, `vbmeta`, and in `super`: `vendor`, `odm`, `vendor_dlkm`, `system_dlkm`; `boot`/`init_boot` with the LineageOS kernel (or our rebuild of it, **Decision 3**) and our initramfs | `system`: a minimal Halium system image, run in a container | `userdata`: formatted for the Arch root (**Decision 1**), so every Android app and file is gone |

The OS parts come from the LineageOS ZIP bundled in the package (taken out
by `scripts/lineage/lineage_extract.py`), never from what the phone had. The
official LineageOS ZIP for dodge does carry firmware images too
(`ships_fw: true` in the LineageOS wiki data); this package leaves them out
and writes none of those partitions.

### What still comes from the phone, and why

- **The boot chain** (`xbl`, `abl`, `tz`, `hyp`, …). It is signed by
  Qualcomm and OnePlus, runs before any kernel, and enforces anti-rollback.
  Nothing can replace it; writing an older one can hard-brick the phone.
- **Remote-processor firmware** (`modem`, `dsp`, `bluetooth`, Wi-Fi). The
  modem, audio DSP, sensors DSP and radios are separate processors that load
  signed firmware from these partitions. The LineageOS kernel and vendor
  HALs talk to that firmware, so it must be new enough for them: LineageOS
  for dodge expects the Android 16 OxygenOS firmware.
- **Calibration** (`persist`, `modemst1/2`, `fsg`). Unique to each phone
  (IMEI, radio calibration, sensor data). Losing it cannot be undone.

So the package is universal in what it installs, and the phone's firmware
only has to be recent enough. `installer/firmware_check.sh` reads (never
writes) each firmware partition the LineageOS build lists, compares its
SHA-256 with `firmware-reference.txt`, shows both version strings where
they differ, and warns. Updating firmware stays the official way
(an OxygenOS update, or LineageOS's own firmware steps).

### The fully independent alternative (parked)

The mainline 7.x path (`ci/mainline/`, [`MAINLINE_RAM_BOOT.md`](MAINLINE_RAM_BOOT.md))
uses no Android part at all: a mainline kernel with its own device tree,
systemd and ordinary Arch packages.

- Gains: no Android layer or Halium container, systemd works, kernel updates
  like any Arch machine, open GPU driver (upstream `drm/msm` + freedreno).
- Costs today: no modem, cameras or sensors, and SM8750 support upstream is
  still early (display, USB, GPU on A830 in progress).
- It still runs on the phone's boot chain and still loads the same signed
  remote-processor firmware for anything beyond the CPU. On a Qualcomm phone
  no path is free of the phone's firmware; the difference is only in how
  much of Android sits on top of it.

## Boot flow after installation

```
ABL → kernel (boot) + our initramfs (busybox)
   first-stage vendor modules from vendor_boot, in modules.load order
   mount userdata (ext4) → Arch root; mount vendor/odm/vendor_dlkm read-only
   switch_root → systemd (needs kernel options, see Decision 3)
Arch (systemd)
   ├─ lxc-android: Halium system image in an LXC container
   │    Android init → servicemanager, hwservicemanager, vendor HALs
   │    (radio, camera, sensors, audio, composer, …) over binderfs
   ├─ libhybris + libgbinder: Linux programs call those HALs
   └─ everything else: plain Arch packages
```

## What Arch reaches directly, what stays behind Android HALs

Honest split for this phone (SM8750, vendor kernel):

| Function | Path | Notes |
| --- | --- | --- |
| CPU, memory, thermal, storage, USB, input, battery readout | **Direct** (kernel) | Plain sysfs and standard drivers. |
| GPU (Adreno 830) | **Direct**, Vulkan via Turnip on KGSL | No HAL. Needs community gen8 patches today (Banners-Turnip "A8xx-Linux"); GL through Zink. |
| Wi-Fi | **Direct** (likely) | Vendor `cnss2`/WLAN driver + firmware, `wpa_supplicant` or iwd. Halium ports usually get this working first. |
| Display | Direct DRM is possible, composer HAL is the known path | Vendor `msm_drm` (SDE). The project is headless, so this is last. |
| Modem: calls, SMS, data | **Behind the radio HAL** | ofono + `ofono-ril-binder-plugin`, or ModemManager with a binder plugin. Data over rmnet. |
| Cameras | **Behind the camera HAL** | droidmedia / gst-droid. No open driver path. |
| Sensors | **Behind the sensors HAL** | sensorfw with the hybris backend. |
| Audio | **Behind the audio HAL** | pulseaudio-modules-droid (PipeWire bridges exist). |
| Bluetooth | **Behind the BT HAL** | bluebinder exposes it to BlueZ. |
| Fingerprint, NFC | Behind HALs | Low priority. |

Recommendation: take the direct path for GPU, Wi-Fi and the rest, and the
HAL path for modem, cameras, sensors, audio and Bluetooth. Fighting the
vendor stack there is exactly the "crutches and hardware work" the project
wants to avoid.

## Decisions only the owner can make

1. **Where Arch lives.** Recommended: `userdata`, formatted ext4. That is
   what Droidian, UBports and cmf-phone1-arch do, and it needs no change to
   the partition table. It erases all Android data. The alternative,
   a logical partition in `super` after `wipe-super`, also erases Android
   and makes the way back longer.
2. **Halium system source.** Recommended first: the LuneOS Halium 16 GSI
   (webOS-ports), already used with a vendor kernel on the CMF Phone 1 by
   cmf-phone1-arch. Later, our own minimal system built from the same
   LineageOS release to match the vendor exactly.
3. **Kernel.** The official LineageOS kernel lacks options systemd needs (`FHANDLE`,
   `DEVTMPFS`, `AUTOFS`, `USER_NS`, `PID_NS`, `SYSVIPC`, `POSIX_MQUEUE`).
   Recommended: the LineageOS 6.6 kernel rebuilt from the same source with
   those options (`ci/linux/` already builds it) plus the vendor modules
   rebuilt with it, which is what every Halium port does. The other choice
   is the LineageOS kernel unchanged with a non-systemd init (OpenRC or
   busybox); Arch is built around systemd, so that costs more later.
4. **Test device.** Live mode is zero-write. The installer is not, so its
   first run belongs on a phone you can wipe.

## Installer package (planned)

A recovery-flashable ZIP for LineageOS recovery (`adb sideload`):

```
META-INF/com/google/android/update-binary   shell installer
op13/lineage/                               OS parts of one LineageOS build:
                                            boot, init_boot, vendor_boot, dtbo,
                                            vbmeta, vendor, odm, vendor_dlkm,
                                            system_dlkm, MANIFEST.txt
op13/firmware-reference.txt                 that build's firmware list (read-only check)
op13/firmware_check.sh                      installer/firmware_check.sh
op13/halium-system.img                      the Halium system (Decision 2)
op13/arch-rootfs.tar.zst                    Arch root with lxc-android, libhybris, …
op13/SHA256SUMS
```

Installer steps, each one checked before the next:

1. Refuse unless the device is `dodge`, the bootloader is unlocked and the
   ZIP's checksums match.
2. Refuse unless the `MANIFEST.txt` of a backup made by
   `scripts/host/backup_partitions.sh` was pushed to recovery's `/tmp` first
   and names this phone's serial (the backup itself stays on the PC).
3. Run `firmware_check.sh` (read-only). On a difference, show the warning
   and ask whether to go on; the firmware is never changed.
4. Write only the partitions in the middle column of the table above, from
   `op13/lineage/`, to the active slot. The write list is fixed in the
   installer; every name in `firmware-reference.txt` is refused even if a
   later edit adds it. The logical ones in `super` need `fastbootd` or
   `lptools`; which one is settled when the installer is built.
5. Format `userdata` ext4, unpack the Arch root, put the Halium image in it.

### Way back to stock

1. Flash the official LineageOS ZIP for dodge from recovery, or restore the
   OS partitions from the backup (`fastboot flash boot_X …`). The
   LineageOS ZIP also writes its own firmware images; that is its normal
   install, and your choice.
2. Format data in recovery (Factory reset → Format data). Android starts
   fresh; the old data is gone since installation.

Bootloader partitions are never restored from a backup: an older
bootloader can trip anti-rollback and hard-brick the phone.

## Prior art and credits

- UBports Halium 16 ports (for example
  [sandrrei/ubuntu-touch-pixel-fold](https://github.com/sandrrei/ubuntu-touch-pixel-fold)):
  LXC container layout and kernel options.
- Droidian, and its documentation of Halium on Android 13+ vendors.
- [cmf-phone1-arch](https://github.com/alghiffaryfa19/cmf-phone1-arch) by
  alghiffaryfa19 (GPL-2.0): Arch Linux ARM on a vendor kernel with the LuneOS
  Halium GSI in LXC.
- [hybris-pkgbuilds](https://github.com/dreemurrs-embedded/hybris-pkgbuilds)
  (dreemurrs-embedded): Arch PKGBUILDs for libhybris, lxc-android,
  libgbinder, ofono-ril-binder-plugin, sensorfw, bluebinder and more.
- Halium-Arch by vanyasem (work in progress).
- [Banners-Turnip](https://github.com/The412Banner/banners-turnip) by
  The412Banner (scripts GPL-3.0), with gen8 patches by whitebelyash.
- [Omamobile](https://github.com/derekross/omarchy-mobile) (Derek Ross and
  contributors, MIT): the OnePlus 13 ABL findings and the stage-1 kexec
  approach used by live mode.

No third-party code is copied into this repository; it is referenced.
