"""installer/install.sh against fake adb and fastboot (no phone)."""
from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import textwrap
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALL = ROOT / "installer" / "install.sh"

FAKE_ADB = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys
    st_path = os.environ["FAKE_STATE"]
    st = json.load(open(st_path))
    args = sys.argv[1:]
    with open(os.environ["FAKE_LOG"], "a") as log:
        log.write("adb " + " ".join(args) + "\n")
    if args == ["devices"]:
        print("List of devices attached")
        if st["mode"] == "recovery":
            print(st["serial"] + "\trecovery")
        sys.exit(0)
    if args[:2] != ["-s", st["serial"]]:
        sys.exit(1)
    args = args[2:]
    if args[0] == "shell":
        cmd = " ".join(args[1:])
        if cmd.startswith("getprop "):
            print(st["props"].get(cmd.split()[1], ""))
        elif "firmware_check" in cmd:
            print("firmware check: fake")
            print("eidolon-rc=%d" % st["fw_rc"])
        sys.exit(0)
    if args[0] == "push":
        sys.exit(0)
    if args == ["reboot", "fastboot"]:
        st["mode"] = "fastbootd"
        json.dump(st, open(st_path, "w"))
        sys.exit(0)
    sys.exit(1)
''').lstrip()

FAKE_FASTBOOT = textwrap.dedent(r'''
    #!/usr/bin/env python3
    import json, os, sys
    st = json.load(open(os.environ["FAKE_STATE"]))
    args = sys.argv[1:]
    with open(os.environ["FAKE_LOG"], "a") as log:
        log.write("fastboot " + " ".join(args) + "\n")
    if args == ["devices"]:
        if st["mode"] == "fastbootd":
            print(st["serial"] + "\tfastboot")
        sys.exit(0)
    if args[:2] != ["-s", st["serial"]]:
        sys.exit(1)
    args = args[2:]
    if args[0] == "getvar":
        if args[1] == "all":
            for n in st["logical"]:
                sys.stderr.write("(bootloader) is-logical:%s: yes\n" % n)
            for n in st["physical"]:
                sys.stderr.write("(bootloader) is-logical:%s: no\n" % n)
        else:
            sys.stderr.write("%s: %s\n" % (args[1], st["vars"].get(args[1], "")))
        sys.stderr.write("Finished. Total time: 0.001s\n")
        sys.exit(0)
    sys.exit(0)
''').lstrip()

WRITE_VERBS = ("flash", "delete-logical-partition", "create-logical-partition",
               "resize-logical-partition", "format:ext4", "erase", "--disable-verity")

IMAGES = ["system", "vendor", "odm", "vendor_dlkm", "system_dlkm", "eidolon_seed", "eidolon_extra",
          "boot", "init_boot", "vendor_boot", "dtbo", "vbmeta"]


class InstallerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.pkg = self.tmp / "pkg"
        (self.pkg / "images").mkdir(parents=True)
        for name in IMAGES:
            (self.pkg / "images" / f"{name}.img").write_bytes(name.encode() * 100)
        (self.pkg / "firmware-reference.txt").write_text(
            "# Low-level firmware\nmodem 1000 " + "0" * 64 + " MPSS\nabl 100 " + "1" * 64 + " ABL\n")
        (self.pkg / "firmware_check.sh").write_text("#!/system/bin/sh\n")
        self.write_sums()
        self.backup = self.tmp / "MANIFEST.txt"
        self.backup.write_text("device=dodge\nslot=_a\nserial=ABC123\n")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for name, body in (("adb", FAKE_ADB), ("fastboot", FAKE_FASTBOOT)):
            p = bin_dir / name
            p.write_text(body)
            p.chmod(0o755)
        self.adb, self.fastboot = bin_dir / "adb", bin_dir / "fastboot"
        self.state = self.tmp / "state.json"
        self.log = self.tmp / "log.txt"
        self.set_state()

    def write_sums(self):
        lines = []
        for p in sorted(self.pkg.rglob("*")):
            if p.is_file() and p.name != "SHA256SUMS":
                rel = p.relative_to(self.pkg).as_posix()
                lines.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {rel}\n")
        (self.pkg / "SHA256SUMS").write_text("".join(lines))

    def set_state(self, **over):
        st = {
            "mode": "recovery",
            "serial": "ABC123",
            "props": {"ro.product.device": "dodge", "ro.serialno": "ABC123"},
            "fw_rc": 0,
            "vars": {"is-userspace": "yes", "unlocked": "yes",
                     "snapshot-update-status": "none", "current-slot": "a"},
            "logical": ["system_a", "system_ext_a", "product_a", "vendor_a", "odm_a",
                        "vendor_dlkm_a", "system_dlkm_a", "system_b", "vendor_b", "product_b"],
            "physical": ["boot_a", "boot_b", "modem_a"],
        }
        for k, v in over.items():
            if isinstance(v, dict) and isinstance(st.get(k), dict):
                st[k].update(v)
            else:
                st[k] = v
        self.state.write_text(json.dumps(st))

    def run_install(self, *extra, answer="yes\n"):
        if self.log.exists():
            self.log.unlink()
        env = dict(os.environ, EIDOLON_ADB=str(self.adb), EIDOLON_FASTBOOT=str(self.fastboot),
                   EIDOLON_WAIT_SECONDS="2", FAKE_STATE=str(self.state), FAKE_LOG=str(self.log))
        r = subprocess.run(["bash", str(INSTALL), str(self.pkg), "--backup", str(self.backup), *extra],
                           input=answer, capture_output=True, text=True, env=env, timeout=60)
        calls = self.log.read_text().splitlines() if self.log.exists() else []
        writes = [c for c in calls if c.startswith("fastboot") and any(f" {v}" in c for v in WRITE_VERBS)]
        return r, writes

    def test_full_install_writes_only_the_active_slot(self):
        r, writes = self.run_install()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        s = "fastboot -s ABC123 "
        expected = [
            s + "delete-logical-partition product_a",
            s + "delete-logical-partition system_ext_a",
            *[s + f"flash {n}_a {self.pkg}/images/{n}.img" for n in ("system", "vendor", "odm", "vendor_dlkm", "system_dlkm")],
            s + f"create-logical-partition eidolon_seed_a {len('eidolon_seed') * 100}",
            s + f"flash eidolon_seed_a {self.pkg}/images/eidolon_seed.img",
            s + f"create-logical-partition eidolon_extra_a {len('eidolon_extra') * 100}",
            s + f"flash eidolon_extra_a {self.pkg}/images/eidolon_extra.img",
            *[s + f"flash {n}_a {self.pkg}/images/{n}.img" for n in ("boot", "init_boot", "vendor_boot", "dtbo")],
            s + f"--disable-verity --disable-verification flash vbmeta_a {self.pkg}/images/vbmeta.img",
            s + "format:ext4 userdata",
        ]
        self.assertEqual(writes, expected)
        for w in writes:
            self.assertNotRegex(w, r"_b\b|modem|recovery|persist|metadata")

    def test_slot_b_and_existing_seed_is_resized(self):
        self.set_state(vars={"current-slot": "b"},
                       logical=["system_b", "vendor_b", "odm_b", "vendor_dlkm_b", "system_dlkm_b",
                                "eidolon_seed_b", "eidolon_extra_b", "my_product_b", "system_a"])
        r, writes = self.run_install()
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertIn("fastboot -s ABC123 delete-logical-partition my_product_b", writes)
        self.assertIn(f"fastboot -s ABC123 resize-logical-partition eidolon_seed_b {len('eidolon_seed') * 100}", writes)
        self.assertIn(f"fastboot -s ABC123 resize-logical-partition eidolon_extra_b {len('eidolon_extra') * 100}", writes)
        self.assertFalse([w for w in writes if "_a " in w + " "])

    def test_dry_run_writes_nothing(self):
        r, writes = self.run_install("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr + r.stdout)
        self.assertEqual(writes, [])
        self.assertIn("EVERY ANDROID APP AND FILE IS ERASED", r.stdout)
        self.assertIn("delete  system_ext_a", r.stdout)

    def test_no_confirmation_writes_nothing(self):
        r, writes = self.run_install(answer="y\n")
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(writes, [])

    def assert_refused(self, msg, **state):
        self.set_state(**state)
        r, writes = self.run_install()
        self.assertNotEqual(r.returncode, 0, r.stdout)
        self.assertIn(msg, r.stderr)
        self.assertEqual(writes, [])

    def test_refuses_other_serial(self):
        self.assert_refused("serial", props={"ro.serialno": "OTHER"})

    def test_refuses_other_device(self):
        self.assert_refused("not a OnePlus 13", props={"ro.product.device": "lemonade"})

    def test_refuses_locked_bootloader(self):
        self.assert_refused("locked", vars={"unlocked": "no"})

    def test_refuses_pending_merge(self):
        self.assert_refused("merge is pending", vars={"snapshot-update-status": "merging"})

    def test_refuses_bootloader_fastboot(self):
        self.assert_refused("not fastbootd", vars={"is-userspace": "no"})

    def test_refuses_unknown_logical_partition(self):
        self.assert_refused("unknown logical partition", logical=["system_a", "mystery_a"])

    def test_refuses_failed_firmware_check(self):
        self.assert_refused("could not run", fw_rc=2)

    def test_firmware_difference_is_shown_not_fatal(self):
        self.set_state(fw_rc=1)
        r, _ = self.run_install("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("FIRMWARE DIFFERS", r.stdout)

    def test_refuses_firmware_image_in_package(self):
        (self.pkg / "images" / "modem.img").write_bytes(b"x")
        self.write_sums()
        r, writes = self.run_install()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("firmware partition", r.stderr)
        self.assertFalse(self.log.exists())

    def test_refuses_image_off_the_list(self):
        for name in ("recovery", "persist", "vbmeta_system", "xbl_config"):
            with self.subTest(name=name):
                p = self.pkg / "images" / f"{name}.img"
                p.write_bytes(b"x")
                self.write_sums()
                r, _ = self.run_install()
                self.assertNotEqual(r.returncode, 0)
                self.assertFalse(self.log.exists())
                p.unlink()
                self.write_sums()

    def test_refuses_changed_package(self):
        (self.pkg / "images" / "boot.img").write_bytes(b"changed")
        r, _ = self.run_install()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("SHA256SUMS", r.stderr)
        self.assertFalse(self.log.exists())

    def test_refuses_missing_image(self):
        (self.pkg / "images" / "init_boot.img").unlink()
        self.write_sums()
        r, _ = self.run_install()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("init_boot", r.stderr)

    def test_make_package_output_installs(self):
        src = self.tmp / "src"
        (src / "lineage/images").mkdir(parents=True)
        (src / "boot").mkdir()
        for name in ("dtbo", "vbmeta", "vendor", "odm", "vendor_dlkm", "system_dlkm"):
            (src / "lineage/images" / f"{name}.img").write_bytes(name.encode())
        for name in ("boot", "init_boot", "vendor_boot"):
            (src / "boot" / f"{name}.img").write_bytes(name.encode())
        (src / "lineage/firmware-reference.txt").write_text("modem 1 " + "0" * 64 + " x\n")
        (src / "lineage/MANIFEST.txt").write_text("zip=lineage.zip\nbuild=b\nkernel_release=r\n")
        (src / "lineage/system-apex").mkdir()
        (src / "lineage/system-apex/com.android.tethering.capex").write_bytes(b"apex" * 100)
        (src / "gsi.img").write_bytes(b"gsi")
        (src / "seed.erofs").write_bytes(b"seed" * 10)
        (src / "key.pub").write_text("ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIExample test@pc\n")
        (src / "key").write_text("-----BEGIN OPENSSH PRIVATE KEY-----\nx\n")
        out = self.tmp / "made"
        args = ["bash", str(ROOT / "installer/make_package.sh"), "--lineage", str(src / "lineage"),
                "--gsi", str(src / "gsi.img"), "--seed", str(src / "seed.erofs"),
                "--boot", str(src / "boot"), "--out", str(out)]
        r = subprocess.run(args + ["--ssh-key", str(src / "key")], capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("private key", r.stderr)
        r = subprocess.run(args + ["--ssh-key", str(src / "key.pub")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ssh_key=yes", (out / "PACKAGE.txt").read_text())
        cat = subprocess.run(["debugfs", "-R", "cat /ssh/authorized_keys", str(out / "images/eidolon_extra.img")],
                             capture_output=True, text=True)
        self.assertIn("ssh-ed25519 AAAAC3", cat.stdout)
        self.assertIn("lineage_zip=lineage.zip", (out / "PACKAGE.txt").read_text())
        self.assertIn("extra_apex=com.android.tethering.capex", (out / "PACKAGE.txt").read_text())
        ls = subprocess.run(["debugfs", "-R", "ls -p /apex", str(out / "images/eidolon_extra.img")],
                            capture_output=True, text=True)
        self.assertIn("com.android.tethering.capex", ls.stdout)
        self.pkg = out
        r, writes = self.run_install("--dry-run")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("create   eidolon_seed_a  (40 bytes)", r.stdout)
        self.assertEqual(writes, [])

    def test_never_writes_forbidden_names(self):
        text = INSTALL.read_text()
        for name in ("recovery", "metadata", "persist", "vbmeta_system"):
            self.assertIn(name, text.split("FORBIDDEN=(")[1].split(")")[0])


if __name__ == "__main__":
    unittest.main()
