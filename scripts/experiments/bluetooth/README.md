# Bluetooth through the vendor HAL (experiment)

Now a package that starts by itself: `packages/eidolon-bluetooth`,
[docs/BLUETOOTH.md](../../../docs/BLUETOOTH.md). This is the version that was seen
working on the phone, to compare with. Do not run both.

Worked on a OnePlus 13 on 2026-12-24: BlueZ powers `hci0` on and a scan finds
devices. Pairing, audio and a restart of the phone are not checked.

The HAL in the small Android loads the chip; `BtBridge` passes HCI packets
between it and `eidolon-bt.py`, which gives BlueZ an H4 device on a pty (the
kernel has no `hci_vhci`).

1. `eidolon-android` 19 or newer starts the HALs, gives them the firmware
   and patches the panic call; `eidolon-power` keeps Android while the bridge
   runs.
2. Build `BtBridge.java` against `stubs/` (`javac --release 17`, then `d8
   --min-api 34`; only the `BtBridge*.class` files), put it in
   `/tmp/btbridge.jar`, `eidolon-bt.py` in `/usr/local/lib/`.
3. Run `bt-up.sh` on the phone as root.

`nopanic.py` is not optional: the vendor library panics the kernel on a failed
start (the phone rebooted this way). It patches that call out of a copy.
