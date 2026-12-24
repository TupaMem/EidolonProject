# Roadmap (2026-12-23)

Order: power and heat, display, sensors, camera, mobile network, fingerprint,
then UX. Every step ends with a check on the phone.

## Base decision: two uses of the Android container

Camera, fingerprint and sensors need vendor HALs, not Android apps. They
start with `eidolon-android-mini start` (init, HALs, no zygote, no framework),
which costs far less RAM than app mode. So:

- **HAL host**: may run all the time. It must not be frozen.
- **Apps** (framework): on demand, as now.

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

Done when: a night on battery is measured and the phone wakes every time.

## 2. Display

Have: 60/90/120 Hz modes in Hyprland, full damage tracking (nothing changes,
nothing is rendered), `eidolon-refreshd` (lowers the mode when idle, not yet
tried under Hyprland), `/sys/kernel/oplus_display/{min_fps,adfr_config}`
(`min_fps` reads 120: the panel never drops by itself).

1. `eidolon-refreshd` under Hyprland: 60 Hz when idle. Low risk.
2. Identical frames: measure what still commits on an idle desktop; make
   `eidolon-android-window` drop frames equal to the last one.
3. LTPO: find in the kernel source what `min_fps` and `adfr_config` do, then
   try lower values. A wrong value can corrupt the picture until reboot.

Done when: idle draw is lower by a measured amount and SPR, DPMS and touch
still work.

## 3. Sensors (light, gyro, accelerometer, proximity)

Have: the sensors DSP runs; the vendor `ISensors` HAL is in the images.
Missing: a client and the Linux side.

1. Start the sensors HAL in the HAL host.
2. A small bridge: HAL events to `net.hadess.SensorProxy` on D-Bus (what
   `iio-sensor-proxy` offers, so desktops use it as is).
3. Automatic brightness, rotation, screen off at the ear.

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
3. SMS, then calls (audio routing is its own step). The desktop user has no seat
   session, so the desktop setup gives it `org.freedesktop.ModemManager1.Messaging`
   with a polkit rule.

Bluetooth (not working yet). The chip (`peach`, the vendor HAL calls it
`ganges`) is powered through `/dev/btpower` and sits on `/dev/ttyHS0`. Loading
the firmware by hand from Linux stalls, but the vendor HAL does it in the small
Android (2026-12-24):

- keep `android.hardware.bluetooth` and `.thermal` in `KEEP_HALS`, and start
  both services with the framework (`FRAMEWORK_VENDOR_RC`, `FRAMEWORK_START`
  in `/etc/eidolon/android.conf`); declared but not started, the framework
  does not boot;
- give it the firmware: `image/` of the `bluetooth` partition at
  `/vendor/bt_firmware`, and `image/tmel_peach_20.elf` of the `modem`
  partition at `/vendor/firmware_mnt/image`;
- call `IBluetoothHci.initialize`.

Order seen in the HAL's log: peripheral patch (`brhperifw20`, 8 Mbaud), then
TME-L, then Bluetooth. The peripheral patch succeeded; on the first run with
the TME-L file present the phone rebooted, cause unknown. Next: collect the
kernel log over the network, then repeat.

## 6. Fingerprint

The hardest: the HAL talks to a trusted application in the TEE, and enrolled
fingers must survive a reboot, which live mode (RAM only) does not do.

1. Does the HAL start and reach the sensor?
2. Where its templates can be kept without writing the phone's partitions.
3. PAM module for the lock screen.

## 7. UX

Lock screen, launcher, notifications between Android and Linux, keyboard in
Android windows, one window per app.
