# Universal device layer (plan, first step done)

First step (2026-12-20, with the rename to Eidolon): the engine's names no
longer name the phone (`eidolon-*`), and the two profiles exist as data in
[`profiles/`](../profiles/) (`soc/sm8750.toml`, `device/oneplus-dodge.toml`).
The scripts do not read them yet; their `# profile:` blocks are still where
each value is used.

Agreed on 2026-12-17: this is the direction for every phone this project
may ever support. It is **not built yet**, but nothing new may go against it.
Concretely, from now on:

- Device facts are data, not code. A partition name, an input device, a
  module to hold back, a dmesg line to filter: each goes in one list or
  variable that can later move into a profile file, never spread through a
  generic script's logic.
- No new OnePlus-specific (or SM8750-specific) branches inside generic
  scripts. Where a script must know such a fact today, it reads it from one
  named place at the top of the script, marked `# profile:`.
- Lists come from the phone's own files where they can (modules.load,
  modules.dep, device tree, vendor init scripts), not from hand-written
  tables.

## Shape

One package for all phones, two levels of profile:

| Part | What it holds |
| --- | --- |
| Engine (one for all) | Early boot (module order from the phone's lists, probe holds, storage guard), DSP start, the modem by hand, the input translator, logind and udev drop-ins |
| `soc/<soc>` profile | What every phone on the chip shares. `soc/sm8750`: PDC before EUD, interconnects before `sde_cesta`, the apps SMMU before USB, pd-mapper, rmtfs, remoteproc names |
| `device/<device>` profile | Matched by the device tree's model and compatible, built on a SoC profile. `device/oneplus-dodge`: buttons and alert slider, regulators never to bind, panel and touch (touch only while the panel is on), the modem EFS partitions including `oplusstanvbk`, dmesg noise (`OPLUS_CHG`) |
| Translator daemon | Turns non-standard inputs into standard ones through uinput, for example the alert slider (`KEY_F3` plus `/proc/tristatekey/tri_state`: 1 top, 2 middle, 3 bottom) into ring, vibrate and silent |

Profile format: TOML. Example (`device/oneplus-dodge`):

```toml
[match]
model = "OnePlus 13"
soc = "sm8750"

[coproc]
start = ["adsp", "cdsp", "soccp"]
manual = ["mss"]          # the modem never starts by itself
deadline_s = 280          # the battery gauge gives up ~300 s after boot

[input.power]
device = "pmic_pwrkey"    # KEY_POWER
[input.slider]
device = "oplus,hall_tri_state_key"
trigger = "KEY_F3"
state = "/proc/tristatekey/tri_state"
map = { 1 = "ring", 2 = "vibrate", 3 = "silent" }

[modem.efs]               # rmtfs name = partition (read-only copies in RAM)
modem_fs1 = "modemst1"
modem_fs2 = "modemst2"
modem_fsc = "fsc"
modem_fsg = "fsg"
oem_stanvbk = "oplusstanvbk${slot}"
oem_dycnvbk = "oplusdycnvbk"

[logind]
HandlePowerKey = "ignore"

[dmesg]
noise = ["OPLUS_CHG", "ipa_fws", "wcd_usbss_is_in_reset"]
```

## What moves out of today's scripts

| Today | Later |
| --- | --- |
| Probe holds and order in `ci/live/stage2/init` (SMMU, sde_cesta, EUD, rpmh-regulator) | engine + `soc/sm8750` |
| `eidolon-coproc` | engine command reading `[coproc]` |
| `eidolon-modem-start` and its partition map | engine command reading `[modem.efs]` |
| `eidolon-display-on`, the black frame that keeps touch on | `device/oneplus-dodge` `[display]` |
| logind drop-in, `eidolon-dmesg` filter | `[logind]`, `[dmesg]` |
| `eidolon-pacman-init`, `eidolon-xfer` | engine (not device specific) |

## A new phone (for example a Xiaomi with a LineageOS kernel)

Its modules and buses differ, but its LineageOS kernel already has the
drivers. What is unknown is the order in which they can be started safely.

1. **`hwprobe` (on the PC):** reads the phone's LineageOS build and writes a
   draft profile: module order from vendor_boot and vendor_dlkm, buses,
   remoteprocs and keys from the device tree, firmware paths and modem
   partitions from the vendor's init scripts. A phone on a chip that already
   has a SoC profile (Xiaomi 15 on sm8750) gets that part for free.
2. **Diagnostic boot:** the staged live boot used here (shell only, then
   modules, then USB, then the root), with error codes read from the time to
   Android, screen flashes, and power-off instead of reboot. It finds the
   driver that stops the phone; each fix goes into that phone's profile.
3. Needs an unlocked bootloader that can `fastboot boot`.
   On Qualcomm ABLs a header v3 image may get the phone's own kernel
   started with the flashed `vendor_boot` and our ramdisk, with no second
   kernel (`docs/DIRECT_BOOT.md`, works up to USB on the OnePlus 13); the
   profiles stay the same.

## Other Qualcomm chips: checking before the phone

Moving to another SoC needs more checks that run without the phone:

- **Offline, on the PC or in CI:** the device tree (compatibles, buses,
  which drivers bind where), the module dependency graph and modules.load
  order (cycles, missing symbols, modules our lists leave out: the build 39
  `ufs-oplus-dbg` miss is this kind), the vendor init scripts (which
  services would touch storage), and the profile itself against a schema.
- **In QEMU:** the engine, systemd units, the translator daemon against fake
  input devices, the stage 2 init's logic with a fake /sys, and the live
  chain as `live-lineage.yml` already runs it.
- **Cannot be virtualized:** real Qualcomm hardware probing (clocks,
  interconnects, SMMU), regulators, remoteprocs and their firmware, the
  panel and touch. Those stay with the diagnostic boot on the phone.
