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


class ModuleListTests(unittest.TestCase):
    SCRIPT = ROOT / "ci/seed/install_module_lists.sh"

    def make(self, t: Path, have: list[str]):
        lists = t / "lists"
        for s, load in (("vendor_boot", "/lib/modules/a.ko\n"), ("system_dlkm", "b.ko\n\n"),
                        ("vendor_dlkm", "c-d.ko\n")):
            (lists / s).mkdir(parents=True)
            (lists / s / "modules.load").write_text(load)
        (lists / "vendor_dlkm/modules.blocklist").write_text("blocklist c_d\n# note\n")
        (lists / "vendor_dlkm/modules.options").write_text("options c_d x=1\n")
        mods = t / "root/usr/lib/modules/6.6.1-test/extra"
        mods.mkdir(parents=True)
        for m in have:
            (mods / m).write_bytes(b"")
        return lists

    def run_script(self, t: Path, lists: Path, release: str = "6.6.1-test"):
        env = dict(os.environ, ROOT=str(t / "root"), LISTS=str(lists), KERNEL_RELEASE=release)
        return subprocess.run(["bash", str(self.SCRIPT)], env=env, capture_output=True, text=True)

    def test_lists_and_modprobe_conf(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            r = self.run_script(t, self.make(t, ["a.ko", "b.ko.zst", "c-d.ko"]))
            self.assertEqual(r.returncode, 0, r.stderr)
            dest = t / "root/usr/lib/op13/modules"
            self.assertEqual((dest / "vendor_boot.load").read_text(), "a.ko\n")
            self.assertEqual((dest / "system_dlkm.load").read_text(), "b.ko\n")
            conf = (t / "root/usr/lib/modprobe.d/op13-vendor_dlkm.conf").read_text()
            self.assertEqual(conf, "blacklist c_d\noptions c_d x=1\n")

    def test_missing_module_stops_build(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            r = self.run_script(t, self.make(t, ["a.ko", "c-d.ko"]))
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("b.ko", r.stderr)
