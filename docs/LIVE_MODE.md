# Live mode: the whole system in RAM, on the LineageOS kernel

> **Untested on a phone.** The chain passes in QEMU (`ci/live/qemu_smoke.sh`).
> Nothing below writes to the phone. Current results are in the
> [README](../README.md) status tables.

Live mode runs Arch Linux ARM on the OnePlus 13 with the kernel, vendor
modules and vendor firmware of the **official LineageOS build for dodge**,
taken from LineageOS's own download, not from the phone, with every change
held in RAM. The result is the same whatever the phone has installed, apart
from what the bootloader hands over at boot (see below). A normal reboot returns to Android exactly as it was. It is the test
bench for the full OS ([`FULL_OS_ARCHITECTURE.md`](FULL_OS_ARCHITECTURE.md)):
anything that works here works on the same kernel after installation.

## What it never does

- It is started only with `fastboot boot`. Nothing is flashed, no slot is
  changed, `--set-active` is never used.
- Stage 1 has no storage, USB or display driver at all.
- Stage 2 never loads UFS, RPMB, SD or MMC modules (`*ufs*|*rpmb*|*sdhci*|*mmc*`,
  plus anything listed in `/eidolon/modules.block`). If any disk still appears,
  every disk and partition is set read-only with `blockdev --setro` and the
  boot stops before the Arch root.
- It never opens `/dev/block/by-name`, `super`, `userdata` or `/data`.
- The Arch root is a read-only erofs image downloaded over the USB cable into
  RAM, checked against the SHA-256 you packed in, and mounted under a tmpfs
  overlay. Your writes go to RAM and are gone on reboot.

## How the chain works

```
fastboot boot eidolon-live.img
  │  bootloader (ABL): DTB from the flashed vendor_boot + dtbo overlays,
  │  its command line, bootconfig, vendor_boot + init_boot ramdisks
  ▼
stage 1: tiny mainline kernel (ci/live/stage1.config), built-in initramfs
  │  /eidolon/init: check the payload (SHA-256), unpack the LineageOS Image
  │  and its first-stage modules, keep the bootloader's
  │  /sys/firmware/fdt, chosen/bootargs and /proc/bootconfig,
  │  build the stage-2 initrd + bootconfig trailer, kexec
  ▼
stage 2: the LineageOS kernel (6.6 GKI), our busybox init
  │  first-stage vendor modules in modules.load order (storage skipped)
  │  storage guard, USB NCM + ACM gadget, 172.16.42.1, DHCP for the PC
  │  wget eidolon-live-root.erofs from 172.16.42.2 into RAM, SHA-256 check
  │  erofs read-only + tmpfs overlay = /newroot
  │  LineageOS system_dlkm + vendor_dlkm modules (GPU, …) from the root image,
  │  firmware from /newroot/usr/lib/firmware, storage guard again
  ▼
busybox init (PID 1) → sshd in the Arch root, shell on the USB serial port
```

### Why two stages

From the Omamobile bring-up notes for this phone
([`device/dodge/BRINGUP-M1.md`](https://github.com/derekross/omarchy-mobile/blob/main/device/dodge/BRINGUP-M1.md),
Derek Ross and contributors, MIT); these are their observations, not ours:

1. Under `fastboot boot` the ABL refuses a header v2 image.
2. It starts a header v4 image, but pairs it with the **flashed**
   `vendor_boot` and `init_boot`: the flashed DTB, and the uploaded boot
   ramdisk does not run.
3. A kernel with a built-in initramfs and a forced `rdinit=` does run, and
   that kernel can `kexec` another one. Their mainline-to-mainline chain
   boots on this phone.
4. On RAM boots the ABL leaves `androidboot.slot_suffix` out.

So the Android-side kernel cannot be given our init directly. Stage 1 is a kernel
we control, and it hands the bootloader's own DTB, command line and
bootconfig to the LineageOS kernel. That kernel then sees almost exactly
what it sees on a normal boot, minus Android's init.

### Direct boot (header v3, no stage 1)

Tested up to USB on 2026-12-18; results, the lz4 pitfall and the plan are in
`docs/DIRECT_BOOT.md`.

Point 2 above has a reason in Qualcomm's ABL source (edk2 LinuxLoader,
`QcomModulePkg/Library/BootLib/BootLinux.c`, CodeLinaro mirror of
`kernel-platform-2-0-os_abl_tianocore_edk2`): for a header **v4** image,
when the phone has an `init_boot` partition, the ABL takes the ramdisk from
`init_boot` "anyway", so an uploaded ramdisk is never seen. For a header
**v3** image that branch does not apply: the ABL loads the flashed
`vendor_boot` (DTB, its command line, its ramdisk with the first-stage
modules and `modules.load`) and puts the uploaded image's own ramdisk after
it, as Android did before `init_boot`. Our files win where names clash.

`eidolon_live_patch.py direct` builds such an image: the LineageOS kernel byte
for byte, header v3, and one lz4 legacy ramdisk (like the phone's vendor ramdisk; a gzip one did not unpack after it, build 40) with stage 2 as `/init`
(`eidolon-direct-base.cpio` from the template build), optionally the first-stage
modules, and `meta.env`. The command line adds `eidolon.direct=1 rdinit=/init`
and the `fw_devlink`/`deferred_probe_timeout` values stage 1 sets. Stage 2 is
the same file in both ways in.

What is not known until a phone runs it:

- whether OnePlus's ABL accepts v3 under `fastboot boot` (it refused v2,
  point 1). A refusal leaves the phone in fastboot;
- whether it then still takes `init_boot`: Android starts as normal;
- what a v3 boot changes: there is no bootconfig (the ABL copies it only for
  v4), so `androidboot.*` values arrive on the command line instead.

Loading modules in `modules.load` order alone does not replace stage 2's
workarounds. The holds and late binds (EUD before PDC: reprobe of the USB
chain; apps SMMU first; camera CRM/RSC and sde-cesta held; ldob5 last;
options only for `msm_drm` and the touch driver) come from busybox `insmod`
having no dependency order and from probe order on this SoC, not from
kexec. In the universal layer they are the engine and the `soc/sm8750`
profile, whichever way the kernel was started.

The full OS on this kernel needs no `fastboot boot` at all: our ramdisk
flashed as `init_boot` (`ci/boot/`) is the same path Android takes.

Images (live-lineage workflow): `eidolon-direct-probe-init.img` (restarts as
soon as our init runs), `eidolon-direct-shell.img` (carried modules, serial
shell), `eidolon-direct-shell-flashed.img` (the phone's own vendor_boot
modules; they fit only the same LineageOS build, and stage 2 logs a
mismatch). `bash scripts/live/eidolon-live-arch.sh` boots the Arch root this
way by default since 2026-12-18; the stage 1 path is `EIDOLON_BOOT=kexec`.

## On the test phone (PJZ110, now EvolutionX)

The LineageOS build supports this model (`OP5D0DL1` in its device list).
In live mode the device tree and bootconfig come from the flashed
`vendor_boot` and `dtbo`, so the first boot tests the LineageOS kernel on
that device tree. The bootloader's `androidboot.prjname = "23821"`
is carried over unchanged. The bootloader must be unlocked; on ColorOS 16
in China that needs OnePlus's "Deep Testing" application.

The owner's PJZ110 now runs EvolutionX, so it is already unlocked and the
device tree comes from EvolutionX's `vendor_boot` and `dtbo`. EvolutionX is
built from the same LineageOS device trees, so that device tree is likely
much closer to the LineageOS kernel than ColorOS's would be. Run
`installer/firmware_check.sh` first: it recognises the custom ROM and
compares the firmware hashes only. Details:
[`FULL_OS_ARCHITECTURE.md`](FULL_OS_ARCHITECTURE.md#test-phone-pjz110-china-model-coloros).

## What is still unknown (first things to test)

| Question | How it shows |
| --- | --- |
| Does the LineageOS GKI kernel survive `kexec` from stage 1 (Gunyah, SMMU, GIC state)? Omamobile only proved mainline → mainline. | Phone hangs, or reboots to Android about a minute later. |
| Do the first-stage and dlkm vendor modules work without Android's init and ueventd? | Shell works but `/run/eidolon-modules.err` lists failures. |
| Does a watchdog bite stage 1 (it has no watchdog driver)? | Reboot after a fixed few seconds, every time. |
| Does the USB controller come up from the first-stage modules alone? | No USB device appears on the PC. |

## Where every part comes from

| Part | Source | From the phone? |
| --- | --- | --- |
| Stage-1 kernel, busybox, kexec | built in CI from pinned sources | no |
| Android-side kernel (`boot.img` Image) | official LineageOS build for dodge | no |
| First-stage modules (`vendor_boot` ramdisk) | the same LineageOS build, carried in the payload | no |
| `vendor_dlkm`, `system_dlkm` modules, `/vendor/firmware` | the same LineageOS build, in the Arch root image | no |
| `/odm/firmware`, `/odm/etc/wifi` (Wi-Fi ini, board files) and links in `/vendor/firmware` into odm | the same LineageOS build, in the Arch root image, in the order its own `ueventd.rc` files give | no |
| Bootloader (ABL) and what it hands over at boot: device tree, kernel command line, bootconfig | the phone, at run time | **yes, read in RAM only** |
| Low-level firmware partitions (modem, DSP, Wi-Fi/BT, TrustZone, bootloaders) | stay on the phone, untouched | not read at all in live mode |

No `adb root`, no copy from the phone. `scripts/lineage/fetch_lineage.py`
downloads the build from download.lineageos.org and checks the SHA-256
LineageOS publishes; `scripts/lineage/lineage_extract.py` takes only the OS
parts out of its `payload.bin` and lists the firmware partitions in
`firmware-reference.txt` (name, size, SHA-256, version string) without
extracting them for writing.

### What still depends on the phone, and why

- **The device tree.** The bootloader builds it from the phone's *flashed*
  `vendor_boot` and `dtbo` before stage 1 starts, and fills in what only it
  knows (memory map, serial number, board data). Stage 1 passes it on
  unchanged. It fits the LineageOS kernel exactly when the phone runs that
  same LineageOS build. On OxygenOS or another LineageOS build it is the same
  hardware description from a different build, which may or may not suit
  this kernel. The next step, not done yet: carry the LineageOS DTB and
  dtbo, apply the overlays in stage 1, and copy the bootloader's run-time
  nodes (`/memory`, `/chosen`, `/reserved-memory`) into it before `kexec`.
- **Bootconfig and command line.** Read from the bootloader at run time, as
  on any normal boot.
- **Remote processors.** Modem, audio DSP and similar load their firmware
  from the phone's own firmware partitions. Live mode opens no storage, so
  they stay off unless that firmware is in the root image.
  `lineage_extract.py --modem-files` copies the modem partition's files from
  the LineageOS build into the image (RAM only, needs `mtools`), for example
  if the GPU's zap shader lives there.

## Steps (Linux PC, bootloader unlocked)

0. Tools on the PC: `fastboot`, `python3`, `fakeroot`, `erofs-utils`
   (`mkfs.erofs`, `fsck.erofs`), `lz4`, `zstd`, `e2fsprogs`, `iproute2`, an
   SSH key.
1. **Ready-made first test.** Run the *Live boot image from the official
   LineageOS build* workflow (`live-lineage.yml`; leave the file name empty
   for the newest build). Download `eidolon-live-lineage-*`, check it with
   `sha256sum -c SHA256SUMS`, and look at `BUILD_INFO.txt` for the LineageOS
   build it used. `eidolon-live-lineage-shell.img` stops after the USB link (no
   Arch root yet); it tests stage 1, kexec and the LineageOS kernel:
   ```bash
   adb reboot bootloader
   fastboot boot eidolon-live-lineage-shell.img      # boot, never flash
   ```
   On the PC: `dmesg -w` should show a USB device "OnePlus 13 live"
   (`1d6b:0104`) with a CDC NCM network and an ACM serial port. Open the
   shell with `picocom /dev/ttyACM0` (or `screen /dev/ttyACM0`). Useful
   first looks: `cat /run/eidolon-live.log /run/eidolon-modules.err`, `dmesg`.
2. **The LineageOS parts on your PC** (same build as the workflow used):
   ```bash
   python3 scripts/lineage/fetch_lineage.py ./lineage-zip --file <lineage_file from BUILD_INFO.txt>
   python3 scripts/lineage/lineage_extract.py ./lineage-zip/<that file> ./eidolon-lineage
   ```
3. **Arch in RAM, in one command.** With `ArchLinuxARM-aarch64-latest.tar.gz`
   and its `.sig` downloaded, `bash scripts/live/eidolon-live-arch.sh
   ArchLinuxARM-aarch64-latest.tar.gz` does steps 2 and 3 below: it checks
   the signature against the Arch Linux ARM build key, downloads the newest
   live artifact and its LineageOS build, builds the root here with your SSH
   key, boots the phone, sets 172.16.42.2 on its USB adapter (sudo) and opens
   SSH. A second run reuses the downloads. By hand:
3. **Arch in RAM.** Build the root and pack its checksum in, using the
   template from the same artifact:
   ```bash
   ARCH_TARBALL=ArchLinuxARM-aarch64-latest.tar.gz \
   ARCH_TARBALL_SHA256=<checksum you verified> \
   STOCK_DIR=./eidolon-lineage SSH_PUBKEY=~/.ssh/id_ed25519.pub \
   OUT=eidolon-live-root.erofs bash scripts/live/make_live_rootfs.sh
   python3 scripts/live/eidolon_live_patch.py patch \
       --template eidolon-live-template.img \
       --stock-boot eidolon-lineage/images/boot.img \
       --first-stage-modules eidolon-lineage/modules/vendor_boot \
       --root-sha256 <sha256 printed above> -o eidolon-live.img
   bash scripts/live/serve_live.sh eidolon-live-root.erofs   # leave running
   fastboot boot eidolon-live.img
   ssh root@172.16.42.1
   ```
   The phone needs enough RAM for the image plus your work (the OnePlus 13
   has 12 to 24 GB; a base Arch image is well under 1 GB).
4. **GPU.** `TURNIP_ZIP` and `TURNIP_SHA256` in step 3 add an A8xx Linux
   Turnip build (KGSL) under `/opt/eidolon-turnip`; then `vulkaninfo --summary`
   (package `vulkan-tools`).
5. **Back to Android.** `reboot` in the shell, or hold Power + Volume up.
   The phone boots its normal slot, with nothing changed.

The LineageOS images stay on your PC. Kernel and modules are GPL (source:
LineageOS/android_kernel_oneplus_sm8750); `/vendor/firmware` is not
redistributable, so never commit or publish it.

### When nothing appears

Stage 1 has no screen output. On any stop it waits 60 s and reboots on its
own. If the device tree has a ramoops region, stage 1's log is kept in
RAM across that reboot; after Android is up, `adb root` and
`adb shell 'cat /sys/fs/pstore/*'` show it (read-only). If the phone freezes
instead, hold Power + Volume up for about 10 s.

### Probe images

`live-lineage.yml` also builds `eidolon-live-probe-stage1.img`,
`eidolon-live-probe-kexec.img` and `eidolon-live-probe-modules.img`
(`eidolon_live_patch.py --probe`). Each restarts the phone at one point: stage 1
after its payload check (a normal restart, stage 1 has no reboot-mode
driver), stage 2 right after kexec, and stage 2 after the first-stage
modules. The last two restart into recovery with `eidolon-reboot recovery`
(the kernel's reboot reason; without a handler it is a normal restart), so
recovery's kernel shows the live boot's log under `/sys/fs/pstore`. Stage 2
of the normal images also restarts into recovery 60 s after finding no USB
device controller, instead of waiting where nobody can reach it.

First result on the PJZ110 (2026-12-14, EvolutionX):
`eidolon-live-lineage-shell.img` was accepted by `fastboot boot`, the screen
kept the fastboot logo, no USB device appeared on the PC for over 90 s and
the phone did not restart on its own. That rules out the 60 s restart of a
stage 1 stop, so the stop is in the stage 1 kernel before its init, in the
kexec into the LineageOS kernel, or in stage 2 without USB.

Second result (2026-12-15): all three probes restarted on time, so stage 1,
the kexec into the LineageOS kernel and the first-stage modules work. Every
restart went to Android, not recovery: this kernel has no reboot-mode
handler for "recovery" at that point. The shell image found no USB device
controller and restarted after its wait. Stage 2 now also loads
`modules.load.recovery` (recovery's own extra modules, which give it adb
over USB), asks every USB role switch for device mode while it waits, and
writes a report (controllers, roles, Type-C ports, platform drivers,
remote processors, deferred devices, module errors) to the kernel log
before the restart. Holding Volume down during that restart opens the
bootloader without Android in between, and recovery then shows the report
under `/sys/fs/pstore`.

Third result (2026-12-15, build 49447586029): `fastboot boot` of the shell
image was accepted, no USB device appeared, and the phone was back in
Android 163 s later, too fast to catch with Volume down. Stage 2 now powers
the phone off 30 s after the USB report (`USB_FAIL=poweroff`, the default,
`eidolon_live_patch.py --usb-fail`), so the owner chooses what boots next.
A power-off loses the RAM log. `eidolon-live-lineage-shell-restart.img`
(`--usb-fail restart`) keeps the old behaviour: the installed Android
boots, and with root (adb root, or su from Magisk or KernelSU, which
`collect_logs.sh` now tries) it can read the live boot's report under
`/sys/fs/pstore` until the next restart.

The same day, with root on EvolutionX, `/sys/fs/pstore` was empty and the
PMIC's reset log called every restart a hard reset, so nothing of the live
boot survives a restart on this phone. Android's own log showed the cause
instead: `msm-dwc3 a600000.ssusb` keeps its role at NONE until told
otherwise, and LineageOS's recovery tells it by writing `peripheral` to
`/sys/bus/platform/devices/a600000.ssusb/mode` (`init.qcom.recovery.rc`);
in Android the ADSP's Type-C report does it, and the ADSP needs firmware
that live mode does not have. Stage 2 now writes that file while it waits
for the controller.

Fourth result (2026-12-15, build 49458396330): no USB again, and the
phone came back in Android 132 s after `fastboot boot`, 31 s sooner than
with the 60 s wait of build 8. So stage 2 ran to its USB fallback both
times, writing `peripheral` did not bring a controller up within 45 s, and
the power-off turned straight back into a boot: with the cable in, the
PMIC powers the phone on again (its log names `USB_CHARGER` as a power-on
reason).

Since the time Android comes back is the one thing the PC can measure,
stage 2 now reports the USB state that way (`USB_FAIL=signal`, the
default): it waits 30 s × (1 + code) and restarts. Android then shows up on
the PC about 102 + 30 × (1 + code) s after `fastboot boot` (102 s measured
on builds 8 and 10):

| Android after | Code | msm-dwc3 bound to `*.ssusb` | its `mode` file | a `*.dwc3` core |
| --- | --- | --- | --- | --- |
| ~132 s | 0 | no | no | no |
| ~162 s | 1 | yes | no | no |
| ~192 s | 2 | no | yes | no |
| ~222 s | 3 | yes | yes | no |
| ~252 s | 4 | no | no | yes |
| ~282 s | 5 | yes | no | yes |
| ~312 s | 6 | no | yes | yes |
| ~342 s | 7 | yes | yes | yes |

Fifth result (2026-12-15, build 49461976968): Android back at 133 s, code
0. The `msm-dwc3` glue never bound, no `mode` file, no `dwc3` core. The
timing held to a second (132 s and 133 s for the same 30 s wait), so the
next build asks four new questions with 15 s steps; Android comes back
about 102 + 15 × (1 + code) s after `fastboot boot`:

| Bit | Question |
| --- | --- |
| 1 | the `dwc3-msm` module is loaded |
| 2 | a `*.ssusb` platform device exists |
| 4 | that device waits in `devices_deferred` |
| 8 | some first-stage module failed to load |

Code = round((seconds − 102) / 15) − 1; for example 117 s is 0, 147 s is 2,
207 s is 6, 342 s is 15.

An earlier try also sent the code on the flashlight, which needs no USB and no
firmware: the PMIC's flash LED drivers (`leds-qti-flash`,
`leds-qcom-flash`) are in the first-stage list. One long flash (2 s) when
stage 2 has loaded the first-stage modules; then, if USB fails, code + 1
one-second flashes, a 4 s pause, and again, until the timed restart. The screen
was ruled out: the panel is a command-mode DSC panel
(`..._dsc_cmd` on the bootloader's command line), which shows new content
only when the display driver sends it a frame, so writing into the
splash memory would not appear.

Sixth result (2026-12-15, build 49467177920, clean run): Android back at
270 s, code 10 (bits 2 and 8): a `*.ssusb` device exists, but the
`dwc3-msm` module is not loaded and some module failed. No flash at all:
`leds-qti-flash` depends on `oplus_chg_v2`, as `dwc3-msm` does, so one
failed module explains both, and the flashlight is dropped again. The next
build names that module: it walks the 49 modules `dwc3-msm` needs, in
dependency order, and reports the place of the first one missing, with 7 s
steps. Android comes back about 102 + 7 × (1 + code) s after `fastboot boot`:
code = round((seconds − 102) / 7) − 1. Code 0: all 49 loaded but not
`dwc3-msm`; 1 to 49: the module at that place in `DWC3_CHAIN` (stage 2
init) failed; 50: `dwc3-msm` is loaded.

Stage 1 also stops passing the bootloader's `fw_devlink.strict=1` to
stage 2 and passes `fw_devlink=permissive`: with strict links the USB glue
can wait for ever for the ADSP's Type-C service, which never starts here.

Seventh result (2026-12-15, build 49473947676): Android back at 355 s,
code 35, `secure_buffer`. Its own dependencies (`gh_rm_drv`, `qcom_scm`)
loaded, and everything the USB glue and the flash driver need sits above it.
The cause was our loader, not the kernel: `modules.load.recovery` lists
`secure_buffer` (line 60) before `qcom-scm` (104), which comes before
`gh_rm_drv` (111), busybox `insmod` does not resolve dependencies, and stage 2
retried only once. On that one retry `secure_buffer` still came before
`qcom-scm`. Stage 2 now retries until a pass loads nothing new, and then goes
over `modules.load` again, because `dwc3-msm` is in it and needs modules that
only the recovery list has.

The step is now 15 s (7 s left little room if Android's own boot time
varies), and the codes are shifted so the likely outcome waits least.
Android comes back about 102 + 15 × (1 + code) s after `fastboot boot`:
code = round((seconds − 102) / 15) − 1.

| Seconds (about) | Code | Meaning |
| --- | --- | --- |
| 117 | 0 | `dwc3-msm` loaded, but no USB controller came up |
| 132 | 1 | all 49 modules in, `dwc3-msm` itself did not load |
| 147 to 867 | 2 to 50 | module number code − 1 in `DWC3_CHAIN` failed |

The longest wait is about 14.5 minutes, so `eidolon-test.sh boot` now watches
for 1000 s by default.

Eighth result (2026-12-15, build 49480433156): Android back at 57 s, before
any timing code, with a PS_HOLD hard reset in the PMIC log: something reset
the phone about 41 s in, once the fixed loader reached modules it never
loaded before. A model of the loader (module lists plus each module's
`depends=`) reproduces build 14's code 35 exactly and says those are 132
modules, from `pinctrl-msm` to `dwc3-msm`. Debug build 17 first loads the
lists as builds up to 14 did, then those 132 one at a time, 5 s apart
(`SLOW_MODULES` in stage 2), then the rest. If one of them resets the phone,
Android comes back at about 57 + 5 × (place − 1) + 2 to 5 s, so
place = floor((seconds − 57) / 5) + 1 in `SLOW_MODULES`, give or take one.
If none does, the run takes 660 s longer and the USB code reads as
code = round((seconds − 762) / 15) − 1; watch with
`eidolon-test.sh boot IMAGE 1800`.

Ninth result (2026-12-15, build 49487424294): Android back at 255 s, place
floor((255 − 57) / 5) + 1 = 40, `rpmh-regulator` (a reset during its probe
predicts 254 s; place 39, `pmic-pon-log`, would give 250 to 252 s). It sends
the first requests to the RPMh power controller in this boot, with the
initial voltages and modes from the device tree. Build 19 leaves
`rpmh-regulator` out (`DEBUG_BLOCK` in stage 2) and keeps the 5 s walk: a
reset near 250 s points at `pmic-pon-log`, a later one at another module by
the same formula, and none at all confirms `rpmh-regulator`; then the USB
code reads from 762 s as before. Without it the USB PHY may lack its
supplies, so code 0 (no controller) is likely in that case.

Build 19 was built but not run: build 20 answers more in the same run.
`rpmh-regulator` drives one platform device per power rail, and both the USB
PHYs (`pm_v8d_l2`, `pm_v8g_l3`) and UFS take their supplies from it, so live
mode cannot simply leave it out, and a log on storage could not be written
before it either. Build 20 loads it at its place with automatic binding off,
then binds its devices one at a time, in name order, 5 s apart. A reset while
binding the rail at place j brings Android back at about
259 + 5 × (j − 1) + 2 to 5 s, so j = floor((seconds − 259) / 5) + 1; the
device list comes from `ls /sys/bus/platform/drivers/qcom,rpmh-regulator`
under Android, which binds the same devices.

Tenth result (2026-12-15, build 49494192166): Android back at 352 s. With
build 18's 255 s as the moment `rpmh-regulator` loads, rail j is bound at
262 + 5 × (j − 1) s, and 352 s is exactly rail 19 of 70, `ldob5`
(`pm_humu_l5`, L5B). Under Android it sits at 3.1 V (limits 3.1 to 3.148 V),
enabled, with one consumer; Qualcomm's tree gives it to the eUSB2 repeater
as `vdd3-supply`, so USB needs it. Binding it only sends its initial
3.104 V and high-power mode, which should not reset anything, so the cause
is still open. Build 21 leaves `ldob5` unbound (`DEBUG_SKIP_RAIL`), with
the same timing, to see whether anything else resets the phone and what the
USB code is without it.

Eleventh result (2026-12-15, build 49498919290): Android back at 1169 s, past
the 1117 s mark, so with `ldob5` unbound nothing reset the phone: the other
131 modules and 69 rails all load. The USB code reads as about 2
(round((1169 − 1117) / 15) − 1), but the 132 extra `insmod`s add some
seconds the 1117 s estimate leaves out, so 0 (`dwc3-msm` loaded, no
controller, as expected with the repeater unpowered) is as likely. Build 22
binds `ldob5` after everything else, 20 s before the USB wait: a reset then
brings Android back about 63 s or more earlier than the USB code would
(roughly 1100 to 1130 s against 1194 s or later), and if the repeater and
the eUSB2 PHY come up, the USB serial port appears.

Twelfth result (2026-12-15, build 49505531527): Android back at 1194 s, 25 s
after build 21, exactly the 20 s pause plus 5 s that build 22 added. So
binding `ldob5` last reset nothing, and USB still did not come up, with the
same code as build 21. Binding it early probably let the repeater and the
eUSB2 PHY probe (they wait for it) before the modules and clocks they need
were in; that is a guess.

Build 23 drops the debug pauses: the 132 modules load one after another in
the same order, `rpmh-regulator` binds every rail but `ldob5` at once, and
`ldob5` follows 3 s after the last module. The USB code now says where the
chain stops. `dwc3-msm` waits for the EUD (its extcon), the eUSB2 PHY (which
waits for the repeater) and the QMP PHY; once bound it creates the dwc3 core,
and with it the controller, only when it is told a role (stage 2 writes
`peripheral` to its `mode` file). Stage 2 restarts the phone
180 + 30 × code s after it starts, timed from the kernel's own clock, so the
loading time no longer shifts the code. With about 28 s for `fastboot boot`,
stage 1 and Android's own start, code = round((seconds − 208) / 30).

| Seconds (about) | Code | Where the USB chain stops |
| --- | --- | --- |
| 238 | 1 | `dwc3-msm` module not loaded |
| 268 | 2 | EUD (`*.qcom,msm-eud`) not bound |
| 298 | 3 | eUSB2 repeater (`*eusb2-repeater@fd00`) not bound |
| 328 | 4 | eUSB2 PHY (`88e3000.hsphy`) not bound |
| 358 | 5 | QMP PHY (`88e8000.ssphy`) not bound |
| 388 | 6 | `dwc3-msm` (`a600000.ssusb`) not bound |
| 418 | 7 | dwc3 core (`a600000.dwc3`) missing or not bound |
| 448 | 8 | everything bound, still no controller |

Android back well before 230 s means something reset the phone while
loading. If the controller comes up, the USB serial port and network appear
instead, and Android does not come back by itself.

Thirteenth result (2026-12-15, build 49514363781): Android back at 297 s,
code round((297 − 208) / 30) = 3: the EUD bound, the PMIC's eUSB2 repeater
did not. Nothing reset the phone. The screen went dark at about 50 s, which
builds up to 22 never did: 30 s after the kernel starts, the regulator core
switches off every regulator that reads as on but has no user
(`regulator_init_complete`, `regulator_late_cleanup`; this kernel has no
`regulator_ignore_unused`). With no pauses the clock controllers and power
domains of the display are already registered by then, so the splash
screen's power goes off; in builds 17 to 22 they came long after. The
repeater's probe only looks up its two rails and touches no hardware, so
this does not explain code 3.

Build 24 splits the repeater step, with the same timing
(code = round((seconds − 208) / 30)):

| Seconds (about) | Code | Where the USB chain stops |
| --- | --- | --- |
| 238 | 1 | `dwc3-msm` module not loaded |
| 268 | 2 | EUD not bound |
| 298 | 3 | rail `ldob5` (repeater vdd3) not bound |
| 328 | 4 | rail `ldob15` (repeater vdd18) not bound |
| 358 | 5 | no repeater device (the PMIC driver did not create it) |
| 388 | 6 | no `eusb2-repeater` driver |
| 418 | 7 | repeater still waiting (on the deferred-probe list) |
| 448 | 8 | repeater probe failed for good |
| 478 | 9 | eUSB2 PHY (`88e3000.hsphy`) not bound |
| 508 | 10 | QMP PHY (`88e8000.ssphy`) not bound |
| 538 | 11 | `dwc3-msm` (`a600000.ssusb`) not bound |
| 568 | 12 | dwc3 core (`a600000.dwc3`) missing or not bound |
| 598 | 13 | everything bound, still no controller |

Fourteenth result (2026-12-15, build 49522562718): Android back at 297 s,
code 3: rail `ldob5` itself is not bound, so build 23's repeater was only
waiting for its vdd3. Bound early (build 20) the rail reset the phone; bound
last (builds 22 to 24) it reset nothing and stayed unbound, so its probe
probably fails late. Build 25 keeps the kernel's answer to the late bind
and splits that step; the timing is unchanged
(code = round((seconds − 208) / 30)):

| Seconds (about) | Code | Where the USB chain stops |
| --- | --- | --- |
| 238 | 1 | `dwc3-msm` module not loaded |
| 268 | 2 | EUD not bound |
| 298 | 3 | no `ldob5` device |
| 328 | 4 | no `qcom,rpmh-regulator` driver |
| 358 | 5 | `ldob5` waiting (deferred-probe list) |
| 388 | 6 | `ldob5` bind: No such device |
| 418 | 7 | `ldob5` bind: Invalid argument |
| 448 | 8 | `ldob5` bind: timed out |
| 478 | 9 | `ldob5` unbound, any other answer |
| 508 | 10 | rail `ldob15` not bound |
| 538 | 11 | no repeater device |
| 568 | 12 | no `eusb2-repeater` driver |
| 598 | 13 | repeater waiting (deferred) |
| 628 | 14 | repeater probe failed |
| 658 | 15 | eUSB2 PHY not bound |
| 688 | 16 | QMP PHY not bound |
| 718 | 17 | `dwc3-msm` not bound |
| 748 | 18 | dwc3 core missing or not bound |
| 778 | 19 | everything bound, still no controller |

Fifteenth result (2026-12-15, build 49527880207): Android back at 298 s,
code 3: at the end there is no `ldob5` device at all, so builds 22 to 25
never bound it. (The 2 s gap at 307 s is Android itself restarting its USB
gadget.) Build 26 says when the device was there: once `rpmh-regulator`
loaded (L), once the other rails were bound (B), and whether rail `ldob15`
is still bound at the end (R). Same timing, code = round((seconds − 208) / 30):

| Seconds (about) | Code | Meaning |
| --- | --- | --- |
| 238 / 268 | 1 / 2 | `dwc3-msm` not loaded / EUD not bound |
| 298 to 508 | 3 to 10 | no `ldob5` device; code − 3 = L + 2B + 4R |
| 538 / 568 | 11 / 12 | `ldob5` there but waiting (deferred) / unbound |
| 598 | 13 | rail `ldob15` not bound |
| 628 to 718 | 14 to 17 | repeater: no device, no driver, waiting, failed |
| 748 to 838 | 18 to 21 | eUSB2 PHY, QMP PHY, `dwc3-msm`, dwc3 core not bound |
| 868 | 22 | everything bound, still no controller |

Sixteenth result (2026-12-16, build 49531532949): Android back at 296 s,
code 3: no `ldob5` device was seen at any point and `ldob15` is not bound at
the end. Builds 23 to 26 all came back at 296 to 298 s, code 3 of four
different tables. Each reading fits the others (if no rail device of
`rpmh-regulator` exists at all, every one of them gives code 3), but a reset
at a fixed time would look the same. Build 27 tells the two apart: it waits
270 s instead of 180 s before the code, so Android comes back at about
298 + 30 × code s, never before 328 s; about 297 s again means a fixed-time
reset. Its code is 1 + X + 2Y + 4Z, or 9 if `ldob5` is bound at the end:

| Seconds (about) | Code | X: rail devices once the module loaded | Y: `16500000.rsc` bound | Z: any rail bound |
| --- | --- | --- | --- | --- |
| 328 | 1 | no | no | no |
| 358 | 2 | yes | no | no |
| 388 | 3 | no | yes | no |
| 418 | 4 | yes | yes | no |
| 448 | 5 | no | no | yes |
| 478 | 6 | yes | no | yes |
| 508 | 7 | no | yes | yes |
| 538 | 8 | yes | yes | yes |
| 568 | 9 | `ldob5` bound | | |

Code = round((seconds − 298) / 30).

From build 28 the USB code also goes out on the camera flash while stage 2
waits to restart: one long flash (1.5 s) per ten, one short flash (0.4 s)
per unit, a 4 s pause, and again. `leds-qti-flash` now loads, since
`oplus_chg_v2` does. Code 12 is one long and two short flashes.

Seventeenth result (2026-12-16, build 49696708261): Android back at 597 s.
That is 300 s later than builds 23 to 26, with a wait 90 s longer, so the
code went up by 7. The only reading that fits is code 9 (`ldob5` bound) for
build 27 and code 2 for builds 23 to 26, which means the time from stage 2
starting to Android's USB showing on the PC is about 57 s plus the wait, not
28 s as the tables above assumed. Every earlier table was read one code too
low: builds 23 to 26 all said "EUD not bound". The rails were fine.

Why the EUD stays unbound: `eud.ko` is in `modules.load` and loads early,
but its interrupt comes from the PDC (`qcom-pdc.ko`, recovery list only).
`msm_eud_probe` passes the result of `platform_get_irq_byname()` to
`devm_request_irq()` without checking it, so with no PDC yet the probe fails
for good instead of waiting, and `dwc3-msm` waits for the EUD (its extcon)
for ever. Build 28 asks the kernel to probe the USB chain's unbound devices
again once everything is loaded (`reprobe_usb_chain`, twice, 2 s apart),
and checks the whole chain. Android comes back at about 237 + 30 × code s;
code = round((seconds − 237) / 30):

| Seconds (about) | Code | First missing step |
| --- | --- | --- |
| 267 | 1 | `dwc3-msm` not loaded |
| 297 | 2 | EUD still not bound |
| 327 / 357 | 3 / 4 | rail `ldob5` / `ldob15` not bound |
| 387 / 417 | 5 / 6 | no repeater device / no `eusb2-repeater` driver |
| 447 / 477 | 7 / 8 | repeater waiting (deferred) / failed for good |
| 507 / 537 | 9 / 10 | eUSB2 PHY / QMP PHY not bound |
| 567 / 597 | 11 / 12 | `dwc3-msm` / dwc3 core not bound |
| 627 | 13 | everything bound, still no controller |

If USB comes up, `/dev/ttyACM0` and the `usb0` network appear on the PC and
the phone stays in the live system.

Eighteenth result (2026-12-16, build 49700927717): USB came up. The PC saw
the live gadget (1d6b:0104) at +55 s after `fastboot boot`, and
`/dev/ttyACM0` appeared. Probing the USB chain again once everything is
loaded was the fix: the EUD's probe had failed for good because it ran
before the PDC.

Nineteenth result (2026-12-16, a dump from the build 28 shell): almost
everything still waiting (the modem, ADSP, CDSP and SoCCP remoteprocs,
`msm_drm`, the GPU and camera SMMU TBUs, PCIe, the GENI I2C and SPI
controllers) waits for three interconnect providers: `mc_virt`,
`mmss_noc` and `gem_noc`. Those are the only ones whose bcm voters include
the camera block's `cam_ife_0` to `cam_ife_2`, which live under the camera
RSC. At 1.46 s the camera power manager (`adcb000.crm`) and the camera RSC
(`adc8000.rsc`) failed for good with -EINVAL: both read camera registers
when they probe, and those read as zero until `camcc-sun` turns on
`cam_cc_drv_ahb_clk`, which happens later here. From build 29 stage 2 holds
both devices back (`driver_override`) from the start and binds them once
USB is up, after every module; the log then says `bound late:` and how many
devices are still waiting.

Twentieth result (2026-12-16): the full image of build 28, made by
`scripts/live/eidolon-live-arch.sh`, fetched the Arch root over the USB link,
mounted it on a RAM overlay and started sshd (`ready: ssh root@172.16.42.1`).
None of the `system_dlkm` (77) and `vendor_dlkm` (88) modules loaded; the
cause is still open. The same run with build 29 restarted the phone a few
seconds after USB came up, so binding the camera CRM and RSC late resets
the phone; it becomes a manual step next.

Twenty-first result (2026-12-16, by hand in the build 28 root): kmod's
`insmod` in the Arch root loads the same `system_dlkm` modules that stage 2
could not, and with `depmod` and `modprobe --show-depends` the audio chain
(`q6_notifier`, `gpr`, `spf_core`, `adsp_loader`) loads too. `msm_drm` is
in, but `/sys/class/drm` is empty and only the SPSS remoteproc exists, as
the interconnects predict.

Build 30 changes three things:
- **dlkm modules:** a new `eidolon-load-dlkm` in the Arch root runs `depmod`
  and loads each module with its whole chain, in dependency order, by
  kmod's `insmod`. A module whose chain holds a blocked one (storage) is
  skipped with its chain. Stage 2 runs it for `system_dlkm` only;
  `vendor_dlkm` (audio, display, Wi-Fi, camera drivers) is loaded by hand
  over SSH with `eidolon-load-dlkm vendor_dlkm`, which names every module
  before it goes in, so the last line names the culprit if the phone
  resets. Logs are in `/run/eidolon-live/` in the Arch root.
- **Camera block:** held from the start and bound only by hand: run
  `eidolon-camera-on` over SSH, with `dmesg -w` open in a second SSH window to
  see the last lines if the phone resets.
- **Internet:** after SSH is up, `eidolon-live-arch.sh` asks whether to share
  the PC's internet. On a yes it turns on forwarding and adds one masquerade
  rule for 172.16.42.0/24 (and a UFW route rule if UFW is on), and sets the
  phone's route, DNS (1.1.1.1) and clock; everything on the PC is put back
  when the script ends.

Twenty-second result (2026-12-16, build 30): `eidolon-load-dlkm vendor_dlkm`
loaded 55 more modules (Wi-Fi `cnss2` and `qca_cld3`, audio, `msm_video`,
`msm_kgsl`) with 4 failures and no reset. `eidolon-camera-on` bound the camera
CRM and RSC, and the phone reset right after, most likely in the deferred
probes that the bind sets off (interconnects, PCIe, remoteprocs, display).
Next by hand: hold every waiting device with `driver_override`, then bind
the CRM, the RSC, the three interconnect providers and the rest one at a
time.

Build 31 adds:
- **Build tag:** the USB serial number is `eidolon-live-RUNID-ROOTSHA12`; when
  the phone already runs the image the script would boot and SSH answers,
  the script connects without a restart.
- **reboot and poweroff** in the Arch root under busybox (`reboot`,
  `reboot bootloader`, `reboot recovery`, `poweroff`).
- **The rebuilt kernel with systemd:** `EIDOLON_KERNEL=rebuilt` (or a
  `linux-kernel-build` run id) makes the PC script take that run's `Image`
  and modules, put them in LineageOS's module lists (names with no rebuilt
  twin are listed and left out) and patch the image with `--kernel` and
  `--init systemd`. Stage 2 then hands over with `switch_root` to systemd,
  which runs sshd on the USB address, a root shell on the USB serial port
  (`serial-getty@ttyGS0`, autologin; the generator's `hvc0` masked), no
  coldplug (`systemd-udev-trigger` masked, with one trigger for existing
  network and tty devices) and refuses every storage module (`/etc/modprobe.d`).

Twenty-third result (2026-12-16, build 30, by hand): with every waiting
device held, the camera CRM and RSC, all three interconnect providers, the
QUP engines, the GPU's SMMU and every QTB bound with no reset. The phone
reset the moment `15000000.apps-smmu` was bound. The boot log shows why:
the apps SMMU waits for the interconnects, which wait for the camera block,
so the kernel's 10 s deferred-probe timeout ran out first and USB (`dwc3`,
behind stream ID 0x40), the QUP engines, GPI DMA and the display's SMMU
banks started without it ("deferred probe timeout, ignoring dependency").
An SMMU that binds later takes over those streams under running drivers.

Build 32 binds it the way Android does, before anything that does DMA:
- **Order:** stage 1 adds `deferred_probe_timeout=30`; stage 2 binds the
  camera CRM and RSC right after the first-stage modules (`camcc-sun` is in
  by then), waits up to 15 s for `15000000.apps-smmu` (at 7 s it logs
  what the SMMU waits for and probes it, its unbound suppliers and its
  TBU children again — on 2026-12-19 the TBUs' deferred-probe timer had run
  out before the interconnects came up, so every SMMU retry logged "TBU
  failed probe" and the SMMU was held, leaving no DRM device;
  a 25 s wait ran past the deferred-probe timeout and USB failed, code 10),
  and only then brings up USB. If the SMMU does not bind in time it is held, so that it cannot
  bind later under running drivers. `eidolon-camera-on` has nothing left to do.
  Without the SMMU, `eidolon-modem-start` does not wake Wi-Fi: on 2026-12-18 a
  boot whose SMMU never bound reset the moment the Wi-Fi chip's PCIe link
  came up (`EIDOLON_WIFI_NO_SMMU=1` forces it).
- **Way back:** `EIDOLON_SMMU=hold` on the PC script leaves the SMMU unbound,
  the order of build 30 (the camera block waits for `eidolon-camera-on`, which
  then cannot pull the SMMU in). The USB serial number ends in `-hold`.
- **`eidolon-dmesg`:** `dmesg -w` without the charger driver's retry lines.
- **`EIDOLON_EFS=1`** on the PC script (2026-12-17, untested): the boot carries
  the first-stage UFS modules into the root, unloaded, so that
  `eidolon-modem-start` can read the modem EFS read-only. Without it no storage
  driver reaches the root at all. The USB serial number ends in `-efs`.
- **Modem:** never starts by itself. `eidolon-modem-start` over SSH shows the
  EFS copies and their hashes, then asks before it starts remoteproc2.
Twenty-fourth result (2026-12-16, build 32): the apps SMMU bound 1 s after
the camera CRM/RSC, USB and SSH came up, and `eidolon-load-dlkm vendor_dlkm`
loaded 56 more modules with no reset. Nothing is left in
`devices_deferred`; the GPU (`kgsl-3d0`) and video (`vidc`) bound with
their SMMU banks; the five remoteprocs (spss, adsp, mss, cdsp, soccp) are
there and offline (they need the modem and DSP firmware). No DRM device:
the display's component list waits on `sde_cesta`, which probed at 3 s
before the interconnects were up. Its probe then returns 0 although it
failed (it returns the index of the path name), so it stays bound and
empty, and its driver has no unbind file.

Build 33:
- **Display:** stage 2 holds `*.qcom,sde_cesta` from the start;
  `eidolon-display-on` in the Arch root binds it once the interconnects are
  up, then shows the display's component list and the DRM devices. The
  display then takes the screen over from the bootloader, so the phone may
  reset there.
- **`eidolon-dmesg`** also leaves out the IPA firmware requests and the USB
  audio switch's reset poll (`eidolon-dmesg -a` shows everything).
Twenty-fifth result (2026-12-16, build 33): `eidolon-display-on` bound
`sde_cesta`, the display's DRM device bound with all eight components and
`card0` came up with `card0-DSI-1` (connected, 1080x2400 at 60, 90 and
144 Hz), `card0-DP-1` and `renderD128`, with no reset. The panel stayed
black (no mode set; there is no fbdev).


Twenty-sixth result (2026-12-16, builds 34 to 37, rebuilt kernel with
systemd): systemd ran the Arch root and SSH came up. Both kernels started on
the `performance` governor (Android puts `cpufreq.default_governor=performance`
on the command line), every core at its top clock and 66 C after a minute;
`schedutil` by hand brought that to 55 C, and since build 36 it is set 20 s
after SSH (build 35 set it before USB and hung). The panel stayed black on
build 34 because `insmod` passes no command-line options, so `msm_drm` never
saw `msm_drm.dsi_display0` and bound the default video-mode panel. Build 36
passed every module its options and the USB 3 PHY never came up (flash code
10); build 37 passes them to `msm_drm` and `oplus_bsp_tp_custom` only. On
build 37 the AA569 command-mode panel showed `eidolon-drm-test`'s colour bars
(1440x3168 at 60 Hz) and the Synaptics touch panel registered as an input
device. Touch stayed silent in `evtest` until the panel was held on
(`eidolon-drm-test 0`); then swipes came through at about 125 reports a second.
Build 38 keeps the panel on with a black frame after `eidolon-display-on`
(`eidolon-screen.service`, `eidolon-drm-test hold`); stop it before
`eidolon-drm-test` or a compositor takes the screen.
Build 34 adds `eidolon-drm-test [SECONDS]`, a static tool with no library:
it sets the DSI panel's 60 Hz mode on a dumb buffer with colour bars for
15 s. `eidolon-display-on` also shows the backlight level.
- **Second SSH window:** `bash scripts/live/eidolon-ssh.sh`. Each live boot
  has a new host key, so plain `ssh` warns that it changed.

## Fallbacks if this ABL path fails

1. **Stage 1 refused or hangs before kexec** (same as for any custom kernel
   here): compare with Omamobile's published chain image, which is known to
   start on this ABL; the difference is then in our stage 1 size or config.
2. **Kexec into the LineageOS kernel hangs.** Make stage 1 itself a
   LineageOS 6.6 kernel built from the same source (`ci/linux/`) with the
   built-in initramfs, so no kexec is needed. Its vendor modules must then match its
   version string exactly, which needs the vendor modules rebuilt with it.
   This is the same work the full OS needs anyway (see the kernel decision
   in `FULL_OS_ARCHITECTURE.md`).
3. **Last resort, writes one inactive partition:** flash only `boot_b` and
   boot slot B once. Omamobile notes that `fastboot --set-active` on this ABL
   can reset slot retry counters, so this is not a zero-write path and is
   not recommended on your main phone. A second phone is the safer place.

## Files

| Path | Role |
| --- | --- |
| `ci/live/stage1.config` | Stage-1 kernel options (on top of `allnoconfig`). |
| `ci/live/stage1/init` | Stage 1: payload, bootloader data, kexec. |
| `ci/live/stage2/init` | Stage 2 on the LineageOS kernel: guard, USB, root in RAM. |
| `ci/live/tools/eidolon-bootconfig.c` | Appends a bootconfig trailer to an initrd. |
| `ci/live/build_live_template.sh` | Builds `eidolon-live-template.img` (CI). |
| `ci/live/qemu_smoke.sh`, `ci/live/qemu/stock-standin.config` | The emulator test of the whole chain. |
| `scripts/lineage/fetch_lineage.py` | Downloads the official LineageOS build for dodge, checks its SHA-256. |
| `scripts/lineage/lineage_extract.py` | Takes the OS parts out of it; lists the firmware partitions. |
| `.github/workflows/live-lineage.yml` | Builds the ready shell-only image from the newest (or a named) build. |
| `scripts/live/eidolon_live_patch.py` | Puts the LineageOS kernel and first-stage modules into the template. |
| `scripts/live/make_live_rootfs.sh` | Arch root as erofs, with modules, firmware and your SSH key. |
| `scripts/live/serve_live.sh` | Serves the root over the USB link only. |
| `scripts/live/eidolon-live-arch.sh` | The Arch live boot in one command (PC side); `EIDOLON_KERNEL=rebuilt` for the rebuilt kernel with systemd. |
| `scripts/arch/eidolon-coproc.sh` | Runs on the phone at every live boot (systemd unit or busybox inittab): loads vendor_dlkm, then one PD mapper (the rebuilt kernel's own, which knows `qcom,sun`, or the userspace `pd-mapper` with `EIDOLON_PDM=user`), starts ADSP, CDSP and SoCCP (never the modem) so the battery gauge finds the ADSP before it gives up at ~300 s, and loads msm_kgsl. Its lines are in dmesg as `eidolon-coproc:`. Untested as a whole. |
| `scripts/arch/eidolon-modem-start.sh` | `eidolon-modem-start [DIR]` by hand over SSH. With `EIDOLON_EFS=1` on the PC script it loads the UFS driver, makes every disk read-only, copies modemst1/2, fsc, fsg and the OnePlus NV partitions twice into RAM (`/run/efs`) and checks both copies match; with DIR it takes the files from there (modem_fs1, modem_fs2, modem_fsc, modem_fsg, oem_stanvbk, oem_dycnvbk). It prints sizes and hashes, starts `rmtfs -r` on the RAM copies (never `-P` or `-s`), asks for `yes`, then starts the modem and, once DMS answers, Wi-Fi. Nothing is written to the phone. Untested on a phone. |
| `ci/live/build_qcom_tools.sh` | Builds qrtr, pd-mapper, rmtfs and tqftpserv from pinned linux-msm tags (`ci/live/qcom-tools.env`) on an arm64 runner; the live-lineage run ships them as `eidolon-qcom-tools.tar.gz`, which the PC script puts in the root under /usr/local. |
| `scripts/arch/eidolon-setup.sh` | Runs on the phone (`eidolon-setup`): pacman keyring, cage + foot, the terminal on the screen, power key ignored. |
| `scripts/arch/eidolon-pacman-init.sh` | Runs on the phone (`eidolon-pacman-init`), by itself once the PC script shares its internet: public DNS if names do not resolve, regional mirrors probed from the phone (128 KiB, then 4 MiB for the best four; the three fastest plus known fallbacks go to the top of the mirrorlist, with probe speeds logged; `EIDOLON_MIRRORS`, default tw de3 de sg au, plus the file's own list; `mirror.archlinuxarm.org` stays as the fallback), keyring init and populate, `DisableSandbox` without Landlock, the `eidolon-xfer` `XferCommand` (with `DownloadUser` commented out so curl can write the root-owned sync and cache dirs), `pacman -Syy` and a fresh `archlinuxarm-keyring`, each tried a few times (`EIDOLON_PACMAN_TRIES`), with elapsed times for each stage. Safe to run again. |
| `scripts/arch/eidolon-xfer.sh` | Pacman `XferCommand` around curl for one mirror per call (pacman's own server loop does the failover): drops a mirror below 128 KiB/s for 10 s, logs each attempt as `eidolon-xfer: URL bytes time speed`, and after `EIDOLON_XFER_STALLS` (default 3) consecutive curl 28 stalls demotes that mirror for the rest of the boot (`/run/eidolon/xfer`). While another mirror in the mirrorlist is healthy, calls for the demoted one exit 28 at once so new files skip it without the 10 s stall; a successful file clears its stall streak, and when all are demoted they are all tried again. |
| `ci/live/stage2/eidolon-load-dlkm` | Loads the dlkm modules with kmod, in dependency order, storage chains skipped. |

## Buttons (build 39, 2026-12-17, read with evtest)

| Input | Device | Events |
| --- | --- | --- |
| event0 | `pmic_pwrkey` | power key, not tested yet (a press crashed build 37) |
| event1 | `pmic_resin` | `KEY_VOLUMEUP` |
| event2 | `gpio-keys` | `KEY_VOLUMEDOWN` |
| event5 | `oplus,hall_tri_state_key` | the alert slider: only `KEY_F3` press and release on any change; the position is in `/proc/tristatekey/tri_state`: 1 top, 2 middle, 3 bottom |
| event3 | `oplus_fp_input` | fingerprint gestures, not tested |
| event6 | `oplus,magnetic_cover` | cover sensor, not tested |
| event7 | `touchpanel` | touch (reports while the panel is on) |

Still to do: a small daemon that maps the slider to ring, vibrate and mute.
