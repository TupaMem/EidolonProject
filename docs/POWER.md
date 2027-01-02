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

What the sources say about the first ideas (2026-12-27):

1. Telling the modem that the host sleeps by `smp2p` sleepstate: no. In `sun.dtsi`
   that signal goes to the ADSP, and the kernel already sets it at every suspend.
2. `rmtfs` without `-r`: unlikely. With the same `rmtfs` the disabled modem slept
   all the time.
3. The carrier configuration (mcfg): unlikely, but the test below lists it.

Likelier, all unproven: IMS registration that nobody answers, the search for 5G or
for the empty second SIM slot, and the data channel's power save, which Android's
`netmgrd` switches on and nobody does here. The next section tells them apart.

#### One night for the modem

```sh
sudo eidolon-power modem-trial          # then pull the cable, screen off
cat /run/eidolon/power/modem-trial.txt  # in the morning
```

**Never run on the phone (2026-12-27)**, only against stand-ins for the modem,
ModemManager and the clock. It takes about 70 minutes: six phases of 10 minutes
asleep, each with one change, which is taken back before the next.

| Phase | Change | If the modem sleeps well only here |
| --- | --- | --- |
| `as-is` | none; first and last, as a control | |
| `lte` | LTE alone | the search for 5G, or 5G itself |
| `3g` | 2G and 3G alone | IMS or LTE |
| `no-data` | mobile data disconnected | the data channel: try `wda` |
| `reports` | signal reports on, which the daemon turns off in the dark | (worse here: turning them off helps) |
| `ims` | IMS off in the modem; **only when named**, calls may not come through meanwhile | IMS that nobody serves |
| `sim2` | the empty second SIM slot powered off; **only when named** | the modem looks after an empty slot |
| `csvoice` | voice domain "CS only": no calls over LTE; **only when named** | the modem waits for IMS |
| `datacentric` | usage "data centric"; **only when named** | the same |
| `wda` | the kernel's power save of the data channel; **only when named** | that is the fix |

- The table at the end has a line for each phase: the network it had, how long the
  modem slept, and how much of the phone's sleep the whole chip slept too. Under
  Android the modem slept 94 %.
- Before the phases it writes down what the modem says of itself (`qmicli`, only
  read): IMS, network selection, the SIM slots, the carrier configurations.
  Numbers of the person, the SIM, the phone and the cell are left out.
- All network reports off was tried already: with ModemManager stopped nobody asks
  for any, and the modem slept 30 %. So ModemManager's `terse` mode is no phase.
- The test runs as a unit of its own, so a closed terminal does not stop it. It ends
  when the screen comes on or the cable is back. A call holds it up and is marked.
- Everything is put back at the end, also after a crash of the script (systemd runs
  `modem-trial undo`; it can be run by hand). Not after a crash of the phone: then
  look at `mmcli -m any` whether the modes are the old ones. ModemManager asks the
  modem to keep the modes for good; here that likely ends in RAM (`rmtfs -r`).
- `modem-trial 20 as-is no-data` runs phases of 20 minutes, only those.
- In `lte` and `3g` data is lost for a while, and a call may not come through on a
  network without 2G or 3G.

`wda` sends the kernel the message with which `netmgrd` sets up the power save
(`NLMSG_CLIENT_SETUP` in `qmi_rmnet.c`). That code of the kernel has never run
here. If it crashed, the phone would restart and the log, which is in RAM, would be
gone, so it is not part of the night. `no-data` shows how much it can gain at most.

A 10-minute reading of `charge_counter` is too coarse to compare phases (it gave
48, 12, 36 and 24 mA); compare the sleep counters.

#### Result of 2026-12-31 (LTE, MTS)

The modem slept 47 % of the sleep both with mobile data connected and disconnected,
so idea 2 is not the cause. IMS cannot be read or switched: the modem answers
`InvalidOperation` to the three questions, so `modem_ims = "off"` does nothing here.
The second slot is empty and "active".
Powered off (`sim2`), and with LTE alone, the modem slept as before (47 % and 43 %);
on 2G it slept 94 %, as under Android. So the cause is on LTE only.

| Phase, 10 minutes each, dark, Wi-Fi on | modem asleep |
|---|---|
| as-is (LTE, mobile data connected) | 42-47 % |
| `no-data` | 47 % |
| `lte` (LTE alone) | 43 % |
| `3g` (the network gave 2G) | **94 %** |
| `sim2` | 47 % |

**`csvoice` (voice domain "CS only", still on LTE): the modem slept 93 %** (one
phase of 528 s, 2026-12-31; a call ended the test, so `datacentric` and the
closing control were not measured). To repeat:
`sudo eidolon-power modem-trial 10 csvoice datacentric as-is`.
It is on by `modem_voice = "cs"` in `[power]` of `profiles/soc/sm8750.toml`: the
daemon sets it at its start and back when it ends, but not under a call. That call came in while the mode was
on; whether it could be talked on is not written down. After it ModemManager crashed (SEGV)
and did not find the modem again, also after a restart. Why is not proven; what was found and
changed is in [MOBILE_DATA.md](MOBILE_DATA.md#when-the-modem-or-modemmanager-fails).

#### What is left of the ideas (2026-12-28)

Isaac on 2026-12-28: the modem sleeps 32 % here against 94 % under Android, and that is
the largest reserve left (his figure, the conditions were not written down). What
Android's programs, their start scripts, the kernel and libqmi say about each idea.
**No source proves what keeps the modem awake**; the order is by what fits the
measurements above.

| Idea | For | Against | What to do about it |
| --- | --- | --- | --- |
| 1. IMS without its other half | it exists only while registered, with and without data and ModemManager, as measured. The modem asks a program on the phone for the connection IMS needs (QMI service `IMSDCM`); on Android that is `ims-dataservice-daemon`, here nobody | no source says that the modem stays awake for want of an answer; on a OnePlus 6T it asked once and no more | `modem_ims = "off"`, trial phase `ims` |
| 2. Mobile data beside Wi-Fi | measured: 20 % with it, 37 % without | under Android it was connected as well, at 94 %. So this saves something and is not the cause | `mobile_data_rest`, trial phase `no-data` |
| 3. A second SIM slot that looks for a network | the firmware is set up for two SIMs (`dsds`), Android's radio program decides about the second | nothing seen that differs from Android; libqmi has no documented switch | the slots' state in `report` and `measure` |
| 4. The data channel's power save (WDA) | `netmgrd` switches it on, nobody here | acts only while data is connected, so idea 2 gives as much, without kernel code that never ran here | trial phase `wda`, no key |
| 5. The search for 5G | | the settings are Android's own copy, and Android sleeps 94 % with them in the same place | trial phase `lte`, no key |

Dropped: Android's start scripts do nothing about the modem's power (they copy carrier
files). IPA's votes, the thermal, time, diagnostics and location programs work with a
disabled modem as well, and that one slept 100 %.

**On at once:** only the readings. `report` and `measure` say how often the modem falls
asleep, whether IMS is registered, and the state of the SIM slots:

```
modem asleep: 32 % of that
  12.0 times a minute: 1.60 s asleep, 3.40 s awake each time
modem, IMS: registering
modem, slots: 1: SIM present, active, 2: SIM absent, inactive
modem, network: connected, lte
```

(Invented figures.) An idle LTE phone looks for a call every 0.3 to 2.6 s, by the network's
choice, and needs some hundredths of a second for it. So, as a reading of ours and not from the modem's
documents:

- 20 to 200 times a minute, awake for most of a second each: the usual looks, but
  something drags each of them out;
- a few times a minute, awake for 5 s and more: a connection that is made or kept again and
  again (IMS, data) or a search for a network;
- thousands: something polls.
- `IMS: registered`: idea 1 is out. `registering` each time one looks: it is the first to try.
  `not-registered` says little.

**Off, each behind a key** in `[power]` of `profiles/soc/sm8750.toml` (a device profile wins). Neither
ran on the phone, only against stand-ins:

- `mobile_data_rest = 300`: after 300 s of dark, with Wi-Fi up and the internet behind it,
  the daemon disconnects mobile data (`nmcli connection down`). Calls and messages stay, the modem is
  still registered. Data comes back with the light, when Wi-Fi is lost (that wakes the phone), after a
  message (a picture message is fetched over it) and when the daemon ends. *Risk:* if it
  does not come back, there is no internet away from Wi-Fi; the daemon asks 20 times, 15 s apart, then
  NetworkManager goes on by itself. Each time, ModemManager's own link (`qmapmux`) goes and is made anew, perhaps dozens of
  times a day. On 2026-12-27 it was disconnected by hand once, and connected again after a restart of ModemManager. `rmnet_ipa0` stays up. By hand:
  `sudo nmcli connection up eidolon-mobile`.
- `modem_ims = "off"`: the daemon switches IMS off in the modem ("Set IMS Services Enabled
  Setting", as libqmi 1.38 documents it) and on again when it ends. *Risk:* no calls or messages over
  LTE. They go over 2G and 3G, so in a place or with an operator without those **no call comes through**.
  Make a call and send a message in both directions before relying on it. If the modem crashes and starts again, IMS may be on until
  the daemon restarts. Back: `"keep"` and `sudo systemctl restart eidolon-power`; a restart of the phone does it
  too, as the modem's memory is a copy in RAM.

To try one without a new image, change the copy in `/usr/lib/eidolon/profile/soc.toml` and
restart `eidolon-power`. One at a time, and compare `report` after a night.

Not written: an answer to the modem's `IMSDCM` requests in place of Android's program, which would be
the real cure if idea 1 holds. postmarketOS has such a program (`81voltd`); it is not in Arch, and its source could not
be read here. It is worth the work once `modem_ims = "off"` has shown the gain.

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
- **Wi-Fi power save was off** with the screen on, on purpose: with it on downloads fell
  from 3-5 to 0.4 MB/s (2026-12-19). Since 2026-12-30 it is on
  [while nothing loads](#wi-fi-with-the-screen-on).
- **The governor** boots as `performance` (66 C after a minute, against 55 C with
  `schedutil`; docs/LIVE_MODE.md). Switched 20 s after SSH since build 36.

## Android's services and ours

| Android | Its job | Here | State |
| --- | --- | --- | --- |
| `thermal-engine`, Thermal HAL, OnePlus's `horae` | slow down before it is hot | `eidolon-power daemon` | not yet reached on the phone |
| Power HAL, `perfd` | clocks for the moment | `schedutil`; uclamp by `eidolon-diag` | works |
| PowerManager, screen off | less of everything in the dark | `eidolon-power daemon` (limits, Wi-Fi power save) | measured, see above |
| `system_suspend`, wakelocks | sleep unless something holds the phone awake | `eidolon-power daemon` with systemd's sleep inhibitors | works, [see below](#suspend) |
| `lmkd` | end apps when memory runs out | `systemd-oomd` | works on a kernel with cgroup PSI |
| Cached apps freezer, Doze | stop background apps | `eidolon-app` and systemd's freezer, by hand; the small Android as a whole by `eidolon-power daemon` | Arch apps not automatic yet |
| zram | memory compressed instead of apps killed | `eidolon-power` sets it up when it starts: half the RAM, zstd | done |
| SurfaceFlinger's idle refresh rate | fewer frames when nothing moves | `eidolon-refreshd`; [the panel's own rate](#panel-rate) by `eidolon-boost` | written, never run on the phone |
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

Since 2026-12-28 also `DDRQOS`, the memory's priority: two levels, and the kernel starts
at the higher one (`dcvs.c`, `sun.dtsi`). LineageOS resets every bus there. Not run on
the phone, gain unknown.

## Deep sleep of the cores

**Off by default (`cpu_sleep` in `[power]`), never run on the phone.** While the phone is
awake, an idle core has two ways to rest: `WFI`, which only stops it, and a deeper state
that takes its power away; a whole cluster that rests can go deeper still. Read in the source
(2026-12-28):

- Qualcomm's module `qcom_lpm` decides, with a higher rating than the kernel's own `teo`
  and `menu`. It starts with `sleep_disabled = true` (`qcom-lpm.c`), and until somebody
  writes `N` there it always chooses `WFI`.
- LineageOS writes it at the end of its start (`init.kernel.post_boot-sun_default_6_2.sh`).
  Here nobody did.
- The suspended phone is not affected: the kernel then takes the deepest state itself.

With `cpu_sleep = "on"` the daemon writes it 180 s after the start of the phone
(`cpu_sleep_after`) and puts the old value back when it stops. Without the file, for
example because the module did not load, it says so once and all else goes on.

It is off because a core that does not come back hangs the phone, and that would happen
at every start. LineageOS runs the same kernel this way, but with other services. The
gain is at most 0.04 to 0.16 W while awake: 0.46 to 0.58 W in the dark, less 0.36 W for
the panel and 0.06 W for an awake chip, both from LineageOS's power table. What it can
cost: a core needs about 0.13 ms to come back and a cluster 2 to 4 ms (`sun.dtsi`), so
sound may crackle or a touch lag.

Try it by hand first. It is in RAM, so a restart undoes it:

```sh
eidolon-power measure 60       # "cores asleep: deep sleep off", and only WFI has a share
echo 0 | sudo tee /sys/devices/system/cpu/qcom_lpm/parameters/sleep_disabled
eidolon-power measure 60       # the other states have a share now
```

To keep it, set `cpu_sleep = "on"` in `/usr/lib/eidolon/profile/soc.toml` and restart
`eidolon-power`. **If the phone hangs with it**, restart the phone and run this within three
minutes:

```sh
sudo sed -i 's/^cpu_sleep = .*/cpu_sleep = "off"/' /usr/lib/eidolon/profile/soc.toml && sudo systemctl restart eidolon-power
```

## Android stays for Bluetooth and sound

Neither freezes nor unloads the small Android while `eidolon-bt.py` (the
Bluetooth bridge) or `eidolon-aaudio-sink` runs: both work through its HALs.

## Music in the dark

While music plays the phone does not suspend, so what counts is how often the processor is woken.
With the screen dark `eidolon-sound-rest` has PipeWire send it in blocks of 4096 frames, 12 a second
in place of 23 or 47 ([SOUND.md](SOUND.md#in-the-dark) has how, and how to switch it off).

**The gain in power is not measured, and it has not run on the phone** (2027-01-02). Known is:

| | wakeups a second |
| --- | --- |
| PipeWire, screen on, by what the program asks for | 47 (1024 frames) or 23 (2048) |
| PipeWire, dark | 12 |
| Android's mixer, always while something plays (source of Qualcomm's HAL) | 25 |
| PipeWire, its PulseAudio part and the program together, on a PC, blocks of 1440 frames | 202 |
| the same in blocks of 4096 | 71 |

So at most half of the wakeups by sound go away on the whole chip, two thirds of the work in
Arch. Whether the cores then sleep deeper depends on [their deep sleep](#deep-sleep-of-the-cores), which is
off by default: without it there is less work, but no deeper state.

To compare on the phone: on battery, music on, over SSH, screen dark for 20 s.

```sh
eidolon-power measure 60                       # "sound: blocks of 4096 frames, 12 a second"
systemctl --user stop eidolon-sound-rest
eidolon-power measure 60                       # "sound: blocks as the programs ask"
systemctl --user start eidolon-sound-rest
```

Compare "all cores together woke ... times a second", "CPU load" and "battery draw".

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

### One way to sleep (2026-12-27, not run on the phone)

The daemon always writes `/sys/power/state` itself, with Wi-Fi and without.
Before, it ran `systemctl suspend` when Wi-Fi was not connected. ModemManager
listens for logind's `PrepareForSleep` and removes its modems until the wake
(`sleeping_cb` in `src/main.c` of 1.24.2), so the call that woke the phone would
have had nobody to report it. Read in the source, not seen on the phone.

- **Nobody is told of the sleep:** no `sleep.target`, no `PrepareForSleep`, no
  `delay` inhibitor. A `block` inhibitor on `sleep` holds the phone awake as before.
- **The state is `s2idle` in every case** (`suspend_state`). LineageOS sets it on
  this chip too. From `deep` the Wi-Fi chip does not wake the phone, and for the
  modem it is unknown. The 94 mW above were measured in `deep`; what `s2idle`
  draws was not measured.
- A call or message that comes in the seconds before the sleep ends the attempt:
  the daemon listens to ModemManager and compares the count of packets from the
  coprocessors (`qrtr_ws` in `/sys/class/wakeup`).

`systemctl suspend` typed by hand still removes the modem. ModemManager's
`--test-quick-suspend-resume` would keep it and only turn network reports off. It
is not used: it is a test option, it acts only on logind's signal, and the daemon
sends none.

### After a wakeup

How long the phone stays up depends on what woke it. Before, it was 30 s with
Wi-Fi and about 60 s without, whatever the reason.

| Woken by | Awake for |
| --- | --- |
| call or SMS (QMI services 9 and 5), another modem service, mobile data | `wake_stay`, 20 s; a call for as long as it lasts |
| magic packet, a lost network, any other word of the Wi-Fi chip | `wake_stay` |
| alarm of the clock, power key | 10 s; `eidolon-power alarm` until its command ends, 10 minutes at most |
| a network report of the modem (service 3), a frame that matched a Wi-Fi pattern | `wake_stray`, 3 s |
| another named interrupt, another coprocessor | `wake_stray`, and a new start of the sleep |
| unknown | `wake_stay` |

After a network report or a stray frame, USB, IPv6 and the rest stay as the sleep
needs them, so 3 s is nearly all it costs. With `suspend_push` on, a matching frame
may be the push: 20 s.

Calls and messages do not wait for the daemon's next look. It reads
ModemManager's `CallAdded` and `Added` signals (`gdbus monitor`), so frozen apps run
again the moment the phone rings.

**Where the reason comes from.** `/sys/kernel/wakeup_reasons/last_resume_reason`
names an interrupt only if its driver armed it as a wake source: the clock
(`pm8xxx_rtc_alarm`), the power key, IPA. The modem's (`glink-native-1`) and the
Wi-Fi chip's (`wlan_wake_irq`) are requested with `IRQF_NO_SUSPEND` and never
appear there. For those the daemon reads the kernel's log since the last
`PM: suspend entry`:

- `qrtr_print_wakeup_reason: src[0x0:...] ... service[0x9]` (`net/qrtr/af_qrtr.c`):
  the first packet from a coprocessor, with its QMI service. Node 0 is the modem.
- `WLAN triggered wakeup: RECV_MAGIC_PATTERN` (`wma_features.c`). This build of the
  driver does send such lines to the kernel's log (`PATTERN_MATCH_FOUND`, phone log of
  2026-12-23); the one for a magic packet was not seen yet.

The names are in `[power.wake]` of `profiles/soc/sm8750.toml`. All of them come from
the sources of the kernel (2d6daf0) and its modules (9546408).

### What a night cost

```sh
eidolon-power report        # the last 12 hours
eidolon-power report 24
```

The daemon writes down every sleep and every refused try: how long it was, what
ended it, how long the modem, the whole chip (`aosd`) and its main supply
(`cxsd`) slept meanwhile (`qcom_stats`), how often the modem did, and the battery's charge
counter.
`report` adds them up, for example (invented figures):

```
from 2026-12-28 00:10 to 2026-12-28 08:05
in the dark: 7 h 55 min, asleep 7 h 36 min (96 %) in 61 sleeps, 2 refused
modem asleep: 21 % of that
  47.0 times a minute: 0.27 s asleep, 1.01 s awake each time
whole chip asleep: 20 % of that
cx rail asleep: 20 % of that
battery: 760 mAh in 7 h 55 min, 96 mA on average
woken by, times, awake after it:
  unknown                             38  13 min 40 s
  modem: network report               20  1 min 15 s
  alarm                                3  32 s
```

"Awake after it" is the time until the next sleep, only while the screen stayed
dark. Time on a charger is left out of the battery line. The journal is
`/run/eidolon/power/sleep.log`, in RAM: a restart empties it. Nothing of it was
run on the phone (2026-12-27).

### Wake over Wi-Fi (`suspend_wifi = "on"`)

While Wi-Fi is connected, a dark phone sleeps also with a cable in (charger or
PC) and a magic packet wakes it (6 x `FF` and 16 x the MAC of `wlan0`, UDP).
After the packet it stays up for 20 seconds, time to open an SSH session,
which then keeps it awake. Multicast to all nodes of the LAN (seen: Steam's
discovery, UDP 27036) wakes it too: the Wi-Fi firmware lets it through, and the
phone then sleeps again. For the sleep the daemon:

- takes the USB gadget down and the port's role to `none`: as a PC's device the
  controller refuses every suspend. A PC loses the USB link until the wake. With
  something plugged into the phone (role `host`) it stays awake;
- turns IPv6 and multicast on `wlan0` off: they woke it every few seconds;
- loads [the filter in the Wi-Fi chip](#a-filter-in-the-wi-fi-chip).

All of it is put back after the wake. Tried on 2026-12-23 by hand: 81 s asleep
until the packet came. Not measured: the battery draw in this sleep, a sleep of
hours, a sleep on a charger. Without Wi-Fi it is as above: battery only, and
only the power key, an alarm and the modem wake it.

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

The daemon tells Android when the screen goes dark and lights up without a lock screen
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

Suspended, only a magic packet, the modem, the power key or an alarm wakes it, so
nothing arrives over Wi-Fi meanwhile. With `suspend_push = "on"` (off by default) the Wi-Fi chip
wakes the phone for any TCP packet sent to it, so a push arrives and the phone
sleeps again 20 s later. Every chatty connection wakes it too: tried on sm8750
on 2026-12-27, with a push server that pinged every 15 or 45 s it slept a sixth
to a quarter of the time. A wake pattern cannot name a port: it woke for packets
from ports outside its own. The filter can, with `suspend_push_from`
([below](#a-filter-in-the-wi-fi-chip), not tried). Not over mobile data.

Freezing all of it (before 2026-12-26) let Android's watchdog kill
`system_server` after 8 minutes; the daemon puts the watchdog off before the
first freeze. Not yet tried over hours.

With the window closed for `android_unload` seconds (600, 0: never) the daemon
takes Android's apps level out of RAM (`eidolon-android-mini unload`, about 1 GB
back). Its drivers and sound server stay, and so do Arch's sound and Bluetooth
([ANDROID_APPS.md](ANDROID_APPS.md#two-levels)). The menu entries stay too;
opening one starts the apps level again.

### Google's services

In Android's images by default since 2027-01-02 ([ANDROID_APPS.md](ANDROID_APPS.md#googles-services)).
**Nothing of this was measured on the phone**; it is read from the release and from our code.

- **Images: 193 MiB more RAM**, always, also with no Android app open: the live root is in RAM and the
  images with it (the size was measured on a PC, compressed as on the phone).
- **Running: not known.** Play services keep processes of their own beside every app. On usual phones that is a
  few hundred MB; here it comes on top of the apps level's 1 GB or so, and goes with it. What they
  compile and download for themselves (updates of Play services and of the Store) lands in `/data`, in RAM too, and
  stays after the apps level is unloaded, until the container starts anew.
- **Only while the apps level is up.** With no Android window for `android_unload` seconds it ends, Google's
  services with it: `unload` waits only for installed apps with a foreground service, and Play services are part
  of the image. So no push through Google arrives after that; an app that
  relies on it, without a service of its own, is silent until it is opened.
- **With an app's window open in the dark** they may wake the phone. They are on Android's list of packages that Doze
  does not cut off from the network, their push connection has a heartbeat, and Android here may set alarms
  that wake a suspended phone: the container keeps `CAP_WAKE_ALARM`. Each such alarm is about 10 s awake
  ([after a wakeup](#after-a-wakeup)); how many there are is open.

The 0.4% of a core above is not a figure for them: whether that Android had them was not noted.

## The modem, while dark

Signal strength reports (QMI NAS 0x51) wake the suspended phone, and a large
threshold does not stop them (30 dB tried, 2026-12-27). Our ModemManager takes
100 dB as "no reports" (`signal-quiet.patch`); the daemon sets it while the
screen is off. Not yet tried on the phone.

## Wi-Fi with the screen on

Power save lets the Wi-Fi chip switch its radio off between the access point's beacons (about ten
a second). It slows long downloads down: 0.4 MB/s instead of 3-5 over a path of 160 ms
(2026-12-19). So with the screen on `eidolon-power` has it on only while little goes over
Wi-Fi (`wifi_save_lit = "on"` in `[power]`). **Written on 2026-12-30, tried on stand-ins only. The gain
is a guess, at most 0.1 W, and was not measured.**

| When | Wi-Fi |
|---|---|
| from 64 KiB or 40 packets a second on, both ways together (`wifi_busy`) | full speed, and 30 s more (`wifi_full`) |
| 30 s after the light and after a new connection | full speed |
| on a charger or a PC with the screen on, while pacman runs, while `eidolon-pacman-init` measures mirrors | full speed |
| otherwise with the screen on | power save |
| in the dark | as before: power save on battery, whatever loads |

- **How it is seen:** the daemon reads the interface's four counters every 3 s while power save
  is on, and in its ordinary round (10 s) at full speed. The driver has them in memory (`ucfg_dp_get_dev_stats`), so nobody asks the chip,
  and bash reads them without a new process. That is one small wakeup in 3 s, only with the screen on.
- **A download starts slowly**, for up to 3 s. A page that loads in less stays in power save.
- **SSH and anything else that waits for a single packet** gets its answer later, by up to
  the time between two beacons or a few of them. In steady use 40 packets a second end that. On a charger or a PC's cable
  nothing changes.
- **Music** over the net is mostly below the limit, so it stays in power save. A video is above.
- **Not known:** what it saves, how long an access point holds packets back, and whether one of
  them handles power save badly. Dropouts with the screen on that end with the key at `"off"` would mean that.

NetworkManager switches power save off for each new connection (`wifi.powersave = 2`, which stays, for
a system without the daemon). The daemon did not notice: after a new connection in the dark, power save
stayed off until the next dark. Now it looks at `carrier_changes` and sets it again, in the dark too.

`eidolon-power status` and `measure` have a line `Wi-Fi power save now: on`. **Back to full speed all the time:**
`wifi_save_lit = "off"` in `/usr/lib/eidolon/profile/soc.toml`, then
`sudo systemctl restart eidolon-power`. A process that needs full speed for a while writes its
PID to `/run/eidolon/power/wifi-full`; it counts as long as the process lives.

## A filter in the Wi-Fi chip

`eidolon-apf` loads a small program into the chip, as Android's APF does: the
chip drops frames that would wake a sleeping phone for nothing (broadcast,
multicast, ARP for others, pings) and can let TCP through only from a push
server's ports. The program is checked against hardware/google/apf's
interpreter. On a OnePlus 13 (APF 6000, 2048 bytes) it ran in sleep and dropped
broadcasts. Pings prove nothing there: the firmware answers them itself in sleep
(`gEnableIcmpOffload=1`). Awake, the driver gates it on the screen state
(`gConfigureAPFperScreenState`), which only Android's framework reports to it.

`eidolon-power` loads it before each sleep over Wi-Fi and takes it out after
(`wifi_filter = "on"` in `[power]`; since 2026-12-28, the daemon with it not run on
the phone). It says in its log what the chip saw and dropped: `Wi-Fi filter: 9 frames
seen, 7 dropped`. Without the tool, with a chip that does not take the program or without
an IPv4 address the phone sleeps as before, and the log has the reason. The driver
takes the filter out only while Wi-Fi is connected; if it is gone on waking, the daemon
does it once Wi-Fi is back, also after it was killed itself.

- **Magic packets** pass on any UDP port (six bytes of `FF`; Steam's search has four).
- **IPv6 and multicast** still go off for the sleep. The driver's source does not say
  whether the firmware shows the program every multicast frame, and on the phone only
  broadcasts were seen dropped.
- **IPv6 is dropped whole** (`--no-ipv6`), as it is off for the sleep. An open YouTube tab
  woke the phone every 4 to 25 s without that (2026-12-28): the server sent again and again.
- **TCP from a push server's port only**: with `suspend_push = "on"`, name the ports in
  `suspend_push_from = [443]` (none by default). Then nothing else by TCP wakes the
  phone, SSH included; a magic packet does.
- **Unicast** wakes the phone without `suspend_push` too, by the source
  (`pmo_configure_wow_sta` sets a pattern of our MAC, and
  `__wlan_hdd_cfg80211_suspend_wlan` never reads the patterns `iw` sets). So the filter's
  ports are the only way to tell one TCP sender from another, and `suspend_push` itself
  mostly means 20 s awake instead of 3.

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
The first light thaws them, unless a lock screen covers them ([below](#behind-the-lock-screen)). While a PC is connected over USB the phone does not
suspend, so USB keeps working. A sleep inhibitor, a call and sound hold the apps
awake as they do the phone; when one of them starts later, it thaws them. Apps that the shell starts inside the compositor's unit are not frozen.

### Behind the lock screen

A phone that is lit to see the time woke everything: all frozen apps, Android's screen with its
apps, mobile data at rest, and the minute before the next suspend began anew. While the shell
says that its lock screen covers the apps, the light changes none of that. **Tested with a fake
`/sys` and the shell in the cloud, not run on the phone; no gain was measured.**

| | In the dark | Lit and locked | From the PIN keys on |
|---|---|---|---|
| frozen apps, `background.slice` | asleep | asleep | awake |
| Android's own screen (its Doze) | off | off | on |
| `mobile_data_rest` | at rest | at rest | back |
| CPU and GPU limit of the dark, Wi-Fi's and the modem's rest | on | off, as before | off |
| the wait for the suspend (`suspend_after`) | runs | goes on; 10 s at least once dark again | starts anew |

Apps that are awake when the phone is locked by hand fall asleep `partial_sleep` seconds later, lit or
not. What keeps them awake in the dark does so here too: sound (music, a ringing alarm), a call, a
sleep inhibitor, a download, `partial_keep`. An app that sleeps gets its messages after the unlock.

**How the two talk.** The shell writes its PID into `$XDG_RUNTIME_DIR/eidolon-apps-covered` while
its lock is up. To let the apps run it empties the file *first* and runs `eidolon-power thaw` *second*, as
the user: systemd gives the user their own scopes, so no root is needed and nothing waits for the
daemon, which may be in the middle of something slow. The daemon freezes first and looks at the
file afterwards, so whichever comes last, the apps end up awake. `thaw` finds what sleeps in
`/run/eidolon-apps/asleep` and has the daemon look at once through the pipe `/run/eidolon-apps/look`
(`/run/eidolon` is root's alone).

**Nothing stays asleep for good.** No file, an empty one or the PID of a program that is gone:
the light thaws the apps as it did before. So it is with a shell that crashed, another shell, or no
lock at all. A daemon that follows a killed one takes over its list. Keyboard, rescue picker and
power key are services and never sleep.

To turn it off: Settings > Lock screen > "Apps sleep until it is opened" in hyprphone.
`eidolon-power status` says whether a lock covers the apps and which of them sleep.

## Small wakeups

A core goes into its deep state only when nothing wakes it for a while, and a cluster
needs about 9 ms. So each of these costs little by itself, and all of them stand in the way of
"Deep sleep of the cores". Changed on 2026-12-28 from the source; **none of it was run on
the phone and no gain was measured.** `eidolon-power measure 60` before and after shows the
times a second a core falls asleep.

| What woke the phone | Now | What it costs |
|---|---|---|
| `eidolon-klog`: `dmesg -w`, `grep` and `awk` for each line, about 30 a second | reads `/dev/kmsg` every 5 s, all new lines at once | after a hang the last 5 s are missing in `/var/log/eidolon/kernel.log` |
| journald: the same lines once more | `ReadKMsg=no`: the kernel log is not in the journal | `journalctl -k` is empty; `dmesg`, `kernel.log` and `eidolon-logs` have it |
| the Wi-Fi firmware's log, about two messages a second to nobody | `gEnablefwlog=0` in the driver's file; the driver passes it on to the firmware (`cnss_set_fw_log_mode`) | no firmware log when Wi-Fi itself is to be debugged |
| `eidolon-composer`: 10 looks a second for new Android windows | waits for the change of `eidolon.displays` | nothing known |
| hyprphone: the system monitor's figures every 3 s, `mmcli` every 10 s | only while somebody shows them; on ModemManager's signals | the bare signal strength is up to 10 s late, as before |

**Looking for a hang:** `dmesg -w` over SSH ([LIVE_MODE.md](LIVE_MODE.md)) has every line at once as
before; it asks the kernel and neither of the two above. A hang loses nothing there.

Back to the old way, each by itself:

```sh
# the kernel log every second (or: which seconds a hang may take)
sudo systemctl edit eidolon-klog     # [Service] Environment=EIDOLON_KLOG_EVERY=1
# the kernel log in the journal
echo -e '[Journal]\nReadKMsg=yes' | sudo tee /etc/systemd/journald.conf.d/zz-kmsg.conf && sudo systemctl restart systemd-journald
```

The firmware's log is `driver_ini` in `[wifi]` of the profile. It is written when the root image
is made, so it takes a new image. The composer is a binary of the release
`android-tools`, so it takes `eidolon-android-fetch` too.

## Commands

```sh
eidolon-power status            # on the phone
eidolon-power thaw              # as the desktop's user: what sleeps behind the lock screen runs again
sudo eidolon-power modem-trial  # a night: what keeps the modem awake
eidolon-power report            # what the sleeps of the last 12 hours were like
eidolon-power measure 60        # read-only averages: load, clocks, idle states, heat, draw, wakeups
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

## Panel rate

Off by default, never run on the phone. The panel can refresh a picture that stands
still less often by itself, but only down to `/sys/kernel/oplus_display/min_fps`. After
a start that is 120 and nobody lowered it. With `lower_when_idle = "on"` in
`[panel.rate]` of the device profile `eidolon-boost` writes 10 half a second after the
last touch or key, and 120 again at the next one. Read in LineageOS's driver
(`oplus_adfr.c`) and the panel's device tree:

- **The value is a floor.** Frames that come faster go out at their own rate: the driver
  itself expects to measure 60 and 120 Hz while the minimum is lower. So a video or an
  animation without a touch should not slow down.
- **A write waits for the next frame**, then goes to the panel with it. That is why it
  comes while a fling or an animation still draws. If nothing draws any more, the panel
  stays at 120 until something does, a clock's next minute for example.
- **Only modes with `h-sync-skew` 0 or 1 take it**: 60, 90 and one of the two 120 Hz
  modes. In the other one (skew 2) the file always says 120 and a write does nothing.
  The first in the device tree, 120 Hz with skew 0, is marked as preferred, and
  `eidolon-desktop` asks Hyprland for the preferred one. Not seen: which one the phone
  is in, as the bootloader may name another.
- **Only the panel's own values.** The driver sends commands from the mode's table and
  no others: it rounds up to the next entry, and takes the top one for a value outside.
  `eidolon-boost` refuses what is not in `values`.
- After the panel was off or changed its mode the driver is at 120 again, until the next
  touch. Its guard for a hot or cold panel is not switched on in this panel's device tree.

It is off because a wrong picture after these commands may stay until a restart, and
the source cannot show how the panel takes them without Android's composer. What it
saves is not known either. By hand, for one time:

```sh
echo 1 > /sys/kernel/oplus_display/test_te    # measure the panel's own rate (once)
echo 10 > /sys/kernel/oplus_display/min_fps   # then move something, and wait
cat /sys/kernel/oplus_display/min_fps /sys/kernel/oplus_display/test_te
echo 120 > /sys/kernel/oplus_display/min_fps
echo 0 > /sys/kernel/oplus_display/test_te    # it costs an interrupt for each refresh
```

`min_fps` still at 120 after the write means the other 120 Hz mode. To keep it: `"on"` in
`/usr/lib/eidolon/profile/device.toml` and `systemctl restart eidolon-boost`.
