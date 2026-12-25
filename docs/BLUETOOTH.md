# Bluetooth

BlueZ drives the phone's own chip through the vendor's HAL. The stock kernel is
enough, no module is built, and nothing is written to the phone's partitions.

It is the experiment of 2026-12-24 ([scripts/experiments/bluetooth](../scripts/experiments/bluetooth/README.md)),
with which BlueZ found devices on the phone, made into a service. **The service
has not run on a phone yet.**

| Part | Checked |
| --- | --- |
| The HAL loads the chip, BlueZ turns the adapter on and scans | on the phone, by hand |
| The bridge in Android: all packet types, a chip that does not start, a HAL that ends | tests, with stand-ins for Android's binder and the HAL (`tests/fake-android`) |
| Units: start, a bridge or an Android that dies, stop and start again; the adapter on `hci_uart`, BlueZ `Powered: yes` | a virtual machine with systemd and BlueZ 5.72 and a virtual chip (kernel 6.8) |
| The bridge without `system_server`, the HAL started by Android's init as its own user | read in the sources, not run |
| Pairing, music, sleep | not run |

## How it fits together

```
bluetoothctl, the shell, WirePlumber
      |  D-Bus
bluetoothd (BlueZ) - kernel, hci0 on hci_uart
      |  pty, H4
eidolon-bt.py                       eidolon-bluetooth.service
      |  stdin, stdout, H4
BtBridge (Java, in Android)         eidolon-apps.jar
      |  binder
the vendor's Bluetooth HAL - /dev/btpower, /dev/ttyHS0 - the chip
```

1. `eidolon-android-mini.service` starts Android's HAL level at boot
   ([ANDROID_APPS.md](ANDROID_APPS.md#two-levels)). `pre-init-qcom.sh` gives the HAL its
   firmware from the phone's partitions and patches out the call with which it
   panics the kernel; the profile's `hal_bluetooth` opens its device nodes to it and
   sets the address.
2. `eidolon-bt.py` starts BtBridge, waits for the chip (`initialized 0`), and only
   then makes the kernel's adapter: the kernel gives its first command two seconds.
3. udev sees `hci0` and starts BlueZ, which turns it on.

If the HAL, the bridge or Android ends, the adapter goes, and systemd starts the
chain again after three seconds, six times in 15 minutes at most. The apps of
Android come and go without touching it.

**Address.** Made from the phone's serial number, so it is the same at every
start and paired devices know the phone. The maker's own is in the modem's memory.
Another one: `BT_ADDRESS=02:11:22:33:44:55` in `/etc/eidolon/android.conf`.

**Pairings** are BlueZ's, in `/var/lib/bluetooth`. A live boot keeps its root in
RAM, so there they go with a reboot.

**Music.** Headphones become a sink of PipeWire and take the sound when they
connect. Only the music profile (A2DP) is on: speech over a headset goes from
this chip to the DSP and not through BlueZ, and comes with calls.

## Install

The set "Bluetooth (test)", or the packages `eidolon-android` 0.1-21 and
`eidolon-bluetooth` with `android-tools` 8. The root has to be from this version
or later: `[bluetooth]` in `/usr/lib/eidolon/profile/soc.toml`. Packages come from
the CI run of the branch until they are in the release. Then a reboot, or:

```
systemctl daemon-reload
eidolon-android-fetch
systemctl restart eidolon-android-mini
systemctl --user restart wireplumber
```

To pair by hand:

```
bluetoothctl
  scan on
  pair AA:BB:CC:DD:EE:FF
  trust AA:BB:CC:DD:EE:FF
  connect AA:BB:CC:DD:EE:FF
```

## What not to do

- **No `rfkill block bluetooth`.** The chip's driver has a switch of its own there
  (`bt_power`), which cuts its power under the HAL. Off is `bluetoothctl power off`;
  off with the chip is `systemctl stop eidolon-bluetooth`.
- **No `bt-up.sh` of the experiment beside it.** The HAL takes one client.
- **Not Android's own Bluetooth.** For the same reason `eidolon-android-mini` tells
  Android that the phone has none (`unavailable-feature`), so its stack does not
  start with the apps.

## Sleep

- Partial sleep freezes apps, not this. Music counts as sound for
  `eidolon-power`, so the phone stays awake while it plays ([POWER.md](POWER.md)).
- For a real suspend the kernel drops all connections, by its own rule for
  adapters that cannot wake it. Headphones and keyboards connect again after the
  wake, and a keyboard does not wake the phone.

## If it behaves differently on the phone

First look: `eidolon-doctor` (row `bluetooth`), then

```
systemctl status eidolon-android-mini eidolon-bluetooth bluetooth
journalctl -b -u eidolon-bluetooth
eidolon-android-mini exec /system/bin/logcat -d -b all | grep -iE 'bluetooth|btpower|vendor.qti.bt'
dmesg | grep -iE 'btpower|hci|ttyHS'
```

| What you see | What to turn |
| --- | --- |
| `off: no [bluetooth]` | an older root: copy `profiles/soc/sm8750.toml` to `/usr/lib/eidolon/profile/soc.toml` |
| `no /dev/btpower` | the driver `btpower` of vendor_dlkm is not loaded: `dmesg` |
| Nothing after the start, then `did not start in time` | BtBridge waits for the HAL: `eidolon-android-mini exec /system/bin/service check android.hardware.bluetooth.IBluetoothHci/default`. Not found: is `vendor.bluetooth-aidl-qti` running (`getprop init.svc.vendor.bluetooth-aidl-qti`)? |
| `bridge:` lines of a Java error, class not found | the class path. `JAVA` in `eidolon-bt.py`: with the apps level up, compare with `/proc/$(pidof system_server)/environ`, which the experiment used |
| `initialized 1` or higher, "permission denied" on a node in logcat | `RC_BOOT` in `hal_bluetooth` (profile). The experiment ran the HAL as root: `eidolon-android-mini exec /vendor/bin/hw/android.hardware.bluetooth@aidl-service-qti` after `setprop ctl.stop vendor.bluetooth-aidl-qti` shows whether that is the difference |
| `initialized` other than 0, firmware in logcat | the files in Android's `/vendor/bt_firmware/image`, and `tmel_*` in `/vendor/firmware_mnt/image` (`pre-init-qcom.sh`) |
| The chip needs longer than a minute | `start_timeout` in `[bluetooth]` |
| `hci0` is there, `Opcode ... failed: -110` in `dmesg` | the chip does not answer. A new HAL: `systemctl restart eidolon-bluetooth` |
| Another address than expected | `ro.vendor.bt.boot.macaddr` in Android; the HAL takes a saved one in `/data/vendor/bluetooth` first |
| Headphones pair but there is no sink | `wpctl status`; `journalctl --user -u wireplumber`; is `50-eidolon-bluetooth.conf` read (`seat-monitoring`)? |
| Music stutters | a simpler codec, `bluez5.codecs = [ sbc ]` in `50-eidolon-bluetooth.conf`; is the CPU limited by heat (`eidolon-power status`)? |
| After a suspend the adapter is dead | `systemctl restart eidolon-bluetooth`; if that always helps, a unit after `suspend.target` can do it |
| The adapter goes when Android's apps start | Android's own stack took the chip after all: `eidolon-android-mini exec /system/bin/cmd bluetooth_manager disable`, and see who gives the feature: `eidolon-android-mini exec /system/bin/pm list features` |
| Bluetooth in the way of something else | `systemctl mask eidolon-bluetooth`, or `HALS="thermal"` in `/etc/eidolon/android.conf`: then the HAL does not start either |

A change in `BtBridge.java` needs a new `android-tools` (raise `VERSION` in
`android-tools.lock`).
