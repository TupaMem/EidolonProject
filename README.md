# Eidolon Project: Arch Linux ARM on a phone's LineageOS kernel

> **Experimental.** Nothing here writes to the phone's storage. Everything
> below is a live boot: `fastboot boot` of an image from the PC, Arch in RAM,
> and a reboot returns to Android. Do not flash anything from this
> repository yet.

Arch Linux ARM (AArch64) runs on the OnePlus 13 (`dodge`, SM8750) on the
**unchanged kernel of the official LineageOS build**, started straight by the
phone's bootloader with our own ramdisk. No custom kernel, no Android
userspace, no stage 1 loader.

Eidolon is one engine for every phone (the `eidolon-*` commands, packages
and boot chain) plus a profile per chip and per phone in
[`profiles/`](profiles/) ([`docs/UNIVERSAL_LAYER.md`](docs/UNIVERSAL_LAYER.md)).
The first and so far only phone is the OnePlus 13 (`dodge`, SM8750), and
everything below was seen on it.

Until 2026-12-20 the names came from the phone (OnePlus 13). The old
settings, script names on the PC and commands on the phone still work for
now ([`scripts/lib/old-names.sh`](scripts/lib/old-names.sh),
[`scripts/live/old-names-root.sh`](scripts/live/old-names-root.sh)).

## Status (2026-12-18)

Each line says where it was seen: **phone** (the test phone, a PJZ110, with
the kernel of the official LineageOS build, 6.6.164) or **not on hardware
yet**.

### Direct boot on the stock LineageOS kernel (the main path)

| Part | State |
| --- | --- |
| Boot | phone: the bootloader takes a header v3 image (LineageOS kernel, the phone's flashed `vendor_boot` ramdisk, ours on top, all lz4). USB serial about 17 s after `fastboot boot` (55 s on the older kexec path). |
| Arch root, SSH | phone: Arch Linux ARM in RAM, `ssh root@172.16.42.1` over the USB cable. PID 1 is busybox (see Limits). |
| DSPs, battery | phone: PD mapper, ADSP, CDSP and SoCCP started at boot by `eidolon-coproc`; battery level and charging read. |
| GPU | phone: KGSL up, `/dev/kgsl-3d0`. Userspace (Turnip) not tried on Linux yet. |
| Display | phone: `mdss_mdp` bound, DSI-1 1440x3168 command mode, backlight. A picture on this kernel not shown yet (colour bars were shown on the rebuilt kernel). |
| Modem | phone: starts from a copy of the phone's own EFS backup, kept in RAM and served read-only (`eidolon-modem-start`). No SIM, calls or mobile data yet. |
| Wi-Fi | phone: `wlan0` with its real MAC from the modem, scan, WPA2 connection and internet, with wpa_supplicant and dhcpcd by hand. Through NetworkManager (`eidolon-wifi`): not on hardware yet. |
| First setup, logs, health check | not on hardware yet: `eidolon-firstboot` (keyring, mirror, full `pacman -Syu`, NetworkManager), logs in `/var/log/eidolon` pulled to the PC, `eidolon-doctor`, `/etc/eidolon-release`, rescue shell with Volume down held. |
| One image with the root inside | phone: the bootloader takes the 455 MiB image and stays in fastboot (2026-12-18, 2026-12-20), so it is off by default; `EIDOLON_ROOT_IN_IMAGE=auto` tries it. |
| Touch, buttons | not checked on this path yet. |
| Panel colours | phone (2026-12-21): the panel needs sub-pixel rendering from the display controller; `eidolon-ui` sets it, so colours stay right after the screen goes off ([DISPLAY_SPR.md](docs/DISPLAY_SPR.md)). |
| On-screen installer | not on hardware yet (branch installer-ui): `eidolon-ui` on the panel, Material You, like Android's first setup: welcome (Russian or English) → Wi-Fi list and password → package sets and any extra packages (search like archinstall) → your account (user, sudo) → install animation → black screen with the address for `ssh root@ADDRESS`, dark while someone is logged in. Own screen keyboard. The phone updates Arch in RAM from the mirrors itself. Back end `eidolon-installer`, the same steps over SSH. The screen and scripts update with a root rebuild on the PC, no CI ([DIRECT_BOOT.md](docs/DIRECT_BOOT.md#updating-the-screen-and-the-micro-system-without-ci)). |
| Modem without the PC | not on hardware yet: `eidolon-modem-auto` reads the phone's own EFS partitions read-only into RAM at boot (`EIDOLON_EFS=1`, the default now), so Wi-Fi gets its MAC with no backup on the PC. |

### Seen only on the rebuilt kernel (the kexec path)

| Part | State |
| --- | --- |
| systemd | phone: PID 1 with the rebuilt kernel (FHANDLE, DEVTMPFS, Landlock added). |
| Picture, touch | phone: colour bars on the panel; touch events while the panel is on. |
| Buttons | phone: power, volume up and down, the alert slider. |

### Not working yet

Sound, camera, Bluetooth, SIM and mobile data, fingerprint, sensors,
suspend, a desktop on the screen.

## Quick start

On a Linux PC, with the phone's bootloader unlocked and the phone in the
bootloader, or in Android with USB debugging:

```bash
git clone https://github.com/TupaMem/EidolonProject
cd EidolonProject
./install.sh
```

That is the whole install. `./install.sh` finds out which phone is plugged
in, takes its profile from [`profiles/device/`](profiles/device/) and runs
that profile's boot engine (for the OnePlus 13,
`scripts/live/eidolon-live-arch.sh`). The engine takes the newest successful
`live-lineage.yml` run, checks every download, builds the Arch root on the
PC with your SSH key, builds the boot image, `fastboot boot`s it and opens
SSH. It asks before it shares the PC's internet with the phone and, once, before it opens a
firewall port. `./install.sh --help` lists its switches: `--device NAME`,
`--kernel lineage|rebuilt|RUN_ID`, `--run RUN_ID`, `--no-gapps`, `--build-only`.

The small Android for apps comes with Google's Play services and Play Store, which your PC downloads from
MindTheGapps (0.5 GB, once); `--no-gapps` leaves them out. Google does not certify this device: what
that means and how to register it is in
[`docs/ANDROID_APPS.md`](docs/ANDROID_APPS.md#googles-services).

Everything else happens on the phone, in the installer on its screen: Wi-Fi,
package sets, your account. The phone downloads Arch packages from the
mirrors itself. Our own packages (the GPU driver `eidolon-turnip-kgsl`,
`eidolon-android`, `eidolon-android-window` and the rest of
[`packages/`](packages/)) travel in the root as sources: when a chosen set
needs one, the phone builds it itself after its `pacman -Syu`
(`eidolon-build`, also by hand over SSH). The Android set also downloads the
small Android's binaries (`eidolon-composer`, `eidolon-binder-stub`,
`eidolon-aaudio-sink`, `eidolon-audio-init`, `eidolon-keymint`) from this repository's release
`android-tools-VERSION`, which `android-tools.yml` publishes
(`eidolon-android-fetch`; version and checksums are in
[`android-tools.lock`](packages/eidolon-android/android-tools.lock)). What the phone
built comes back to the PC's `~/.cache/eidolon/pkgs` while the script runs,
so the next root carries it and the phone does not build it again.

The engine still runs by itself (`bash scripts/live/eidolon-live-arch.sh
[RUN_ID]`, or with a signed Arch Linux ARM tarball of your own as the first
argument). The older manual steps (`scripts/live/eidolon-phone-makepkg.sh`,
`scripts/host/eidolon-build-aaudio-sink.sh`) still work.

Optional switches:

| Variable | Meaning |
| --- | --- |
| `EIDOLON_BOOT` | `direct` (default) or `kexec` (the older stage 1 path) |
| `EIDOLON_ROOT_IN_IMAGE` | `0` (default), `auto` or `1`: the root over USB or inside the image |
| `EIDOLON_KERNEL=lineage` | LineageOS's own kernel instead of the newest rebuilt one (the default; not tried with direct boot) |
| `EIDOLON_GAPPS=0` | as `--no-gapps`: Android without Google's services (a path: the MindTheGapps zip from there) |
| `EIDOLON_COPROC=0` | do not start the DSPs at boot |
| `EIDOLON_EFS=0` | no storage driver at all; the modem only by hand from a backup (default `1`: the phone's own EFS partitions read-only, modem at boot) |
| `EIDOLON_ROOT_TRIM=0`, `EIDOLON_EROFS_OPTS` | keep the root whole; other erofs options |

On the phone's screen: the installer (Wi-Fi, packages, your user
account). Over SSH: `eidolon-installer state|scan|join|search|install|user|password|log`,
`eidolon-doctor` (what came up), `eidolon-firstboot --status`,
`eidolon-wifi` and `eidolon-wifi NAME`, `eidolon-modem-start DIR`, `eidolon-logs`.
Details and the test log: [`docs/DIRECT_BOOT.md`](docs/DIRECT_BOOT.md).

## Safety

- The image is booted with `fastboot boot`, never flashed.
- With `EIDOLON_EFS=1` (the default) the UFS driver loads and every disk is set
  read-only before anything reads it; only the modem's EFS partitions are
  read, into RAM. With `EIDOLON_EFS=0` no storage driver loads at all.
- The modem's EFS comes from your own backup
  (`scripts/host/backup_partitions.sh`) or a read-only copy, lives in RAM,
  and the modem's writes stay there.
- Every change in Arch is in RAM and gone after a reboot, the installer's
  too: it installs into the running system in RAM, never to storage.
- SSH takes your PC's key only for root. The account you make on the screen
  logs in by password or the same key and has sudo.

## Limits of the stock kernel

- No FHANDLE or DEVTMPFS, so systemd cannot be PID 1. busybox init runs the
  root, and `eidolon-netd` starts udev, D-Bus and NetworkManager.
- No TMPFS_XATTR, so the RAM overlay's upper layer is ext2 in a file in RAM.
- No Landlock, so pacman runs with `DisableSandbox`.
- erofs with lz4 only (no lzma, no squashfs).
- The battery gauge gives up if the ADSP is not up about 280 s after boot.

## Roadmap

1. One image with everything (LineageOS kernel, our ramdisk, the root),
   tried on the phone.
2. An installer that unpacks the same root to storage and puts our ramdisk
   in `init_boot`, so the phone starts Arch without the PC. Every write to
   the phone waits for the owner's yes.
3. One final rebuild of the LineageOS kernel from the running commit with
   the options above (systemd, Landlock, erofs lzma).
4. The universal layer: one engine with SoC and device profiles
   ([`docs/UNIVERSAL_LAYER.md`](docs/UNIVERSAL_LAYER.md)); `eidolon-doctor` is
   the first piece of its hardware probe.
5. Mobile data on the phone ([`docs/MOBILE_DATA.md`](docs/MOBILE_DATA.md):
   written, not run yet), sound ([`docs/SOUND.md`](docs/SOUND.md)) and Bluetooth
   ([`docs/BLUETOOTH.md`](docs/BLUETOOTH.md)) as services, the sound of phone calls
   ([`docs/CALLS.md`](docs/CALLS.md): written, not run yet), a mobile desktop.

## Repository

| Path | What it is |
| --- | --- |
| `install.sh` | The install in one command: finds the phone and its profile, runs its engine. |
| `scripts/live/` | PC side: `eidolon-live-arch.sh` (the engine), the root builder, the image patcher. |
| `ci/live/` | The live ramdisk: busybox, stage 2 (`ci/live/stage2/init`), the QEMU checks. |
| `scripts/arch/` | Scripts inside the Arch root (`eidolon-*`), with `eidolon-build` (our packages built on the phone) and `eidolon-android-fetch`. |
| `scripts/lineage/` | Download and take apart the official LineageOS build. |
| `scripts/host/` | Read-only backup of the phone's partitions, test helpers. |
| `ci/linux/` | The rebuilt LineageOS kernel (optional path). |
| `installer/`, `ci/boot/`, `ci/seed/` | The later installer and its boot images. Not tested on a phone. |
| `ci/halium/`, `packages/` | Halium GSI check and our Arch packages, for the Android container later. |
| `profiles/` | Facts about a chip and a phone (`soc/sm8750`, `device/oneplus-dodge`). |
| `tools/eidolon-rename.py`, `tools/eidolon-restack.sh` | The rename to Eidolon as one pass, and moving this branch onto a newer base with the rename made again. |
| `tests/` | Host tests: `bash tests/run_tests.sh`. |

More: [`docs/LIVE_MODE.md`](docs/LIVE_MODE.md) (live mode in full, kexec path),
[`docs/UPDATES.md`](docs/UPDATES.md) (updates on the phone),
[`docs/FULL_OS_ARCHITECTURE.md`](docs/FULL_OS_ARCHITECTURE.md) (the full OS
design), [`docs/TRIAL_RUN.md`](docs/TRIAL_RUN.md) (trial run, in Russian).
Dual boot on slot B, the mainline 7.x RAM image, the Kleaf GKI build and the
dual-boot Magisk module were removed on 2026-12-20; they remain in Git
history.

## License

No license is specified yet. Public visibility does not grant reuse rights.
Third-party projects this work builds on are credited in
[`docs/FULL_OS_ARCHITECTURE.md`](docs/FULL_OS_ARCHITECTURE.md); none of their
code is copied here.
