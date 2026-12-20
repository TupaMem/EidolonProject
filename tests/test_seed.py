from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RESTORE = ROOT / "installer/eidolon-restore.sh"
SEED = ROOT / "ci/seed"


def restore(*args: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["sh", str(RESTORE), *args], text=True, capture_output=True, check=False)


def make_seed(base: Path) -> Path:
    seed = base / "seed"
    (seed / "etc").mkdir(parents=True)
    (seed / "etc/eidolon-arch").write_text("marker\n")
    (seed / "usr/bin").mkdir(parents=True)
    (seed / "usr/bin/tool").write_text("#!/bin/sh\n")
    os.symlink("usr/bin", seed / "bin")
    return seed


class RestoreTests(unittest.TestCase):
    def test_empty_userdata_is_unpacked_once(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            data = base / "data"
            (data / "lost+found").mkdir(parents=True)
            seed = make_seed(base)
            self.assertEqual(restore("state", str(data)).stdout.strip(), "empty")
            result = restore("unpack", str(data), str(seed))
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((data / "eidolon/arch/etc/eidolon-arch").is_file())
            self.assertTrue((data / "eidolon/arch/bin").is_symlink())
            self.assertFalse((data / "eidolon/arch.partial").exists())
            self.assertEqual(restore("state", str(data)).stdout.strip(), "arch")
            again = restore("unpack", str(data), str(seed))
            self.assertNotEqual(again.returncode, 0)
            self.assertIn("not empty", again.stderr)

    def test_foreign_userdata_is_left_alone(self) -> None:
        for name in ("media", ".hidden", "eidolon"):
            with tempfile.TemporaryDirectory() as temp:
                base = Path(temp)
                data = base / "data"
                (data / name).mkdir(parents=True)
                (data / name / "keep").write_text("user file\n")
                seed = make_seed(base)
                self.assertEqual(restore("state", str(data)).stdout.strip(), "foreign", name)
                result = restore("unpack", str(data), str(seed))
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(sorted(p.name for p in data.iterdir()), [name])
                self.assertEqual((data / name / "keep").read_text(), "user file\n")

    def test_half_done_unpack_is_not_taken_for_arch(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            data = Path(temp) / "data"
            (data / "eidolon/arch.partial/etc").mkdir(parents=True)
            (data / "eidolon/arch.partial/etc/eidolon-arch").write_text("marker\n")
            self.assertEqual(restore("state", str(data)).stdout.strip(), "foreign")

    def test_seed_without_marker_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            data = base / "data"
            data.mkdir()
            seed = base / "seed"
            seed.mkdir()
            result = restore("unpack", str(data), str(seed))
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(list(data.iterdir()), [])

    def test_verify_checks_hash_of_the_first_bytes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            dev = Path(temp) / "dev"
            dev.write_bytes(b"seed-image" + b"\0" * 100)
            import hashlib
            good = hashlib.sha256(b"seed-image").hexdigest()
            self.assertEqual(restore("verify", str(dev), good, "10").returncode, 0)
            self.assertNotEqual(restore("verify", str(dev), good, "11").returncode, 0)
            self.assertNotEqual(restore("verify", str(dev), "xyz", "10").returncode, 0)


class SeedBuildTests(unittest.TestCase):
    def test_build_checks_signature_and_locks_accounts(self) -> None:
        script = (SEED / "build_seed.sh").read_text(encoding="utf-8")
        self.assertIn("VALIDSIG $ALARM_KEY_FPR", script)
        self.assertIn("passwd -l root", script)
        self.assertIn("userdel -r alarm", script)
        self.assertIn('[ "$SIZE" -le "$SEED_MAX_BYTES" ]', script)
        pins = (SEED / "pins.env").read_text(encoding="utf-8")
        self.assertRegex(pins, r"ALARM_KEY_FPR=[0-9A-F]{40}\n")

    def test_seed_brings_no_kernel_or_firmware(self) -> None:
        packages = (SEED / "packages.txt").read_text(encoding="utf-8")
        self.assertNotRegex(packages, r"(?m)^(linux|linux-aarch64|linux-firmware)\b")
        self.assertIn("linux-aarch64 linux-firmware", (SEED / "build_seed.sh").read_text(encoding="utf-8"))

    def test_qemu_init_uses_the_shared_restore_script(self) -> None:
        init = (SEED / "qemu/init").read_text(encoding="utf-8")
        self.assertIn("/eidolon/eidolon-restore.sh state", init)
        self.assertIn("/eidolon/eidolon-restore.sh verify", init)
        self.assertNotRegex(init, r"mkfs|rm -rf|dd ")

    def test_workflow_is_manual_and_actions_are_pinned(self) -> None:
        workflow = (ROOT / ".github/workflows/seed-image.yml").read_text(encoding="utf-8")
        self.assertRegex(workflow, r"on:\n  workflow_dispatch:\n")
        self.assertNotIn("pull_request", workflow)
        for uses in re.findall(r"uses: (\S+)", workflow):
            self.assertRegex(uses, r"@[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
