"""eidolon-sound-rest: while the screen is dark, music wakes the processor less often
(eidolon-sound-rest.service of the desktop's user, docs/SOUND.md "In the dark").

PipeWire wakes itself, every program that plays and the player in Android once for each block of
sound. How big a block is, the programs choose: 1024 or 2048 frames mostly, 47 or 23 a second. In
the dark nobody sees a picture that the sound has to fit, so this raises the smallest block that
PipeWire may use (its setting clock.min-quantum). It goes up in small steps: a program keeps a little
more than one block ready, learns of a bigger one from the block itself, and a big jump
would catch it with too little. Down it goes at once, that needs nothing from anybody.

Only for the sink "Phone" (speaker and wired headset), and not while something records, plays
elsewhere as well (the setting counts for all of PipeWire) or asks for a short delay.

$XDG_RUNTIME_DIR/eidolon-sound-rest says what it does and why, for a person.
"""
import json
import os
import select
import signal
import socket
import subprocess
import sys
import time
import tomllib
from fractions import Fraction
from pathlib import Path

SYS = Path(os.environ.get("EIDOLON_SYS", "/sys"))
PROFILE = Path(os.environ.get("EIDOLON_PROFILE", "/usr/lib/eidolon/profile"))
STATE = Path(os.environ.get("XDG_RUNTIME_DIR", "/tmp")) / "eidolon-sound-rest"
PHONE = "eidolon-phone"   # eidolon-sound.pipewire.conf
RATE = 48000
LIT = 2048                # the biggest block that PipeWire uses by itself (default.clock.max-quantum)
MOST = 8192               # and can use at all (default.clock.quantum-limit)
FIRST, STEP = 512, 256    # frames; every program has more than a step in reserve
EACH = 0.3                # s for a step: three of the biggest blocks before the last, and the answers
AFTER = float(os.environ.get("EIDOLON_SOUND_REST_AFTER", 5))   # s of a dark screen


def log(text):
    print(text, flush=True)


def block(profile=PROFILE):
    """[sound] dark_block: frames, 0 for never. The phone's own value wins over the chip's; an image from
    before this service has none."""
    for name in ("device.toml", "soc.toml"):
        try:
            value = tomllib.loads((profile / name).read_text()).get("sound", {}).get("dark_block")
        except FileNotFoundError:
            continue
        if value is not None:
            if type(value) is int and (value == 0 or LIT < value <= MOST):
                return value
            log(f"[sound] dark_block = {value!r} in {name}: 0, or frames from {LIT + 1} to {MOST}")
            return 0
    return 4096


def dark():
    """Every backlight at 0, as eidolon-power sees it: the panel is never switched off here."""
    levels = []
    for f in SYS.glob("class/backlight/*/brightness"):
        try:
            levels.append(int(f.read_text()))
        except (OSError, ValueError):
            pass
    return bool(levels) and not any(levels)


def against(nodes):
    """Why blocks have to stay as small as the programs ask for, or None. NODES: the properties of those that run."""
    if not any(p.get("node.name") == PHONE for p in nodes):
        return "nothing plays on the phone"
    for p in nodes:
        name, kind = p.get("node.name"), str(p.get("media.class") or "")
        if name == PHONE or "Audio" not in kind:
            continue
        if kind.startswith("Stream/Input"):
            # Somebody who only looks at what plays (a level meter) loses nothing.
            if str(p.get("stream.capture.sink")).lower() == "true" or str(p.get("stream.monitor")).lower() == "true":
                continue
            return f"{name} records"
        if kind.startswith("Audio/"):
            return f"{name} is in use as well"
        try:
            asked = Fraction(p["node.latency"]) * RATE
        except (KeyError, TypeError, ValueError, ZeroDivisionError):
            continue
        if asked < FIRST:
            return f"{name} asks for a short delay"
        # ALSA programs have a buffer of a fixed size, two periods at least. PipeWire cannot make it bigger.
        if str(name).startswith("alsa_playback.") and asked * 2 < TARGET:
            return f"{name} has a small buffer"
    return None


class Graph:
    """What PipeWire says of its nodes, while this is open: {id: (state, properties)}."""
    def __init__(self):
        self.nodes, self.text, self.json = {}, "", json.JSONDecoder()
        self.p = subprocess.Popen(["pw-dump", "--monitor", "--no-colors"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def fileno(self):
        return self.p.stdout.fileno()

    def hear(self):
        """False: PipeWire is gone."""
        data = os.read(self.fileno(), 1 << 20)
        self.text += data.decode(errors="replace")
        while self.text.rstrip().endswith("]"):   # else a part of it is still to come
            try:
                objects, end = self.json.raw_decode(self.text.lstrip())
            except ValueError:
                break
            self.text = self.text.lstrip()[end:]
            for o in objects:
                info = o.get("info")
                if not info:
                    self.nodes.pop(o.get("id"), None)
                elif str(o.get("type")).endswith(":Node"):
                    self.nodes[o["id"]] = (info.get("state"), info.get("props") or {})
        return bool(data)

    def running(self):
        return [props for state, props in self.nodes.values() if state == "running"]

    def close(self):
        self.p.kill()
        self.p.wait()
        self.p.stdout.close()


def setting(key, frames):   # 0: what PipeWire's configuration says
    try:
        r = subprocess.run(["pw-metadata", "-n", "settings", "0", f"clock.{key}-quantum", str(frames)],
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=5)
        return r.returncode == 0
    except subprocess.TimeoutExpired:
        return False


class Blocks:
    """The smallest block that PipeWire may use."""
    def __init__(self):
        self.now, self.at, self.said = 0, 0.0, None

    def up(self):
        """One step, if it is due."""
        if self.now >= TARGET or time.monotonic() < self.at:
            return
        if not self.now:
            setting("max", TARGET)   # a program that asks for more than it gets today has that much ready
        self.now = min(self.now + STEP, TARGET) if self.now else FIRST
        setting("min", self.now)
        self.at = time.monotonic() + EACH
        if self.now == TARGET:
            self.say(f"blocks of {TARGET} frames, {RATE / TARGET:.0f} a second")

    def down(self, why):
        was = self.now
        if was:
            self.now = 0
            setting("min", 0)
            setting("max", 0)
        self.say(f"blocks as the programs ask: {why}", was == TARGET)

    def say(self, text, loud=True):
        if text != self.said:
            self.said = text
            if loud:
                log(text)
            try:
                STATE.write_text(text + "\n")
            except OSError:
                pass

    def wait(self):
        return None if self.now >= TARGET else max(0.0, self.at - time.monotonic())


def main():
    if not TARGET:
        log("off: [sound] dark_block")
        return 0
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))   # through the finally below
    # The kernel's own events: a backlight says so when it changes.
    events = socket.socket(socket.AF_NETLINK, socket.SOCK_RAW | socket.SOCK_CLOEXEC | socket.SOCK_NONBLOCK, 15)   # NETLINK_KOBJECT_UEVENT
    events.bind((0, 1))
    blocks, graph, since, again = Blocks(), None, None, 0.0
    blocks.now = 1   # one before this may have been killed
    try:
        blocks.down("the screen is on")
        while True:
            now, wait = time.monotonic(), None
            if not dark():
                since = None
                blocks.down("the screen is on")
                if graph:
                    graph.close()
                    graph = None
            else:
                since = now if since is None else since
                due = max(since + AFTER, again)
                if graph and graph.nodes:
                    why = against(graph.running())
                    if why:
                        blocks.down(why)
                    else:
                        blocks.up()
                        wait = blocks.wait()
                elif not graph and now >= due:
                    graph = Graph()
                elif not graph:
                    wait = due - now
            ready, _, _ = select.select([events] + ([graph] if graph else []), [], [], wait)
            if events in ready:
                try:
                    while events.recv(65536):
                        pass
                except OSError:   # all read, or more came than the socket holds
                    pass
            if graph in ready and not graph.hear():
                graph.close()
                graph, again = None, time.monotonic() + 5
                blocks.now = 0   # its settings went with it
                blocks.say("PipeWire is gone")
    finally:
        blocks.down("the service has stopped")
        if graph:
            graph.close()


TARGET = block()
if __name__ == "__main__":
    sys.exit(main())
