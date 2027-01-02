# Roadmap (2026-12-23)

Order: power and heat, display, sensors, camera, mobile network, fingerprint,
then UX. Every step ends with a check on the phone.

## Base decision: two uses of the Android container

Camera, fingerprint and sensors need vendor HALs, not Android apps. They
start with `eidolon-android-mini start` (init, HALs, no zygote, no framework),
which costs far less RAM than app mode. So:

- **HAL level**: runs all the time (`eidolon-android-mini.service`).
- **Apps level** (framework): on demand on top of it, `eidolon-android-apps.service`.

Written 2026-12-25 ([ANDROID_APPS.md](ANDROID_APPS.md#two-levels)), not yet run on the phone.

To measure first: RAM, wakeups and heat of the HAL host alone, idle.

## 1. Power and heat

Have: `eidolon-power` (limits by temperature and dark screen, Wi-Fi mode),
enabled in newly built images; screen off after a minute (`hypridle`).
Missing: phone suspend (off until the long trial passed), Android app sleep
(off: a long freeze kills `system_server`).

1. Measure the draw: idle lit, idle dark, app mode, HAL host (`eidolon-power measure`).
2. Long suspend trial, 15 minutes with the cable out; then `suspend = "on"`.
3. Freeze background apps in the dark (`background.slice`).
4. Android apps: stop the whole container after a long idle instead of
   freezing it (frees the RAM too; costs a 3 minute start).
5. Charging limits and heat while charging.

Open, first (Isaac, 2026-12-28): a registered modem sleeps 20-37 % of the time here against 94 %
under the phone's Android, so the chip rarely powers down
([POWER.md](POWER.md#the-modem-keeps-the-chip-awake-2026-12-27-open)). The likeliest
cause, not proven, is IMS without Android's half of it. Two changes are written and off,
`modem_ims` and `mobile_data_rest`; `eidolon-power report` shows what tells the causes apart,
and `eidolon-power modem-trial` tries them in a night.

Done when: a night on battery is measured and the phone wakes every time.

## 2. Display

Have: 60/90/120 Hz modes in Hyprland, full damage tracking (nothing changes,
nothing is rendered), `eidolon-refreshd` (lowers the mode when idle, not yet
tried under Hyprland), `/sys/kernel/oplus_display/{min_fps,adfr_config}`
(`min_fps` reads 120: the panel never drops by itself).

1. `eidolon-refreshd` under Hyprland: 60 Hz when idle. Low risk.
2. Identical frames: measure what still commits on an idle desktop; make
   `eidolon-android-window` drop frames equal to the last one.
3. LTPO: `min_fps` read in the source, and `eidolon-boost` can lower it when idle
   ([POWER.md](POWER.md#panel-rate)). Off until it is tried on the phone: a wrong
   value can corrupt the picture until reboot.

Done when: idle draw is lower by a measured amount and SPR, DPMS and touch
still work.

## 3. Sensors (light, accelerometer, proximity)

Have (2026-12-30, not run on the phone): `packages/eidolon-sensors` gives
`net.hadess.SensorProxy` from the sensor DSP itself, beside Android's own HAL; hyprphone
turns the screen, follows the light and goes dark at the ear
([SENSORS.md](SENSORS.md): how to look, switch off and take back).
Missing: the gyroscope (no program asks for it), Android apps' use of the sensors at the
same time seen on the phone.

1. On the phone: `eidolon-sensors status`, then `watch`.
2. The light: is it `wise_rgb`, and does the screen's own light disturb it? Then the curve
   (`autoBrightness.js` in hyprphone).

Done when: the screen turns the right way, brightness follows the room without
flicker, and the screen goes dark and comes back in a call.

## 4. Camera

Have: vendor camera provider in the images; app mode hides the camera
features (`trim.list`), the HAL host must not.

1. Start the camera provider; list the cameras.
2. Frames to a PipeWire camera (and `v4l2loopback` if the kernel has it).
3. A viewfinder, stills, then video and focus.

## 5. Mobile network

Have: LTE data works on the phone (checked 2026-12-24,
[MOBILE_DATA.md](MOBILE_DATA.md)). The set carries `chatty` for SMS; an SMS can be
created on the modem, sending and receiving are not checked.

1. Data: install the set "Mobile data (test)", connect, and go by the table
   "If it behaves differently on the phone".
2. Put the set on by default once the packages are in the release.
3. SMS, then calls. Their sound is written and not yet run on the phone ([CALLS.md](CALLS.md)). The desktop user has no seat
   session, so the desktop setup gives it `org.freedesktop.ModemManager1.Messaging`
   with a polkit rule.

Sound of Arch and Bluetooth are services on the HAL level ([SOUND.md](SOUND.md),
[BLUETOOTH.md](BLUETOOTH.md)), written 2026-12-25 and not yet run on the phone.
Next: go by the tables "If it behaves differently on the phone", then speech over a
Bluetooth headset.

## 6. Fingerprint

The hardest: the HAL talks to a trusted application in the TEE, and enrolled
fingers must survive a reboot, which live mode (RAM only) does not do.

1. Does the HAL start and reach the sensor?
2. Where its templates can be kept without writing the phone's partitions.
3. PAM module for the lock screen.

## 7. UX

Lock screen, launcher, notifications between Android and Linux, one window per
app. Typing, scrolling and the clipboard in Android windows are written and wait
for the phone ([ANDROID_APPS.md](ANDROID_APPS.md)).
