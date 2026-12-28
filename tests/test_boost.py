import importlib.util
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "scripts/arch/eidolon-boost.py"
DEVICE = SRC.parents[2] / "profiles/device/oneplus-dodge.toml"
spec = importlib.util.spec_from_file_location("eidolon_boost", SRC)
boost = importlib.util.module_from_spec(spec)
spec.loader.exec_module(boost)


class Boost(unittest.TestCase):
    def test_floor_follows_the_thermal_cap(self):
        with tempfile.TemporaryDirectory() as d:
            Path(d, "freq_table_mhz").write_text("1100 734 607 525 160\n")
            cap = Path(d, "max_pwrlevel")
            floor = Path(d, "min_clock_mhz")
            cap.write_text("0\n")
            gpu = boost.Gpu(d)
            gpu.set(True)
            self.assertEqual(floor.read_text(), "607")
            cap.write_text("3\n")
            gpu.set(True)
            self.assertEqual(floor.read_text(), "525")
            gpu.set(False)
            self.assertEqual(floor.read_text(), "160")

    def test_cpu_floor_and_back(self):
        with tempfile.TemporaryDirectory() as d:
            policy = Path(d, "policy0")
            policy.mkdir()
            Path(policy, "cpuinfo_min_freq").write_text("384000\n")
            Path(policy, "cpuinfo_max_freq").write_text("3532800\n")
            cpu = boost.Cpu(d)
            cpu.set(True)
            self.assertEqual(Path(policy, "scaling_min_freq").read_text(), "1236480")
            cpu.set(False)
            self.assertEqual(Path(policy, "scaling_min_freq").read_text(), "384000")

    def test_panel_rate_only_when_the_profile_asks(self):
        with tempfile.TemporaryDirectory() as d:
            rate, profile = Path(d, "min_fps"), Path(d, "device.toml")
            ours = DEVICE.read_text().replace("/sys/kernel/oplus_display/min_fps", str(rate))
            on = ours.replace('lower_when_idle = "off"', 'lower_when_idle = "on"')
            rate.write_text("120\n")
            for text in (ours, "", "[panel]\nscale = 3\n", on.replace("idle = 10 ", "idle = 12 "), "not toml"):
                profile.write_text(text)
                self.assertIsNone(boost.panel(profile))
            self.assertIsNone(boost.panel(Path(d, "none")))
            profile.write_text(on)
            panel = boost.panel(profile)
            panel.set(False)
            self.assertEqual(rate.read_text(), "10")
            panel.set(True)
            self.assertEqual(rate.read_text(), "120")
            rate.write_text("120\n")   # the screen was off and on: the driver starts at 120 again
            panel.set(False)
            self.assertEqual(rate.read_text(), "10")
            rate.unlink()
            panel.file = d   # it cannot be read or written: the clocks go on
            panel.set(True)

    def test_daemon_lowers_the_panel_after_a_touch(self):
        """The whole loop on stand-ins: a hint raises, half a second later the panel may rest."""
        with tempfile.TemporaryDirectory() as d:
            gpu, cpu, rate = Path(d, "gpu"), Path(d, "cpu"), Path(d, "min_fps")
            gpu.mkdir()
            cpu.mkdir()
            Path(gpu, "freq_table_mhz").write_text("1100 607 160\n")
            Path(gpu, "max_pwrlevel").write_text("0\n")
            rate.write_text("120\n")
            profile = Path(d, "device.toml")
            profile.write_text(DEVICE.read_text().replace("/sys/kernel/oplus_display/min_fps", str(rate))
                               .replace('lower_when_idle = "off"', 'lower_when_idle = "on"'))
            code = (f"import importlib.util as u; s = u.spec_from_file_location('b', {str(SRC)!r}); "
                    f"b = u.module_from_spec(s); s.loader.exec_module(b); b.has_keys = lambda p: False; "
                    f"b.Gpu.__init__.__defaults__ = ({str(gpu)!r},); b.Cpu.__init__.__defaults__ = ({str(cpu)!r},); "
                    f"b.panel.__defaults__ = ({str(profile)!r},); b.SOCK = {d + '/sock'!r}; b.main()")
            p = subprocess.Popen([sys.executable, "-c", code])
            try:
                def until(hz):
                    end = time.monotonic() + 10
                    while rate.read_text().strip() != hz:
                        self.assertLess(time.monotonic(), end, f"not {hz}")
                        time.sleep(0.01)
                until("10")
                with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as s:
                    s.sendto(b"1500", d + "/sock")
                until("120")
                began = time.monotonic()
                until("10")
                self.assertAlmostEqual(time.monotonic() - began, boost.SETTLE, delta=0.4)
                self.assertEqual(Path(gpu, "min_clock_mhz").read_text(), "607")   # the clocks stay up longer
                p.terminate()
                self.assertEqual(p.wait(10), 0)
                self.assertEqual(rate.read_text(), "120")
            finally:
                p.kill()
                p.wait()

    def test_deadlines(self):
        d = {}
        touch = lambda v: boost.EVENT.pack(0, 0, boost.EV_KEY, boost.BTN_TOUCH, v)
        boost.on_events(touch(1), d, "a", 10)
        self.assertEqual(d["a"], 10 + boost.HELD)
        boost.on_events(touch(0), d, "a", 11)
        self.assertEqual(d["a"], 11 + boost.AFTER)
        boost.on_hint(b"999999999", d, 0)
        self.assertEqual(d["hint"], boost.HELD)
        boost.on_hint(b"junk", d, 5)
        self.assertEqual(d["hint"], boost.HELD)


if __name__ == "__main__":
    unittest.main()
