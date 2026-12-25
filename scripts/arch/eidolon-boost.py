#!/usr/bin/env python3
"""Input boost: hold a GPU clock floor while anyone touches the phone or presses a button.

The GPU governor raises the clock only after frames have been dropped. Sources: every evdev
device with keys, and datagrams on /run/eidolon-boost.sock holding "MILLISECONDS" (touch-shell
grabs the touchscreen, so it has to tell). Every floor expires by itself.
"""
import glob, os, select, signal, socket, struct, sys, time

KGSL = "/sys/class/kgsl/kgsl-3d0"
SOCK = "/run/eidolon-boost.sock"
FLOOR_MHZ = 607
AFTER = 1.0      # after a lift or a key: flings and animations still draw
HELD = 30.0      # a finger that stays; bounds a lost release
EVENT = struct.Struct("qqHHi")
EV_KEY, BTN_TOUCH = 1, 330


def read(path):
    with open(path) as f:
        return f.read()


class Gpu:
    def __init__(self, root=KGSL):
        self.root = root
        self.table = [int(v) for v in read(root + "/freq_table_mhz").split()]  # fastest first
        self.written = None

    def set(self, on):
        mhz = self.table[-1]
        if on:  # never above the thermal cap (eidolon-power moves max_pwrlevel)
            cap = self.table[int(read(self.root + "/max_pwrlevel"))]
            mhz = max(mhz, min(cap, max((f for f in self.table if f <= FLOOR_MHZ), default=mhz)))
        if mhz != self.written:
            with open(self.root + "/min_clock_mhz", "w") as f:
                f.write(str(mhz))
            self.written = mhz


def on_events(data, deadlines, source, now):
    for _, _, kind, code, value in EVENT.iter_unpack(data):
        if kind == EV_KEY:
            deadlines[source] = now + (HELD if code == BTN_TOUCH and value else AFTER)


def on_hint(data, deadlines, now):
    try:
        ms = int(data)
    except ValueError:
        return
    deadlines["hint"] = now + min(max(ms, 0) / 1000, HELD)


def has_keys(path):
    try:
        caps = read(f"/sys/class/input/{os.path.basename(path)}/device/capabilities/key")
    except OSError:
        return False
    return caps.strip() != "0"


def main():
    if sys.argv[1:] == ["off"]:  # the unit, after a crash
        return Gpu().set(False)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    gpu = Gpu()
    sock = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
    if os.path.exists(SOCK):
        os.unlink(SOCK)
    sock.bind(SOCK)
    os.chmod(SOCK, 0o660)
    try:
        import grp
        os.chown(SOCK, 0, grp.getgrnam("video").gr_gid)
    except (KeyError, PermissionError):
        pass
    devices, deadlines, scanned = {}, {}, -10.0
    try:
        while True:
            now = time.monotonic()
            if now - scanned > 5:
                scanned = now
                for path in glob.glob("/dev/input/event*"):
                    if path not in devices.values() and has_keys(path):
                        try:
                            devices[os.open(path, os.O_RDONLY | os.O_NONBLOCK)] = path
                        except OSError:
                            pass
            until = max(deadlines.values(), default=0)
            gpu.set(until > now)
            # while boosted, look again soon: the thermal cap may move
            ready, _, _ = select.select([sock, *devices], [], [], min(until - now, 1) if until > now else None)
            now = time.monotonic()
            for r in ready:
                if r is sock:
                    on_hint(sock.recv(32), deadlines, now)
                    continue
                try:
                    on_events(os.read(r, EVENT.size * 64), deadlines, devices[r], now)
                except OSError:  # unplugged
                    deadlines.pop(devices.pop(r), None)
                    os.close(r)
    finally:
        gpu.set(False)


if __name__ == "__main__":
    main()
