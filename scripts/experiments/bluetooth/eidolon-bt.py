#!/usr/bin/env python3
"""eidolon-bt: give BlueZ an HCI device backed by the vendor HAL in the small Android.
Experiment: needs the HAL prepared by trace.sh (firmware, patched library, folders)."""
import fcntl, os, pty, struct, subprocess, sys, termios, threading, tty

JAVA = ('export $(tr "\\000" "\\n" < /proc/$(pidof system_server)/environ | grep -E "^(ANDROID_[A-Z0-9_]*|'
        'BOOTCLASSPATH|DEX2OATBOOTCLASSPATH)="); CLASSPATH=/data/local/tmp/btbridge.jar exec app_process / BtBridge')
EXEC = ["nsenter", "-t", "1", "-a", "env", "PATH=/system/bin:/usr/bin", "/usr/lib/eidolon/eidolon-android-mini", "exec"]

bridge = subprocess.Popen(EXEC + ["/system/bin/sh", "-c", JAVA], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, bufsize=0)
for line in bridge.stderr:
    print("bridge:", line.decode(errors="replace").strip(), flush=True)
    if line.startswith(b"initialized"):
        break
if not line.startswith(b"initialized 0"):
    sys.exit("eidolon-bt: the chip did not initialize")
threading.Thread(target=lambda: [print("bridge:", x.decode(errors="replace").strip(), flush=True) for x in bridge.stderr],
                 daemon=True).start()

master, slave = pty.openpty()
tty.setraw(slave)
fcntl.ioctl(slave, termios.TIOCSETD, struct.pack("i", 15))  # N_HCI
fcntl.ioctl(slave, 0x400455C8, 0)  # HCIUARTSETPROTO, H4
print("eidolon-bt: hci device up", flush=True)


def down():
    while data := os.read(master, 4096):
        bridge.stdin.write(data)


threading.Thread(target=down, daemon=True).start()
while data := bridge.stdout.read(4096):
    while data:
        data = data[os.write(master, data):]
sys.exit("eidolon-bt: the bridge ended")
