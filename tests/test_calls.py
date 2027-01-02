"""The sound of phone calls (packages/eidolon-calls, CallAudio.java, docs/CALLS.md)."""
import importlib.util
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packages/eidolon-calls"
JAVA = [ROOT / "packages/eidolon-android/apps" / f"{n}.java" for n in ("CallAudio", "Headset", "Sound")]
DIALING, RINGING_OUT, RINGING_IN, ACTIVE, HELD, WAITING, OVER = range(1, 8)
CALL, OTHER = "/org/freedesktop/ModemManager1/Call/3", "/org/freedesktop/ModemManager1/Call/4"


def daemon():
    spec = importlib.util.spec_from_file_location("eidolon_call_audio", PKG / "eidolon-call-audio.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.log = lambda text: None
    return m


def with_gi():
    """A Python that has PyGObject: not always the one that runs the tests."""
    for p in ("python3", "/usr/bin/python3", "/usr/bin/python3.12"):
        if shutil.which(p) and subprocess.run([p, "-c", "from gi.repository import Gio"], capture_output=True).returncode == 0:
            return p
    return None


def classes(folder):
    files = [str(f) for f in sorted((ROOT / "tests/fake-android").rglob("*.java"))] + [str(f) for f in JAVA]
    subprocess.run(["javac", "-d", str(folder), *files], check=True, capture_output=True)


class FakeBridge:
    def __init__(self):
        self.log, self.opened = [], 0

    def open(self):
        self.opened += 1

    def close(self):
        self.log.append("close")

    def send(self, line):
        self.log.append(line)


class FakeHeadsets:
    route = None

    def open(self): pass
    def close(self): pass
    def now(self): return self.route


class LogicTests(unittest.TestCase):
    """Which words go to Android for which calls, without a bus."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.m = daemon()
        self.m.STATE = Path(tmp.name) / "state/volume.json"
        self.later, self.changes = [], 0
        self.b, self.h = FakeBridge(), FakeHeadsets()
        self.a = self.audio()

    def audio(self, **conf):
        def changed():
            self.changes += 1
        return self.m.CallAudio(conf, self.b, self.h, changed, lambda s, f: self.later.append((s, f)))

    def said(self):
        log, self.b.log = self.b.log, []
        return log

    def answers(self):
        while self.a.waiting:
            self.a.hear("ok")

    def talk(self):
        self.a.call(CALL, ACTIVE)
        self.a.hear("ready 9 6")
        self.answers()
        self.said()

    def test_an_outgoing_call(self):
        self.a.call(CALL, DIALING)   # the ringing at the other end is sound already
        self.assertEqual((self.b.opened, self.said()), (1, []))
        self.a.hear("ready 9 6")
        self.assertEqual(self.said(), ["start 0x11c05000 earpiece 6"])
        self.a.hear("ok")
        self.a.call(CALL, RINGING_OUT)
        self.a.call(CALL, ACTIVE)
        self.assertEqual(self.said(), [])
        self.a.call(CALL, OVER)
        self.assertEqual(self.said(), ["stop", "close"])
        self.a.call(CALL, None)      # CallDeleted comes after it
        self.assertEqual((self.said(), self.b.opened), ([], 1))

    def test_ringing_only_gets_ready(self):
        self.a.call(CALL, RINGING_IN)
        self.a.hear("ready 9 6")
        self.assertEqual((self.said(), self.a.on), ([], False))
        self.a.call(CALL, ACTIVE)
        self.assertEqual(self.said(), ["start 0x11c05000 earpiece 6"])
        self.a.call(CALL, OVER)
        self.a.call(OTHER, RINGING_IN)
        self.a.call(OTHER, OVER)     # not taken: no word of it
        self.assertEqual(self.said(), ["stop", "close", "close"])

    def test_a_second_call_is_the_same_sound(self):
        self.talk()
        self.a.call(OTHER, WAITING)
        self.a.call(CALL, HELD)
        self.a.call(OTHER, ACTIVE)
        self.a.call(CALL, OVER)
        self.assertEqual(self.said(), [])
        self.a.call(OTHER, OVER)
        self.assertEqual(self.said(), ["stop", "close"])

    def test_speaker_and_microphone(self):
        got = []
        self.talk()
        self.a.set_speaker(True, got.append)
        self.a.set_speaker(True, got.append)          # as it is
        self.a.set_muted(True, got.append)
        self.assertEqual(self.said(), ["route speaker 6", "mute on"])
        self.a.hear("ok")
        self.a.hear("error the microphone refused (-38)")
        self.assertEqual(got, [None, None, "the microphone refused (-38)"])
        self.assertEqual((self.a.public()["route"], self.a.public()["muted"]), ("speaker", True))
        self.a.set_route("headset", got.append)
        self.assertEqual(got[-1], "no headset now")
        self.a.set_route("earpiece", got.append)
        self.assertEqual(self.said(), ["route earpiece 6"])
        self.a.call(CALL, OVER)
        self.assertEqual(got[-1], "the call is over")  # nobody is left waiting
        self.talk()                                    # and the next call starts fresh
        self.assertEqual((self.a.speaker, self.a.muted), (False, False))

    def test_pressed_before_android_is_ready(self):
        got = []
        self.a.call(CALL, ACTIVE)
        self.a.set_speaker(True, got.append)
        self.a.set_muted(True, got.append)
        self.assertEqual((self.said(), got), ([], [None, None]))
        self.a.hear("ready 9 6")
        self.assertEqual(self.said(), ["start 0x11c05000 speaker 6", "mute on"])

    def test_a_headset_takes_the_call(self):
        self.h.route = "headset"
        self.talk()
        self.assertEqual(self.a.public()["routes"], ["headset", "speaker"])
        self.a.set_speaker(True, lambda _: None)
        self.h.route = None
        self.a.jack()
        self.assertEqual(self.said(), ["route speaker 6", "route speaker 6", "unplug"])
        self.h.route = "headphones"
        self.a.jack()
        self.a.jack()                                  # said twice by the kernel
        self.assertEqual(self.said(), ["route headphones 6"])
        self.h.route = None
        self.a.jack()
        self.assertEqual(self.said(), ["route earpiece 6", "unplug"])

    def test_the_volume_of_each_route_is_kept(self):
        got = []
        self.a.set_volume("up", got.append)
        self.assertEqual(got, ["no call"])
        self.talk()
        for v in ("up", "up", "up", "up", "3", "down", "0", "x"):
            self.a.set_volume(v, got.append)
        self.answers()
        self.assertEqual(self.said(), ["volume 7", "volume 8", "volume 9", "volume 3", "volume 2", "volume 1"])
        self.assertIn("no volume x", got)
        self.a.set_volume("2", got.append)
        self.a.set_speaker(True, got.append)
        self.assertEqual(self.said(), ["volume 2", "route speaker 6"])
        self.a.call(CALL, OVER)
        self.assertEqual(json.loads(self.m.STATE.read_text()), {"earpiece": 2})
        self.a = self.audio()
        self.a.call(CALL, ACTIVE)
        self.said()
        self.a.hear("ready 9 6")
        self.assertEqual(self.said(), ["start 0x11c05000 earpiece 2"])

    def test_the_lowest_level_does_not_go_below(self):
        self.talk()
        self.a.set_volume("1", lambda _: None)
        self.a.set_volume("down", lambda _: None)
        self.assertEqual(self.said(), ["volume 1"])

    def test_a_sound_server_that_ends(self):
        self.talk()
        self.a.set_speaker(True, lambda _: None)
        self.said()
        self.a.lost("ended")
        self.assertEqual((self.said(), self.a.public()["error"]), (["close"], "ended"))
        seconds, again = self.later.pop()
        self.assertEqual(seconds, 1)
        again()
        self.assertEqual(self.b.opened, 2)
        self.a.hear("error no class path")             # not even the first word
        self.assertEqual((self.later[-1][0], self.a.error), (2, "no class path"))
        self.later.pop()[1]()
        self.a.hear("ready 9 6")
        self.assertEqual(self.said(), ["close", "start 0x11c05000 speaker 6"])
        self.a.hear("ok but: the voice refused (-38)")
        self.assertEqual(self.a.error, "but: the voice refused (-38)")
        self.a.lost("ended")
        self.a.call(CALL, OVER)
        self.later.pop()[1]()                          # too late for this call
        self.assertEqual(self.b.opened, 3)

    def test_the_modem_that_is_gone(self):
        self.talk()
        self.a.forget()
        self.assertEqual((self.said(), self.a.on), (["stop", "close"], False))

    def test_profile(self):
        self.a = self.audio(vsid=0x11DC5000)
        self.a.call(CALL, ACTIVE)
        self.a.hear("ready 9 6")
        self.assertEqual(self.said(), ["start 0x11dc5000 earpiece 6"])
        self.m.PROFILE = ROOT / "tests/none"
        self.assertEqual(self.m.settings(), {})
        import tomllib
        conf = tomllib.loads((ROOT / "profiles/soc/sm8750.toml").read_text())["calls"]
        self.assertEqual((conf["vsid"], conf["usb_headset"]), (0x11C05000, "off"))


class HeadsetTests(unittest.TestCase):
    """What eidolon-headset says is in the jack, and USB."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        self.m = daemon()
        self.m.JACK, self.m.PROC = self.t / "jack", self.t / "proc"
        self.watched = []

        def watch(path, function):
            self.watched.append(path)
            return lambda: self.watched.remove(path)
        self.h = self.m.Headsets(True, None, watch)

    def test_jack(self):
        self.h.open()
        self.assertEqual((self.watched, self.h.now()), ([self.t / "jack"], None))   # nobody looks after it
        for said, route in (("", None), ("headset\n", "headset"), ("headphones\n", "headphones"), ("x y\n", None)):
            (self.t / "jack").write_text(said)
            self.assertEqual(self.h.now(), route)
        self.h.close()
        self.h.close()
        self.assertEqual(self.watched, [])

    def test_usb(self):
        card = self.t / "proc/asound/card1"
        card.mkdir(parents=True)
        (card / "pcm0p").mkdir()
        self.assertIsNone(self.h.now())                   # the phone's own
        (card / "usbid").write_text("1234:5678\n")
        self.assertIsNone(self.h.now())                   # no microphone
        (card / "pcm0c").mkdir()
        self.assertEqual(self.h.now(), "usb:1")
        self.h.usb = False
        self.assertIsNone(self.h.now())


@unittest.skipUnless(shutil.which("javac"), "needs a JDK")
class CallAudioTests(unittest.TestCase):
    """CallAudio with a stand-in for Android's AudioSystem (tests/fake-android)."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        classes(cls.tmp.name)

    def talk(self, *lines, **env):
        r = subprocess.run(["java", "-cp", self.tmp.name, "CallAudio"], input="".join(x + "\n" for x in lines), text=True,
                           capture_output=True, env=dict(os.environ, **env), timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.splitlines(), [x[7:] for x in r.stderr.splitlines() if x.startswith("audio: ")]

    HUSH = ["setStreamVolumeIndex 3 0 false 4", "setStreamVolumeIndex 3 0 false 8"]   # media in a headset, in a call
    END = ["setParameters vsid=297816064;call_state=1", "setPhoneState 0 1000", "clearDevicesRole 14 1", "muteMicrophone false",
           "setStreamVolumeIndex 3 9 false 4", "setStreamVolumeIndex 3 9 false 8"]

    def test_a_call_and_its_end(self):
        out, calls = self.talk("start 0x11C05000 earpiece 6", "stop")
        self.assertEqual(out, ["ready 9 6", "ok", "ok"])
        self.assertEqual(calls, [*self.HUSH, "initStreamVolume 0 1 9", "setStreamVolumeIndex 0 6 false 1", "setDevicesRole 14 1 [1@]",
                                 "muteMicrophone false", "setPhoneState 2 1000", "setParameters vsid=297816064;call_state=2", *self.END])

    def test_end_of_input_ends_the_call(self):
        self.assertEqual(self.talk("start 0x11C05000 speaker 6")[1][-6:], self.END)
        self.assertEqual(self.talk()[1], [])              # ringing that nobody took

    def test_routes(self):
        out, calls = self.talk("start 297816064 earpiece 6", "route headset 5", "route speaker 4", "route headset 5",
                               "route usb:2 3", "unplug", "route earpiece 6", "route moon 1", "route usb:2;x 1")
        self.assertEqual(out, ["ready 9 6"] + ["ok"] * 7 + ["error no route moon", "error no route usb:2;x"])
        self.assertEqual([c for c in calls if "Connection" in c], [
            "setDeviceConnectionState 4@ 1 0", "setDeviceConnectionState 80000010@ 1 0",
            "setDeviceConnectionState 4000000@card=2;device=0 1 0", "setDeviceConnectionState 82000000@card=2;device=0 1 0",
            "setDeviceConnectionState 82000000@card=2;device=0 0 0", "setDeviceConnectionState 4000000@card=2;device=0 0 0",
            "setDeviceConnectionState 80000010@ 0 0", "setDeviceConnectionState 4@ 0 0"])
        self.assertEqual([c.split("[")[1] for c in calls if "setDevicesRole" in c],
                         ["1@]", "4@]", "2@]", "4@]", "4000000@card=2;device=0]", "1@]"])

    def test_what_is_in_the_jack_stays_after_the_call(self):
        for lines, gone in ((["stop"], 0), (["unplug", "stop"], 2)):   # Headset takes it away, for music it is needed
            calls = self.talk("start 297816064 headset 6", *lines)[1]
            self.assertEqual(len([c for c in calls if c.endswith("@ 1 0")]), 2)
            self.assertEqual(len([c for c in calls if c.endswith("@ 0 0")]), gone)
        out, calls = self.talk("start 297816064 headset 6", "unplug", REFUSE="setDeviceConnectionState")   # it was first
        self.assertEqual(out[1:], ["ok", "ok"])
        self.assertEqual([c for c in calls if c.endswith(" 0 0")], [])

    def test_media_after_a_call_that_was_killed(self):
        self.assertEqual(self.talk("start 297816064 headset 6", MEDIA="0")[1][-1], "setStreamVolumeIndex 3 7 false 8")   # the profile's

    def test_only_the_mode_is_needed(self):
        for refused in ("setDevicesRoleForStrategy", "setDevicesRole", "setParameters"):
            out, calls = self.talk("start 297816064 earpiece 6", REFUSE=refused)
            self.assertTrue(out[1].startswith("ok"), out)
            self.assertIn("setPhoneState 2 1000", calls)
        self.assertEqual(out[1], "ok but: the voice refused (-38)")
        out, calls = self.talk("start 297816064 earpiece 6", "volume 4", REFUSE="setPhoneState")
        self.assertEqual(out[1:], ["error the call mode refused (-38)", "error no call"])
        self.assertIn("setPhoneState 0 1000", calls)

    def test_words(self):
        out, calls = self.talk("volume 3", "start 297816064 earpiece 6", "volume 9", "volume 10", "mute on", "", "x", "route speaker")
        self.assertEqual(out[1:], ["error no call", "ok", "ok", "error the volume is 1 to 9", "ok", "error what is ", "error what is x",
                                   "error what is route speaker"])
        self.assertIn("muteMicrophone true", calls)


GI = with_gi()
MODEM = '''
import sys
from gi.repository import Gio, GLib
bus = Gio.bus_get_sync(Gio.BusType.SYSTEM)
MM, M, C = "org.freedesktop.ModemManager1", "/org/freedesktop/ModemManager1/Modem/0", "/org/freedesktop/ModemManager1/Call/3"
state, there = 3, sys.argv[1:] == ["there"]
info = Gio.DBusNodeInfo.new_for_xml("""<node><interface name="org.freedesktop.DBus.ObjectManager"><method name="GetManagedObjects">
<arg direction="out" type="a{oa{sa{sv}}}"/></method></interface>
<interface name="org.freedesktop.ModemManager1.Call"><property name="State" type="i" access="read"/></interface></node>""")
def managed(b, s, p, i, name, args, inv):
    calls = GLib.Variant("ao", [C] if there else [])
    inv.return_value(GLib.Variant("(a{oa{sa{sv}}})", ({M: {MM + ".Modem.Voice": {"Calls": calls}}},)))
bus.register_object("/org/freedesktop/ModemManager1", info.interfaces[0], managed, None, None)
bus.register_object(C, info.interfaces[1], None, lambda *_: GLib.Variant("i", state), None)
loop = GLib.MainLoop()
def line(ch, cond):
    global state
    word = sys.stdin.readline().split()
    if not word:
        loop.quit(); return False
    if word[0] == "added": bus.emit_signal(None, M, MM + ".Modem.Voice", "CallAdded", GLib.Variant("(o)", (C,)))
    elif word[0] == "deleted": bus.emit_signal(None, M, MM + ".Modem.Voice", "CallDeleted", GLib.Variant("(o)", (C,)))
    else:
        old, state = state, int(word[0])
        bus.emit_signal(None, C, MM + ".Call", "StateChanged", GLib.Variant("(iiu)", (old, state, 0)))
    return True
GLib.io_add_watch(0, GLib.IO_IN | GLib.IO_HUP, line)
Gio.bus_own_name_on_connection(bus, MM, 0, lambda *_: print("up", flush=True), None)
loop.run()
'''


@unittest.skipUnless(GI and shutil.which("dbus-daemon") and shutil.which("gdbus") and shutil.which("javac"), "needs PyGObject, D-Bus and a JDK")
class WholeWayTests(unittest.TestCase):
    """The daemon on a real bus, a stand-in for ModemManager, and CallAudio behind the socket."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        (self.t / "classes").mkdir()
        (self.t / "run").mkdir()
        classes(self.t / "classes")
        bus = subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--print-address"], stdout=subprocess.PIPE, text=True)
        self.end(bus)
        address = bus.stdout.readline().strip()
        self.env = dict(os.environ, DBUS_SESSION_BUS_ADDRESS=address, DBUS_SYSTEM_BUS_ADDRESS=address, XDG_RUNTIME_DIR=str(self.t / "run"),
                        XDG_STATE_HOME=str(self.t / "state"), EIDOLON_CALL_SOCKET=str(self.t / "sock"), EIDOLON_PROFILE=str(self.t),
                        EIDOLON_HEADSET=str(self.t / "run/jack"), PYTHONUNBUFFERED="1")
        self.heard = open(self.t / "android.log", "w+")
        self.addCleanup(self.heard.close)
        self.server = socket.socket(socket.AF_UNIX)
        self.addCleanup(self.server.close)
        self.server.bind(str(self.t / "sock"))
        self.server.listen()
        threading.Thread(target=self.serve, daemon=True).start()

    def end(self, p):
        def stop():
            p.terminate()
            p.wait(10)
            for f in (p.stdin, p.stdout):
                if f:
                    f.close()
        self.addCleanup(stop)
        return p

    def serve(self):   # as systemd with Accept=yes
        while True:
            try:
                c, _ = self.server.accept()
            except OSError:
                return
            with c:
                subprocess.run(["java", "-cp", str(self.t / "classes"), "CallAudio"], stdin=c, stdout=c, stderr=self.heard)

    def wait(self, what, text):
        end = time.monotonic() + 20
        while time.monotonic() < end:
            if what():
                return
            time.sleep(0.05)
        self.fail(f"{text}\n{(self.t / 'android.log').read_text()}\n{(self.t / 'daemon.log').read_text()}")

    def asked(self, line):
        self.wait(lambda: f"audio: {line}\n" in (self.t / "android.log").read_text(), f"Android never heard: {line}")

    def ask(self, method, *args):
        r = subprocess.run(["gdbus", "call", "--session", "-d", "org.mobian_project.CallAudio", "-o", "/org/mobian_project/CallAudio",
                            "-m", method, *args], env=self.env, capture_output=True, text=True, timeout=20)
        return r.stdout.strip() or r.stderr

    def get(self, interface, name):
        return self.ask("org.freedesktop.DBus.Properties.Get", interface, name)

    def start(self, *modem):
        self.modem = self.end(subprocess.Popen([GI, "-c", MODEM, *modem], env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True))
        self.assertEqual(self.modem.stdout.readline(), "up\n")
        with open(self.t / "daemon.log", "w") as log:
            self.daemon = self.end(subprocess.Popen([GI, "-I", str(PKG / "eidolon-call-audio.py")], env=self.env, stdout=log, stderr=log))
        self.wait(lambda: "AudioMode" not in self.get("org.mobian_project.CallAudio", "AudioMode") and
                  "uint32" in self.get("org.mobian_project.CallAudio", "AudioMode"), "no daemon on the bus")

    def say(self, word):
        self.modem.stdin.write(f"{word}\n")
        self.modem.stdin.flush()

    def test_an_incoming_call(self):
        self.start()
        state = self.t / "run/eidolon-call.json"
        A, E = "org.mobian_project.CallAudio", "org.eidolon.CallAudio1"
        self.assertEqual(self.get(A, "AudioMode"), "(<uint32 0>,)")
        self.say("added")
        time.sleep(0.3)
        self.assertFalse(state.exists())
        self.say(ACTIVE)
        self.asked("setParameters vsid=297816064;call_state=2")
        self.assertEqual(self.get(A, "AudioMode"), "(<uint32 1>,)")
        self.assertEqual(self.ask(f"{A}.SelectMode", "1"), "(true,)")
        self.assertIn("Invalid mode 7", self.ask(f"{A}.SelectMode", "7"))
        self.assertEqual(self.ask(f"{A}.EnableSpeaker", "true"), "(true,)")
        self.asked("setDevicesRole 14 1 [2@]")
        self.assertEqual(self.get(A, "SpeakerState"), "(<uint32 1>,)")
        self.assertEqual(self.ask(f"{A}.MuteMic", "true"), "(true,)")
        self.asked("muteMicrophone true")
        self.assertEqual(self.get(A, "MicState"), "(<uint32 0>,)")
        self.assertEqual(self.ask(f"{E}.SetVolume", "up"), "()")
        self.asked("setStreamVolumeIndex 0 7 false 2")
        self.assertIn("no headset now", self.ask(f"{E}.SetRoute", "headset"))
        for what, there in (("headset\n", "headset"), ("", "earpiece")):   # as eidolon-headset writes it
            (self.t / "run/part").write_text(what)
            (self.t / "run/part").replace(self.t / "run/jack")
            self.wait(lambda: json.loads(state.read_text())["routes"][0] == there, f"the jack: {there}")
        self.asked("setDevicesRole 14 1 [4@]")
        self.assertEqual(self.ask(f"{A}.EnableSpeaker", "true"), "(true,)")
        self.assertEqual(json.loads(state.read_text()), {"route": "speaker", "routes": ["earpiece", "speaker"], "volume": 7, "steps": 9,
                                                         "muted": True, "error": ""})
        self.say(OVER)
        self.asked("setPhoneState 0 1000")
        self.wait(lambda: not state.exists(), "the file stays")
        self.assertEqual(json.loads((self.t / "state/eidolon/call-volume.json").read_text()), {"speaker": 7})

    def test_started_in_the_middle_of_a_call_and_stopped_in_it(self):
        self.start("there")
        self.say(ACTIVE)
        self.asked("setPhoneState 2 1000")
        self.daemon.terminate()
        self.assertEqual(self.daemon.wait(10), 0)
        self.asked("setPhoneState 0 1000")

    def test_the_try_without_a_call(self):
        def attempt(*route):
            r = subprocess.run(["sh", str(PKG / "eidolon-call"), "try", *route], env=dict(self.env, EIDOLON_CALL_TRY="0"),
                               capture_output=True, text=True, timeout=30)
            return r.returncode, r.stdout, r.stderr
        self.assertEqual(attempt("speaker"), (0, "ready 9 6\nstart 0x11C05000 speaker 6: ok\nstop: ok\n", ""))
        self.asked("setPhoneState 0 1000")
        self.assertIn("kitchen 6: ok but: no route kitchen\nstop: ok\n", attempt("kitchen")[1])
        self.server.close()
        (self.t / "sock").unlink()
        code, out, err = attempt()
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no answer", err)

    def test_modem_manager_ends(self):
        self.start()
        self.say(DIALING)
        self.asked("setPhoneState 2 1000")
        self.modem.stdin.close()
        self.modem.wait(10)
        self.modem.stdin = None
        self.asked("setPhoneState 0 1000")


class PackageTests(unittest.TestCase):
    def test_the_parts_fit_together(self):
        unit, sock, bridge, user, pkg = ((PKG / n).read_text() for n in (
            "eidolon-call-audio@.service", "eidolon-call-audio.socket", "eidolon-call-bridge", "eidolon-call-audio.service", "PKGBUILD"))
        self.assertIn(re.search(r"ListenStream=(\S+)", sock).group(1), (PKG / "eidolon-call-audio.py").read_text())
        self.assertIn("SocketGroup=audio\nAccept=yes", sock)
        self.assertIn("java CallAudio\n", bridge)
        self.assertIn("pkill -f '^app_process / CallAudio'", unit)
        self.assertIn("BusName=org.mobian_project.CallAudio", user)
        for path in re.findall(r"Exec\w+=-?(/usr/lib/eidolon/\S+)", unit + user) + ["/usr/lib/eidolon/eidolon-call-audio.py"]:
            self.assertIn(f'"$pkgdir{path}"', pkg)
        self.assertIn("CallAudio.java", (ROOT / "ci/android/build_apps.sh").read_text())
        subprocess.run(["sh", "-n", str(PKG / "eidolon-call-bridge")], check=True)

    def test_the_command(self):
        with tempfile.TemporaryDirectory() as t:
            for n in ("busctl", "systemctl"):
                (Path(t) / n).write_text('#!/bin/sh\necho "$*"\n')
                (Path(t) / n).chmod(0o755)
            env = dict(os.environ, PATH=f"{t}:{os.environ['PATH']}", XDG_RUNTIME_DIR=t)

            def run(*args):
                r = subprocess.run(["sh", str(PKG / "eidolon-call"), *args], env=env, capture_output=True, text=True)
                return r.returncode, r.stdout.split("CallAudio ", 2)[-1].strip()
            self.assertEqual(run("speaker", "on"), (0, "org.mobian_project.CallAudio EnableSpeaker b true"))
            self.assertEqual(run("mic", "on"), (0, "org.mobian_project.CallAudio MuteMic b false"))
            self.assertEqual(run("volume", "up"), (0, "org.eidolon.CallAudio1 SetVolume s up"))
            self.assertEqual(run("speaker", "x")[0], 2)
            self.assertEqual(run("volume")[0], 2)
            (Path(t) / "eidolon-call.json").write_text('{"route": "speaker"}\n')
            self.assertEqual(run(), (0, '{"route": "speaker"}'))


if __name__ == "__main__":
    unittest.main()
