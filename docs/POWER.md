# Heat and battery life

State (2026-12-23): the limits for a dark screen were measured on the phone;
the ones for heat ran on a fake `/sys` only, their temperatures are our choice.
Suspend: see below.

## Measured

OnePlus 13, on battery, backlight 0, nothing running, 2 minutes each
(`eidolon-power-20261223-144544.txt`):

| | Battery draw | Chip, average / highest | CPU clocks, average |
| --- | --- | --- | --- |
| without | 806 mW | 44 / 58 C | 3122 and 2696 MHz |
| `dark_level` 3 | 565 mW | 39 / 41 C | 1511 and 1608 MHz |
| without again | 765 mW | 41 / 47 C | 2996 and 2319 MHz |

28 % less than the mean of the two runs without. One run only. The clocks are
those at the moment of a reading, which itself wakes the CPU, so they are not
what an idle CPU ran at. The wakeup counts of that log are wrong (sources of the
same name were mixed up), fixed since.

What is left in the dark is likely the panel, which stays on with its backlight
at 0: LineageOS's power profile for this phone gives a lit panel 93 mA without
backlight, about 0.36 W. That is a table value, not our measurement.

### The modem keeps the chip awake (2026-12-27, open)

OnePlus 13, on battery, LTE (MTS), signal 96-100 %. The battery reports 4872 mAh
full.

| Awake, static picture, brightness about 35 % | mA | W |
|---|---|---|
| Arch alone, screen on | 180 | 0.69 |
| with Android's framework and Firefox, Firefox shown | 162 | 0.61 |
| the same, Android Settings shown | 168 | 0.64 |
| screen off, not suspended | 121-150 | 0.46-0.58 |

Screen off and left alone for 25 minutes it was suspended 88 % of the time, woke
6 times, and still took about 100 mA.

`/sys/kernel/debug/qcom_stats` (19.2 MHz ticks) shows why. Phases of 10 minutes,
timed on the phone with `CLOCK_BOOTTIME_ALARM`:

| Phase | modem asleep, of 600 s | chip in `aosd`, of the CPU's sleep |
|---|---|---|
| everything on | 170 | 25 % |
| Android's container stopped | 160 | 21 % |
| also the modem disabled | 600 | 100 % |
| also Wi-Fi off | 601 | 100 % |

A second run, with everything on again:

| Phase | modem asleep, of 600 s | chip in `aosd`, of the CPU's sleep |
|---|---|---|
| everything on | 123 (20 %) | 20 % |
| mobile data disconnected, still registered | 223 (37 %) | 35 % |
| also ModemManager stopped | 177 (30 %) | 25 % |

The same phone under its Android (EvolutionX, Android 17), same place, mobile
data on and connected, Wi-Fi on, USB out for about 33 minutes: **the modem was
asleep 94 %**. So the cause is on our side, not the radio or the signal.

In one idle minute the modem sent the host no QMI message, and `rmtfs` and
`tqftpserv` read almost nothing after boot.

Not tried yet, in this order:

1. Telling the modem that the host sleeps or the screen is off (`smp2p`
   sleepstate, what Android's radio layer sends as the device state).
2. `rmtfs` without `-r`, writing to its copy in RAM (`/run/efs`): the modem may
   be retrying writes. Internal storage stays untouched.
3. The carrier configuration (mcfg) and Android's other modem daemons.

A 10-minute reading of `charge_counter` is too coarse to compare phases (it gave
48, 12, 36 and 24 mA); compare the sleep counters.

#### How to repeat it

- Time the phases from the PC or with `CLOCK_BOOTTIME_ALARM` (`timerfd`, clock
  9). `sleep` and Python's `time.sleep` stop counting while the phone is
  suspended, so a script's phases drift.
- An open SSH session holds the phone awake: a figure taken over SSH is the
  awake draw.
- The screen goes off after a few idle seconds; hold it on with repeated
  `hyprphone-screen on`.
- Under Android: `mount -t debugfs debugfs /sys/kernel/debug` as root, then the
  same `qcom_stats`. `aosd` stays 0 while USB is connected; the modem's counter
  is valid either way. Mobile data is a setting per SIM (`mobile_data1`), not
  the global `mobile_data`.

#### Side effects seen

- After `mmcli --disable` or a stopped ModemManager the modem object may not
  come back: `systemctl restart ModemManager`, wait a minute, then
  `nmcli con up eidolon-mobile`.
- After `eidolon-android-mini stop`, run `eidolon-android-mounts start` before
  `eidolon-android-mini start`.
- With Android's framework and Firefox up, 1.8 GB stayed available and 4.1 GB
  was in swap; Firefox once stopped answering (Hyprland's "not responding"
  dialog).

#### Still unchecked

- Whether Android in the container enters Doze by itself: tried only with
  `dumpsys deviceidle force-idle`.
- Whether the ModemManager threshold patch stops the signal reports
  ([below](#the-modem-while-dark)).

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
| `thermal-engine`, Thermal HAL, OnePlus's `horae` | slow down before it is hot | `eidolon-power daemon` | not yet reached on the phone |
| Power HAL, `perfd` | clocks for the moment | `schedutil`; uclamp by `eidolon-diag` | works |
| PowerManager, screen off | less of everything in the dark | `eidolon-power daemon` (limits, Wi-Fi power save) | measured, see above |
| `system_suspend`, wakelocks | sleep unless something holds the phone awake | `eidolon-power daemon` with systemd's sleep inhibitors | new, **off** in the profile |
| `lmkd` | end apps when memory runs out | `systemd-oomd` | works on a kernel with cgroup PSI |
| Cached apps freezer, Doze | stop background apps | `eidolon-app` and systemd's freezer, by hand; the small Android as a whole by `eidolon-power daemon` | Arch apps not automatic yet |
| zram | memory compressed instead of apps killed | `eidolon-power` sets it up when it starts: half the RAM, zstd | done |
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
  at 0, on battery or connected to a PC (not on a charger). Wi-Fi power save is
  on for that time, so downloads are slow then.

It looks every 10 s, every 30 s in the dark, every 2 s near a limit. A change
of the backlight wakes it at once (`udevadm monitor`), so the limit is gone
when the screen comes on.

**It cannot make the phone less safe.** It writes `scaling_max_freq` and the
GPU's `max_pwrlevel`. For both the kernel takes the stricter of that value and
its own thermal limit (`freq_qos` in `cpufreq.c`, `kgsl_pwrctrl.c`). It never
writes a cooling device, a trip point or anything of the charger; a test keeps
it so. If it dies its last limit stays, which is slower, not hotter; systemd
starts it again (the stock kernel's busybox boot does not). Stopped normally it removes its limits.

## Memory and cache bus boost

The kernel boots with `boost_freq` of the DDR and LLCC buses
(`/sys/devices/system/cpu/bus_dcvs/`) at their top clock, which holds them there
(4761 and 1211 MHz) with nothing to do. The daemon sets it to the lowest clock
(547 and 350 MHz) and the load monitors raise the clock as needed. Measured on
2026-12-24 while charging from a PC, screen off: about 0.2 W less. Discharge
power and speed under load were not measured.

## Android stays for Bluetooth and sound

Neither freezes nor unloads the small Android while `eidolon-bt.py` (the
Bluetooth bridge) or `eidolon-aaudio-sink` runs: both work through its HALs.

## Real-time clock boost

The daemon sets `kernel.sched_util_clamp_min_rt_default` to 0 (Android does the
same). At the kernel's 1024 every real-time thread, the display's and the GPU's
among them, runs at the top clock. Measured on 2026-12-24, screen on and
nothing to do, two times 60 s each:

| | Six small cores, average | at 3.5 GHz |
| --- | --- | --- |
| 1024 | 1.1 GHz | 23 % of the time |
| 0 | 0.43 GHz | never |

Battery draw and smoothness were not measured.

## Suspend

On (`suspend = "on"`) since the 15 minute trial of 2026-12-23: 896 of 903 s
asleep in two stretches, about 94 mW (565 mW awake with the screen off and the
limits on), Wi-Fi still connected, and the clock's alarm woke it. One wakeup
came from the touch panel. With the daemon on, the phone sleeps after `suspend_after` seconds unless there is external power, an SSH session,
a running pacman, a systemd sleep inhibitor (`systemd-inhibit --what=sleep
CMD` is our wakelock), a call in ModemManager, or sound that plays or is
recorded (a `RUNNING` stream of the sound card or in PipeWire, which covers
Bluetooth), until a minute after the last tone.

Programs' own timers stand still in this sleep. What has to happen on time is
set with `eidolon-power alarm NAME TIME CMD...` (any user may), a systemd timer
with `WakeSystem=yes`, which sets the clock's alarm and so wakes the phone.
hyprphone sets its alarms, snoozes, timers and reminders this way. The timers are
gone after a restart; hyprphone sets them again when it starts.

Not tried on the phone (2026-12-25): sound and calls holding the sleep off, a
wake by `eidolon-power alarm`, and whether an incoming call wakes it at all.

### Wake over Wi-Fi (`suspend_wifi = "on"`)

While Wi-Fi is connected, a dark phone sleeps also with a cable in (charger or
PC) and a magic packet wakes it (6 x `FF` and 16 x the MAC of `wlan0`, UDP).
After a wake it stays up for 20 to 30 seconds, time to open an SSH session,
which then keeps it awake. Multicast to all nodes of the LAN (seen: Steam's
discovery, UDP 27036) wakes it too: the Wi-Fi firmware lets it through, and the
phone then sleeps again. For the sleep the daemon:

- takes the USB gadget down and the port's role to `none`: as a PC's device the
  controller refuses every suspend. A PC loses the USB link until the wake. With
  something plugged into the phone (role `host`) it stays awake;
- chooses `s2idle`: from `deep` the Wi-Fi chip does not wake the phone;
- turns IPv6 and multicast on `wlan0` off: they woke it every few seconds;
- writes `/sys/power/state` itself, so systemd's sleep hooks do not run.
  Inhibitors are still honoured.

All of it is put back after the wake. Tried on 2026-12-23 by hand: 81 s asleep
until the packet came. Not measured: the battery draw in this sleep, a sleep of
hours, a sleep on a charger. Without Wi-Fi it is as above: battery only, and
only the power key wakes it.

The first try goes in steps, from the PC:

```sh
bash scripts/host/eidolon-suspend-try.sh
```

The cable has to be out: as a PC's device the USB controller refuses every
suspend (`dwc3_core_prepare`, seen on the phone on 2026-12-23). So this works
only on battery, which the daemon asks for anyway.

It uses the kernel's own test mode (`/sys/power/pm_test`): programs are frozen,
then devices are put to sleep, then the platform, the other CPU cores and the
core system, each for 5 s and back. When all of them came back, the phone really
sleeps for 30 s with an alarm of its clock set. Before each step the screen
blinks as many times as the step's number: with the cable out and pstore empty
after restarts, that is the only sign of the step that hung. If a driver hangs,
the phone has to be restarted by hand and what was open on it is lost; nothing
is written to its partitions.

One long dark of 4 s is the end of the test, however it went. A refused step is
tried again, the third time with Wi-Fi off, which stays off until the end.

Seen on the phone on 2026-12-23: freezing the programs came back. Putting the
devices to sleep was refused with the cable out and no device named, right after
Wi-Fi had been disconnected. From the source: with no wake trigger set, the
kernel leaves the network on the way to sleep (`wiphy_suspend`), and the Wi-Fi
driver takes timed wake locks for that (`target_if_wake_lock_timeout_acquire`,
`wlan_mgmt_txrx_desc_get`), which call the sleep off (`pm_system_wakeup`). So
`eidolon-power` sets a trigger (`iw phy ... wowlan enable any`) before a sleep,
and Wi-Fi stays connected.

With that the phone went through every step on 2026-12-23 and slept for 30 s:
the clock's alarm woke it, all DSPs were still running and Wi-Fi was up. Three
steps needed a second try. In each the Wi-Fi chip's wake interrupt came while
the devices were being put to sleep (`hif_wake_interrupt_handler`), so a packet
at that moment calls a sleep off. The daemon tries again by itself.

What a sleep costs, and what ends it, is the next measurement:

```sh
bash scripts/host/eidolon-suspend-try.sh long        # 15 minutes, cable out
```

It sleeps again after each wakeup until the time is over, and logs the reasons,
the battery's charge counter and the chip's own sleep states (`qcom_stats`:
`cxsd` and `aosd` have to grow, or the chip only stopped its CPUs).

## The small Android

The daemon tells Android when the screen goes dark and lights up
(`eidolon-android-mini screen off|on`), so Android's own Doze can start: apps'
alarms and jobs are batched as on any Android phone. An app that has to receive
at once needs the battery exemption, as there too.

**Freezing is off by default** (`android_after = 0`): measured on 2026-12-27 with the screen
dark, an idle Android took 0.4% of one core awake and none frozen, too little to
pay for dead push connections and the daemon's own polling.

With `android_after` above 0, while the screen is dark or no Android window is
on an active workspace for that many seconds, the daemon puts Android's framework and
apps to sleep (`eidolon-android-mini freeze`) and wakes them (`thaw`) within
about a second of a window's return. Frozen are the Java processes,
SurfaceFlinger and the composer. The native daemons run on, so Arch's sound,
microphone and Bluetooth keep working; apps post no notification and play
nothing meanwhile. What those three run inside Android starts with
`eidolon-android-mini keep`, which does not count as work that holds Android awake.

Data from the network wakes it for 8 seconds: a rule counts the packets for
Android (`iptables-legacy -t mangle -L FORWARD -v`) and the daemon looks every
1-2 s. So an app's own push connection stays open and its notification arrives.
Not while the whole phone is suspended, and not for apps whose level was
unloaded.

Suspended, only a magic packet, the power key or an alarm wakes it, so nothing
arrives meanwhile. With `suspend_push = "on"` (off by default) the Wi-Fi chip
wakes the phone for any TCP packet sent to it, so a push arrives and the phone
sleeps again 20 s later. Every chatty connection wakes it too: tried on sm8750
on 2026-12-27, with a push server that pinged every 15 or 45 s it slept a sixth
to a quarter of the time. The chip cannot be told a port: it woke for packets
from ports outside its pattern. Not over mobile data.

Freezing all of it (before 2026-12-26) let Android's watchdog kill
`system_server` after 8 minutes; the daemon puts the watchdog off before the
first freeze. Not yet tried over hours.

With the window closed for `android_unload` seconds (600, 0: never) the daemon
takes Android's apps level out of RAM (`eidolon-android-mini unload`, about 1 GB
back). Its drivers and sound server stay, and so do Arch's sound and Bluetooth
([ANDROID_APPS.md](ANDROID_APPS.md#two-levels)). The menu entries stay too;
opening one starts the apps level again.

## The modem, while dark

Signal strength reports (QMI NAS 0x51) wake the suspended phone, and a large
threshold does not stop them (30 dB tried, 2026-12-27). Our ModemManager takes
100 dB as "no reports" (`signal-quiet.patch`); the daemon sets it while the
screen is off. Not yet tried on the phone.

## A filter in the Wi-Fi chip

`eidolon-apf` loads a small program into the chip, as Android's APF does: the
chip drops frames that would wake a sleeping phone for nothing (broadcast,
multicast, ARP for others, pings) and can let TCP through only from a push
server's ports. The program is checked against hardware/google/apf's
interpreter. On a OnePlus 13 (APF 6000, 2048 bytes) it ran in sleep and dropped
broadcasts. How many wakeups that saves is not measured, and the daemon does not
load it. Pings prove nothing there: the firmware answers them itself in sleep
(`gEnableIcmpOffload=1`). Awake, the driver gates it on the screen state
(`gConfigureAPFperScreenState`), which only Android's framework reports to it.

```sh
eidolon-apf info                   # the chip's APF version and space
eidolon-apf on --tcp-from 2586     # load; `off` removes it
eidolon-apf count                  # frames the chip saw and dropped
```

## Sound comes first

While something plays or records (sound card or PipeWire, and a minute after),
the phone does not suspend, no app is frozen or stopped, and Android is neither
frozen nor unloaded, whoever plays it.

## Partial sleep

`[power] partial_sleep` seconds after the screen goes dark the daemon freezes the
apps: `background.slice` and the scopes of `eidolon-app`, except one that is
downloading (it holds a `.part` or `.crdownload` file open) and those that
`partial_keep` names (globs of scopes; by default GNOME Calls and Chatty, so a call
rings and an SMS is shown at once while the phone is not suspended). Everything else runs:
compositor, shell, power key, network, modem, SSH and all of Android, whose apps
would otherwise miss their notifications.
The first light thaws them. While a PC is connected over USB the phone does not
suspend, so USB keeps working. A sleep inhibitor, a call and sound hold the apps
awake as they do the phone; when one of them starts later, it thaws them. Apps that the shell starts inside the compositor's unit are not frozen.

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

1. The suspend test above.
2. The trial at `dark_level` 4 (`eidolon-power-try.sh 120 3 4`), and which wakeups are left.
3. Freeze background apps in the dark (`background.slice`).
4. `eidolon-refreshd` under Hyprland.

## Input boost

`eidolon-boost` holds the GPU at 607 MHz or more, and each CPU cluster at 35 % of its top or more, while the screen is touched or a button is
pressed, and 1.5 seconds after: the governors react only after frames are lost. It never goes
above the thermal caps (`max_pwrlevel`, `scaling_max_freq`). touch-shell grabs the touchscreen, so it reports fingers
to `/run/eidolon-boost.sock` (a datagram with the milliseconds to hold; group `video`). Anything
else may send the same, for animations that start without a touch.
