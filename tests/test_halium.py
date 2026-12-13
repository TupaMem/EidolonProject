from __future__ import annotations

import importlib.util
import re
import struct
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location("inspect_gsi", ROOT / "ci/halium/inspect_gsi.py")
gsi = importlib.util.module_from_spec(spec)
spec.loader.exec_module(gsi)


def elf(machine: int) -> bytes:
    return b"\x7fELF" + b"\x02\x01\x01" + b"\0" * 11 + struct.pack("<H", machine) + b"\0" * 40


def system_tree(base: Path, sdk: str = "36", machine: int = 183, lib64: bool = True) -> Path:
    root = base / "sys"
    (root / "system/bin").mkdir(parents=True)
    (root / "system/build.prop").write_text(
        f"ro.build.version.sdk={sdk}\nro.product.cpu.abilist=arm64-v8a\nro.build.fingerprint=x/y\n")
    (root / "system/bin/init").write_bytes(elf(machine))
    if lib64:
        (root / "system/lib64").mkdir()
    return root


class GsiCheckTests(unittest.TestCase):
    def test_matching_system(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            lines, ok = gsi.check(system_tree(Path(temp)), {"ro.board.api_level": "202504"})
            self.assertTrue(ok, lines)

    def test_system_older_than_vendor_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            lines, ok = gsi.check(system_tree(Path(temp), sdk="36"), {"ro.vendor.api_level": "202604"})
            self.assertFalse(ok)
            self.assertTrue(any("vendor needs at least 37" in l for l in lines))

    def test_32bit_or_other_cpu_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            self.assertFalse(gsi.check(system_tree(Path(temp), machine=40), {"ro.board.api_level": "202504"})[1])
        with tempfile.TemporaryDirectory() as temp:
            self.assertFalse(gsi.check(system_tree(Path(temp), lib64=False), {"ro.board.api_level": "202504"})[1])

    def test_vndk_vendor_needs_vndk_apex(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            vendor = {"ro.vendor.build.version.sdk": "34", "ro.vndk.version": "34"}
            root = system_tree(Path(temp), sdk="36")
            self.assertFalse(gsi.check(root, vendor)[1])
            (root / "system/apex").mkdir()
            (root / "system/apex/com.android.vndk.v34.apex").write_bytes(b"")
            self.assertTrue(gsi.check(root, vendor)[1])

    def test_missing_vendor_level_fails(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            self.assertFalse(gsi.check(system_tree(Path(temp)), {})[1])

    def test_workflow_never_uploads_images(self) -> None:
        workflow = (ROOT / ".github/workflows/halium-gsi.yml").read_text(encoding="utf-8")
        upload = workflow[workflow.index("Upload report"):]
        self.assertIn("/report/", upload)
        self.assertNotIn("/gsi", upload)
        self.assertNotIn("/lineage", upload)
        for uses in re.findall(r"uses: (\S+)", workflow):
            self.assertRegex(uses, r"@[0-9a-f]{40}$")


if __name__ == "__main__":
    unittest.main()
