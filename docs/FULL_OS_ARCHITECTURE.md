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
| Low-level firmware partitions: `xbl`, `xbl_config`, `abl`, `tz`, `hyp`, `aop`, `devcfg`, `modem`, `dsp`, `bluetooth`, `keymaster`, … (every name in `firmware-reference.txt`), and the calibration data `persist`, `modemst1/2`, `fsg` | `vendor_boot`, `dtbo`, `vbmeta`, and in `super`: `vendor`, `odm`, `vendor_dlkm`, `system_dlkm`, plus our `eidolon_seed` (base Arch image); `boot`/`init_boot` with the LineageOS kernel (or our rebuild of it, **Decision 3**) and our initramfs | `system`: a minimal Halium system image, run in a container | `userdata`: formatted for the Arch root (**Decision 1**), so every Android app and file is gone |

The OS parts come from the official LineageOS ZIP, put into the package (taken out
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
  for dodge expects the Android 16 firmware (OxygenOS 16, or ColorOS 16 on the China PJZ110).
- **Calibration** (`persist`, `modemst1/2`, `fsg`). Unique to each phone
  (IMEI, radio calibration, sensor data). Losing it cannot be undone.

So the package is universal in what it installs, and the phone's firmware
only has to be recent enough. `installer/firmware_check.sh` reads (never
writes) each firmware partition the LineageOS build lists, compares its
SHA-256 with `firmware-reference.txt`, shows both version strings where
they differ, and warns. Updating firmware stays the official way
(an OxygenOS update, or LineageOS's own firmware steps).

### The fully independent alternative (removed 2026-12-20, in Git history)

The mainline 7.x path (a RAM image on the community mainline kernel)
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
   mount userdata (ext4 or f2fs)
     Arch root there → go on
     userdata empty (first boot, or after a factory reset) → restore the
       base Arch from the eidolon_seed partition (see "Arch base image"), go on
     anything else → stop and say so; never format, never write over files
   switch_root → systemd (needs kernel options, see Decision 3)
   (vendor, odm and vendor_dlkm are mapped from super later, from Arch)
Arch (systemd)
   ├─ lxc-android: Halium system image in an LXC container
   │    Android init → servicemanager, hwservicemanager, vendor HALs
   │    (radio, camera, sensors, audio, composer, …) over binderfs
   ├─ libhybris + libgbinder: Linux programs call those HALs
   └─ everything else: plain Arch packages
```

### Boot images (`ci/boot/`, written, not tested on a phone)

- `boot.img`: LineageOS's boot header with the rebuilt kernel `Image`.
- `vendor_boot.img`: LineageOS's own (device tree, command line, ramdisk),
  with each first-stage module swapped for the rebuilt one of the same name;
  every other ramdisk file stays byte for byte.
- `init_boot.img`: `ci/boot/init`, static busybox, `eidolon-lp` (reads the
  partition table in `super`: list, device-mapper table, or the byte range
  of a one-piece partition such as `eidolon_seed`), `eidolon-restore.sh` and the
  seed's checksum. It finds `userdata` and `super` by their GPT names, takes
  the slot from bootconfig, accepts ext4 or f2fs `userdata`, and stops
  without changing anything when something is off.
- `build_boot.sh` builds all three; `check_boot.py` checks the kernel, the
  module set and vermagic, the unchanged vendor_boot files and the
  init_boot contents. `boot-images.yml` runs both; it uploads `boot.img`
  and `init_boot.img` only, never `vendor_boot.img`. First CI run
  (49188078768): all 399 first-stage modules swapped with vermagic
  `6.6.144-4k-eidolon-g01ee97578159`, every other vendor_boot file unchanged;
  boot.img 37 MB, init_boot.img 1.6 MB, vendor_boot.img 24 MB, all within
  their partitions.
- Not covered yet: loading the second-stage modules from `vendor_dlkm`
  (they are in the Arch root's `/usr/lib/modules` too), and whether ABL on
  dodge boots a `vendor_boot` it did not sign (verification is off in
  `vbmeta`, which is what makes that allowed on an unlocked bootloader).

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
| Sensors | **Beside the sensors HAL** | libssc and iio-sensor-proxy, straight from the sensor DSP ([SENSORS.md](SENSORS.md)). |
| Audio | **Behind the audio HAL** | pulseaudio-modules-droid (PipeWire bridges exist). |
| Bluetooth | **Behind the BT HAL** | `eidolon-bluetooth` gives it to BlueZ ([BLUETOOTH.md](BLUETOOTH.md)). |
| Fingerprint, NFC | Behind HALs | Low priority. |

Recommendation: take the direct path for GPU, Wi-Fi and the rest, and the
HAL path for modem, cameras, sensors, audio and Bluetooth. Fighting the
vendor stack there is exactly the "crutches and hardware work" the project
wants to avoid.

### The vendor's HAL interfaces (measured)

From the LineageOS 24.0 vendor's VINTF manifests (GSI workflow run
49198061618, `vendor-hals.txt`). Every HAL a bridge service needs is
**AIDL**, none HIDL, so each bridge talks AIDL over binder (libgbinder):

| Function | Interface on this vendor | Bridge on the Arch side |
| --- | --- | --- |
| Modem | `android.hardware.radio.{config,modem,sim,network,data,voice,messaging}`, slots 1 and 2 | ofono with the binder plugin, which needs its AIDL radio support |
| Sensors | `android.hardware.sensors.ISensors/default` | none: it takes one client, Android's ([SENSORS.md](SENSORS.md)) |
| Vibration | `android.hardware.vibrator.IVibrator/default` | hfd-service, AIDL backend to check |
| Display | `android.hardware.graphics.composer3.IComposer/default` | compositor through libhybris (`libhwc2_compat_layer`) |
| Camera | `android.hardware.camera.provider.ICameraProvider/vendor_qti/0` | later (camera app, Waydroid) |
| Audio | `android.hardware.audio.core.IModule/default` (+ bluetooth, usb, r_submix) | audio bridge, later |
| Charging | kernel `oplus_chg` (rebuilt, in `vendor_dlkm`); toggles in `vendor.lineage.health.{IChargingControl,IFastCharge}` | the kernel charges on its own; the HAL only adds switches |

None of ofono's binder plugin, sensorfw, hfd-service or libhybris is in
the Arch Linux ARM repositories (libgbinder is, in `extra`), so each
becomes a PKGBUILD in `packages/`, built in CI from a pinned upstream
commit, once its AIDL support for these interfaces is confirmed.

## Arch packages (`packages/`, built into `eidolon_seed`)

`ci/seed/build_packages.sh` builds every `packages/*/PKGBUILD` with
makepkg inside the Arch root under construction (a throwaway build user;
`fakeroot` and the packages' `makedepends` are removed again afterwards)
and installs them; the built packages are kept in the seed artifact.
`ci/seed/install_module_lists.sh` adds LineageOS's module load lists
(names and options only, never a module), and stops the build when a
listed module is missing from the rebuilt kernel. First run (seed run
49197191920): 123 first-stage, 77 `system_dlkm` and 362 `vendor_dlkm`
entries, all present in the kernel build; QEMU first and second boot
passed, with `eidolon-load-modules` skipped as intended under the VM kernel.

| Package | What it does | State |
| --- | --- | --- |
| `eidolon-modules` | Loads `system_dlkm` and `vendor_dlkm` modules in LineageOS's order and options at boot (includes `oplus_chg_v2.ko`, the haptics drivers) | Enabled; skips itself under any other kernel |
| `eidolon-lp` | Read-only reader for `super`'s partition table (same source as the early-boot init) | Built in CI |
| `eidolon-android` | The Android container: maps the slot's `system` (GSI), `vendor`, `odm`, `vendor_dlkm`, `system_dlkm` and `eidolon_extra` read-only with dm-linear, adds `eidolon_extra/apex` (the tethering APEX) to `/system/apex` with a read-only overlay, runs the GSI with LXC, links `/dev/binder`, `/dev/hwbinder` and `/dev/vndbinder` into the container's own binderfs | **Not enabled**: first thing to try on the phone |
| `eidolon-refreshd` | Refresh-rate daemon (below) | User service, not enabled |
| `eidolon-waydroid` | Binder devices for Waydroid: its own binderfs as `/dev/anbox-*`, and the Halium container's `/dev/binder` mounted as the Waydroid container's `/dev/host_binder` (below) | **Not enabled**: Waydroid has no Android 16 images yet |

GSI layout as the container sees it (GSI run 49198061618): `/init` links
to `/system/bin/init`; `/vendor`, `/odm`, `/vendor_dlkm`, `/system_dlkm`,
`/data`, `/apex` and `/system/apex` exist as mount points; `system_ext`
and `product` are links into `/system`; the GSI's `init.rc` mounts its own
binderfs (hence the links through `/proc/PID/root`); `init.halium.rc` is
present.

## Refresh rate (LTPO) and `eidolon-refreshd`

On Android, SurfaceFlinger drops the panel to a low-rate display mode
after an idle timer and raises it on touch; the composer HAL and the
panel's LTPO timing do the rest. `eidolon-refreshd` does the same as a
Wayland client: `ext-idle-notify-v1` reports the user idle (an idle
inhibitor, as video players set, keeps the rate up) and
`wlr-output-management-v1` switches the panel to the lowest mode of the
same size, and back to the highest on input. Apps can hold a minimum rate
over D-Bus (`org.eidolon.Display1`, session bus: `Hold`, `Release`,
`CurrentRate`, `Rates`, `Idle`, `Enabled`). The policy has unit tests; the
daemon was run against headless sway (one mode only, so no switch).

**Open problem, measured:** the GSI's `libhwc2_compat_layer.so` exports 29
`hwc2_compat_*` functions, among them `display_get_active_config` but no
call that sets the active config. A compositor going through libhybris
therefore sees one mode, and `eidolon-refreshd` has nothing to switch to.
Ways forward, in order of effort: add a set-active-config call to the
compat layer (our own GSI build, the "own system later" branch of
Decision 2); or a compositor backend that talks to
`composer3.IComposer` itself over libgbinder, keeping libhybris only for
EGL and buffers. The vendor composer accepts a single client, so the mode
switch has to go through whichever process owns the display; a separate
daemon cannot open its own composer client next to it.

The compat library exports no C++ symbols either (GSI run 49201401058),
so there is no way around it in the released GSI. Upstream libhybris
(commit `7079712a`) also lacks the call, though its `HWC2::Display` already
has `getConfigs` and `setActiveConfigWithConstraints`.
`ci/halium/patches/libhybris-hwc2-configs.patch` adds
`hwc2_compat_display_get_configs` and `hwc2_compat_display_set_active_config`
on top of them (and the hybris-side wrappers). The compat side builds
inside an Android tree; the next two sections say how it was built anyway
and how it gets into the image.

### Only the patched library, on a free runner (2026-12-14)

The owner's PC cannot take a full GSI build, and none is needed: the patch
changes one file, `/system/lib64/libhwc2_compat_layer.so`, which can be
replaced inside the Android container over the LuneOS GSI (like the
tethering APEX). `halium-hwc2-lib.yml` builds just that target on a free
`ubuntu-24.04` runner: shallow sync of the same pins with the projects in
`ci/halium/hwc2/trim.txt` left out (about 70 GB checked out; git objects
dropped after patching), `ALLOW_MISSING_DEPENDENCIES=true`, and
`m libhwc2_compat_layer`. If the build stops on a file of a left-out project,
the script syncs that project back and retries (`missing_projects.py`).
`check_lib.py` then compares the library with the GSI's own copy.

First passing run (49255744650, about 50 minutes, build 29 minutes, peak
14 GiB RAM plus 7 GiB swap during Soong's analysis): all 192 imported symbols
resolve in the GSI's libraries, the same libraries are needed, nothing the
GSI's copy exports is gone, the two new calls are exported, and the only new
import is `calloc`. The library is published as a release `hwc2-lib-<run id>`
in this repository (`hwc2-lib-release.yml`, run after every successful
library build): the library, `BUILD_INFO`, `check.txt`, the patches it was
built with, the Apache License 2.0 and a NOTICE saying it is modified and
naming every source and pin. Upstream PR:
Halium/libhybris #26. Not run on a phone yet.

### In the image (2026-12-14)

Four packages take the new calls from the container to `eidolon-refreshd`.
None of it has run on a phone yet.

- `eidolon-hwc2-compat`: the library from an `hwc2-lib-*` release,
  refused unless its `check.txt` says it fits the GSI and its sha256 matches
  `BUILD_INFO`. It goes to
  `/usr/lib/eidolon/android/overlay/system/lib64/`, and `eidolon-android-mounts`
  bind-mounts every file under that overlay read-only over the GSI's own
  copy, after the APEX overlay and before `/data` (and unmounts them first
  on stop). The GSI image is not changed. `seed-image.yml` takes the newest
  release (`hwc2_run_id=latest`), the release or else the 14-day artifact of
  a given run id, or `none` to leave the package out.
- `eidolon-android-binder` now also links `/system`, `/vendor`, `/odm`,
  `/apex`, `/linkerconfig` and `/dev/__properties__` into the container's
  root (`/proc/PID/root/...`), next to the binder nodes, so that libhybris
  on the Arch side finds the Android libraries, the linker configuration
  and the properties by their Android paths. A path that exists and is not
  such a link is left alone and stops the service.
- `libhybris` (Halium `halium-13.0` @`7598b31`, the GSI's own, plus the
  same patch) and `android-headers` (Halium `herrie/halium-16.0`). Its EGL,
  GLES, OpenCL and Vulkan libraries go to `/usr/lib/libhybris-egl`, not
  over mesa's: the compositor is started with that directory in
  `LD_LIBRARY_PATH`.
- `wlroots0.17-hwc`: FuriLabs' wlroots 0.17.4 with the hwcomposer backend
  and our `0001-hwcomposer-display-modes.patch`. The backend used to offer
  one custom mode (the active config). It now lists the composer's configs
  of the output's size as modes (the active one preferred) and applies a
  mode commit with `hwc2_compat_display_set_active_config`, updating its
  frame timing. It first checks with `hybris_dlsym` that the compat layer
  has the calls; libhybris's wrappers would call a null pointer otherwise.
  Built with the hwcomposer and libinput backends only.

`eidolon-refreshd` needs no change: it already switches modes over
`wlr-output-management-v1`, and the compositor's commit now reaches the
composer. Still open: which compositor and shell run on top of
`wlroots0.17-hwc` (Phosh's Phoc and Sway 1.9 are the 0.17 ones); that is
the owner's choice.

Seed run 49273208294 built all 16 project packages with these in, the
library from run 49255744650; the image is 795 MB and unpacks and boots
systemd twice in QEMU.

### Trial-run access (eidolon-debug, 2026-12-14)

The full OS had no way in for a first test (root locked, no USB network).
`packages/eidolon-debug` adds a USB gadget (CDC NCM network, phone
172.16.42.1, plus an ACM serial port that streams the journal), sshd with
the key that `make_package.sh --ssh-key` puts into `eidolon_extra` as
`ssh/authorized_keys` (copied to `/root/.ssh` at boot only if none exists),
and `eidolon-collect-logs`. On the PC, `scripts/host/collect_logs.sh` takes
the archive over ssh, or reads pstore and the Arch journal over adb in
recovery. `backup_partitions.sh` now also runs from recovery, where adb is
root on EvolutionX too. Guide: [`TRIAL_RUN.md`](TRIAL_RUN.md). Untested on
a phone.

### Our own GSI build (owner's decision, 2026-12-14)

The owner chose both routes: the patch goes upstream, and we build the GSI
ourselves meanwhile. LuneOS builds its GSI from the `Halium/android`
`halium-16.0` manifest, whose libhybris is **`Halium/libhybris` branch
`halium-13.0`** (not `libhybris/libhybris`), with Herrie82's three
device-tree patches, `lunch` release `bp4a` and `m systemimage` (their notes:
`webOS-ports/luneos-porting-mcp`, `knowledge/gsi-building.md`). Both patches
in `ci/halium/patches/` apply to that branch: the hwc2 config calls, and
`libhybris-media-no-medialog.patch` for the `libmedialogservice` that
Android 16 removed (LuneOS's "trap 3").

`ci/halium/gsi/build_gsi.sh` (pins in `ci/halium/gsi/pins.env`) does the
whole build and checks that the new calls are in `libhwc2_compat_layer.so`;
`halium-gsi-build.yml` runs it on a self-hosted runner, by hand only, and
uploads nothing. `ci/halium/gsi/setup_runner.sh` prepares the PC. Needs,
from Google's AOSP requirements and the trimmed Halium manifest (estimates
until the first run measures them):

| | Minimum | Recommended |
| --- | --- | --- |
| CPU | x86_64, 4 cores | 8 cores or more |
| RAM | 32 GiB with 16 GiB swap | 64 GiB |
| Disk | 350 GiB free, SSD | 400 GiB |
| OS | Ubuntu 22.04/24.04 or Debian 12 (WSL2 on Windows 11 works, with the tree on WSL's own disk) | native Linux |
| Network | about 100 GB to download on the first sync | |

First build: a few hours on a desktop (2 to 6, by CPU); later builds after
a patch change take minutes to tens of minutes. Not run yet.

## Waydroid (planned, after the refresh-rate service)

Owner's decision (2026-12-14): one LineageOS-based system image shared by
two containers. The Halium container runs all the time and owns the
hardware. Waydroid runs a second container on demand, with its own binder
namespace and its own composer HAL drawing into a Wayland window, starts
when an Android app is opened and stops afterwards. Camera and sensors
reach it through the bridge services when an app needs them.

What Waydroid publishes (survey run 49202670151, `waydroid-images.yml`):
system images are LineageOS 20 (Android 13) only; Halium vendor images
exist up to `HALIUM_13` (`HALIUM_12` points at the same file), and nothing
for 14 to 17. Waydroid would class this vendor as `HALIUM_17` (vendor SDK
37). Its Halium vendor image gets GPU buffers from the host's **HIDL**
allocator over `/dev/host_hwbinder` (it stops its own gralloc when that node
exists) and composes with `hwcomposer.waydroid` behind composer 2.1. This
vendor's allocator is **AIDL** on `/dev/binder`, with a stable-C mapper,
which an Android 13 system cannot use. Stock Waydroid would therefore fall
back to software rendering (SwiftShader) here.

That is why the plan shares one system image: the second container runs
the same Android 16 system as the Halium container, so it speaks this
vendor's allocator and mapper, and only the composer is Waydroid's (a
Wayland-backed composer built for that system). Open points, in order:
which composer HAL draws into a Wayland window on an Android 16 system
(Waydroid's is HWC2 behind HIDL composer 2.1); whether the vendor's
allocator service can run a second time inside the Waydroid container (it
works on dma-heap and KGSL directly, so nothing there is exclusive, unlike
the composer); and how the host compositor imports Qualcomm gralloc
buffers (through libhybris).

### Update (2026-12-15): the GSI cannot be the shared image

The LuneOS Halium 16 GSI is built from `vendor/halium/config/halium.mk`,
which leaves out the Java framework: no `app_process`, `framework.jar`,
`services.jar` or `surfaceflinger` binary (Halium starts `minisfservice`
and the other mini services instead). It cannot run Android apps, so a
second container cannot reuse it for Waydroid.

Waydroid's own Android 16 work (`waydroid/android_vendor_waydroid`,
branch `dev/lineage-23.2`, `waydroid-patches/base-patches-36`, about 170
patches, 36 of them in `frameworks/native`) is written for a Halium host:
libbinder gains a second driver, `/dev/host_binder`, and the services named
in `/system/etc/hostaidls.conf` (the graphics allocator, the camera
provider, the vendor Codec2 stores) are looked up in the host's
servicemanager (patches 0014, 0018, 0019, 0024, 0026). That answers the
allocator question above: Waydroid's Android 16 system would use this
vendor's AIDL allocator from the Halium container, and the camera with it.

So the Waydroid system image is Waydroid's Android 16 build, not ours.
Building it means a full LineageOS 23.2 build with those patches, which
neither a free CI runner nor the owner's PC can do. Our part is the host
side: give the Waydroid container the Halium container's binder as
`/dev/host_binder`, its own `/dev/binder` and `/dev/hwbinder`, and a
Wayland compositor that imports the buffers (wlroots with `android_wlegl`).

Waydroid image lists (survey run 49450562618, 2026-12-15): system images
are still LineageOS 20 (Android 13), Halium vendor images stop at
`HALIUM_13`, and `HALIUM_14` to `HALIUM_17` do not exist. The package
`eidolon-waydroid` prepares the host side meanwhile. `eidolon-waydroid-binder
link` mounts a fresh binderfs (a binder context apart from the Halium
container's), links its nodes as `/dev/anbox-binder`, `anbox-hwbinder` and
`anbox-vndbinder`, the names Waydroid's tools pick for a Halium vendor, and
adds an `lxc.include` of `waydroid-host-binder.conf` to Waydroid's LXC
config. That snippet binds the host's `/dev/binder` (the Halium
container's, through `eidolon-android-binder`) as `/dev/host_binder`, which
Waydroid's tools (main, 2026-11-16) do not do yet; they already bind
`/dev/hwbinder` as `host_hwbinder`.

## Decisions only the owner can make

1. **Where Arch lives.** Decided (owner, 2026-12-13): `userdata`, formatted
   ext4, plus a read-only base image that a factory reset does not touch and
   that early boot unpacks into an empty `userdata`. See "Arch base image".
   It erases all Android data, as replacing Android does anyway.
2. **Halium system source.** Decided (owner, 2026-12-13): the LuneOS
   Halium 16 GSI first (webOS-ports, release `halium-luneos-20261116`,
   pinned with its SHA-256 in `ci/halium/pins.env`); our own minimal
   system built from the same LineageOS release only if the GSI does not
   work. What `halium-gsi.yml` found against LineageOS 24.0's vendor and
   odm (files only, nothing booted):
   - arm64 with 64-bit userspace, no VNDK needed (vendor API level 202604):
     fine.
   - The GSI is Android 16 (SDK 36); LineageOS 24.0 sets the vendor API
     level to 202604 (Android 17), though OnePlus's own blobs are from
     Android 16. Android only promises that a newer system runs an older
     vendor, not the reverse.
   - Every symbol and symbol version that the vendor's and odm's 1,554
     programs and libraries take from the system is present in the GSI:
     the version gap does not show at the library level.
   - One library is missing from the GSI as released:
     `libcom.android.tethering.connectivity_native.so`, from the tethering
     APEX that the GSI leaves out. Qualcomm's modem services `nicmd`, `qms`
     and `libnicm_modemproxy.so` need it. The APEX on the phone today
     belongs to the system that the installer replaces, so the package
     brings its own: `com.android.tethering` from LineageOS 24.0's system
     image (the same build as the vendor), added to the container. With it
     added, every library and symbol the vendor needs is present
     (run 49195497893). Mainline APEXes are built to run on older Android
     releases, which is what makes an Android 17 APEX on the Android 16 GSI
     reasonable; whether the modem services then work is a phone test.
   - `servicemanager` and `hwservicemanager` (for HIDL HALs) are in the
     GSI; `vndservicemanager` comes from LineageOS's vendor.
   Usual GSI pitfalls and how the installer handles them: `vbmeta` is
   flashed with verity and verification off (our boot images are unsigned);
   the GSI goes to `system_<slot>` through fastbootd, which resizes it in
   `super`; `system_ext` and `product` are deleted so they cannot shadow
   the GSI; the vendor is LineageOS's own, never one from an older OS.
   Android's first-stage init, fstab and AVB on `system` do not apply,
   because the GSI runs in a container, not as the phone's OS.
3. **Kernel and init.** Measured from the LineageOS 24.0 build's own
   `/proc/config.gz` (CI run 49092647734, `kernel.config` in the artifact):
   `FHANDLE`, `DEVTMPFS`, `AUTOFS_FS`, `SYSVIPC`, `POSIX_MQUEUE`, `PID_NS`,
   `IPC_NS`, `USER_NS`, `TMPFS_POSIX_ACL`, `TMPFS_XATTR` and `VT` are off;
   `CGROUPS`, `CGROUP_BPF`, `NET_NS`, `UTS_NS`, `ANDROID_BINDERFS`, `DRM`
   and `INPUT_EVDEV` are on. All of the missing ones except `AUTOFS_FS` are
   built-in only, so no module can add them.
   - systemd cannot start without `FHANDLE`, and udev needs `DEVTMPFS`.
   - Halium needs `DEVTMPFS`, `SYSVIPC` and the namespaces whatever the init:
     the Halium kernel fragments list them, and lxc-android runs Android in
     a container, which needs `PID_NS`, `IPC_NS` and `USER_NS`.
   - So a non-systemd init (Artix: OpenRC, runit, s6, dinit) does **not**
     avoid the rebuild: it removes only `FHANDLE` and `AUTOFS_FS` from the
     list. Artix for aarch64 is also a community port only (ARMtix:
     unsigned packages, generic mainline-kernel images), and the hybris
     stack ships systemd units (`lxc-android`, phosh, pulseaudio drop-ins)
     that would need rewriting, with elogind or seatd for the compositor.
   - Decided (owner, 2026-12-13): Arch with systemd, on the LineageOS 6.6
     kernel rebuilt from the same source and commit with these options
     (`ci/linux/build_kernel.sh`, workflow `linux-kernel-build.yml`, pinned in `ci/linux/pins-lineage-24.0.env`). Changing core options changes
     struct layouts and symbol CRCs, so the LineageOS-built vendor modules
     do not load on the rebuilt kernel: CI also rebuilds them from
     `LineageOS/android_kernel_oneplus_sm8750-modules` (display, KGSL,
     camera, audio, Wi-Fi, data, video, DSP, BT, OPlus drivers; the list is
     `TARGET_KERNEL_EXT_MODULES` in `android_device_oneplus_sm8750-common`)
     with DTBs from `android_kernel_oneplus_sm8750-devicetrees`. Each
     LineageOS update means rebuilding at the new kernel and modules
     commits; the vendor and odm partitions themselves stay as LineageOS
     built them. This is what every Halium port does.
4. **Test device.** Decided (owner, 2026-12-13): a **PJZ110**, the China
   model, on ColorOS. Live mode is zero-write; the installer is not, so it
   runs there first. What that model changes is in the next section.

## Test phone: PJZ110 (China model, ColorOS)

Checked against the LineageOS device trees (`android_device_oneplus_dodge`,
`android_device_oneplus_sm8750-common`) and the LineageOS 24.0 build:

- **LineageOS accepts it.** The build's device list
  (`TARGET_OTA_ASSERT_DEVICE`, and `pre-device` in the OTA) is
  `OP5D0DL1,OP5D55L1`; `OP5D0DL1` is the PJZ110 (project `23821`),
  `OP5D55L1` the global models (project `23893`). The LineageOS wiki lists
  PJZ110 among the supported models.
- **Model-specific files sit in `odm`** (touch panel firmware
  `odm/firmware/tp/23821`, NFC and charging configs), picked at boot by
  `ro.boot.prjname`, which the bootloader sets. The installer writes
  LineageOS's `odm`, so they come along. Live mode carries the bootloader's
  bootconfig over, so `prjname` reaches the LineageOS kernel too.
- **Firmware.** LineageOS takes its firmware list from the global
  `CPH2653_16.0.10.600(EX01)` firmware and its normal install writes that
  onto every model, PJZ110 included. This package writes no firmware, so a
  PJZ110 keeps ColorOS's own China firmware, and every hash in
  `firmware-reference.txt` differs even when that firmware is current.
  `firmware_check.sh` therefore also reads, read-only, the installed OS's
  Android version and build (`my_manifest` or `system`, mounted read-only)
  and the model from `prjname`. On a PJZ110 it treats the hash difference as
  a note and warns only when the installed OS is not Android 16 (ColorOS 16).
- **Untested combination.** LineageOS vendor parts (built from global
  blobs) on ColorOS China firmware has not been reported working or broken.
  Live mode does not start the modem or DSPs, so radio and audio show only
  after installation. If they fail, the fix LineageOS itself uses is its
  firmware: flashed once, the official way
  ([LineageOS firmware steps for dodge](https://wiki.lineageos.org/devices/dodge/fw_update/)),
  as the owner's own step. Going back to ColorOS afterwards takes a full
  ColorOS flash. This project still never writes firmware.
- **Bootloader unlock.** On ColorOS 16 in China OnePlus requires a "Deep
  Testing" application before unlocking, one request every 30 days
  ([Android Authority, Aug 2025](https://www.androidauthority.com/oneplus-bootloader-unlocking-restriction-coloros-16-3587810)).
  Unlocking also wipes the phone. If this PJZ110 is already unlocked,
  nothing changes.
- **Now on EvolutionX (owner, 2026-12-13).** The bootloader is already
  unlocked, so the Deep Testing step is done. EvolutionX is LineageOS-based
  and installs firmware the LineageOS way, so the firmware on the phone is
  whatever EvolutionX's last install left, probably the global LineageOS
  set; hashes may well match `firmware-reference.txt`. On a custom ROM the
  Android version does not date the firmware, so `firmware_check.sh`
  detects one (`ro.lineage.*`, `ro.evolution.*`, `ro.modversion`) and goes
  by the partition hashes alone, warning on any difference.
- **Android 17.** If the phone already runs ColorOS 17, the firmware is
  newer than LineageOS 24.0 expects and the check warns. Do not downgrade
  without checking anti-rollback first.
- **`super` on ColorOS.** ColorOS keeps its `my_*` partitions in `super`, so
  the free space measured on LineageOS (about 6.1 GB) is not what this phone
  has now. The installer reads the layout first (`lpdump`, read-only) and
  plans `eidolon_seed` from what it sees. Writing LineageOS's partitions
  replaces ColorOS's, so the `my_*` ones have to go; that is part of
  replacing the OS and is listed for the owner before it happens.
- **Live mode on PJZ110.** The device tree comes from ColorOS's flashed
  `vendor_boot` and `dtbo` (see `LIVE_MODE.md`): the LineageOS kernel on the
  ColorOS device tree is the first thing to test.

## Installer (written, not tested on a phone)

The installer runs on the PC: `installer/install.sh` drives LineageOS
recovery over adb and then fastbootd. Creating and resizing logical
partitions in `super` (`eidolon_seed`, the Halium system) needs fastbootd, the
userspace fastboot that LineageOS recovery starts with `adb reboot
fastboot`; a sideload ZIP would need a static `lptools` of our own inside
recovery. This way every write goes through the phone's own fastbootd code.

The package is a folder made by `installer/make_package.sh` (it holds vendor
files and a GSI, so it stays on the PC and is never uploaded):

```
images/dtbo.img vbmeta.img vendor.img odm.img vendor_dlkm.img system_dlkm.img
                                  from lineage_extract.py --os-images
images/boot.img init_boot.img vendor_boot.img
                                  rebuilt kernel and our early-boot init
images/system.img                 the Halium system (Decision 2)
images/eidolon_seed.img              the base Arch root (see below)
firmware-reference.txt            that LineageOS build's firmware list
firmware_check.sh install.sh PACKAGE.txt SHA256SUMS
```

`install.sh PACKAGE --backup op13-backup/MANIFEST.txt [--dry-run]`, each
step checked before the next:

1. Package: every file matches `SHA256SUMS`; every image is on the fixed
   write list; none is named in `firmware-reference.txt` or on the
   never-write list (`persist`, `modemst1/2`, `fsg`, `metadata`, `misc`,
   `frp`, `recovery`, `vbmeta_system`, `vbmeta_vendor`, ...).
2. Recovery (adb): exactly one phone, `dodge`, with the serial named in the
   backup's `MANIFEST.txt` (made by `scripts/host/backup_partitions.sh`).
   `firmware_check.sh` runs read-only; a difference is shown in the plan,
   the firmware is never changed.
3. fastbootd: the same serial, `is-userspace` yes, `unlocked` yes,
   `snapshot-update-status` none (no update merge pending), the active
   slot, and the logical partitions of that slot. `system_ext`, `product`
   and ColorOS's `my_*` are deleted (the Halium system replaces them); any
   other unknown logical partition stops the install.
4. The plan is printed. Nothing is written until `yes` is typed.
   `--dry-run` stops here.
5. Active slot only: delete the partitions above; flash `system` (GSI),
   `vendor`, `odm`, `vendor_dlkm`, `system_dlkm`; create or resize
   `eidolon_seed` and flash it; flash `boot`, `init_boot`, `vendor_boot`,
   `dtbo`; flash `vbmeta` with verity and verification off (our boot images
   are not signed by LineageOS); `format:ext4 userdata`. The other slot is
   never touched.

The first boot unpacks Arch from `eidolon_seed` into the empty `userdata`, the
same path a factory reset takes. LineageOS recovery's factory reset formats
`userdata` as f2fs, so the early-boot init has to accept an empty f2fs
`userdata` as well as ext4.

Tested only against fake `adb` and `fastboot` (`tests/test_installer.py`):
the exact write sequence for slot a and b, the dry run, and every refusal.
Untested on a phone: whether fastbootd on dodge formats `userdata` from
the PC and accepts `create-logical-partition` while the other slot's
partitions exist.

### Arch base image (`eidolon_seed`) and restore after a factory reset

A factory reset in recovery formats `userdata`, and with it the Arch root.
So the package keeps a compressed copy of the base Arch root where a reset
does not reach, and early boot unpacks it whenever `userdata` is empty.

**Placement: a logical partition `eidolon_seed` in `super`.** Measured on
`lineage-24.0-20261208` (run `49090081470`, `super-layout.txt`): the group
`oneplus_dynamic_partitions` allows 13,325,303,808 bytes per slot, and the
build uses 7,216,775,168 of it (odm 2.5 GB, vendor 0.36 GB, system +
system_ext + product 4.29 GB, dlkm 0.07 GB). That leaves about 6.1 GB, and
the Halium system is smaller than LineageOS's system + system_ext + product,
which frees more. A base Arch with lxc-android, libhybris, Mesa and the
usual tools is expected near 1 GB as erofs (lz4hc); 1.5 GiB is the budget,
checked once the image is built.

| Place | Survives a reset | Fits | Cost |
| --- | --- | --- | --- |
| **`eidolon_seed` in `super` (chosen)** | yes | yes, about 6 GB free | One more logical partition; the installer already writes logical partitions, and it never touches vendor ones beyond the table above. |
| Inside the `system` image, next to Halium | yes | yes | Ties every Arch base update to a Halium image rebuild. |
| `boot`/`init_boot` ramdisk | yes | no: `boot` is 96 MiB and the kernel takes about 40 MB | — |
| Only in the package on the PC | no | — | After a reset you run the installer again. Stays the fallback anyway. |

**How the restore works** (in our initramfs, before `switch_root`):

1. Mount `userdata`. If it holds `/eidolon/arch` with the marker
   `/eidolon/arch/etc/eidolon-arch`, boot it.
2. If `userdata` holds nothing but `lost+found`, it is a fresh one: check
   `eidolon_seed` against the SHA-256 kept in the initramfs, mount it
   read-only, and copy it to `/eidolon/arch` with the seed's own `cp -a`
   (keeps owners, xattrs and file capabilities) into a temporary folder,
   renamed only when the copy finished. Then boot it. Takes a minute or two.
3. Anything else (files but no marker, an unreadable or encrypted
   filesystem, a bad seed): stop with a message, keep the log in pstore,
   and offer recovery. It never formats and never writes over existing
   files.

What it brings back is the clean base from the last install: user files in
`/home` and anything installed later are gone after a reset, and `pacman
-Syu` brings the system up to date. Installing a newer package refreshes
`eidolon_seed`. Rejected alternative: running Arch as an overlay on top of the
read-only seed, which avoids the copy but makes every package update
shadow files in the seed and leaves two layers to keep in step.

### Way back to stock

1. Flash the official LineageOS ZIP for dodge from recovery, or restore the
   OS partitions from the backup (`fastboot flash boot_X …`). Delete
   `eidolon_seed` from `super` (`fastboot delete-logical-partition eidolon_seed`
   in fastbootd) to free its space. The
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
