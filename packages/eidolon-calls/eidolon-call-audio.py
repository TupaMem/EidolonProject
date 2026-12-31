"""eidolon-call-audio: the sound of phone calls (user service eidolon-call-audio, docs/CALLS.md).

The modem and the sound DSP carry the voice between them; Android's sound server only starts and
routes it. This follows ModemManager's calls, opens the socket behind which CallAudio in the small
Android makes those calls to the sound server, and closes it when the last call is over.

For programs with a call on the screen it is what callaudiod was (org.mobian_project.CallAudio:
GNOME Calls' buttons for the loudspeaker and the microphone), and next to it, on the same object:

    org.eidolon.CallAudio1   SetRoute(s)     one of Routes: speaker, and headset or earpiece
                             SetVolume(s)    1 to VolumeSteps, "up" or "down"
                             Route, Routes, Volume, VolumeSteps, Error

$XDG_RUNTIME_DIR/eidolon-call.json is there while a call has the sound, with the same values, for
shells and scripts that would rather look at a file.
"""
import fcntl
import json
import os
import signal
import socket
import struct
import sys
import tomllib
from pathlib import Path

PROFILE = Path(os.environ.get("EIDOLON_PROFILE", "/usr/lib/eidolon/profile"))
SOCKET = os.environ.get("EIDOLON_CALL_SOCKET", "/run/eidolon-call-audio.sock")
RUNTIME = Path(os.environ.get("XDG_RUNTIME_DIR", f"/run/user/{os.getuid()}"))
STATE = Path(os.environ.get("XDG_STATE_HOME") or Path.home() / ".local/state") / "eidolon/call-volume.json"
SYS = Path(os.environ.get("EIDOLON_SYS", "/sys"))
DEV = Path(os.environ.get("EIDOLON_DEV", "/dev"))
PROC = Path(os.environ.get("EIDOLON_PROC", "/proc"))

# MMCallState: dialling, ringing at the other end, talking, held. The network's own tones are
# sound of the call too, so it starts with the dialling.
SOUNDING = {1, 2, 4, 5}
OVER = 7

# linux/input-event-codes.h
EV_SYN, EV_SW = 0, 5
SW_HEADPHONE_INSERT, SW_MICROPHONE_INSERT = 2, 4
EVENT = struct.Struct("@llHHi")
EVIOCGSW = 0x8001451B   # one byte of switches


def log(text):
    print(text, flush=True)


def settings():
    """[calls]: the phone's own profile over the chip's."""
    found = {}
    for name in ("soc.toml", "device.toml"):
        try:
            with open(PROFILE / name, "rb") as f:
                found.update(tomllib.load(f).get("calls", {}))
        except FileNotFoundError:
            pass
    return found


class Headsets:
    """What is plugged in. The switches of the sound card's jack are open only during a call: they
    also report the buttons of a headset, which would wake a sleeping phone for nobody."""
    def __init__(self, usb, changed, watch, unwatch):
        self.usb, self.changed, self.watch, self.unwatch = usb, changed, watch, unwatch
        self.jacks = {}   # fd: [bits, watch]

    def open(self):
        for node in sorted((SYS / "class/input").glob("event*")):
            try:
                bits = int((node / "device/capabilities/sw").read_text().split()[-1], 16)
                if not bits >> SW_HEADPHONE_INSERT & 1:
                    continue
                fd = os.open(DEV / "input" / node.name, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            except (OSError, ValueError, IndexError) as e:
                if not isinstance(e, (FileNotFoundError, IndexError)):
                    log(f"{node.name}: {e}")
                continue
            now = 0
            try:
                now = fcntl.ioctl(fd, EVIOCGSW, b"\0")[0]
            except OSError as e:
                log(f"{node.name}: {e}")
            self.jacks[fd] = [now, self.watch(fd, self.read)]

    def close(self):
        for fd, (_, w) in self.jacks.items():
            self.unwatch(w)
            os.close(fd)
        self.jacks.clear()

    def read(self, fd):
        """False: the device is gone, and its watch with it."""
        jack, said, there = self.jacks[fd], False, True
        while there:
            try:
                data = os.read(fd, EVENT.size * 32)
            except BlockingIOError:
                break
            except OSError:
                data = b""
            if not data:
                del self.jacks[fd]
                os.close(fd)
                said, there = True, False
            for *_, kind, code, value in EVENT.iter_unpack(data[:len(data) // EVENT.size * EVENT.size]):
                if kind == EV_SW and code in (SW_HEADPHONE_INSERT, SW_MICROPHONE_INSERT):
                    jack[0] = jack[0] & ~(1 << code) | bool(value) << code
                    said = True
        if said:
            self.changed()
        return there

    def now(self):
        """The route of what is plugged in, or None."""
        for bits, _ in self.jacks.values():
            if bits >> SW_HEADPHONE_INSERT & 1:
                return "headset" if bits >> SW_MICROPHONE_INSERT & 1 else "headphones"
        if self.usb:
            for card in sorted((PROC / "asound").glob("card[0-9]*")):
                # Only with a microphone: without one it is a DAC or a dock.
                if (card / "usbid").exists() and any(card.glob("pcm*p")) and any(card.glob("pcm*c")):
                    return f"usb:{card.name[4:]}"
        return None


class CallAudio:
    """What the sound of the calls should be, and the one connection that makes it so.

    BRIDGE has open(), close() and send(line); it tells hear(line) and lost(why). CHANGED is
    called after anything in public() is another one, LATER(seconds, function) runs a function once."""
    def __init__(self, conf, bridge, headsets, changed, later):
        self.vsid = int(conf.get("vsid", 0x11C05000))
        self.bridge, self.headsets, self.changed, self.later = bridge, headsets, changed, later
        self.calls = {}           # object path: MMCallState
        self.on = False           # a call sounds
        self.connected = self.ready = self.started = False
        self.waiting = []         # [line, function to call with None or what went wrong]
        self.fails = 0
        self.speaker = self.muted = False
        self.plugged = None
        self.steps, self.first = 0, 0
        self.error = ""
        try:
            self.levels = {k: int(v) for k, v in json.loads(STATE.read_text()).items()}
        except (OSError, ValueError, AttributeError):
            self.levels = {}

    # What others may see and ask for

    def route(self):
        return "speaker" if self.speaker else self.plugged or "earpiece"

    def kind(self):
        """Headsets of every sort share a level and a name."""
        return self.route() if self.route() in ("speaker", "earpiece") else "headset"

    def level(self):
        if not self.steps:
            return 0
        return min(max(self.levels.get(self.kind(), self.first), 1), self.steps)

    def public(self):
        return {"route": self.kind(), "routes": ["headset" if self.plugged else "earpiece", "speaker"],
                "volume": self.level(), "steps": self.steps, "muted": self.muted, "error": self.error}

    def set_speaker(self, on, done):
        if on == self.speaker:
            return done(None)
        self.speaker = on
        self.reroute(done)

    def set_route(self, name, done):
        if name not in self.public()["routes"]:
            return done(f"no {name} now")
        self.set_speaker(name == "speaker", done)

    def set_muted(self, on, done):
        self.muted = on
        self.changed()
        self.ask("mute on" if on else "mute off", done)

    def set_volume(self, text, done):
        if not self.steps:
            return done("no call")
        now = self.level()
        try:
            want = now + 1 if text == "up" else now - 1 if text == "down" else int(text)
        except ValueError:
            return done(f"no volume {text}")
        want = min(max(want, 1), self.steps)
        if want == now:
            return done(None)
        self.levels[self.kind()] = want
        self.changed()
        self.ask(f"volume {want}", done)

    def save(self):
        try:
            STATE.parent.mkdir(parents=True, exist_ok=True)
            STATE.write_text(json.dumps(self.levels) + "\n")
        except OSError as e:
            log(f"the volume is not kept: {e}")

    # The calls

    def call(self, path, state):
        """One call of the modem is in STATE now (None: it is gone)."""
        if state is None or state == OVER:
            self.calls.pop(path, None)
        else:
            self.calls[path] = state
        self.follow()

    def forget(self):
        self.calls.clear()
        self.follow()

    def follow(self):
        on = any(s in SOUNDING for s in self.calls.values())
        # Already while it rings: Android's Java takes a moment to start.
        if self.calls and not self.connected:
            self.connect()
        if on and not self.on:
            self.on = True
            self.headsets.open()
            self.plugged = self.headsets.now()
            log(f"a call, on {self.route()}")
            self.changed()
            self.start()
        elif self.on and not on:
            self.on = False
            log("the call is over")
            self.headsets.close()
            self.save()
            self.ask("stop", lambda _: None)
            # The next call starts as a call does: at the ear, with the microphone on.
            self.started = self.speaker = self.muted = False
            self.plugged = None
            self.changed()
        if not self.calls:
            self.disconnect()

    def jack(self):
        """Something was plugged in or out: it takes the call, as on Android."""
        new = self.headsets.now()
        if not self.on or new == self.plugged:
            return
        old, self.plugged = self.plugged, new
        log(f"plugged in: {new or 'nothing'}")
        if new:
            self.speaker = False
        self.reroute(lambda _: None)
        if old and not new:
            self.ask("unplug", lambda _: None)

    # The bridge

    def connect(self):
        self.connected = True
        self.ready = self.started = False
        self.bridge.open()

    def disconnect(self):
        if self.connected:
            self.connected = self.ready = self.started = False
            self.fails = 0
            self.bridge.close()   # what was sent is still heard, and the end is a stop
            self.answer_all("the call is over")

    def start(self):
        if self.on and self.ready and not self.started:
            self.started = True
            self.ask(f"start {self.vsid:#x} {self.route()} {self.level()}", lambda _: None)
            if self.muted:
                self.ask("mute on", lambda _: None)

    def reroute(self, done):
        self.changed()
        self.ask(f"route {self.route()} {self.level()}", done)

    def ask(self, line, done):
        """Before the start there is nothing to change yet: the start has it all."""
        if not self.started:
            return done(None)
        self.waiting.append([line, done])
        self.bridge.send(line)

    def answer_all(self, why):
        waiting, self.waiting = self.waiting, []
        for _, done in waiting:
            done(why)

    def hear(self, line):
        word, _, rest = line.partition(" ")
        if not self.ready:
            numbers = rest.split()
            if word != "ready" or len(numbers) != 2:
                return self.lost(rest or line or "no answer")
            self.steps, self.first = map(int, numbers)
            self.ready = True
            self.changed()
            self.start()
            return
        if not self.waiting:
            return log(f"not asked for: {line}")
        asked, done = self.waiting.pop(0)
        wrong = rest if word != "ok" or rest else ""
        log(f"{asked}: {line}")
        if asked.startswith("start "):
            self.error = wrong
            if word == "ok":
                self.fails = 0
            self.changed()
        done(None if word == "ok" else wrong)

    def lost(self, why):
        """The sound server or Android ended, or never was there. A call is worth trying on."""
        if not self.connected:
            return
        self.connected = self.ready = self.started = False
        self.bridge.close()
        self.answer_all(why)
        if self.calls:
            self.fails += 1
            log(f"no sound for the call: {why}")
            self.error = why
            self.changed()
            self.later(min(self.fails, 5), self.again)

    def again(self):
        if self.calls and not self.connected:
            self.connect()


def show(audio):
    """The file for shells: there while a call sounds, never half written."""
    path = RUNTIME / "eidolon-call.json"
    try:
        if not audio.on:
            path.unlink(missing_ok=True)
            return
        part = path.with_suffix(".part")
        part.write_text(json.dumps(audio.public()) + "\n")
        part.replace(path)
    except OSError as e:
        log(f"{path}: {e}")


INTERFACES = """<node>
  <interface name="org.mobian_project.CallAudio">
    <method name="SelectMode"><arg direction="in" name="mode" type="u"/><arg direction="out" name="success" type="b"/></method>
    <method name="EnableSpeaker"><arg direction="in" name="enable" type="b"/><arg direction="out" name="success" type="b"/></method>
    <method name="MuteMic"><arg direction="in" name="mute" type="b"/><arg direction="out" name="success" type="b"/></method>
    <property name="AudioMode" type="u" access="read"/>
    <property name="SpeakerState" type="u" access="read"/>
    <property name="MicState" type="u" access="read"/>
  </interface>
  <interface name="org.eidolon.CallAudio1">
    <method name="SetRoute"><arg direction="in" name="route" type="s"/></method>
    <method name="SetVolume"><arg direction="in" name="volume" type="s"/></method>
    <property name="Route" type="s" access="read"/>
    <property name="Routes" type="as" access="read"/>
    <property name="Volume" type="u" access="read"/>
    <property name="VolumeSteps" type="u" access="read"/>
    <property name="Error" type="s" access="read"/>
  </interface>
</node>"""


def main():
    import gi
    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib

    NAME, PATH = "org.mobian_project.CallAudio", "/org/mobian_project/CallAudio"
    MM = "org.freedesktop.ModemManager1"
    loop = GLib.MainLoop()
    system = Gio.bus_get_sync(Gio.BusType.SYSTEM)
    session = Gio.bus_get_sync(Gio.BusType.SESSION)

    class Bridge:
        """Lines to and from the socket. Its other end starts Android's Java, one for a connection."""
        def __init__(self):
            self.sock, self.watch, self.buffer = None, 0, b""

        def open(self):
            self.buffer = b""
            try:
                self.sock = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM | socket.SOCK_CLOEXEC)
                self.sock.connect(SOCKET)
                self.sock.setblocking(False)
            except OSError as e:
                why = f"{SOCKET}: {e.strerror}"
                # Not from in here: whoever opens it is not done yet.
                GLib.idle_add(lambda: audio.lost(why) and False)
                return
            self.watch = GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, self.sock.fileno(), GLib.IOCondition.IN | GLib.IOCondition.HUP, self.read)

        def close(self):
            if self.watch:
                GLib.source_remove(self.watch)
            if self.sock:
                self.sock.close()
            self.sock, self.watch = None, 0

        def send(self, line):
            try:
                self.sock.sendall(line.encode() + b"\n")
            except OSError as e:
                why = str(e.strerror)
                GLib.idle_add(lambda: audio.lost(why) and False)

        def read(self, *_):
            mine = self.sock
            try:
                data = mine.recv(4096)
            except BlockingIOError:
                return True
            except OSError:
                data = b""
            if not data:
                audio.lost("Android's side ended (journalctl -u 'eidolon-call-audio@*')")
                return False
            self.buffer += data
            while b"\n" in self.buffer and self.sock is mine:
                line, _, self.buffer = self.buffer.partition(b"\n")
                audio.hear(line.decode(errors="replace").strip())
            return self.sock is mine

    def properties():
        p = audio.public()
        return {"org.mobian_project.CallAudio": {
                    "AudioMode": GLib.Variant("u", audio.on), "SpeakerState": GLib.Variant("u", audio.speaker),
                    "MicState": GLib.Variant("u", not audio.muted)},
                "org.eidolon.CallAudio1": {
                    "Route": GLib.Variant("s", p["route"]), "Routes": GLib.Variant("as", p["routes"]),
                    "Volume": GLib.Variant("u", p["volume"]), "VolumeSteps": GLib.Variant("u", p["steps"]),
                    "Error": GLib.Variant("s", p["error"])}}

    said = {}

    def changed():
        show(audio)
        for name, values in properties().items():
            old = said.get(name, {})
            new = {k: v for k, v in values.items() if k not in old or old[k].unpack() != v.unpack()}
            said[name] = values
            if new:
                session.emit_signal(None, PATH, "org.freedesktop.DBus.Properties", "PropertiesChanged",
                                    GLib.Variant("(sa{sv}as)", (name, new, [])))

    def watch(fd, read):
        # The device that is gone would be readable for ever.
        return GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, fd, GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
                                     lambda f, _: read(f))

    def later(seconds, function):
        GLib.timeout_add_seconds(seconds, lambda: function() and False)

    conf = settings()
    headsets = Headsets(conf.get("usb_headset", "off") == "on", lambda: audio.jack(), watch, GLib.source_remove)
    audio = CallAudio(conf, Bridge(), headsets, changed, later)

    if headsets.usb:   # no switch says it; while a call holds the phone awake a look costs nothing
        GLib.timeout_add_seconds(3, lambda: audio.jack() or True)

    # ModemManager, which may come and go

    def state_of(path):
        def got(bus, result):
            try:
                audio.call(path, bus.call_finish(result).unpack()[0])
            except GLib.Error:
                audio.call(path, None)
        system.call(MM, path, "org.freedesktop.DBus.Properties", "Get", GLib.Variant("(ss)", (MM + ".Call", "State")),
                    GLib.VariantType("(v)"), Gio.DBusCallFlags.NONE, 5000, None, got)

    def there(*_):
        def got(bus, result):
            try:
                objects = bus.call_finish(result).unpack()[0]
            except GLib.Error as e:
                return log(f"ModemManager: {e.message}")
            for interfaces in objects.values():
                for path in interfaces.get(MM + ".Modem.Voice", {}).get("Calls", []):
                    state_of(path)
        system.call(MM, "/org/freedesktop/ModemManager1", "org.freedesktop.DBus.ObjectManager", "GetManagedObjects", None,
                    GLib.VariantType("(a{oa{sa{sv}}})"), Gio.DBusCallFlags.NO_AUTO_START, 10000, None, got)

    def signal_of(_bus, _sender, path, _interface, name, values):
        values = values.unpack()
        if name == "StateChanged":
            audio.call(path, values[1])
        elif name == "CallAdded":
            state_of(values[0])
        elif name == "CallDeleted":
            audio.call(values[0], None)

    for interface, name in ((".Call", "StateChanged"), (".Modem.Voice", "CallAdded"), (".Modem.Voice", "CallDeleted")):
        system.signal_subscribe(MM, MM + interface, name, None, None, Gio.DBusSignalFlags.NONE, signal_of)
    Gio.bus_watch_name_on_connection(system, MM, Gio.BusNameWatcherFlags.NONE, there, lambda *_: audio.forget())

    # The programs with a call on the screen

    def method(_bus, _sender, _path, _interface, name, values, invocation):
        values = values.unpack()

        def told(wrong):   # callaudiod's way: a success or none
            invocation.return_value(GLib.Variant("(b)", (wrong is None,)))

        def done(wrong):
            if wrong is None:
                invocation.return_value(None)
            else:
                invocation.return_dbus_error("org.eidolon.CallAudio1.Error", wrong)
        if name == "SelectMode":
            # ModemManager says when there is a call. A program that is late, or gone, changes nothing.
            if values[0] > 1:
                invocation.return_dbus_error("org.freedesktop.DBus.Error.InvalidArgs", f"Invalid mode {values[0]}")
            else:
                told(None)
        elif name == "EnableSpeaker":
            audio.set_speaker(values[0], told)
        elif name == "MuteMic":
            audio.set_muted(values[0], told)
        elif name == "SetRoute":
            audio.set_route(values[0], done)
        elif name == "SetVolume":
            audio.set_volume(values[0], done)

    for interface in Gio.DBusNodeInfo.new_for_xml(INTERFACES).interfaces:
        session.register_object(PATH, interface, method, lambda _b, _s, _p, i, name: properties()[i][name], None)

    def lost_name(*_):
        log(f"{NAME} belongs to another program (callaudiod?)")
        loop.quit()
    Gio.bus_own_name_on_connection(session, NAME, Gio.BusNameOwnerFlags.DO_NOT_QUEUE, None, lost_name)

    show(audio)   # an earlier one may have left the file
    for s in (signal.SIGTERM, signal.SIGINT):
        GLib.unix_signal_add(GLib.PRIORITY_HIGH, s, loop.quit)
    loop.run()
    audio.forget()   # stops the sound and closes the socket
    return 0


if __name__ == "__main__":
    sys.exit(main())
