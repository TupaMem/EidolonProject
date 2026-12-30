"""The sensors for Arch's programs: packages/eidolon-sensors (docs/SENSORS.md)."""
import os
import shutil
import signal
import socket
import struct
import subprocess
import tempfile
import time
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packages/eidolon-sensors"
CC = shutil.which("cc") or shutil.which("gcc")
NEW, GONE = 4, 5


@unittest.skipUnless(CC, "no C compiler")
class DaemonTests(unittest.TestCase):
    """eidolon-sensord with a UNIX socket for the QRTR bus, and scripts for ssccli and the proxy."""

    @classmethod
    def setUpClass(cls):
        cls.build = tempfile.TemporaryDirectory()
        cls.bin = f"{cls.build.name}/sensord"
        subprocess.run([CC, "-Wall", "-Wextra", "-Werror", "-o", cls.bin, str(PKG / "eidolon-sensord.c")], check=True)

    @classmethod
    def tearDownClass(cls):
        cls.build.cleanup()

    def start(self, there: str, wait: str = "1", proxy: str = "exec sleep 100"):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        (self.t / "there").write_text(there)   # what the DSP has published
        for name, body in {
            "probe": f'echo "$2 ${{SSC_LIGHT_DATA_TYPE:-}}" >> {self.t}/probed\n'
                     f'[ "$2" != light ] || set -- x "$SSC_LIGHT_DATA_TYPE"\ngrep -qx "$2" {self.t}/there\n',
            "proxy": f'echo "$SSC_LIGHT_DATA_TYPE $SSC_LIGHT_PLACE" >> {self.t}/started\n{proxy}\n',
        }.items():
            (self.t / name).write_text("#!/bin/sh\n" + body)
            (self.t / name).chmod(0o755)
        self.bus = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(self.bus.close)
        self.bus.bind(f"{self.t}/bus")
        self.bus.settimeout(10)
        self.log = open(self.t / "log", "w")
        self.addCleanup(self.log.close)
        self.p = subprocess.Popen([self.bin, f"{self.t}/proxy"], stdout=self.log, stderr=self.log, env={
            **os.environ, "EIDOLON_SENSORS_QRTR": f"{self.t}/bus", "EIDOLON_SENSORS_PROBE": f"{self.t}/probe",
            "EIDOLON_SENSORS_WAIT": wait, "EIDOLON_SENSORS_LIGHT": "ambient_light:0 wise_rgb:9"})
        self.addCleanup(self.p.wait)
        self.addCleanup(self.p.kill)
        ask, self.to = self.bus.recvfrom(64)
        self.assertEqual(struct.unpack("<5I", ask), (10, 400, 0, 0, 0))   # a lookup of the sensor service

    def say(self, kind: int, port: int, service: int = 400):
        self.bus.sendto(struct.pack("<5I", kind, service, 1, 5, port), self.to)

    def text(self, name: str) -> str:
        f = self.t / name
        return f.read_text() if f.exists() else ""

    def until(self, check, what: str):
        end = time.monotonic() + 15
        while not check():
            self.assertLess(time.monotonic(), end, f"{what}\n{self.text('log')}")
            time.sleep(0.02)

    def proxies(self) -> int:
        return len(self.text("started").splitlines())

    def test_the_proxy_lives_as_long_as_the_service(self):
        self.start("accelerometer\nproximity\nwise_rgb\n")
        self.bus.sendto(bytes(20), self.to)       # the end of the first list
        self.say(NEW, 7, service=3)               # another service
        time.sleep(0.3)
        self.assertEqual(self.text("probed"), "")
        self.say(NEW, 7)
        self.until(lambda: self.proxies() == 1, "no proxy")
        self.assertEqual(self.text("started"), "wise_rgb 9\n")
        self.assertEqual(self.text("probed").splitlines(),
                         ["accelerometer ", "proximity ", "light ambient_light", "light wise_rgb"])
        self.say(NEW, 7)                          # told twice: nothing changed
        self.say(GONE, 9)                         # another one went
        time.sleep(0.3)
        self.assertNotIn("went away", self.text("log"))
        # the DSP restarts: the proxy goes and comes again
        self.say(GONE, 7)
        self.until(lambda: "went away" in self.text("log"), "it did not notice")
        self.assertEqual(subprocess.run(["pgrep", "-P", str(self.p.pid)], capture_output=True).stdout, b"")
        self.say(NEW, 8)
        self.until(lambda: self.proxies() == 2, "no second proxy")
        self.p.send_signal(signal.SIGTERM)
        self.assertEqual(self.p.wait(10), 0)

    def test_sensors_that_come_late_are_waited_for(self):
        self.start("accelerometer\n", wait="30")
        self.say(NEW, 7)
        self.until(lambda: "light wise_rgb" in self.text("probed"), "no probe")
        self.assertEqual(self.proxies(), 0)
        (self.t / "there").write_text("accelerometer\nproximity\nambient_light\n")
        self.until(lambda: self.proxies() == 1, "no proxy")
        self.assertEqual(self.text("started"), "ambient_light 0\n")
        self.assertEqual(self.text("probed").splitlines().count("accelerometer "), 1)

    def test_no_sensors_no_proxy_and_no_more_looking(self):
        self.start("")
        self.say(NEW, 7)
        self.until(lambda: "waiting for a restart" in self.text("log"), "it goes on looking")
        n = len(self.text("probed"))
        time.sleep(2.5)
        self.assertEqual((len(self.text("probed")), self.proxies()), (n, 0))
        (self.t / "there").write_text("accelerometer\n")
        self.say(GONE, 7)
        self.say(NEW, 7)
        self.until(lambda: self.proxies() == 1, "no proxy after the restart")
        self.assertIn("the DSP has no light", self.text("log"))

    def test_a_proxy_that_ends_is_not_started_again_at_once(self):
        self.start("accelerometer\nproximity\nwise_rgb\n", proxy="exit 1")
        self.say(NEW, 7)
        self.until(lambda: "ended by itself" in self.text("log"), "no end")
        time.sleep(1)
        self.assertEqual(self.proxies(), 1)
        self.p.send_signal(signal.SIGTERM)
        self.assertEqual(self.p.wait(10), 0)


class ScriptTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        for d in ("lib", "dev", "profile"):
            (self.t / d).mkdir()
        for n in ("eidolon-sensord", "iio-sensor-proxy"):
            (self.t / "lib" / n).write_text(f'#!/bin/sh\necho "{n}|$EIDOLON_SENSORS_LIGHT|${{1##*/}}"\n')
            (self.t / "lib" / n).chmod(0o755)

    def run_it(self, *args: str) -> str:
        env = {"PATH": os.environ["PATH"], "EIDOLON_PROFILE": f"{self.t}/profile",
               "EIDOLON_SENSORS_LIB": f"{self.t}/lib", "EIDOLON_DEV": f"{self.t}/dev"}
        return subprocess.run(["sh", str(PKG / "eidolon-sensors"), *args], env=env, capture_output=True, text=True, check=True).stdout

    def test_with_the_phones_profile(self):
        for kind, name in (("device", "device/oneplus-dodge"), ("soc", "soc/sm8750")):
            shutil.copy(ROOT / f"profiles/{name}.toml", self.t / f"profile/{kind}.toml")
        (self.t / "dev/fastrpc-adsp-secure").touch()
        self.assertEqual(self.run_it("run"), "eidolon-sensord|ambient_light:0 wise_rgb:9 rgb:9|iio-sensor-proxy\n")
        self.assertEqual(self.run_it("udev"), "ACCEL_MOUNT_MATRIX=-1, 0, 0; 0, -1, 0; 0, 0, 1\n")

    def test_a_phone_without_a_profile_or_a_dsp(self):
        self.assertEqual(self.run_it("run"), "iio-sensor-proxy||\n")
        (self.t / "dev/fastrpc-sdsp").touch()
        self.assertEqual(self.run_it("run"), "eidolon-sensord|ambient_light:0|iio-sensor-proxy\n")
        self.assertEqual(self.run_it("udev"), "ACCEL_MOUNT_MATRIX=-1, 0, 0; 0, -1, 0; 0, 0, 1\n")
        (self.t / "profile/device.toml").write_text('[sensors]  # x\naccel_matrix = "0, 1, 0; -1, 0, 0; 0, 0, 1"  # y\n')
        self.assertEqual(self.run_it("udev"), "ACCEL_MOUNT_MATRIX=0, 1, 0; -1, 0, 0; 0, 0, 1\n")


class PackageTests(unittest.TestCase):
    def test_in_the_image_and_in_ci(self):
        self.assertIn(" eidolon-sensors ", (ROOT / "scripts/arch/install.profiles").read_text())
        ci = (ROOT / ".github/workflows/eidolon-packages.yml").read_text()
        self.assertIn("packages/eidolon-sensors/**", ci)
        self.assertRegex(ci, r"\$\{ONLY:-[^}]* eidolon-sensors ")

    def test_upstreams_by_commit(self):
        pkg = (PKG / "PKGBUILD").read_text()
        self.assertRegex(pkg, r"(?m)^_proxy=[0-9a-f]{40} ")
        self.assertRegex(pkg, r"(?m)^_libssc=[0-9a-f]{40} ")

    def test_nothing_about_this_phone_in_the_engine(self):
        words = tomllib.loads((ROOT / "profiles/device/oneplus-dodge.toml").read_text())["sensors"]["light"][1:]
        for f in ("eidolon-sensord.c", "eidolon-sensors", "81-eidolon-sensors.rules"):
            for w in (*words, "dodge", "sm8750"):
                self.assertNotIn(w.split(":")[0] + ":", (PKG / f).read_text(), f)


if __name__ == "__main__":
    unittest.main()
