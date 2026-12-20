"""ci/boot: the super metadata reader against a synthetic super image."""
from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "ci/boot/eidolon-lp.c"

MAX_META = 65536


def lp_metadata(parts: list[tuple[str, list[tuple[int, int, int, int]]]], minor: int = 2) -> bytes:
    """parts: (name, [(sectors, type, target_sector, source)])."""
    pe, ee = b"", b""
    n_ext = 0
    for name, extents in parts:
        pe += name.encode().ljust(36, b"\0") + struct.pack("<IIII", 0, n_ext, len(extents), 0)
        for sectors, typ, target, source in extents:
            ee += struct.pack("<QIQI", sectors, typ, target, source)
            n_ext += 1
    ge = b"default".ljust(36, b"\0") + struct.pack("<IQ", 0, 0)
    tables = pe + ee + ge
    header_size = 256 if minor >= 2 else 128
    hdr = struct.pack("<IHHI", 0x414C5030, 10, minor, header_size) + b"\0" * 32
    hdr += struct.pack("<I", len(tables)) + b"\0" * 32
    hdr += struct.pack("<III", 0, len(parts), 52)
    hdr += struct.pack("<III", len(pe), n_ext, 24)
    hdr += struct.pack("<III", len(pe) + len(ee), 1, 48)
    hdr += struct.pack("<III", len(tables), 0, 64)
    hdr = hdr.ljust(header_size, b"\0")
    return (hdr + tables).ljust(MAX_META, b"\0")


def super_image(path: Path, slots: list[bytes]) -> None:
    geo = struct.pack("<II", 0x616C4467, 52) + b"\0" * 32 + struct.pack("<III", MAX_META, len(slots), 4096)
    with path.open("wb") as f:
        f.write(b"\0" * 4096)
        f.write(geo.ljust(4096, b"\0") * 2)
        for m in slots:
            f.write(m)
        f.truncate(8 * 1024 * 1024)


class LpToolTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cc = shutil.which("cc") or shutil.which("gcc") or shutil.which("clang")
        if not cc:
            raise unittest.SkipTest("no C compiler")
        cls.tmp = Path(tempfile.mkdtemp())
        cls.tool = cls.tmp / "eidolon-lp"
        subprocess.run([cc, "-O2", "-Wall", "-Wextra", "-Werror", "-o", str(cls.tool), str(SRC)], check=True)
        slot_a = lp_metadata([
            ("system_a", [(2048, 0, 4096, 0)]),
            ("eidolon_seed_a", [(1000, 0, 8192, 0)]),
            ("vendor_a", [(100, 0, 10000, 0), (50, 1, 0, 0), (20, 0, 12000, 0)]),
        ])
        slot_b = lp_metadata([("system_b", [(10, 0, 20000, 0)])], minor=0)
        cls.super = cls.tmp / "super.img"
        super_image(cls.super, [slot_a, slot_b])

    def run_tool(self, *args):
        return subprocess.run([str(self.tool), *args], capture_output=True, text=True)

    def test_list(self):
        r = self.run_tool("list", str(self.super), "0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(),
                         ["system_a 1048576 1", "eidolon_seed_a 512000 1", "vendor_a 87040 3"])
        r = self.run_tool("list", str(self.super), "1")
        self.assertEqual(r.stdout.splitlines(), ["system_b 5120 1"])

    def test_range_single_extent(self):
        r = self.run_tool("range", str(self.super), "0", "eidolon_seed_a")
        self.assertEqual(r.stdout.strip(), f"{8192 * 512} {1000 * 512}")

    def test_range_refuses_several_extents(self):
        r = self.run_tool("range", str(self.super), "0", "vendor_a")
        self.assertEqual(r.returncode, 2)
        self.assertIn("single extent", r.stderr)

    def test_dm_table(self):
        r = self.run_tool("table", str(self.super), "0", "vendor_a")
        self.assertEqual(r.stdout.splitlines(), [
            f"0 100 linear {self.super} 10000",
            "100 50 zero",
            f"150 20 linear {self.super} 12000",
        ])

    def test_refusals(self):
        self.assertIn("no such partition", self.run_tool("range", str(self.super), "0", "nope").stderr)
        self.assertIn("slot out of range", self.run_tool("list", str(self.super), "2").stderr)
        plain = self.tmp / "plain.img"
        plain.write_bytes(b"\0" * 65536)
        self.assertIn("no liblp geometry", self.run_tool("list", str(plain), "0").stderr)

    def test_bounds(self):
        bad = bytearray(lp_metadata([("x_a", [(1, 0, 1, 0)])]))
        struct.pack_into("<III", bad, 80, 0, 1000, 52)   # more partitions than the tables hold
        path = self.tmp / "bad.img"
        super_image(path, [bytes(bad)])
        r = self.run_tool("list", str(path), "0")
        self.assertEqual(r.returncode, 2)
        self.assertIn("out of bounds", r.stderr)

    def test_other_block_device_refused(self):
        path = self.tmp / "multi.img"
        super_image(path, [lp_metadata([("x_a", [(1, 0, 1, 1)])])])
        self.assertIn("another block device", self.run_tool("table", str(path), "0", "x_a").stderr)


if __name__ == "__main__":
    unittest.main()


import sys  # noqa: E402

sys.path.insert(0, str(ROOT / "ci/boot"))
import ramdisk  # noqa: E402


class RamdiskTests(unittest.TestCase):
    def test_swap_keeps_everything_else(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            src = ramdisk.write([
                {"name": "lib", "mode": 0o040755, "data": b""},
                {"name": "lib/modules/a.ko", "mode": 0o100644, "data": b"old-a"},
                {"name": "lib/modules/modules.load", "mode": 0o100644, "data": b"a.ko\n"},
                {"name": "first_stage_ramdisk/fstab.qcom", "mode": 0o100640, "data": b"fstab"},
            ])
            (t / "in.cpio").write_bytes(src)
            (t / "mods/extra").mkdir(parents=True)
            (t / "mods/extra/a.ko").write_bytes(b"new-a")
            self.assertEqual(ramdisk.swap_modules(t / "in.cpio", t / "out.cpio", t / "mods"), 1)
            out = {e["name"]: e for e in ramdisk.read((t / "out.cpio").read_bytes())}
            self.assertEqual(out["lib/modules/a.ko"]["data"], b"new-a")
            self.assertEqual(out["lib/modules/modules.load"]["data"], b"a.ko\n")
            self.assertEqual(out["first_stage_ramdisk/fstab.qcom"]["mode"], 0o100640)

    def test_swap_refuses_missing_module(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            (t / "in.cpio").write_bytes(ramdisk.write([{"name": "lib/modules/b.ko", "mode": 0o100644, "data": b"x"}]))
            (t / "mods").mkdir()
            with self.assertRaises(ValueError):
                ramdisk.swap_modules(t / "in.cpio", t / "out.cpio", t / "mods")

    def test_cpio_tool_reads_our_archive(self):
        if not shutil.which("cpio"):
            self.skipTest("no cpio")
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            (t / "f").write_text("hello")
            (t / "spec").write_text(f"dir bin 0755\nfile init {t / 'f'} 0755\nlink bin/sh busybox\n")
            ramdisk.pack(t / "a.cpio", t / "spec")
            r = subprocess.run(["cpio", "-it"], input=(t / "a.cpio").read_bytes(), capture_output=True)
            self.assertEqual(r.stdout.decode().split(), ["bin", "init", "bin/sh"])

    def test_workflow_never_uploads_vendor_boot(self):
        wf = (ROOT / ".github/workflows/boot-images.yml").read_text()
        keep = wf.split("Keep only our own images")[1].split("Upload")[0]
        self.assertNotIn("vendor_boot.img", keep.replace("# vendor_boot", ""))
        self.assertIn("upload/", wf.split("upload-artifact")[1])

    def test_init_never_formats(self):
        text = (ROOT / "ci/boot/init").read_text()
        for word in ("mkfs", "mke2fs", "rm -rf", "dd ", "format"):
            self.assertNotIn(word, text.replace("formats or deletes", ""))
