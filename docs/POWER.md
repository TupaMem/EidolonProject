# Heat and battery life

State (2026-12-23): written and tested on a fake `/sys` only. **Nothing here
was measured on the phone yet**; the numbers in the profile are our choice.
`scripts/host/eidolon-power-try.sh` measures them on the phone.

## What the phone lacked

Read from the code of this repository, LineageOS's kernel (the commit in
`ci/linux/pins-lineage-24.0.env`) and its device trees:

- **Nothing limited heat before the emergency.** The kernel slows the GPU from
  95 C and takes CPU cores out at 108 C, with 115 C as the last trip
  (`sun-thermal.dtsi`). Everything below that is left to user space: Android's
  thermal engine. Arch had none; only `eidolon-build` paused itself. (The CPU's
  own limit in firmware, LMh, was not looked at.)
- **A dark screen changed nothing.** Off is backlight 0 (never DPMS, which hung
  the panel), so every limit, Wi-Fi mode and clock stayed as with the screen on.
- **No suspend.** The kernel can (`CONFIG_PM_WAKELOCKS`, autosleep), nothing
  asked for it, and it was never tried.
- **Wi-Fi power save is off**, on purpose: with it on downloads fell from 3-5 to
  0.4 MB/s (2026-12-19).
- **The governor** boots as `performance` (66 C after a minute, against 55 C with
  `schedutil`; docs/LIVE_MODE.md). Switched 20 s after SSH since build 36.

## Android's services and ours

| Android | Its job | Here | State |
| --- | --- | --- | --- |
| `thermal-engine`, Thermal HAL, OnePlus's `horae` | slow down before it is hot | `eidolon-power daemon` | new, untested on the phone |
| Power HAL, `perfd` | clocks for the moment | `schedutil`; uclamp by `eidolon-diag` | works |
| PowerManager, screen off | less of everything in the dark | `eidolon-power daemon` (limits, Wi-Fi power save) | new, untested on the phone |
| `system_suspend`, wakelocks | sleep unless something holds the phone awake | `eidolon-power daemon` with systemd's sleep inhibitors | new, **off** in the profile |
| `lmkd` | end apps when memory runs out | `systemd-oomd` | works on a kernel with cgroup PSI |
| Cached apps freezer, Doze | stop background apps | `eidolon-app` and systemd's freezer, by hand | not automatic yet |
| zram | memory compressed instead of apps killed | kernel module there, not set up | open |
| SurfaceFlinger's idle refresh rate | fewer frames when nothing moves | `eidolon-refreshd` | written, never run on the phone |
| Charger HAL, `horae` while charging | charge slower when hot | the kernel's and the charger's own rules only | we do not touch charging |

Ready-made tools, by what is known of them and not tried here: Intel's `thermald` is for Intel's CPUs, and
`power-profiles-daemon` and `tuned` choose profiles but have no limit by the
phone's temperature or a dark backlight, and need systemd, which the stock
kernel's boot does not run. So this one part is ours; for the rest we use
systemd's and the kernel's.

## How `eidolon-power` works

One engine for every phone (docs/UNIVERSAL_LAYER.md). It holds no fact about a
chip: `[power]` and `[power.cap]` are in `profiles/soc/sm8750.toml`, and a
device profile can override single values. On the phone both are in
`/usr/lib/eidolon/profile`, chosen when the root is made (`EIDOLON_DEVICE`,
`oneplus-dodge` by default). No profile, no limits.

A **level** is a column of `[power.cap]`; 0 is no limit. The highest of three
wins:

- **Chip:** from `cpu_hot` one level up every 2 s, from `cpu_cool` down again,
  in between it holds.
- **Battery:** the same with `battery_hot` and `battery_cool`, one level a
  minute. It stands for how warm the case is; the phone has no skin sensor that
  the kernel names as one.
- **Dark screen:** `dark_level`, `dark_after` seconds after every backlight is
  at 0, and only on battery. Wi-Fi power save is on for that time.

It looks every 10 s, every 30 s in the dark, every 2 s near a limit. A change
of the backlight wakes it at once (`udevadm monitor`), so the limit is gone
when the screen comes on.

**It cannot make the phone less safe.** It writes `scaling_max_freq` and the
GPU's `max_pwrlevel`. For both the kernel takes the stricter of that value and
its own thermal limit (`freq_qos` in `cpufreq.c`, `kgsl_pwrctrl.c`). It never
writes a cooling device, a trip point or anything of the charger; a test keeps
it so. If it dies its last limit stays, which is slower, not hotter; systemd
starts it again (the stock kernel's busybox boot does not). Stopped normally it removes its limits.

## Suspend

Off (`suspend = "off"`) until one was tried on the phone: whether the DSPs,
Wi-Fi and the panel come back is unknown. When on, a phone that was dark for
`suspend_after` seconds sleeps unless there is external power, an SSH session,
a running pacman or a systemd sleep inhibitor (`systemd-inhibit --what=sleep
CMD` is our wakelock). Known gaps before it can be on: alarms do not wake the
phone, and the Android container, calls and music hold no inhibitor.

Trying it once is Isaac's decision. A kernel log has to stream to the PC,
because pstore was empty after restarts.

## Commands

```sh
eidolon-power status            # on the phone
eidolon-power measure 60        # read-only averages: load, clocks, heat, draw, wakeups
bash scripts/host/eidolon-power-try.sh   # on the PC: without, with, without
```

The last one needs no new image and writes only to the phone's RAM. The cable
has to be out while it measures, because on external power the battery's
current says nothing about the phone's use.

## Next, in this order

1. The trial's log: do the dark limits lower the draw, and which wakeups are left.
2. One suspend by hand with the kernel log on the PC.
3. Freeze background apps in the dark (`background.slice`).
4. `eidolon-refreshd` under Hyprland.
