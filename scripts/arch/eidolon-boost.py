#!/usr/bin/env python3
"""Input boost: hold a GPU and CPU clock floor while anyone touches the phone or presses a button.

The governors raise the clocks only after frames have been dropped. Sources: every evdev
device with keys, and datagrams on /run/eidolon-boost.sock holding "MILLISECONDS" (touch-shell
grabs the touchscreen, so it has to tell). Every floor expires by itself.

It also tells the panel how rarely it may refresh a picture that stands still, if the
device profile asks for it ([panel.rate], docs/POWER.md).
"""
import glob, os, select, signal, socket, struct, sys, time, tomllib

KGSL = "/sys/class/kgsl/kgsl-3d0"
CPUFREQ = "/sys/devices/system/cpu/cpufreq"
SOCK = "/run/eidolon-boost.sock"
PROFILE = "/usr/lib/eidolon/profile/device.toml"
CPU_SHARE = 0.35  # of each cluster's top: enough for the drawer and window animations (measured)
FLOOR_MHZ = 607
AFTER = 1.5      # after a lift or a key: flings, animations and app launches still draw
HELD = 30.0      # a finger that stays; bounds a lost release
SETTLE = 0.5     # after the same, for the panel: its driver acts on the next frame, so
                 # while flings and animations still bring some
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


class Cpu:
    def __init__(self, root=CPUFREQ):
        self.policies = sorted(glob.glob(root + "/policy*"))
        self.on = None

    def set(self, on):
        if on == self.on:
            return
        self.on = on
        for p in self.policies:  # a thermal cap on scaling_max_freq wins in the kernel
            khz = int(read(p + "/cpuinfo_min_freq"))
            if on:
                khz = max(khz, int(int(read(p + "/cpuinfo_max_freq")) * CPU_SHARE))
            with open(p + "/scaling_min_freq", "w") as f:
                f.write(str(khz))


class Panel:
    """The lowest rate the panel may fall to by itself; frames that come faster are shown as they come."""

    def __init__(self, file, idle, busy):
        self.file, self.idle, self.busy = file, idle, busy
        self.on = None

    def set(self, on):
        if on == self.on:
            return
        self.on = on
        hz = str(self.busy if on else self.idle)
        try:  # the driver resets it when the panel starts, so what it says counts
            if read(self.file).strip() != hz:
                with open(self.file, "w") as f:
                    f.write(hz)
        except OSError as e:  # the clocks matter more
            print(f"panel rate: {e}", file=sys.stderr, flush=True)


def panel(path=PROFILE):
    """From the profile; None if it does not ask for it, or for a rate the panel's modes do not have."""
    try:
        with open(path, "rb") as f:
            rate = tomllib.load(f).get("panel", {}).get("rate", {})
        if rate.get("lower_when_idle") != "on":
            return None
        for hz in (rate["idle"], rate["busy"]):
            if hz not in rate["values"]:
                raise ValueError(f"{hz} is not one of {rate['values']}")
        return Panel(rate["file"], rate["idle"], rate["busy"])
    except (OSError, KeyError, TypeError, ValueError) as e:
        print(f"panel rate stays: {e!r}", file=sys.stderr, flush=True)
        return None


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
    screen = panel()
    if sys.argv[1:] == ["off"]:  # the unit, after a crash
        if screen:
            screen.set(True)
        Cpu().set(False)
        return Gpu().set(False)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    gpu, cpu = Gpu(), Cpu()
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
            cpu.set(until > now)
            wait = min(until - now, 1) if until > now else None
            if screen:
                moving = until - now - (AFTER - SETTLE)
                screen.set(moving > 0)
                if moving > 0:
                    wait = min(wait, moving)
            # while boosted, look again soon: the thermal cap may move
            ready, _, _ = select.select([sock, *devices], [], [], wait)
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
        if screen:
            screen.set(True)
        gpu.set(False)
        cpu.set(False)


if __name__ == "__main__":
    main()
