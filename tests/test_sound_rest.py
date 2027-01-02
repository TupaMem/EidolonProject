"""Music in the dark (packages/eidolon-android/eidolon-sound-rest.py, docs/SOUND.md "In the dark")."""
import importlib.util
import json
import os
import re
import signal
import socket
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packages/eidolon-android"


def module():
    spec = importlib.util.spec_from_file_location("eidolon_sound_rest", PKG / "eidolon-sound-rest.py")
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    m.log, m.TARGET = lambda text: None, 4096
    return m


PHONE = {"node.name": "eidolon-phone", "media.class": "Audio/Sink"}
DRIVER = {"node.name": "Dummy-Driver"}


def stream(name="Firefox", latency="1200/48000", kind="Stream/Output/Audio", **more):
    return {"node.name": name, "media.class": kind, "node.latency": latency, **more}


class RuleTests(unittest.TestCase):
    def test_when_the_blocks_stay_small(self):
        m = module()
        for nodes, want in (
                ([], "nothing plays"),
                ([DRIVER, {"node.name": "bluez_output.1", "media.class": "Audio/Sink"}, stream()], "nothing plays"),
                ([PHONE, DRIVER, stream()], None),
                ([PHONE, stream(latency="8192/44100"), stream("mpv", None)], None),
                ([PHONE, stream(), {"node.name": "bluez_output.1", "media.class": "Audio/Sink"}], "bluez_output.1 is in use"),
                ([PHONE, stream(), {"node.name": "eidolon-phone-mic", "media.class": "Audio/Source"}], "eidolon-phone-mic is in use"),
                ([PHONE, stream(), stream("call", kind="Stream/Input/Audio")], "call records"),
                ([PHONE, stream(), stream("meter", kind="Stream/Input/Audio", **{"stream.capture.sink": True})], None),
                ([PHONE, stream(), {"node.name": "camera", "media.class": "Video/Source"}], None),
                ([PHONE, stream("game", "256/48000")], "game asks for a short delay"),
                ([PHONE, stream("alsa_playback.mpg123", "1024/44100")], "small buffer"),
                ([PHONE, stream("alsa_playback.mpg123", "4096/44100")], None)):
            why = m.against(nodes)
            self.assertEqual(why is None, want is None, (why, nodes))
            self.assertIn(want or "", why or "")

    def test_the_profile(self):
        m = module()
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            self.assertEqual(m.block(t), 4096)   # an image from before the key
            (t / "soc.toml").write_text("[sound]\ndark_block = 8192\n")
            self.assertEqual(m.block(t), 8192)
            for wrong in (1024, 9000, '"on"', "true"):
                (t / "device.toml").write_text(f"[sound]\ndark_block = {wrong}\n")
                self.assertEqual(m.block(t), 0, wrong)
            (t / "device.toml").write_text("[sound]\ndark_block = 0\n")
            self.assertEqual(m.block(t), 0)   # the phone's own wins
        self.assertEqual(m.block(ROOT / "profiles/soc"), 4096)   # no soc.toml there
        self.assertRegex((ROOT / "profiles/soc/sm8750.toml").read_text(), r"(?m)^\[sound\]\ndark_block = 4096 ")


class ServiceTests(unittest.TestCase):
    """The loop, with PipeWire's tools and the kernel's events played by this test."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        t = self.t = Path(tmp.name)
        self.m = m = module()
        m.SYS, m.STATE, m.AFTER, m.EACH = t / "sys", t / "state", 0.1, 0.01
        self.light = t / "sys/class/backlight/panel0/brightness"
        self.light.parent.mkdir(parents=True)
        self.light.write_text("200\n")
        os.mkfifo(t / "dump")
        (t / "bin").mkdir()
        for name, text in (("pw-dump", f"echo $$ >> {t}/dumps; exec cat {t}/dump"), ("pw-metadata", f'echo "$4 $5" >> {t}/set')):
            (t / "bin" / name).write_text(f"#!/bin/sh\n{text}\n")
            (t / "bin" / name).chmod(0o755)
        (t / "set").write_text("")
        (t / "dumps").write_text("")
        ours, self.kernel = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        ours.setblocking(False)
        events = mock.Mock(fileno=ours.fileno, bind=lambda a: None)

        def recv(n):
            data = ours.recv(n)
            if data == b"stop":
                raise SystemExit
            return data
        events.recv = recv
        for p in (mock.patch.dict(os.environ, PATH=f"{t}/bin:{os.environ['PATH']}"),
                  mock.patch.object(m.socket, "socket", lambda *a: events), mock.patch.object(signal, "signal")):
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(ours.close)
        self.addCleanup(self.kernel.close)
        self.thread = threading.Thread(target=self.run_it, daemon=True)
        self.thread.start()

    def run_it(self):
        try:
            self.m.main()
        except SystemExit:
            pass

    def stop(self):
        self.kernel.send(b"stop")
        self.thread.join(5)
        self.assertFalse(self.thread.is_alive())

    def screen(self, value):
        self.light.write_text(f"{value}\n")
        self.kernel.send(b"change@/devices/backlight")

    def until(self, what, why):
        end = time.monotonic() + 5
        while not what():
            self.assertLess(time.monotonic(), end, (why, (self.t / "set").read_text()))
            time.sleep(0.01)

    def asked(self):
        return [(k.removeprefix("clock.").removesuffix("-quantum"), int(v)) for k, v in
                (line.split() for line in (self.t / "set").read_text().splitlines())]

    def node(self, id, state, props):
        return {"id": id, "type": "PipeWire:Interface:Node", "info": {"state": state, "props": props}}

    def test_a_night_with_music(self):
        self.until(lambda: self.asked() == [("min", 0), ("max", 0)], "what a killed one left is still there")
        time.sleep(0.2)
        self.assertEqual((self.t / "dumps").read_text(), "", "it watches PipeWire with the screen on")
        self.screen(0)
        with open(self.t / "dump", "w") as pw:
            def say(*objects):
                text = json.dumps(objects, indent=2) + "\n"
                pw.write(text[:30])   # in two parts, as a pipe may bring it
                pw.flush()
                time.sleep(0.02)
                pw.write(text[30:])
                pw.flush()
            say({"id": 0, "type": "PipeWire:Interface:Core", "info": {}}, self.node(36, "idle", PHONE))
            self.until(lambda: "nothing plays" in (self.t / "state").read_text(), "no reason given")
            self.assertEqual(len(self.asked()), 2)
            say(self.node(36, "running", PHONE), self.node(50, "running", stream()))
            self.until(lambda: self.asked()[-1] == ("min", 4096), "not at the top")
            self.assertEqual(self.asked()[2], ("max", 4096))
            steps = [v for k, v in self.asked()[3:]]
            self.assertEqual(steps, list(range(512, 4097, 256)))
            self.assertEqual((self.t / "state").read_text(), "blocks of 4096 frames, 12 a second\n")
            # A recorder comes, then goes.
            say(self.node(51, "running", stream("memo", kind="Stream/Input/Audio")))
            self.until(lambda: self.asked()[-2:] == [("min", 0), ("max", 0)], "still big while something records")
            say({"id": 51, "info": None})
            self.until(lambda: self.asked()[-1] == ("min", 4096), "not up again")
            self.screen(90)
            self.until(lambda: self.asked()[-2:] == [("min", 0), ("max", 0)], "still big with the screen on")
            self.until(lambda: not os.path.exists(f"/proc/{(self.t / 'dumps').read_text().split()[0]}"), "still watching PipeWire")
        self.stop()

    def test_it_leaves_nothing_behind(self):
        self.screen(0)
        with open(self.t / "dump", "w") as pw:
            pw.write(json.dumps([self.node(36, "running", PHONE), self.node(50, "running", stream())]) + "\n")
            pw.flush()
            self.until(lambda: self.asked()[-1] == ("min", 1024), "no step")
            self.stop()
        self.assertEqual(self.asked()[-2:], [("min", 0), ("max", 0)])


class PackageTests(unittest.TestCase):
    def test_the_parts_fit_together(self):
        m = module()
        unit, pkg, conf, c = ((PKG / n).read_text() for n in (
            "eidolon-sound-rest.service", "PKGBUILD", "eidolon-sound.pipewire.conf", "aaudio-sink/eidolon-aaudio-sink.c"))
        self.assertIn('install -Dm644 eidolon-sound-rest.py "$pkgdir/usr/lib/eidolon/eidolon-sound-rest.py"', pkg)
        self.assertIn(" /usr/lib/eidolon/eidolon-sound-rest.py\n", unit)
        self.assertIn('ln -s ../eidolon-sound-rest.service "$pkgdir/usr/lib/systemd/user/default.target.wants/"', pkg)
        self.assertIn("Slice=session.slice\n", unit)   # eidolon-power freezes the apps
        self.assertIn(f'node.name = "{m.PHONE}"', conf)
        self.assertIn("clock.power-of-two-quantum = false\n", conf)   # or the steps would be jumps
        # The player takes for a big block only what PipeWire does not send by itself.
        self.assertEqual(int(re.search(r"#define BIG (\d+)", c).group(1)), m.LIT)
        room = int(re.search(r"#define ROOM (\d+)", c).group(1))
        self.assertGreaterEqual(room, m.MOST + room // 4 * 2)


if __name__ == "__main__":
    unittest.main()
