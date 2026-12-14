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


class AndroidMountTests(unittest.TestCase):
    SCRIPT = ROOT / "packages/op13-android/op13-android-mounts"

    def setUp(self):
        self.t = Path(tempfile.mkdtemp())
        t = self.t
        (t / "proc/self").mkdir(parents=True)
        (t / "proc/bootconfig").write_text('androidboot.slot_suffix = "_b"\n')
        (t / "proc/cmdline").write_text("console=ttyMSM0\n")
        (t / "proc/self/mounts").write_text("")
        for i, name in enumerate(("sda1", "sda7")):
            d = t / f"sys/class/block/{name}"
            d.mkdir(parents=True)
            (d / "uevent").write_text(f"DEVNAME={name}\nPARTNAME={'super' if i else 'xbl_a'}\n")
        self.log = t / "log"
        self.base = t / "run"
        self.fake("op13-lp", 'echo "lp $*" >> {log}\n[ "$4" = "missing_b" ] && exit 2\n'
                  'echo "0 8 linear $2 2048"')
        self.fake("dmsetup", 'echo "dmsetup $* <$(cat)>" >> {log}')
        # The fake mount makes the directories a GSI root has.
        self.fake("mount", 'echo "mount $*" >> {log}\nfor a; do last="$a"; done\n'
                  'case "$last" in */rootfs) mkdir -p "$last/vendor" "$last/odm" "$last/vendor_dlkm" '
                  '"$last/system_dlkm" "$last/system/apex" "$last/data" ;; '
                  '*/op13_extra) mkdir -p "$last/apex"; touch "$last/apex/x.capex" ;; esac')

    def fake(self, name, body):
        p = self.t / name
        p.write_text("#!/bin/sh\n" + body.format(log=self.log) + "\n")
        p.chmod(0o755)

    def run_mounts(self, *args):
        env = dict(os.environ, OP13_ANDROID_BASE=str(self.base), OP13_ANDROID_DATA=str(self.t / "data"),
                   OP13_LP=str(self.t / "op13-lp"), OP13_DMSETUP=str(self.t / "dmsetup"),
                   OP13_MOUNT=str(self.t / "mount"), OP13_UMOUNT=str(self.t / "mount"),
                   OP13_SYSFS=str(self.t / "sys"), OP13_PROC=str(self.t / "proc"), OP13_DEV="/dev")
        r = subprocess.run(["sh", str(self.SCRIPT), *args], env=env, capture_output=True, text=True)
        return r, (self.log.read_text().splitlines() if self.log.exists() else [])

    def test_start_maps_read_only_and_builds_root(self):
        r, log = self.run_mounts("start")
        self.assertEqual(r.returncode, 0, r.stderr)
        maps = [l for l in log if l.startswith("dmsetup")]
        self.assertEqual(len(maps), 6)
        for m in maps:
            self.assertIn("create --readonly op13-", m)
            self.assertIn("linear /dev/sda7 2048", m)
        self.assertIn("lp table /dev/sda7 1 system_b", log)
        for l in log:
            if l.startswith("mount ") and f"--bind {self.t / 'data'}" not in l:
                self.assertRegex(l, r" -o ro[ ,]")
        self.assertTrue(any("overlay" in l and "op13_extra/apex:" in l for l in log))
        self.assertIn(f"mount --bind {self.t / 'data'} {self.base / 'rootfs/data'}", log)

    def test_missing_partition_stops(self):
        (self.t / "proc/bootconfig").write_text('androidboot.slot_suffix = "_a"\n')
        self.fake("op13-lp", 'echo "lp $*" >> {log}\n[ "$4" = "odm_a" ] && exit 2\necho "0 8 linear $2 0"')
        r, log = self.run_mounts("start")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("odm_a", r.stderr)

    def test_never_writes_super(self):
        text = self.SCRIPT.read_text()
        self.assertNotIn("losetup", text)
        self.assertEqual(text.count("create --readonly"), 1)
        self.assertNotRegex(text, r"\bdd\b|mkfs|mke2fs|-o rw")


class RefreshPolicyTests(unittest.TestCase):
    def test_policy_unit_tests(self):
        import shutil
        cc = shutil.which("cc") or shutil.which("gcc")
        if not cc:
            self.skipTest("no C compiler")
        src = ROOT / "packages/op13-refreshd"
        with tempfile.TemporaryDirectory() as temp:
            exe = Path(temp) / "test_policy"
            subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Wpedantic", "-Werror", "-o", str(exe),
                            str(src / "tests/test_policy.c"), str(src / "src/policy.c")], check=True)
            r = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_pkgbuild_ships_every_source(self):
        src = ROOT / "packages/op13-refreshd"
        text = (src / "PKGBUILD").read_text()
        for f in ("meson.build", "meson_options.txt", "op13-refreshd.service", "src", "tests"):
            self.assertIn(f'"$startdir"/{f}', text)
            self.assertTrue((src / f).exists(), f)
