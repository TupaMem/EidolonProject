"""scripts/live/op13-live-arch.sh and the camera-block hold in stage 2 (no phone)."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/live/op13-live-arch.sh"
INIT = ROOT / "ci/live/stage2/init"


class LiveArchScriptTests(unittest.TestCase):
    def run_it(self, *args, path=None):
        env = dict(os.environ, OP13_WORK=tempfile.mkdtemp())
        if path is not None:
            env["PATH"] = path
        return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=60)

    def test_syntax(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

    def test_needs_the_signature_next_to_the_tarball(self):
        with tempfile.TemporaryDirectory() as t:
            tb = Path(t) / "ArchLinuxARM-aarch64-latest.tar.gz"
            tb.write_bytes(b"x")
            r = self.run_it(str(tb))
            self.assertNotEqual(r.returncode, 0)
            self.assertIn(".sig", r.stderr)

    def test_rejects_a_run_id_that_is_not_a_number(self):
        with tempfile.TemporaryDirectory() as t:
            tb = Path(t) / "a.tar.gz"
            tb.write_bytes(b"x")
            (Path(t) / "a.tar.gz.sig").write_bytes(b"x")
            r = self.run_it(str(tb), "12;rm")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("RUN_ID", r.stderr)

    def test_checks_the_build_key_and_never_flashes(self):
        s = SCRIPT.read_text()
        self.assertIn("ALARM_KEY=68B3537F39A313B3E574D06777193F152BDBE6A6", s)
        self.assertIn('VALIDSIG .*$ALARM_KEY', s)
        self.assertIn('fastboot boot "$IMG"', s)
        self.assertNotIn("fastboot flash", s)
        self.assertNotIn("actions/upload", s)  # the SSH key stays on the PC


    def test_pulls_once_and_names_packages(self):
        s = SCRIPT.read_text()
        self.assertIn('git -C "$REPO" pull --ff-only', s)
        self.assertIn('OP13_PULLED=1 exec bash "$0" "$@"', s)
        self.assertIn("mkfs.erofs:erofs-utils:erofs-utils", s)
        self.assertIn('sudo pacman -S --needed $arch_pkgs', s)


class CameraHoldTests(unittest.TestCase):
    def test_held_from_the_start_and_bound_once_usb_is_up(self):
        init = INIT.read_text()
        self.assertIn('HOLD_DEVICES="adcb000.crm adc8000.rsc"', init)
        hold = init.index("echo op13-hold > \"$f\"")
        self.assertLess(hold, init.index("load_list /lib/modules\n"))
        self.assertLess(init.index('log "USB gadget on $UDC'), init.index("\n    release_held\n"))
        # The power manager before the RSC that uses it.
        self.assertLess(init.index("adcb000.crm"), init.index("adc8000.rsc"))

    def test_release_clears_the_override_and_probes(self):
        with tempfile.TemporaryDirectory() as t:
            dev = Path(t) / "devices"
            for d in ("adcb000.crm", "adc8000.rsc"):
                (dev / d).mkdir(parents=True)
                (dev / d / "driver_override").write_text("op13-hold\n")
            probe = Path(t) / "drivers_probe"
            init = INIT.read_text()
            start = init.index("HOLD_DEVICES=")
            end = init.index("\n}\n", init.index("release_held() {")) + 3
            block = init[start:end].replace("/sys/bus/platform/devices", str(dev)).replace(
                "/sys/bus/platform/drivers_probe", str(probe))
            script = "log() { echo \"$*\"; }\n" + block + "release_held\n"
            out = subprocess.run(["sh", "-c", script], check=True, capture_output=True,
                                 text=True).stdout
            self.assertEqual((dev / "adcb000.crm/driver_override").read_text(), "\n")
            self.assertEqual(probe.read_text(), "adc8000.rsc\n")  # the last write
            self.assertIn("still unbound: adcb000.crm", out)


if __name__ == "__main__":
    unittest.main()
