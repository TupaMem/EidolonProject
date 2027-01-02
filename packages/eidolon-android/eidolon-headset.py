"""eidolon-headset: Arch's sound in a wired headset (eidolon-headset.service, docs/SOUND.md).

The kernel says on the sound card's input device what is in the headset jack. Android's framework
would tell its sound server, which then moves sound and microphone there; it does not run here, so
this does. The telling is Headset of eidolon-apps.jar, in the small Android, and it is there only
while something is plugged in: its end takes the headset away again.

/run/eidolon-headset/jack holds the same for others (eidolon-call-audio.py): "headset" (with a
microphone), "headphones", or nothing. No file: nobody looks after the jack.
"""
import fcntl
import os
import select
import signal
import struct
import subprocess
import sys
import time
from pathlib import Path

MINI = os.environ.get("EIDOLON_ANDROID_MINI", "/usr/lib/eidolon/eidolon-android-mini")
STATE = Path(os.environ.get("EIDOLON_HEADSET", "/run/eidolon-headset/jack"))
SYS = Path(os.environ.get("EIDOLON_SYS", "/sys"))
DEV = Path(os.environ.get("EIDOLON_DEV", "/dev"))
JACK_WAIT = float(os.environ.get("EIDOLON_JACK_WAIT", 60))   # s for the sound card to show up

# linux/input-event-codes.h
EV_SW = 5
SW_HEADPHONE_INSERT, SW_MICROPHONE_INSERT = 2, 4
EVENT = struct.Struct("@llHHi")
EVIOCGSW = 0x8001451B   # one byte of switches


def log(text):
    print(text, flush=True)


def jacks():
    """The open input devices with a switch for headphones, {fd: switches}. On this chip the buttons
    of a headset are another device ("Button Jack"), so nothing is read but what is plugged."""
    found = {}
    for node in sorted((SYS / "class/input").glob("event*")):
        try:
            if not int((node / "device/capabilities/sw").read_text().split()[-1], 16) >> SW_HEADPHONE_INSERT & 1:
                continue
            fd = os.open(DEV / "input" / node.name, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        except (OSError, ValueError, IndexError) as e:
            if not isinstance(e, (FileNotFoundError, IndexError)):
                log(f"{node.name}: {e}")
            continue
        found[fd] = 0
        try:
            found[fd] = fcntl.ioctl(fd, EVIOCGSW, b"\0")[0]
        except OSError as e:
            log(f"{node.name}: {e}")
    return found


def switches(fd, now):
    """The device's switches after what it has to say. OSError: it is gone."""
    while True:
        try:
            data = os.read(fd, EVENT.size * 32)
        except BlockingIOError:
            return now
        if not data:
            raise OSError("end of file")
        for *_, kind, code, value in EVENT.iter_unpack(data[:len(data) // EVENT.size * EVENT.size]):
            if kind == EV_SW and code in (SW_HEADPHONE_INSERT, SW_MICROPHONE_INSERT):
                now = now & ~(1 << code) | bool(value) << code


def plugged(all_switches):
    for bits in all_switches:
        if bits >> SW_HEADPHONE_INSERT & 1:
            return "headset" if bits >> SW_MICROPHONE_INSERT & 1 else "headphones"
    return ""


def publish(what):
    part = STATE.with_suffix(".part")
    part.write_text(what and what + "\n")
    part.replace(STATE)


class Android:
    """The one that tells Android's sound server, while there is something to tell."""
    def __init__(self):
        self.p, self.fails, self.again = None, 0, None   # AGAIN: when to try once more

    def tell(self, what):
        if self.p is None:
            if not what or self.again and time.monotonic() < self.again:
                return
            self.again = None
            self.p = subprocess.Popen([MINI, "java", "Headset"], stdin=subprocess.PIPE, stdout=subprocess.PIPE, bufsize=0)
        try:
            if what:
                self.p.stdin.write(what.encode() + b"\n")
                return
        except OSError:
            return   # it ended: hear() finds out
        self.close()

    def hear(self):
        """False: it ended by itself, the sound server with it or no Android there."""
        data = os.read(self.p.stdout.fileno(), 4096)
        for line in data.decode(errors="replace").splitlines():
            log(f"Android: {line}")
            if line == "ok":
                self.fails = 0
        if data:
            return True
        self.close()
        self.fails += 1
        self.again = time.monotonic() + min(2 ** self.fails, 60)
        return False

    def close(self):
        """The end of its input takes the headset away from Android."""
        if self.p is None:
            return
        self.p.stdin.close()
        try:
            self.p.wait(10)
        except subprocess.TimeoutExpired:
            log("it does not end")
            subprocess.run(["pkill", "-f", "^app_process / Headset"], check=False)   # not in our cgroup
            self.p.kill()
            self.p.wait()
        self.p.stdout.close()
        self.p, self.again = None, None

    def timeout(self):
        return None if self.again is None else max(0, self.again - time.monotonic())


def main():
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))   # through the finally below
    end = time.monotonic() + JACK_WAIT
    while not (found := jacks()):
        if time.monotonic() >= end:
            log("this phone's sound card has no headset jack")
            return 0
        time.sleep(3)
    android, now = Android(), None
    try:
        while True:
            new = plugged(found.values())
            if new != now:
                log(f"plugged in: {new or 'nothing'}")
                now = new
                publish(now)
                android.again = None
                android.tell(now)
            elif android.p is None:
                android.tell(now)
            watched = [*found, *([android.p.stdout] if android.p else [])]
            for ready in select.select(watched, [], [], android.timeout())[0]:
                if ready in found:
                    found[ready] = switches(ready, found[ready])
                elif not android.hear():
                    log(f"the telling ended, again in {android.timeout():.0f} s")
    except OSError as e:   # the sound card went with its DSP: systemd starts this again, and it waits for the new one
        log(f"the headset jack: {e.strerror or e}")
        return 1
    finally:
        android.close()
        STATE.unlink(missing_ok=True)


if __name__ == "__main__":
    sys.exit(main())
