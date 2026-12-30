# Sensors: accelerometer, light, proximity (2026-12-30)

Written and tested without the phone. **Not run on it yet.**

```
 sensor chips -- sensor DSP (on the ADSP) --- QRTR bus, QMI service 400 ---+-- Android's sensor HAL (apps)
                      |  asks for its files                                |
                      +-- sscrpcd, in the small Android, from boot on      +-- libssc -- iio-sensor-proxy
                                                                                          |  D-Bus, net.hadess.SensorProxy
                                                                               hyprphone, monitor-sensor, any desktop
```

`packages/eidolon-sensors` holds upstream's iio-sensor-proxy 3.9 and libssc with two
patches, and `eidolon-sensord`, which starts the proxy once the DSP has its sensors, ends
it when the DSP goes away and starts it again after. It is in the base set, starts by
itself, and sleeps until something happens.

- **A sensor is on only while a program has claimed it.** Nobody listens: nothing is on.
  hyprphone claims the accelerometer and the light only with the screen lit, and proximity
  only in a call.
- **Only proximity may wake the phone**, as on Android. The other samples do not even
  interrupt the processor one by one (`libssc-phone.patch`).
- **Android keeps its own sensors.** Each client has a session of its own in the DSP.

## Why not Android's HAL

`ISensors` has one client: `initialize()` ends whatever the one before it had going. A
bridge from it, or sensorfw (`packages/sensorfw`, not used), would take the sensors from
`system_server` as soon as an app opens, or lose them to it, and would stand on the
container. The DSP itself has no such limit, and needs only what runs from boot on anyway:
`sscrpcd` and the one restart of the ADSP (`profile-qcom.conf`, `hal_sensors`).

## What is known, and from where

| | |
| --- | --- |
| The way works on another OnePlus 13: accelerometer, proximity, compass | [omamobile](https://github.com/omamobile/omamobile/tree/main/device/dodge/sensors), 2026-10-21, with a mainline kernel |
| The matrix (`accel_matrix`) | the same source; also seen on the 13R |
| Samples without interrupts | yzddmr6's measurement on the OnePlus Pad 2 Pro (sm8750) |
| The light is not at the usual place (`ambient_light`) on this phone | omamobile |
| It is in `wise_rgb`, tenth number | the 13R with the same chip (tcs3720). **A guess for this phone** |

Not known until it runs here: that LineageOS's 6.6 kernel passes service 400 through (the
modem's services come the same way), where the light is, and how much of the screen's own
light the sensor sees through the panel.

## On the phone

```sh
eidolon-sensors status        # Accelerometer AmbientLight Proximity, or no-...
eidolon-sensors watch         # readings until Ctrl+C
journalctl -b -u eidolon-sensors
ssccli --sensor accelerometer # one sensor without the proxy; upright: Y about +9.8
SSC_LIGHT_DATA_TYPE=wise_rgb SSC_LIGHT_PLACE=9 ssccli --sensor light
```

New images have it all. A phone that is already installed gets the package with
`sudo pacman -U` of the file from the `eidolon-packages` release, then a restart; the
place of the light is in the profile, which only a new image brings
(`light = [...]` under `[sensors]` in `/usr/lib/eidolon/profile/device.toml`).

**Off:** `sudo systemctl disable --now eidolon-sensors`, back with `enable --now`.
**Gone:** `sudo pacman -R eidolon-sensors`. Nothing else depends on it: hyprphone then
says "No rotation sensor" and "No light sensor", and the brightness stays with the slider.

## Profile

`[sensors]` in `profiles/device/*.toml` (the phone) or `profiles/soc/*.toml` (its chip):

| Key | |
| --- | --- |
| `accel_matrix` | rows of x, y, z from the sensor's axes to iio-sensor-proxy's. Without it: Android's axes |
| `light` | `"TYPE:PLACE"`, the first type that the DSP has is taken. Without it: `ambient_light:0` |

A phone without a Qualcomm sensor DSP needs nothing: the same service then starts
iio-sensor-proxy for the kernel's own (IIO) sensors.

## In hyprphone

- **Turning the screen** (off until switched on, as on Android): the picture, touches and
  gestures turn together. Never upside down.
- **Automatic brightness** (on where there is a light sensor): 1.5 s of brighter or 4 s of
  darker light change it, over a second. The slider still works, holds until the light is
  another one, and teaches the curve. It never lights a dark screen.
- **An ear at the phone in a call:** the screen goes dark without locking. Only calls of
  the modem; `eidolon-power` holds off sleep during them.
