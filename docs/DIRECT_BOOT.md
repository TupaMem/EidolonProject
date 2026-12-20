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
(direct is now the default, so `OP13_BOOT=direct` can be left out)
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

## The micro system in the image (branch direct-boot, not yet tried on the phone)

Isaac's condition for merging into main (2026-12-18): the image must boot a
small but complete Arch with pacman, its first setup and its own logs.

| Part | Where | What it does |
|---|---|---|
| First setup | `op13-firstboot` (busybox inittab `once`, systemd unit) | offline part at once (`op13-pacman-init --offline`: keyring, pacman without sandbox), then waits for a default route: DNS, mirror, keyring, then a full `pacman -Syu` together with `/usr/lib/op13/firstboot.pkgs` (networkmanager, wpa_supplicant, iw). A full upgrade, because `-Syy` on an old root breaks the next `pacman -S` (wpa_supplicant wanted libssl.so.4, 2026-12-18). Regional mirrors are probed from the phone with a 128 KiB range, then the best four with a 4 MiB range; the three fastest and known fallbacks go to the top of the mirrorlist, and every probe speed is logged. An `op13-xfer` `XferCommand` around curl drops a mirror below 128 KiB/s for 10 s so pacman moves to the next mirror in the same file, logs each attempt as `op13-xfer: URL bytes time speed`, and demotes a mirror for the rest of the boot after 3 stalled files (`OP13_XFER_STALLS`, `/run/op13/xfer`); while another mirror is healthy, calls for the demoted one exit 28 at once so new files skip it without another 10 s stall, a successful transfer resets its stall streak, and if every mirror is demoted all are tried again (`DownloadUser` is commented out so curl can write the root-owned sync and cache dirs). Downloads are tried again after a stall (2026-12-18: through a VPN the geo mirror led to va.us and two files failed with "Operation too slow"; 2026-12-19: de4 won the status-line probe, then held one package at 12 KB/s after 110 MB; 2026-12-20: de4 won the probe again and stalled 17 files, so later files now skip it). Logs also carry stage times and 10-second download speed samples (`op13-installer` in `/var/log/op13/install.log`, first setup in `/var/log/op13/firstboot.log`). Marker `/var/lib/op13/firstboot.done`; `op13-firstboot --status`, `--now` |
| Network | NetworkManager; under busybox `op13-netd udev|dbus|nm` (inittab `respawn`), under systemd its units | the standard stack, so nmcli, nmtui and a desktop network menu all work; USB (`usb*`), `eth0` and modem links (`rmnet*`) are left alone, DNS stays the public servers (`dns=none`); udev does not load modules (`80-drivers.rules` masked) and keeps kernel names (`99-default.link` masked) |
| Wi-Fi | `op13-wifi` | lists networks; `op13-wifi NAME` connects with `nmcli --ask`, the password typed on the phone; needs the modem's MAC (`op13-modem-start`). First connection by hand on 2026-12-18: wpa_supplicant + dhcpcd, lease from the home router |
| Kernel log | `op13-klog` (respawn) | `dmesg -w` without known noise into `/var/log/op13/kernel.log`, rotated at 16 MiB |
| System log | busybox `syslogd` (busybox init) / journald in RAM, 64 MiB (systemd) | `/var/log/messages` |
| Log bundle | `op13-logs` | tar.gz of `/var/log`, `/run/op13-live`, dmesg, journal, `op13-doctor`, mounts, memory, PSI (`pressure.txt`), `oomctl`, `systemd-cgtop`, processes, network; `op13-logs -` writes to stdout |
| Logs on the PC | `op13-live-arch.sh` | pulls `op13-logs -` every 5 minutes after internet sharing and once at exit into `op13-live-work/logs/` (`latest.tar.gz`, the one before is kept) |
| Health check | `op13-doctor` (`--env` for KEY=VALUE) | release, init, USB, network, DSPs, modem, battery, display, touch, GPU, Wi-Fi, temperature, PSI pressure (`/proc/pressure`, 10 s `some`), systemd-oomd state, deferred probes, module failures, first setup; device facts at the top under `# profile:` (groundwork for hwprobe) |
| Release | `/etc/op13-release` | build, tag, boot path, image commit, running kernel, init, root sha256 and source, plus what the root build recorded (`/usr/lib/op13/release.build`: commit, branch, date, Arch tarball, LineageOS kernel) |
| Rescue | stage 2 | Volume-down held when stage 2 starts → USB serial shell only, no Arch root; skipped under QEMU |
| SSH key | `op13-live-arch.sh` | the PC key is baked into the root (as before) |

### Overlay upper layer on ext2

The stock LineageOS kernel has no `TMPFS_XATTR`. On a tmpfs upper layer
overlayfs then cannot hide a directory of the erofs root: removing one gives
an I/O error, and pacman left a broken entry in its database (2026-12-18).
Stage 2 therefore puts the upper layer on an ext2 file system in a sparse
file in RAM (up to 8 GiB, 90% of free RAM at most), which has xattrs. If that
fails it falls back to tmpfs and logs it. In a running boot with the tmpfs
upper, a clean pacman database helps:
`mount -t tmpfs pacdb /run/pacman-db; cp -a /var/lib/pacman/. /run/pacman-db/;
mount --bind /run/pacman-db /var/lib/pacman`.

### Smaller root

`make_live_rootfs.sh` trims the root by default (`OP13_ROOT_TRIM=0` keeps
everything): `/boot`, the Arch kernel's modules and firmware (the phone uses
LineageOS's), man/info/doc, the pacman cache and non-English locales. pacman
gets `IgnorePkg = linux-aarch64 linux-firmware` and `NoExtract` for the same
paths, so an update does not bring them back. The image is erofs with
`-zlz4hc,12 -C65536 -Eztailpacking` (a couple of minutes on a PC;
`-C262144 -Eztailpacking,fragments,dedupe` packs a bit smaller but runs on one
core for 10 minutes and more, `OP13_EROFS_OPTS` takes either): the stock LineageOS
kernel reads erofs lz4 only (no lzma, no deflate, no squashfs). If the phone
refuses to mount it, `OP13_EROFS_OPTS="-zlz4hc"` is the plain fallback. The
same file is meant for the installer later.

### Switches of `op13-live-arch.sh` for this path

Direct boot is the default since 2026-12-18 (`OP13_BOOT=direct`; the older
stage 1 path is `OP13_BOOT=kexec`). The two switches below need it.

- `OP13_ROOT_IN_IMAGE`: the root inside the boot image, one image with
  everything and no USB download after boot. `auto` (default): the script
  reads `fastboot getvar max-download-size`, builds the image with the root
  and uses it when it fits, otherwise the root goes over USB as before.
  `1`: stop if it does not fit or the value is unknown. `0`: always over
  USB. The script prints the size of both. Not tested on a phone yet.
- `OP13_COPROC=0`: op13-coproc is not started at boot (to start the DSPs by
  hand one at a time, for example while the PC runs
  `ssh root@172.16.42.1 dmesg -w`).

## On-screen installer (branch installer-ui, not yet tried on the phone)

Isaac's first installer stage (2026-12-18): a touch UI on the panel, pick a
Wi-Fi network, type its password, and the phone downloads Arch Linux ARM
itself and installs it into RAM; afterwards SSH works over Wi-Fi with no PC.
Reading the modem EFS from the phone's own partitions was allowed read-only
("Да, только чтение"); nothing is written to storage.

| Part | Where | What it does |
|---|---|---|
| Screen | `op13-ui` (`ci/live/tools/op13-ui`, LVGL 9.6.1, Roboto + Material Icons, one static binary) | Material You (dark, orange), modelled on Android's first setup: welcome (modem and Wi-Fi state, language switch Русский / English) → Wi-Fi list (signal, lock, auto scan) → network password → package sets (switches) and "Дополнительные пакеты": search the repositories like archinstall (groups too, up to 16 packages, chips to remove, "already installed" marks; checked again before install) → your account (user name and password twice, in wheel with sudo, the PC's key copied; or skip: root with the PC's key only) → install (progress ring, steps) → black screen "SSH запущен" with the Wi-Fi address on its own line. Own screen keyboard (letters, ?123 and `=\<`, a bubble over the pressed key, Shift once or Caps on a double tap, Backspace repeats). Legacy DRM like `op13-drm-test`: dumb buffers, only the changed areas are copied, page flip, mode set if flips are refused. Touch from the first evdev device named "touch". On the last screen the panel goes dark (DPMS off and backlight 0) while an SSH session is open (`ssh_clients` from `op13-installer state`) and lights again when the last one ends; the text moves a little every minute (OLED). Messages (snackbars) sit above the keyboard and its buttons, follow it as it opens and closes, and close on a tap. `op13-ui --dump FILE.ppm [welcome\|net\|netpass\|pkgs\|own\|ownlist\|rootpw\|install\|done]` draws a screen on a PC (`OP13_LANG=en` for English), `--shots DIR` the whole flow frame by frame |
| Start | `screen-run` (busybox `respawn` from stage 2) | `op13-display-on` once, then the UI: `/usr/lib/op13/op13-ui` (in the root built on the PC) before `/usr/local/bin/op13-ui` (from the boot image), five tries per binary (log `/var/log/op13/ui.log`), else `op13-drm-test hold` as before |
| Back end | `op13-installer state\|scan\|join\|profiles\|search WORDS\|check PKG...\|install SET... [-- PKG...]\|user NAME\|password\|log` | the same steps over SSH. `OP13_LANG=en` gives its texts in English (the screen passes its language). `search` ranks `pacman -Ss` results (exact name first, a group line first, at most 40 and a `#more` count). `join` writes a NetworkManager key file (mode 600, in RAM) and brings it up; the password comes on stdin, never on a command line. `install` runs `op13-pacman-init`, then `op13-firstboot --now` with the chosen sets (`/usr/lib/op13/install.profiles`): a full `pacman -Syu`, progress from the package cache and pacman's lines |
| Modem at boot | `op13-modem-auto` (inittab `once`) | after `op13-coproc`, `op13-modem-start` with the phone's own EFS (UFS read-only, `OP13_EFS=1`, the default now), so `wlan0` gets its MAC |
| SSH | `sshd-run` | listens on every interface (USB and Wi-Fi); `PasswordAuthentication yes` in `/etc/ssh/sshd_config`, restarted when an account or password is set. root: the PC's key only (`root:*`) until `op13-installer password` turns on root's password (`/etc/op13/root-password`). The account made on the screen (`op13-installer user`, `/etc/op13/user`) logs in by password or the same key and uses sudo |
| First setup | `/usr/lib/op13/installer.on` | `op13-firstboot` at boot does only the offline part; the online part is the installer's button |
| Arch base | `ci/live/build_arch_base.sh` (job `arch-base`, arm64 runner) | the signed Arch Linux ARM tarball without linux-aarch64 and linux-firmware, `pacman -Syu` with NetworkManager, wpa_supplicant and iw, the keyring removed (each phone makes its own); `op13-arch-base.tar.gz` in the run's artifact, used by `op13-live-arch.sh` when no tarball is given |

### Updating the screen and the micro system without CI

| What changed | What it takes |
|---|---|
| `scripts/arch/*`, `install.profiles` | the next `op13-live-arch.sh` rebuilds only the root on the PC (the root's name carries a hash of these files); no CI |
| `op13-ui` (C, `lv_conf.h`, `build.sh`) | the same, when the PC has `aarch64-linux-gnu-gcc`: `op13-live-arch.sh` builds `op13-ui` (LVGL and the fonts are fetched once and cached, later builds take seconds) and puts it in the root as `/usr/lib/op13/op13-ui`. `OP13_UI=FILE` uses a binary you give, `OP13_UI=0` the boot image's |
| `op13-ui` on a running phone | `scp op13-ui root@PHONE:/usr/lib/op13/op13-ui && ssh root@PHONE pkill -x op13-ui`: busybox init starts the new one at once (RAM only, gone at reboot) |
| stage 2 (`ci/live/stage2/init`) | nothing extra: `op13-live-arch.sh` packs this checkout's stage 2 into the image |
| busybox, `op13-drm-test` and the other C tools in `ci/live` | a `live-lineage` run (CI) |

"Into RAM" means the running system: the image already holds a whole Arch
root, and the install brings it up to date from the mirrors and adds the
chosen sets. A separate clean root (pacstrap) comes with installing to
storage, which is a later step and waits for Isaac's yes.

## Systemd takes over after the install (rebuilt kernel, not yet tried)

Isaac's next step (2026-12-19): the micro system installs Arch with systemd
and hands the host over to it, in RAM for now (storage comes later). With
the rebuilt kernel (`OP13_KERNEL=RUN_ID`) the image boots as always:
busybox init, the installer on the screen. Stage 2 has already written the
systemd units (`prepare_systemd`) and a restart action into busybox's
inittab. When the install is done, `op13-installer handover` (run by the
install itself, or by hand over SSH):

1. saves the command lines of the daemons the running modem and DSPs need
   (`KEEP_DAEMONS`: rmtfs, tqftpserv, pd-mapper, qrtr-ns) to
   `/run/op13-live/handover.keep`;
2. sends busybox init SIGQUIT: it stops every process (SIGTERM, then
   SIGKILL a second later) and runs `/bin/op13-handover` as PID 1;
3. `op13-handover` starts the saved daemons again at once, enables
   NetworkManager, points the firmware loader at `/usr/lib/firmware` and
   `switch_root`s into the same Arch root with systemd. If that fails,
   busybox init comes back instead of a halt.

The kernel, the firmware and the running DSPs, modem and Wi-Fi chip stay as
they are; SSH drops for the minute systemd needs and comes back
(`op13-live-sshd.service`), the screen comes back as `op13-screen.service`
(the installer UI on its last screen). Log: `/run/op13-live/handover.log`.
`OP13_INIT=systemd` keeps the old way (systemd at once, no installer);
`OP13_NO_HANDOVER=1` for the installer keeps busybox after the install.
The stock kernel never hands over (no devtmpfs or fhandle).

Unknown until it runs: whether the modem minds rmtfs being gone for about
two seconds.

## GPU: Turnip on KGSL

Systemd took over on the phone on 2026-12-19; graphics are next. The GPU
is Qualcomm's KGSL driver (`/dev/kgsl-3d0`), not upstream msm. Arch Linux
ARM's mesa (26.3.2) builds Turnip with `freedreno-kmds=msm,virtio`, so it
cannot use it. `packages/op13-turnip-kgsl` builds the same Mesa release with
`freedreno-kmds=kgsl`, Vulkan only, into `/opt/op13-turnip-kgsl`, with its
own ICD file in `/usr/share/vulkan/icd.d`; Arch's mesa stays. It is built on
the phone itself, no CI:
`bash scripts/live/op13-phone-makepkg.sh op13-turnip-kgsl` (any package
directory works the same way). On the phone on 2026-12-19 it found the
Adreno 830 and `op13-vk-smoke` (clear, read back, fill) passed.

One stack for every compositor (on the phone on 2026-12-19: OpenGL 4.6 via Zink, sway with foot and es2gears, vkcube through Wayland as dma-bufs):

| Layer | Piece | What it gives |
| --- | --- | --- |
| Vulkan | Turnip on KGSL (this package) | Vulkan 1.4 on the GPU; dma-buf import and export, format modifiers |
| GPU to display | `VK_LAYER_OP13_drm_node` (implicit layer, this package) | the Qualcomm GPU reports the display's DRM nodes (`card0`, `renderD128`), so wlroots' and gamescope's Vulkan renderers and Zink pick it |
| OpenGL, EGL, GBM | Arch's own mesa, Zink (`/usr/share/drirc.d/50-op13-msm-drm-zink.conf`: driver `msm_drm` uses `zink`) | GBM and EGL on the display node for KWin, Mutter, sway, Hyprland, Weston, and OpenGL for their clients |

`OP13_NO_DRM_NODE_LAYER=1` turns the layer off; `MESA_LOADER_DRIVER_OVERRIDE`
still overrides the driconf file.

The KGSL-only build gets no libdrm from Mesa's meson (`dep_libdrm =
null_dep`), and without `HAVE_LIBDRM` the Vulkan WSI has no DRM image path:
Wayland frames went out as fd -1 ("dup failed: Bad file descriptor"). The
package turns libdrm on and stops right after `meson setup` if it is off.

### Desktop set in the installer

`op13-phone-makepkg.sh` keeps a copy of each package it builds on the PC
(`~/.cache/op13/pkgs`, `OP13_PKGS`; `--fetch NAME` copies the phone's last
build without building). `op13-live-arch.sh` puts them in the root
(`/usr/lib/op13/pkgs`), and the installer serves them as the local
repository `[op13]`. A set that names one of them (`op13-*`) shows only when
the image carries it: the set **desktop** (`op13-turnip-kgsl sway swaybg
foot ttf-dejavu seatd uwsm`, plus the PipeWire stack). After its install
`op13-desktop setup` enables seatd and the desktop for the user from the
account screen (groups seat, video, input, audio) in place of the
installer's screen. There is no custom desktop service or unit: setup leaves
`/var/lib/systemd/linger/USER` (the file `loginctl enable-linger` creates)
and enables upstream systemd user units in `~/.config/systemd/user/`, the
same links `systemctl --user enable` makes: uwsm's
`wayland-session@sway.desktop.target` (or `hyprland.desktop.target`) and
PipeWire's own service and socket units. At boot systemd-logind starts
`user@UID.service`; uwsm runs the compositor's standard `wayland-sessions`
desktop entry from that session, and PipeWire brings up audio. uwsm's
environment preloader reads `~/.config/uwsm/env` for the profile's DRM card
and the no-VT libseat backend.

`op13-desktop files` (run while the root is built) adds what any compositor
needs from the system, as profile data: a libinput quirk that drops the
touch panel's pressure axes (min == max, so libinput dropped the whole
panel), and udev rules that keep `Virtual-1` and `Virtual-2` disconnected
(while connected they broke the atomic commit), give the video group the
GPU's dma-buf heap and the backlight, and wake the backlight when it is
left at 0. Because the live boot masks udev coldplug, setup reloads the
rules and triggers `add` for `kgsl-3d0`, `dma_heap`, `input` and `backlight`
itself (`udevadm trigger` matches sysfs names, not `/dev` paths; 2026-12-20
the GPU node stayed root-only so Hyprland's Zink failed, and `/dev/input/event7`
stayed root-only so the touchpanel was missing). `op13-desktop run`
and `COMPOSITOR=` in `/etc/op13/desktop` remain the manual helper.
The set **hyprland** is always offered (it names no `op13-*` package).
After its packages (`hyprland`, the shell's repository packages, `base-devel`)
are installed, `op13-desktop setup hyprland` builds `op13-turnip-kgsl` on the
phone from the repository's GitHub sources for the root's branch
(`OP13_GPU_SRC` overrides the archive URL; Mesa's tarball still comes from
`archive.mesa3d.org` with its pinned sha256), then downloads hyprphone from
`https://github.com/TupaMem/hyprphone` and runs its `install.sh --yes
--no-packages --no-autologin --scale 3` as the account user. The install
script deploys the nandoroid shell, `~/.config/hypr/hyprland.lua` and the
hyprphone config; `op13-desktop` enables `hyprland.desktop` through uwsm as
for sway. Both desktop sets include `pipewire-audio`, `pipewire-pulse`,
`pipewire-alsa`, `wireplumber`, `alsa-ucm-conf` and `alsa-utils`; their
upstream user units are enabled for the account alongside the session.
Hyprland 0.57.2 ran on the phone on 2026-12-19, touch included; the panel
needed three axes dropped (min == max): `ABS_PRESSURE`,
`ABS_MT_WIDTH_MAJOR`, `ABS_MT_PRESSURE`.

### Resource limits (Android-like, upstream systemd)

The LineageOS kernel lacks `CONFIG_CFS_BANDWIDTH` and `CONFIG_CGROUP_PIDS`,
so `CPUQuota=` and `TasksMax=` do not work. Its command line also carries
`cgroup_disable=pressure` (built into `CONFIG_CMDLINE` and again in the
vendor_boot DT/bootconfig), which removes the per-cgroup PSI files
(`cpu.pressure`, `memory.pressure`, `io.pressure` are missing under
`/sys/fs/cgroup`); system-wide `/proc/pressure` still works. The root uses
only upstream mechanisms, no custom units:

- **`systemd-oomd`** is enabled (`multi-user.target.wants` and
  `sockets.target.wants` links, plus the D-Bus alias). Its drop-in
  `/etc/systemd/system/user@.service.d/50-op13-resources.conf` sets
  `ManagedOOMMemoryPressure=kill`, limit 40% for 10 s, `MemoryHigh=75%` and
  `MemoryMax=90%` on the user manager. **On the current stock kernel oomd
  cannot monitor or kill**: it watches `memory.pressure` files, which
  `cgroup_disable=pressure` removes, so `oomctl` lists no monitored cgroups
  and `op13-doctor` reports `oomd warn`. `MemoryHigh`/`MemoryMax` do work
  now: the kernel reclaims under `MemoryHigh` (8.1 GiB) and its own OOM
  killer enforces `MemoryMax` (9.7 GiB). Once a rebuilt kernel enables
  cgroup PSI, oomd kills the leaf cgroup causing pressure (a `uwsm` /
  `op13-app` scope), not the whole session.
- **Slices**: `/etc/systemd/user/app.slice.d` and
  `app-graphical.slice.d` set `CPUWeight=200` (background slices stay at
  the upstream 30), so background tasks lose CPU contention without a
  hard quota.
- **Freezer**: `op13-app [--background] -- CMD` runs a program in its own
  user scope (`op13-<name>.scope` in `app.slice`, or `background.slice`
  with nice 10). `systemctl --user freeze op13-<name>.scope` /
  `thaw` pauses it instead of killing it (verified on the phone:
  `cgroup.freeze` 0 -> 1 -> 0).
- **Diagnostics**: `op13-diag [-w S] [-c S] [-m UCLAMP_MAX] [-n NICE] -- CMD`
  runs a command with a 120 s wall timeout, `RLIMIT_CPU` 60 s (hard kill
  5 s later), nice 10 and, as root, `uclampset -M 200` so a stuck tool stays
  on little cores. Non-root callers skip uclamp (needs `CAP_SYS_NICE`).
- **Monitoring**: `op13-doctor` prints system-wide PSI (`some` avg10) and
  oomd state (including the missing cgroup PSI warning); `op13-logs`
  snapshots `/proc/pressure/*`, `/sys/fs/cgroup/memory.pressure`, `oomctl`
  and `systemd-cgtop`.
- **Not taken**: Android's `lmkd` and `task_profiles.json` (tied to Android
  init/Binder/ActivityManager). No swap/zram is configured yet; without
  swap oomd warns that pressure handling is degraded and reacts later, so
  `MemoryHigh` throttling gives it time.

## Kernel: what one final rebuild would fix

The stock kernel works; a single rebuild of LineageOS's kernel is acceptable
later (Isaac, 2026-12-18). Kernel #4 had FHANDLE, DEVTMPFS, Landlock and the
SM8750 PD mapper but was built from 6.6.144 while the phone runs
6.6.164 (`2d6daf0b0524`). A final rebuild should:

- start from the running commit `2d6daf0b0524`, so the flashed vendor_boot
  and vendor_dlkm modules match;
- keep `ci/linux/op13-linux.config` (systemd needs FHANDLE, DEVTMPFS,
  AUTOFS, namespaces; pacman's sandbox needs Landlock);
- drop `cgroup_disable=pressure` (from `CONFIG_CMDLINE` and from the
  vendor_boot bootargs the bootloader adds; a kexec boot with our own
  command line or a small kernel patch can ignore the vendor_boot copy),
  so per-cgroup PSI exists and `systemd-oomd` can monitor user slices;
- add `CONFIG_CFS_BANDWIDTH=y` and `CONFIG_CGROUP_PIDS=y` to make
  `CPUQuota=` and `TasksMax=` work;
- add `EROFS_FS_ZIP_LZMA` (and `EROFS_FS_ZIP_DEFLATE`) for a smaller root.

Image #40 crashed on kernel #4 when the DSPs started (2026-12-17), cause
unknown. To find it: boot with `OP13_COPROC=0` and start ADSP, CDSP and
SoCCP one at a time while the PC follows dmesg.

## Open questions

- **Size of `fastboot boot`.** The test phone's bootloader takes up to
  805306368 bytes (768 MiB, `fastboot getvar max-download-size`,
  2026-12-18). The trimmed erofs root has not been measured yet (the
  untrimmed root of 2026-12-16 was about 1.2 GiB); `OP13_ROOT_IN_IMAGE=auto`
  checks the fit on every run. If it does not fit, the first things to
  leave out are firmware the live system never loads (camera, video, NPU)
  and the modem partition's files, which the phone has on its own modem
  partition. squashfs is not an option: the stock kernel has no squashfs.
- Whether the phone's flashed `vendor_boot` modules or carried ones are the
  better default (they fit only the same LineageOS build; stage 2 logs a
  vermagic mismatch).
- The QEMU direct check runs in the next CI build of this branch.
