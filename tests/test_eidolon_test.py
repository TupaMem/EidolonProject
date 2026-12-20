"""scripts/host/eidolon-test.sh with a fake USB sysfs and fake tools (no phone)."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/host/eidolon-test.sh"


class EidolonTestScriptTests(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp())
        self.usb = self.t / "usb"
        self.usb.mkdir()

    def dev(self, name, vid, pid):
        d = self.usb / name
        d.mkdir()
        (d / "idVendor").write_text(vid + "\n")
        (d / "idProduct").write_text(pid + "\n")

    def run_it(self, *args, **env):
        e = dict(os.environ, EIDOLON_USB_SYSFS=str(self.usb), EIDOLON_TTY_GLOB=str(self.t / "ttyACM*"),
                 EIDOLON_LOGDIR=str(self.t / "logs"), **env)
        return subprocess.run(["bash", str(SCRIPT), *args], env=e, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=60)

    def test_state_names_the_phone_modes(self):
        self.dev("1-1", "18d1", "d00d")
        self.dev("1-2", "1d6b", "0104")
        self.dev("1-3", "1d6b", "0002")  # a root hub is not the phone
        r = self.run_it("state")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sorted(r.stdout.split()), ["fastboot", "live-usb"])

    def test_watch_logs_changes_and_serial_port(self):
        self.dev("1-1", "22d9", "2765")
        (self.t / "ttyACM0").write_text("eidolon-live: hello\n")
        r = self.run_it("watch", "1")
        self.assertEqual(r.returncode, 0, r.stderr)
        log = next((self.t / "logs").glob("watch-*.log")).read_text()
        self.assertIn("usb: android", log)
        self.assertIn("serial port", log)

    def test_watch_says_how_long_nothing_lasted(self):
        import shutil
        import threading
        import time
        self.dev("1-1", "18d1", "d00d")

        def phone():
            time.sleep(1.2)
            shutil.rmtree(self.usb / "1-1")
            time.sleep(2.5)
            self.dev("1-2", "22d9", "2765")

        th = threading.Thread(target=phone)
        th.start()
        r = self.run_it("watch", "6")
        th.join()
        self.assertEqual(r.returncode, 0, r.stderr)
        log = next((self.t / "logs").glob("watch-*.log")).read_text()
        self.assertIn("usb: nothing", log)
        self.assertRegex(log, r"usb: android \(after [23]s of nothing\)")
        # No terminal here, so no live counter in the output or the log.
        self.assertNotIn("nothing for", r.stderr + log)

    def test_fetch_refuses_a_folder_in_use(self):
        d = self.t / "dl"
        d.mkdir()
        (d / "BUILD_INFO.txt").write_text("x")
        r = self.run_it("fetch", "123", str(d), EIDOLON_GH="false")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("not empty", r.stderr)

    def test_fetch_downloads_each_artifact_and_resumes(self):
        gh = self.t / "fake-gh"
        calls = self.t / "gh-calls"
        gh.write_text(
            "#!/bin/sh\n"
            f"echo \"$*\" >> {calls}\n"
            "case \"$1 $2\" in\n"
            "  'api repos/'*) echo '11 eidolon-qcom-tools-40-1 100'; echo '12 eidolon-live-lineage-40-1 200' ;;\n"
            "  'auth token') exit 1 ;;\n"
            "  'run download')\n"
            "    while [ $# -gt 0 ]; do case \"$1\" in -n) n=$2; shift ;; -D) d=$2; shift ;; esac; shift; done\n"
            f"    [ \"$n\" = eidolon-live-lineage-40-1 ] && [ ! -e {calls}.fail ] && {{ : > {calls}.fail; exit 1; }}\n"
            "    mkdir -p \"$d\"; echo img > \"$d/$n.img\"; (cd \"$d\" && sha256sum \"$n.img\" > SHA256SUMS) ;;\n"
            "esac\n")
        gh.chmod(0o755)
        d = self.t / "dl"
        r = self.run_it("fetch", "50203526550", str(d), EIDOLON_GH=str(gh))
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("run the same command again", r.stderr)
        r = self.run_it("fetch", "50203526550", str(d), EIDOLON_GH=str(gh))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("eidolon-qcom-tools-40-1 already here", r.stderr)
        self.assertIn("eidolon-live-lineage-40-1/eidolon-live-lineage-40-1.img", r.stdout)
        self.assertEqual(calls.read_text().count("-n eidolon-qcom-tools-40-1"), 1)

    def test_unknown_command_shows_usage(self):
        r = self.run_it("nope")
        self.assertEqual(r.returncode, 2)
        self.assertIn("eidolon-test.sh fetch", r.stdout)


if __name__ == "__main__":
    unittest.main()
