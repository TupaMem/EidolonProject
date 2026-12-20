# Image check without the phone

`.github/workflows/image-check.yml` builds the direct boot images with the
same script the PC uses (`scripts/live/eidolon-live-arch.sh`, with
`EIDOLON_BUILD_ONLY=1` it stops after building) and checks them in GitHub
Actions. Nothing touches a phone; only reports and console logs are kept
(artifact `image-check-<kernel>-<run>`), never an image.

It runs on a push that changes stage 2, `scripts/arch`, `scripts/live` or
`scripts/ci`, and by hand (Actions → Image check → Run workflow: a
live-lineage run id, and which kernel).

## What is checked

Inputs: the newest successful `live-lineage.yml` run (busybox, tools, Arch
base), the LineageOS build it names (downloaded and checked by
`fetch_lineage.py`), and for the rebuilt kernel the newest
`linux-kernel-build.yml` run. The root gets a throwaway SSH key.

| Kernel | Images (init) |
| --- | --- |
| LineageOS, unchanged | busybox |
| rebuilt (systemd options) | handover (installer first), systemd |

For each image, `scripts/ci/image_check.py`:

- header v3, sizes, total against the device profile's download buffer
  (`[fastboot]` in `profiles/device/oneplus-dodge.toml`, the first profile value a script reads);
- the kernel is byte for byte the one it was built from; its own config
  (IKCONFIG) has what stage 2 and the init need (lz4 ramdisk, erofs with
  compression, overlay, loop; devtmpfs, fhandle and friends for systemd);
- command line, lz4 legacy ramdisk, `/init` is this checkout's stage 2,
  static aarch64 busybox, `meta.env` (init, root checksum), first-stage
  modules complete and built for this kernel;
- the root: `fsck.erofs` reads every file back, the files the boot uses
  exist, the dlkm module lists are complete and match the kernel, shell
  scripts parse.

Then `scripts/ci/qemu_boot.py` boots the image with the root inside in QEMU
(aarch64 `virt`, no KVM on the runners, so TCG). It plays the header v3
bootloader: the image's kernel unchanged, the build's vendor ramdisk followed
by ours, the vendor command line (without its console and earlycon)
followed by the image's, plus `console=ttyAMA0 eidolon.qemu`. The GKI kernel
has the PL011 console, PCI host and GICv3 built in, so the phone's own
kernel runs there. The log is cut into stages: kernel → stage 2 → root on
the RAM overlay → sshd listening (busybox init) or multi-user.target
(systemd). For systemd a debug shell on the serial port reports the failed
units, `systemctl is-system-running`, sshd's state and `eidolon-doctor`.

## What it cannot show

The phone's bootloader (whether it accepts the image, the 768 MiB buffer in
practice), the flashed vendor_boot and device tree, and every Qualcomm
probe: clocks, interconnects, SMMU, regulators, remoteprocs and their
firmware, panel, touch, modem, USB gadget. Under QEMU those drivers find no
devices, so stage 2's USB wait times out (about a minute) and eidolon-coproc,
the display and the screen fail; that is expected and listed, not counted
as a failure. The installer's own steps (screen, Wi-Fi, pacman) and the
handover to systemd after an install are not driven yet. SSH is not tried:
the kernel has no built-in network card driver QEMU can offer.

## Locally

```sh
KERNEL=rebuilt WORK=./check-work OUT=./check-report bash scripts/ci/image-check.sh
```

Needs `gh` signed in and the tools `eidolon-live-arch.sh` lists, plus
`qemu-system-aarch64`.
