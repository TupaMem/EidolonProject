import importlib.util
import tempfile
import unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "scripts/arch/eidolon-boost.py"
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
