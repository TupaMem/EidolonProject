# Direct boot: the LineageOS kernel with our own ramdisk

Status on 2026-12-18: **full Arch boots this way on the phone** (OnePlus 13,
LineageOS kernel unchanged, `6.6.164-4k-g2d6daf0b0524`): SSH into the Arch
root works. PID 1 is busybox, as on every boot with the unchanged LineageOS
kernel. Branch `direct-boot`; not on `main` yet.

## Idea

The LineageOS kernel already loads `vendor_boot`, its first-stage modules
and everything Android needs. So the kernel does not have to be rebuilt or
started a second time (stage 1 + kexec): we keep it byte for byte and only
replace the ramdisk with ours. Unlike our own stage 1, this needs no
per-phone build of a loader: any phone with an unlocked Qualcomm ABL and a
LineageOS build gives us the kernel, `vendor_boot` and `modules.load`.

## How the bootloader starts it

Qualcomm's ABL (edk2 LinuxLoader, `BootLinux.c`):

- header **v4** and an `init_boot` partition: the ramdisk is taken from
  `init_boot` in any case, so an uploaded ramdisk is never seen. This is why
  the earlier live images needed stage 1 and kexec;
- header **v3**: no `init_boot` branch. The ABL loads the flashed
  `vendor_boot` (device tree, its command line, its ramdisk with the
  first-stage modules and `modules.load`) and puts the uploaded image's
  ramdisk after it. Our files win where names clash. There is no bootconfig
  (copied only for v4), so `androidboot.*` arrive on the command line.

`scripts/live/op13_live_patch.py direct` builds the image: the LineageOS
kernel unchanged, header v3, command line
`op13.direct=1 rdinit=/init fw_devlink=permissive fw_devlink.strict=0
deferred_probe_timeout=30`, and one ramdisk: `op13-direct-base.cpio`
(stage 2 as `/init`, busybox, tools), optionally the build's own first-stage
modules, and `op13/meta.env`. Stage 2 is the same file as on the kexec path.

### Pitfall: the ramdisk must be lz4 legacy

The phone's vendor ramdisk is lz4 legacy (magic `02 21 4c 18`). The kernel's
lz4 decoder (`lib/decompress_unlz4.c`) reads the next 4 bytes after a chunk
as the next chunk's size unless they are that magic, so a gzip ramdisk
appended after it does not unpack: no `/init`, the phone restarts into
Android. Our ramdisk is therefore lz4 legacy too, as Android's generic
ramdisk is. The QEMU check (`ci/live/qemu_smoke.sh`, direct run) now puts an
lz4 fake vendor ramdisk in front, which the first version did not.

## Results on the phone (2026-12-18, build 40 + images built on the PC)

| Image | Result |
| --- | --- |
| `op13-direct-probe-init.img` (gzip) | Android at +16 s: ramdisk did not unpack |
| sleep image, gzip | Android at +18 s: same cause |
| sleep image, lz4 | no restart: our `/init` runs |
| `op13-direct-shell-flashed` (lz4, phone's own vendor_boot modules) | USB serial (`live-usb`, `/dev/ttyACM0`) at **+17 s**, against +55 s via kexec |

In the shell image's log the late binds behave as on the kexec path:
camera CRM/RSC, ldob5, EUD reprobe. That confirms these workarounds come
from probe order on this SoC, not from kexec: in the universal layer they
stay the engine and the `soc/sm8750` profile, whichever way the kernel was
started.

Full Arch over this path, 05:08 UTC: **SSH works**.
`OP13_BOOT=direct bash scripts/live/op13-live-arch.sh ArchLinuxARM-aarch64-latest.tar.gz RUN_ID`
(the image carries the first-stage modules from the LineageOS zip, matching
its kernel). In the Arch root stage 2's logs are in `/run/op13-live/`
(`op13-live.log`, module errors), not in `/run`.

PID 1 is busybox because the unchanged LineageOS kernel has no `FHANDLE` or
`DEVTMPFS`, which systemd needs. For systemd the same path takes the
rebuilt kernel (the LineageOS tag with our config fragment) and its own
modules: `OP13_KERNEL=rebuilt OP13_BOOT=direct ...`, untested.

## Plan: one image for live mode and for installing

Agreed with Isaac on 2026-12-18:

1. Every setup step done by hand so far (`op13-setup`, `op13-pacman-init`,
   `op13-coproc`, firmware paths, logind drop-in, ...) is baked into the
   image, so a boot gives a ready system with no commands typed.
2. The same image runs in two modes:
   - **live (now):** Arch unpacked into RAM, nothing written to the phone;
   - **install (later):** the same image is an installer. It unpacks the
     root onto the device (a partition or flash storage) and puts our
     ramdisk in `init_boot`, so the phone starts it without `fastboot boot`
     and without the PC. `ci/boot/` (our `init_boot` ramdisk) and
     `installer/` already hold the pieces for that step. Every write to the
     phone waits for Isaac's yes.
3. Device facts stay in one place per profile (`docs/UNIVERSAL_LAYER.md`):
   the direct path changes how the kernel is started, not the profiles.

## Open questions

- **Size of `fastboot boot`.** Today the root (about 1.2 GiB) comes over USB
  from the PC after boot. Carrying it inside the boot image would need it
  to fit the bootloader's buffer: check with
  `fastboot getvar max-download-size`. If it does not fit, the options are a
  trimmed root as squashfs with zstd, or keeping the root over USB in live
  mode and on storage once installed.
- Whether the phone's flashed `vendor_boot` modules or carried ones are the
  better default (they fit only the same LineageOS build; stage 2 logs a
  vermagic mismatch).
- The QEMU direct check runs in the next CI build of this branch.
