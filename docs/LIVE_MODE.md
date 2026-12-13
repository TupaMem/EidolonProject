# Live mode: the whole system in RAM, on the phone's own kernel

> **Untested on a phone.** The chain passes in QEMU (`ci/live/qemu_smoke.sh`).
> Nothing below writes to the phone. Results go to
> [`PROJECT_STATUS.md`](../PROJECT_STATUS.md).

Live mode runs Arch Linux ARM on the OnePlus 13 with the phone's **own stock
kernel** and its **own vendor modules and firmware**, with every change held
in RAM. A normal reboot returns to Android exactly as it was. It is the test
bench for the full OS ([`FULL_OS_ARCHITECTURE.md`](FULL_OS_ARCHITECTURE.md)):
anything that works here works on the same kernel after installation.

## What it never does

- It is started only with `fastboot boot`. Nothing is flashed, no slot is
  changed, `--set-active` is never used.
- Stage 1 has no storage, USB or display driver at all.
- Stage 2 never loads UFS, RPMB, SD or MMC modules (`*ufs*|*rpmb*|*sdhci*|*mmc*`,
  plus anything listed in `/op13/modules.block`). If any disk still appears,
  every disk and partition is set read-only with `blockdev --setro` and the
  boot stops before the Arch root.
- It never opens `/dev/block/by-name`, `super`, `userdata` or `/data`.
- The Arch root is a read-only erofs image downloaded over the USB cable into
  RAM, checked against the SHA-256 you packed in, and mounted under a tmpfs
  overlay. Your writes go to RAM and are gone on reboot.

## How the chain works

```
fastboot boot op13-live.img
  │  bootloader (ABL): stock DTB from vendor_boot + dtbo overlays,
  │  its command line, bootconfig, vendor_boot + init_boot ramdisks
  ▼
stage 1: tiny mainline kernel (ci/live/stage1.config), built-in initramfs
  │  /op13/init: check the payload (SHA-256), unpack the stock Image,
  │  keep the bootloader's /sys/firmware/fdt, chosen/bootargs,
  │  /proc/bootconfig and /lib/modules (first-stage vendor modules)
  │  build the stage-2 initrd + bootconfig trailer, kexec
  ▼
stage 2: the phone's stock kernel (6.6, LineageOS 23.2), our busybox init
  │  first-stage vendor modules in modules.load order (storage skipped)
  │  storage guard, USB NCM + ACM gadget, 172.16.42.1, DHCP for the PC
  │  wget op13-live-root.erofs from 172.16.42.2 into RAM, SHA-256 check
  │  erofs read-only + tmpfs overlay = /newroot
  │  system_dlkm + vendor_dlkm modules (GPU, …) from the root image,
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
   `vendor_boot` and `init_boot`: the stock DTB, and the uploaded boot
   ramdisk does not run.
3. A kernel with a built-in initramfs and a forced `rdinit=` does run, and
   that kernel can `kexec` another one. Their mainline-to-mainline chain
   boots on this phone.
4. On RAM boots the ABL leaves `androidboot.slot_suffix` out.

So the stock kernel cannot be given our init directly. Stage 1 is a kernel
we control, and it hands the bootloader's own DTB, command line and
bootconfig to the stock kernel. The stock kernel then sees almost exactly
what it sees on a normal boot, minus Android's init.

## What is still unknown (first things to test)

| Question | How it shows |
| --- | --- |
| Does the stock GKI kernel survive `kexec` from stage 1 (Gunyah, SMMU, GIC state)? Omamobile only proved mainline → mainline. | Phone hangs, or reboots to Android about a minute later. |
| Do the first-stage and dlkm vendor modules work without Android's init and ueventd? | Shell works but `/run/op13-modules.err` lists failures. |
| Does a watchdog bite stage 1 (it has no watchdog driver)? | Reboot after a fixed few seconds, every time. |
| Does the USB controller come up from the first-stage modules alone? | No USB device appears on the PC. |

## Steps (Linux PC, phone on LineageOS 23.2, bootloader unlocked)

0. Tools on the PC: `adb`, `fastboot`, `python3`, `fakeroot`,
   `erofs-utils` (`mkfs.erofs`), `iproute2`, an SSH key.
1. **Template.** Run the *Live boot template* workflow in Actions
   (`live-boot-template.yml`), download `op13-live-template-*`, and check it:
   `sha256sum -c SHA256SUMS`.
2. **Copy from the phone (read-only).** On the phone: Settings → System →
   Developer options → *Rooted debugging* on. Then:
   ```bash
   adb root
   bash scripts/live/pull_stock.sh ./op13-stock
   ```
   It copies boot, vendor_boot, init_boot and dtbo of the active slot (checked
   by SHA-256 on both ends), the dlkm modules and the firmware. These files are
   your phone's own: keep them on your PC, never commit them.
3. **First boot: serial shell only.** This tests stage 1, kexec and the stock
   kernel without any root image:
   ```bash
   python3 scripts/live/op13_live_patch.py patch \
       --template op13-live-template.img \
       --stock-boot op13-stock/images/boot.img \
       --shell-only -o op13-live-shell.img
   adb reboot bootloader
   fastboot boot op13-live-shell.img      # boot, never flash
   ```
   On the PC: `dmesg -w` should show a USB device "OnePlus 13 live"
   (`1d6b:0104`) with a CDC NCM network and an ACM serial port. Open the
   shell with `picocom /dev/ttyACM0` (or `screen /dev/ttyACM0`). Useful
   first looks: `cat /run/op13-live.log /run/op13-modules.err`, `dmesg`.
4. **Arch in RAM.** Build the root and pack its checksum in:
   ```bash
   ARCH_TARBALL=ArchLinuxARM-aarch64-latest.tar.gz \
   ARCH_TARBALL_SHA256=<checksum you verified> \
   STOCK_DIR=./op13-stock SSH_PUBKEY=~/.ssh/id_ed25519.pub \
   OUT=op13-live-root.erofs bash scripts/live/make_live_rootfs.sh
   python3 scripts/live/op13_live_patch.py patch \
       --template op13-live-template.img \
       --stock-boot op13-stock/images/boot.img \
       --root-sha256 <sha256 printed above> -o op13-live.img
   bash scripts/live/serve_live.sh op13-live-root.erofs   # leave running
   fastboot boot op13-live.img
   ssh root@172.16.42.1
   ```
   The phone needs enough RAM for the image plus your work (the OnePlus 13
   has 12 to 24 GB; a base Arch image is well under 1 GB).
5. **GPU.** `TURNIP_ZIP` and `TURNIP_SHA256` in step 4 add an A8xx Linux
   Turnip build (KGSL) under `/opt/op13-turnip`; then `vulkaninfo --summary`
   (package `vulkan-tools`).
6. **Back to Android.** `reboot` in the shell, or hold Power + Volume up.
   The phone boots its normal slot, with nothing changed.

### When nothing appears

Stage 1 has no screen output. On any stop it waits 60 s and reboots on its
own. If the stock device tree has a ramoops region, stage 1's log is kept in
RAM across that reboot; after Android is up, `adb root` and
`adb shell 'cat /sys/fs/pstore/*'` show it (read-only). If the phone freezes
instead, hold Power + Volume up for about 10 s.

## Fallbacks if this ABL path fails

1. **Stage 1 refused or hangs before kexec** (same as for any custom kernel
   here): compare with Omamobile's published chain image, which is known to
   start on this ABL; the difference is then in our stage 1 size or config.
2. **Kexec into the stock kernel hangs.** Make stage 1 itself a LineageOS
   6.6 kernel built from the same source (`ci/linux/`) with the built-in
   initramfs, so no kexec is needed. Its vendor modules must then match its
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
| `ci/live/stage2/init` | Stage 2 on the stock kernel: guard, USB, root in RAM. |
| `ci/live/tools/op13-bootconfig.c` | Appends a bootconfig trailer to an initrd. |
| `ci/live/build_live_template.sh` | Builds `op13-live-template.img` (CI). |
| `ci/live/qemu_smoke.sh`, `ci/live/qemu/stock-standin.config` | The emulator test of the whole chain. |
| `scripts/live/pull_stock.sh` | Read-only copy of what the live boot needs from the phone. |
| `scripts/live/op13_live_patch.py` | Puts the stock kernel into the template, on the PC. |
| `scripts/live/make_live_rootfs.sh` | Arch root as erofs, with modules, firmware and your SSH key. |
| `scripts/live/serve_live.sh` | Serves the root over the USB link only. |
