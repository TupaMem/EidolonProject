"""packages/: Arch packages of the full OS, tested without a phone."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOADER = ROOT / "packages/op13-modules/op13-load-modules"


class ModuleLoaderTests(unittest.TestCase):
    def run_loader(self, lists: dict[str, str], fail: set[str] = frozenset()):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            for name, text in lists.items():
                (t / name).write_text(text)
            log = t / "log"
            fake = t / "modprobe"
            fake.write_text("#!/bin/sh\necho \"$2\" >> %s\ncase \" %s \" in *\" $2 \"*) exit 1 ;; esac\nexit 0\n"
                            % (log, " ".join(sorted(fail))))
            fake.chmod(0o755)
            env = dict(os.environ, OP13_MODLIST_DIR=str(t), OP13_MODPROBE=str(fake))
            r = subprocess.run(["sh", str(LOADER)], env=env, capture_output=True, text=True)
            calls = log.read_text().split() if log.exists() else []
            return r, calls

    def test_order_and_blocklist(self):
        r, calls = self.run_loader({
            "system_dlkm.load": "kernel/net/a-b.ko\nc.ko\n",
            "vendor_dlkm.load": "d.ko\ne.ko\n",
            "vendor_dlkm.blocklist": "blocklist e\n",
            "vendor_boot.load": "first.ko\n",
        })
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls, ["first", "a_b", "c", "d"])

    def test_failure_is_reported_and_rest_load(self):
        r, calls = self.run_loader({"vendor_dlkm.load": "x.ko\ny.ko\nz.ko\n"}, fail={"y"})
        self.assertEqual(r.returncode, 1)
        self.assertEqual(calls, ["x", "y", "z"])
        self.assertIn("y did not load", r.stderr)

    def test_no_lists(self):
        r, calls = self.run_loader({})
        self.assertEqual(r.returncode, 2)
        self.assertEqual(calls, [])

    def test_service_does_not_fail_the_boot_on_one_module(self):
        unit = (ROOT / "packages/op13-modules/op13-load-modules.service").read_text()
        self.assertIn("SuccessExitStatus=1", unit)


if __name__ == "__main__":
    unittest.main()
