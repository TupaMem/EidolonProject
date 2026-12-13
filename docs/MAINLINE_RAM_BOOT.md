# RAM-only test boot on mainline 7.x

> **Parked.** The mainline 7.x image is kept as an experiment. The project now
> uses the phone's own stock kernel ([`LIVE_MODE.md`](LIVE_MODE.md),
> [`FULL_OS_ARCHITECTURE.md`](FULL_OS_ARCHITECTURE.md)), so modem, cameras and
> the rest stay on the vendor's drivers. Its workflow runs only by hand.

**Untested on a phone.** Nothing here writes to the phone. `fastboot boot`
loads the image into RAM for one boot. Slot A, slot B, Android and its data
stay as they are, and the next restart is Android again.

This is test ladder step 2 in [ARCH_SLOT_B_PLAN.md](ARCH_SLOT_B_PLAN.md):
does Arch Linux with the mainline kernel come up on this phone at all,
before anything is installed.

## Credit and licences

- **Kernel port:** the OnePlus 13 (dodge) bring-up by Martin Lund (mrlund),
  tag [`dodge-v3-20261101`](https://github.com/mrlund/linux-omarchy-mobile/tree/dodge-v3-20261101)
  (`6cc4b65df980`), on the Omamobile kernel by Derek Ross. Linux is GPL-2.0.
  The board DTS (`sm8750-oneplus-dodge.dts`) is BSD-3-Clause, by index986.
- **Chain-loader design and stage-2 DTB edits:**
  [Omamobile](https://github.com/derekross/omarchy-mobile) by Derek Ross and
  contributors (MIT). The build runs their `device/dodge/chainload/stage2-dtb.py`
  unmodified from a pinned commit. Nothing of theirs is copied into this
  repository; `ci/mainline/chain/init` and `initramfs/init` are written here.
- The pins for all sources are in [`ci/mainline/pins.env`](../ci/mainline/pins.env).
  A built image contains GPL code; its sources are those pinned commits.

The port's author reports display, touch, GPU (Freedreno), Wi-Fi, Bluetooth,
audio and USB working on their phone, on OxygenOS, booted the same way. That
is their report, not something checked here.

## How it works

The bootloader starts a header-v4 `boot.img` under `fastboot boot`, but it
pairs it with the flashed `vendor_boot` (Android's DTB) and ignores any
ramdisk in it. So the image is a two-stage chain:

1. **Stage 1** is the test kernel with a built-in initramfs and a forced
   command line. It runs on Android's DTB just long enough to run
   `ci/mainline/chain/init`, which copies this boot's memory map into the
   stage-2 DTB and starts stage 2 with `kexec`.
2. **Stage 2** is the same kernel with the port's DTB and
   `ci/mainline/initramfs/init`. It brings up a USB network and a serial
   console to the PC, connects to the Arch root image that the PC serves
   over the cable (NBD), and starts its systemd.

The test kernel is built **without UFS support**, so neither stage can see,
mount or write the phone's internal storage. The initramfs also refuses to
go on if it finds a storage controller.

## What you need

- The phone on LineageOS with its bootloader unlocked. LineageOS needs an
  unlocked bootloader, so this should already be the case. Check with
  `fastboot getvar unlocked` (read-only). Never relock or unlock for this
  test: unlocking wipes the phone.
- A Linux PC with `fastboot`, `adb`, `qemu-nbd` (qemu-utils), `fakeroot`
  and `e2fsprogs`, and a USB-C data cable.
- The `op13-mainline-test-image-*` artifact from the "Mainline RAM-only test
  image" workflow run (Actions tab), unpacked. Check it with
  `sha256sum -c SHA256SUMS`.
- `ArchLinuxARM-aarch64-latest.tar.gz` from archlinuxarm.org, and its
  checksum, checked by you.

## Steps

1. **Optional, GPU firmware.** With Android running and USB debugging on:
   `bash scripts/host/pull_firmware.sh ./op13-firmware`. This only reads
   over adb. Without it the system boots, but the GPU stays off.
2. **Root image on the PC:**

   ```sh
   ARCH_TARBALL=ArchLinuxARM-aarch64-latest.tar.gz \
   ARCH_TARBALL_SHA256=<checksum> \
   MODULES_TARBALL=modules.tar.gz \
   FIRMWARE_DIR=./op13-firmware \
   OUT_IMG=op13-root.img \
   bash scripts/host/make_rootfs_image.sh
   ```

3. **Serve it:** `bash scripts/host/serve_rootfs.sh op13-root.img` and leave
   it running.
4. **Phone to fastboot:** `adb reboot bootloader`, or hold Volume Down while
   powering on.
5. **Boot from RAM:** `fastboot boot op13-ramboot.img`.
   Only `fastboot boot`. Never `fastboot flash`, never `--set-active`, never
   `fastboot erase` for this test.
6. **What should happen:** within a minute the screen shows kernel messages,
   the PC sees a new USB network adapter and a serial port, and the serve
   script prints that 172.16.42.2 is up. Then `ssh alarm@172.16.42.1`
   (password `alarm`). The serial console is `/dev/ttyACM0` on the PC
   (`screen /dev/ttyACM0`), useful when SSH does not come up.
7. **Back to Android:** run `reboot` over SSH, or hold Power + Volume Up +
   Volume Down until the phone restarts. If stage 1 fails, it restarts the
   phone by itself after about four minutes. If stage 2 finds no root image,
   it waits with a shell on the serial port.

If your PC does not take an address from the phone by DHCP, the serve
script prints the `ip addr add` command to set 172.16.42.2 by hand.

## Things to check once it is up

```sh
uname -r
ls /sys/class/drm          # card*-DSI-1 when msm drives the panel
dmesg | grep -iE 'msm|adreno|zap'
```

For the GPU, install Mesa (`pacman -S mesa vulkan-freedreno glmark2`; the
phone needs internet through the PC for that). Whether Arch Linux ARM's
current Mesa already has the Adreno 830 entries has not been checked here.

## Known risks and gaps

- **Not run on a phone yet.** The port was tested on OxygenOS. Stage 1 runs
  on LineageOS's DTB here, which may differ; if stage 1 hangs, the phone
  stays on a black screen until you hold the three buttons.
- **Stage 1 fills the memory map at run time** from the DTB the bootloader
  gave this boot. The Omamobile chain instead bakes it in from a rooted
  capture of `/sys/firmware/fdt`. Both read the same bootloader map, but
  this way has not booted yet.
- **Root over the cable:** if the cable is unplugged while Arch runs, its
  root disappears. Shutdown can stall when the NBD client is stopped; hold
  the three buttons then.
- **No internal storage, by design.** Wi-Fi, modem, sensors and audio
  firmware are not copied, so those stay off in this test.
- **Anti-rollback:** a RAM boot does not change slots or firmware, so it
  does not touch OnePlus anti-rollback. Installing to slot B later does; see
  the plan.
