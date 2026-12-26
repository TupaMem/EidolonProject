"""eidolon-bt: the phone's Bluetooth chip for BlueZ (eidolon-bluetooth.service, docs/BLUETOOTH.md).

The vendor's HAL in the small Android runs the chip, BtBridge in there makes an H4
stream of it, and this gives the stream to the kernel as a serial Bluetooth
adapter on a pty: the stock kernel has hci_uart, but no hci_vhci.

It ends when any part of the chain does, and systemd starts it again. What it needs
to know of the chip is [bluetooth] of the profile (profiles/soc, profiles/device).
"""
import fcntl
import os
import pty
import signal
import socket
import struct
import subprocess
import sys
import termios
import threading
import time
import tomllib
import tty

PROFILE = "/usr/lib/eidolon/profile"
MINI = "/usr/lib/eidolon/eidolon-android-mini"
DRIVERS = "/sys/bus/platform/drivers"
AID_BLUETOOTH = 1002          # Android's group, which the HAL runs in
N_HCI = 15                    # the kernel's line discipline for Bluetooth on a serial port
HCIUARTSETPROTO = 0x400455C8
H4 = 0
# app_process outside of Android's zygote: init's own ANDROID_* and class paths. No
# system_server to take them from, it comes and goes with the apps.
JAVA = r"""export PATH=/system/bin
export $(tr '\000' '\n' < /proc/$(pidof -s servicemanager)/environ | grep -E '^ANDROID_[A-Z0-9_]*=')
/apex/com.android.sdkext/bin/derive_classpath /data/local/tmp/classpath || exit 1
while read -r _ name value; do export "$name=$value"; done < /data/local/tmp/classpath
CLASSPATH=/data/local/tmp/eidolon-apps.jar exec app_process / BtBridge"""


def log(text):
    print(text, flush=True)


def settings():
    """[bluetooth]: the phone's own profile over the chip's."""
    found = {}
    for name in ("soc.toml", "device.toml"):
        try:
            with open(f"{PROFILE}/{name}", "rb") as f:
                found.update(tomllib.load(f).get("bluetooth", {}))
        except FileNotFoundError:
            pass
    return found


def android(*command, **more):
    return subprocess.run([MINI, "keep", *command], stdin=subprocess.DEVNULL, timeout=30, check=False, **more)


def notify(text):
    """systemd's sd_notify."""
    path = os.environ.get("NOTIFY_SOCKET")
    if path:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
            s.sendto(text.encode(), "\0" + path[1:] if path[0] == "@" else path)


def open_uart(chip):
    # A serial bus that stayed unbound at boot (2026-12-26) is bound here, and
    # its late port gets the group that the container gave only to nodes it found.
    nodes = chip.get("nodes", ())
    if "bind" in chip and not all(map(os.path.exists, nodes)):
        driver, device = chip["bind"]
        log(f"binding {driver} to {device}")
        try:
            with open(f"{DRIVERS}/{driver}/bind", "w") as f:
                f.write(device)
        except OSError as e:
            log(f"not bound: {e}")
        for _ in range(50):
            if all(map(os.path.exists, nodes)):
                break
            time.sleep(0.1)
    for node in nodes:
        if not os.path.exists(node):
            sys.exit(f"no {node}: the chip's driver is not loaded")
        if os.stat(node).st_gid != AID_BLUETOOTH:
            try:
                os.chown(node, 0, AID_BLUETOOTH)
                os.chmod(node, 0o660)
            except OSError as e:
                log(f"{node} stays as it is: {e}")


def attach():
    """The kernel's adapter: (our end, the kernel's end) of a pty."""
    ours, theirs = pty.openpty()
    tty.setraw(theirs)
    fcntl.ioctl(theirs, termios.TIOCSETD, struct.pack("i", N_HCI))
    fcntl.ioctl(theirs, HCIUARTSETPROTO, H4)
    return ours, theirs


def write_all(fd, data):
    while data:
        data = data[os.write(fd, data):]


class Bridge:
    def __init__(self):
        self.over = threading.Event()   # a part of the chain ended, or systemd stops us
        self.why = ""
        self.initialized = threading.Event()
        self.good = False
        self.p = subprocess.Popen([MINI, "keep", "/system/bin/sh", "-c", JAVA], stdin=subprocess.PIPE,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)
        threading.Thread(target=self.messages, daemon=True).start()

    def end(self, why):
        self.why = self.why or why
        self.over.set()
        self.initialized.set()

    def messages(self):
        for line in self.p.stderr:
            line = line.decode(errors="replace").strip()
            log(f"bridge: {line}")
            if line.startswith("initialized"):
                self.good = line == "initialized 0"
                self.initialized.set()
        self.end("the bridge to the HAL ended")

    def pump(self, source, target, why):
        try:
            while data := os.read(source, 4096):
                write_all(target, data)
        except OSError as e:
            why = f"{why} ({e.strerror})"
        self.end(why)

    def run(self, ours):
        for args in ((ours, self.p.stdin.fileno(), "the kernel let go of the adapter"),
                     (self.p.stdout.fileno(), ours, "the bridge to the HAL ended")):
            threading.Thread(target=self.pump, args=args, daemon=True).start()

    def close(self):
        """End of input: the HAL turns the chip off, the bridge ends."""
        try:
            self.p.stdin.close()
        except OSError:
            pass
        try:
            self.p.wait(5)
        except subprocess.TimeoutExpired:
            log("the bridge does not end")   # ExecStopPost ends it


def main():
    chip = settings()
    if chip.get("backend") != "hal":
        sys.exit(f"off: no [bluetooth] with backend = \"hal\" in {PROFILE}/soc.toml (a root from before 2026-12-25?)")
    for name in chip.get("modules", ()):
        subprocess.run(["modprobe", name], check=False)   # it says itself what is wrong
    open_uart(chip)

    bridge = Bridge()
    signal.signal(signal.SIGTERM, lambda *_: bridge.end("stopped"))
    # The chip first and the kernel's adapter after it: the kernel gives the
    # first command two seconds, loading the firmware takes longer.
    if not bridge.initialized.wait(chip.get("start_timeout", 60)):
        bridge.end("the chip did not start in time")
    if bridge.over.is_set() or not bridge.good:
        bridge.close()
        if bridge.why == "stopped":
            return
        # A HAL that is stuck, or has a client that died, is new after this.
        if chip.get("service"):
            android("/system/bin/setprop", "ctl.restart", chip["service"])
        sys.exit(bridge.why or "the chip did not start")
    ours, theirs = attach()
    bridge.run(ours)
    log("the adapter is there")
    notify("READY=1")
    bridge.over.wait()
    os.close(theirs)   # the kernel says goodbye to the chip, so this comes first
    bridge.close()
    if bridge.why != "stopped":
        sys.exit(bridge.why)


if __name__ == "__main__":
    main()
