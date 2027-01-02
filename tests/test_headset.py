"""A wired headset outside of calls (packages/eidolon-android/eidolon-headset.py, Headset.java, docs/SOUND.md)."""
import importlib.util
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packages/eidolon-android"
SW, KEY, SYN = 5, 1, 0
PHONES, MIC = 2, 4   # the switches

# eidolon-android-mini, as far as this needs it.
MINI = '''#!/bin/sh
[ "$*" = "java Headset" ] || { echo "error $*"; exit 1; }
echo start >> "$T/android.log"
[ ! -e "$T/broken" ] || { echo "error no class path"; exit 1; }
exec java -cp "$T/classes" Headset 2>> "$T/android.log"
'''


def module():
    spec = importlib.util.spec_from_file_location("eidolon_headset", PKG / "eidolon-headset.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.log = lambda text: None
    return m


def classes(folder):
    files = [str(f) for f in sorted((ROOT / "tests/fake-android").rglob("*.java"))]
    subprocess.run(["javac", "-d", str(folder), *files, str(PKG / "apps/Headset.java"), str(PKG / "apps/Sound.java")], check=True, capture_output=True)


class Phone(unittest.TestCase):
    """The jack as the kernel shows it, with a FIFO for its events."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        self.m = module()
        self.m.SYS, self.m.DEV = self.t / "sys", self.t / "dev"
        (self.t / "dev/input").mkdir(parents=True)
        for n, sw in (("event2", "0"), ("event5", "8"), ("event7", "54")):   # 8: the alert slider's kind, 0x54: a jack
            d = self.t / "sys/class/input" / n / "device/capabilities"
            d.mkdir(parents=True)
            (d / "sw").write_text(sw + "\n")
            os.mkfifo(self.t / "dev/input" / n)

    def event(self, w, *values):
        os.write(w, b"".join(self.m.EVENT.pack(0, 0, *v) for v in (*values, (SYN, 0, 0))))


class JackTests(Phone):
    def test_switches(self):
        found = self.m.jacks()
        self.assertEqual(list(found.values()), [0])
        fd, = found
        self.addCleanup(os.close, fd)
        self.assertEqual(self.m.plugged(found.values()), "")
        w = os.open(self.t / "dev/input/event7", os.O_WRONLY)
        now = 0
        for events, what in (([(SW, PHONES, 1), (SW, MIC, 1)], "headset"), ([(KEY, 226, 1)], "headset"),
                             ([(SW, MIC, 0)], "headphones"), ([(SW, PHONES, 0)], "")):
            self.event(w, *events)
            now = self.m.switches(fd, now)
            self.assertEqual(self.m.plugged([now]), what)
        os.close(w)   # the sound card went with its DSP
        with self.assertRaises(OSError):
            self.m.switches(fd, now)


@unittest.skipUnless(shutil.which("javac"), "needs a JDK")
class WholeWayTests(Phone):
    """The service with Headset.java behind it, and a stand-in for Android's sound server."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        classes(cls.tmp.name)

    def setUp(self):
        super().setUp()
        (self.t / "classes").symlink_to(self.tmp.name)
        (self.t / "run").mkdir()
        (self.t / "mini").write_text(MINI)
        (self.t / "mini").chmod(0o755)
        self.state = self.t / "run/jack"
        self.p = None

    def start(self, **env):
        out = open(self.t / "log", "w")
        self.addCleanup(out.close)
        self.p = subprocess.Popen(["python3", "-I", "-u", str(PKG / "eidolon-headset.py")], stdout=out, stderr=subprocess.STDOUT, env=dict(
            os.environ, T=str(self.t), EIDOLON_ANDROID_MINI=str(self.t / "mini"), EIDOLON_HEADSET=str(self.state),
            EIDOLON_SYS=str(self.t / "sys"), EIDOLON_DEV=str(self.t / "dev"), **env))
        self.addCleanup(self.stop)
        self.wait(self.state.exists)
        self.w = os.open(self.t / "dev/input/event7", os.O_WRONLY)

    def stop(self):
        if self.p.poll() is None:
            self.p.send_signal(signal.SIGTERM)
        return self.p.wait(15)

    def wait(self, what):
        end = time.monotonic() + 20
        while not what():
            self.assertLess(time.monotonic(), end, (self.t / "log").read_text() + "".join(self.android()))
            time.sleep(0.02)

    def android(self):
        try:
            text = (self.t / "android.log").read_text()
        except FileNotFoundError:
            return []
        return [x.removeprefix("audio: ").replace("setDeviceConnectionState ", "") for x in text.splitlines() if x == "start" or x.startswith("audio: ")]

    def asked(self, *lines):
        self.wait(lambda: self.android() == list(lines))

    IN = ["start", "4@ 1 0", "80000010@ 1 0"]

    def test_in_and_out(self):
        self.start()
        self.assertEqual((self.state.read_text(), self.android()), ("", []))   # no Java for an empty jack
        self.event(self.w, (SW, PHONES, 1), (SW, MIC, 1))
        self.asked(*self.IN)
        self.assertEqual(self.state.read_text(), "headset\n")
        self.event(self.w, (KEY, 226, 1))                   # its button
        self.event(self.w, (SW, MIC, 0))                    # headphones now: they come before the headset goes
        self.asked(*self.IN, "8@ 1 0", "4@ 0 0", "80000010@ 0 0")
        self.event(self.w, (SW, PHONES, 0))
        self.asked(*self.IN, "8@ 1 0", "4@ 0 0", "80000010@ 0 0", "8@ 0 0")
        self.assertEqual(self.state.read_text(), "")
        self.assertEqual(self.stop(), 0)
        self.assertFalse(self.state.exists())

    def test_the_service_ends_with_a_headset_in(self):
        self.start()
        self.event(self.w, (SW, PHONES, 1), (SW, MIC, 1))
        self.asked(*self.IN)
        self.assertEqual(self.stop(), 0)
        self.assertEqual(self.android(), [*self.IN, "4@ 0 0", "80000010@ 0 0"])   # Arch's sound is on the speaker again

    def test_the_sound_card_goes(self):
        self.start()
        self.event(self.w, (SW, PHONES, 1))
        self.asked("start", "8@ 1 0")
        os.close(self.w)
        self.assertEqual(self.p.wait(15), 1)   # and systemd starts it again
        self.assertEqual(self.android()[-1], "8@ 0 0")

    def test_android_is_not_there_yet(self):
        (self.t / "broken").touch()
        self.start()
        self.event(self.w, (SW, PHONES, 1))
        self.wait(lambda: self.android() == ["start", "start"])
        (self.t / "broken").unlink()
        self.asked("start", "start", "start", "8@ 1 0")

    def test_connected_by_a_call_already(self):
        self.start(REFUSE="setDeviceConnectionState", CONNECTED="4 80000010")
        self.event(self.w, (SW, PHONES, 1), (SW, MIC, 1))
        self.wait(lambda: "Android: ok\n" in (self.t / "log").read_text())
        self.event(self.w, (SW, MIC, 0))
        self.wait(lambda: "Android: error refused: 8\n" in (self.t / "log").read_text())

    def test_a_phone_without_a_jack(self):
        shutil.rmtree(self.t / "sys")
        r = subprocess.run(["python3", "-I", str(PKG / "eidolon-headset.py")], env=dict(os.environ, EIDOLON_SYS=str(self.t), EIDOLON_JACK_WAIT="0"),
                           capture_output=True, text=True, timeout=20)
        self.assertEqual((r.returncode, r.stdout), (0, "this phone's sound card has no headset jack\n"))


@unittest.skipUnless(shutil.which("gcc"), "needs a C compiler")
class VolumeTests(unittest.TestCase):
    """eidolon-audio-init with a stand-in for libaudioclient."""
    LIB = '''
#include <stdio.h>
static int level[16];
int init(int s, int min, int max) __asm__("_ZN7android11AudioSystem16initStreamVolumeE19audio_stream_type_tii");
int set(int s, int i, _Bool m, unsigned d) __asm__("_ZN7android11AudioSystem20setStreamVolumeIndexE19audio_stream_type_tib15audio_devices_t");
int get(int s, int *i, unsigned d) __asm__("_ZN7android11AudioSystem20getStreamVolumeIndexE19audio_stream_type_tPi15audio_devices_t");
int init(int s, int min, int max) { printf("range %d %d %d\\n", s, min, max); return 0; }
int set(int s, int i, _Bool m, unsigned d) { printf("%d on %u\\n", i, d); level[d] = i; return 0; }
int get(int s, int *i, unsigned d) { *i = level[d]; return 0; }
'''

    def test_speaker_and_headset(self):
        with tempfile.TemporaryDirectory() as t:
            (Path(t) / "lib.c").write_text(self.LIB)
            subprocess.run(["gcc", "-shared", "-fPIC", "-o", f"{t}/libaudioclient.so", f"{t}/lib.c"], check=True)
            subprocess.run(["gcc", "-Wall", "-Wextra", "-Werror", "-o", f"{t}/init", str(PKG / "aaudio-sink/eidolon-audio-init.c"), "-ldl"], check=True)
            for args, want in ((("12", "15", "9"), ["range 3 0 15", "12 on 2", "9 on 4", "9 on 8"]), (("12", "15", ""), ["range 3 0 15", "12 on 2"])):
                r = subprocess.run([f"{t}/init", *args], env=dict(os.environ, LD_LIBRARY_PATH=t), capture_output=True, text=True)
                self.assertEqual((r.returncode, r.stdout.splitlines()[:-1]), (0, want))


class PackageTests(unittest.TestCase):
    def test_the_parts_fit_together(self):
        unit, pkg, mini, apps, volume = ((PKG / n).read_text() for n in (
            "eidolon-headset.service", "PKGBUILD", "eidolon-android-mini", "../../ci/android/build_apps.sh", "eidolon-audio-volume"))
        self.assertIn('install -Dm644 eidolon-headset.py "$pkgdir/usr/lib/eidolon/eidolon-headset.py"', pkg)
        self.assertIn("/usr/lib/eidolon/eidolon-headset.py\n", unit)
        self.assertIn("RuntimeDirectory=eidolon-headset\n", unit)   # /run/eidolon-headset/jack
        self.assertIn('exec app_process / "$0"\'', mini)
        self.assertIn("pkill -f '^app_process / Headset'", unit)
        for n in ("Headset", "Sound", "CallAudio"):
            self.assertIn(f'"$src"/{n}.java', apps)
        self.assertIn("$(getprop eidolon.headset_volume)", volume)


if __name__ == "__main__":
    unittest.main()
