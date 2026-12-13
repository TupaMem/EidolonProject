from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/arch_chroot.sh"
UNUSED_DIR = "/data/local/op13-arch-test-must-not-exist"


class ArchChrootScriptTests(unittest.TestCase):
    def run_script(self, *args: str, **env_extra: str) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory(prefix="op13-chroot-bin-") as temp:
            fake_id = Path(temp) / "id"
            fake_id.write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
            fake_id.chmod(0o755)
            env = {**os.environ, "PATH": f"{temp}:{os.environ['PATH']}", "ARCH_DIR": UNUSED_DIR}
            env.update(env_extra)
            return subprocess.run(
                ["sh", str(SCRIPT), *args], env=env, text=True, capture_output=True, check=False
            )

    def tearDown(self) -> None:
        self.assertFalse(Path(UNUSED_DIR).exists(), "script created the chroot directory")

    def test_syntax(self) -> None:
        result = subprocess.run(["sh", "-n", str(SCRIPT)], capture_output=True, text=True, check=False)
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_status_reports_not_installed(self) -> None:
        result = self.run_script("status")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("installed=no", result.stdout)

    def test_rejects_directory_outside_data_local(self) -> None:
        result = self.run_script("status", ARCH_DIR="/data/media/0/arch")
        self.assertNotEqual(result.returncode, 0)
        result = self.run_script("status", ARCH_DIR="/data/local/../../system")
        self.assertNotEqual(result.returncode, 0)

    def test_install_requires_checksum(self) -> None:
        result = self.run_script("install", ARCH_TARBALL="/nonexistent.tar.gz")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("ARCH_TARBALL_SHA256", result.stderr)

    def test_install_refuses_checksum_mismatch_before_writing(self) -> None:
        with tempfile.TemporaryDirectory(prefix="op13-chroot-tar-") as temp:
            tarball = Path(temp) / "arch.tar.gz"
            tarball.write_bytes(b"not really a tarball")
            wrong = hashlib.sha256(b"something else").hexdigest()
            result = self.run_script("install", ARCH_TARBALL=str(tarball), ARCH_TARBALL_SHA256=wrong)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("SHA-256 mismatch", result.stderr)

    def test_enter_refuses_when_not_installed(self) -> None:
        result = self.run_script("enter")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Not installed", result.stderr)

    def test_enter_uses_private_mount_namespace(self) -> None:
        source = SCRIPT.read_text(encoding="utf-8")
        self.assertIn('exec unshare -m sh "$0" __enter_ns', source)
        self.assertIn("--make-rprivate", source)
        for forbidden in ("dd ", "mkfs", "fastboot", "reboot", "setprop", "/dev/block"):
            self.assertNotIn(forbidden, source)


if __name__ == "__main__":
    unittest.main()
