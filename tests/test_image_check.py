"""scripts/ci/image_check.py and qemu_boot.py on small made-up images (no QEMU run)."""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import shutil
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def load(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)
    return mod


patcher = load("eidolon_live_patch", ROOT / "scripts/live/eidolon_live_patch.py")
check = load("image_check", ROOT / "scripts/ci/image_check.py")
qboot = load("qemu_boot", ROOT / "scripts/ci/qemu_boot.py")

CONFIG = "\n".join(f"CONFIG_{o}=y" for o in (
    "BLK_DEV_INITRD", "RD_LZ4", "EROFS_FS", "EROFS_FS_ZIP", "OVERLAY_FS", "BLK_DEV_LOOP", "TMPFS",
    "PROC_FS", "EXT4_FS", "SERIAL_AMBA_PL011_CONSOLE", "PCI_HOST_GENERIC")) + "\n"


def fake_kernel(config: str = CONFIG) -> bytes:
    head = bytearray(64)
    head[56:60] = b"ARM\x64"
    return (bytes(head) + b"Linux version 6.6.1-test (x)\0" + b"IKCFG_ST" + gzip.compress(config.encode())
            + b"IKCFG_ED" + b"\0" * 1024)


def fake_busybox() -> bytes:
    elf = bytearray(64)
    elf[:6] = b"\x7fELF\x02\x01"
    struct.pack_into("<H", elf, 18, 183)
    return bytes(elf)


def newc(entries) -> bytes:
    return patcher.newc(entries)


@unittest.skipUnless(shutil.which("lz4"), "lz4 tool missing")
class ImageCheckTests(unittest.TestCase):
    def make(self, d: Path, kernel: bytes, init: str = "busybox", root: bytes | None = None) -> Path:
        base = newc([("init", 0o100755, b"#!/bin/busybox sh\necho stage2\n"),
                     ("bin", 0o040755, b""), ("bin/busybox", 0o100755, fake_busybox())])
        stock = patcher.make_boot_v3(kernel, b"\0" * 16, 0, b"")
        (d / "stock.img").write_bytes(stock)
        sha = hashlib.sha256(root or b"r").hexdigest()
        img, _ = patcher.direct_image(base, stock, sha, patcher.DEFAULT_ROOT_URL, init=init, root=root)
        (d / "direct.img").write_bytes(img)
        return d / "direct.img"

    def run_check(self, d: Path, *extra: str) -> tuple[int, str]:
        rep = d / "report.md"
        rc = check.main(["--image", str(d / "direct.img"), "--stock-boot", str(d / "stock.img"),
                         "--report", str(rep), *extra])
        return rc, rep.read_text()

    def test_good_image_passes(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            self.make(d, fake_kernel(), root=b"root bytes")
            rc, rep = self.run_check(d)
            self.assertEqual(rc, 0, rep)
            self.assertIn("root packed inside", rep)
            self.assertIn("identical to the kernel of stock.img", rep)

    def test_systemd_needs_devtmpfs(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            self.make(d, fake_kernel(), init="systemd")
            rc, rep = self.run_check(d, "--init", "systemd")
            self.assertEqual(rc, 1)
            self.assertIn("CONFIG_DEVTMPFS is not set", rep)

    def test_other_kernel_and_size_limit(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            self.make(d, fake_kernel())
            other = patcher.make_boot_v3(fake_kernel(CONFIG + "CONFIG_X=y\n"), b"\0" * 16, 0, b"")
            (d / "stock.img").write_bytes(other)
            (d / "p.toml").write_text("# test\n[fastboot]\nmax_download_size = 4096\n")
            rc, rep = self.run_check(d, "--profile", str(d / "p.toml"))
            self.assertEqual(rc, 1)
            self.assertIn("differs from the kernel of stock.img", rep)
            self.assertIn("over the bootloader buffer", rep)
            (d / "stock.img").unlink()
            self.make(d, fake_kernel())
            rc, rep = self.run_check(d, "--profile", str(d / "p.toml"), "--size-warn")
            self.assertEqual(rc, 0, rep)

    def test_qemu_boot_reads_the_image_like_the_bootloader(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            img = self.make(d, fake_kernel())
            kernel, ramdisk, cmdline = qboot.split_image(img.read_bytes())
            self.assertEqual(kernel, fake_kernel())
            self.assertEqual(ramdisk[:4], qboot.LZ4_LEGACY)
            self.assertIn("eidolon.direct=1", cmdline)
            # A vendor_boot v4 with two ramdisk fragments (one gzip, one lz4).
            frag1 = gzip.compress(newc([("a", 0o100644, b"1")]))
            frag2 = subprocess.run(["lz4", "-l", "-c"], input=newc([("b", 0o100644, b"2")]),
                                   stdout=subprocess.PIPE, check=True).stdout
            page = 4096
            section = frag1 + frag2
            hdr = bytearray(2128)
            hdr[:8] = b"VNDRBOOT"
            struct.pack_into("<II", hdr, 8, 4, page)
            struct.pack_into("<I", hdr, 24, len(section))
            cl = b"console=ttyMSM0,115200n8 earlycon=msm_geni_serial,0xa94000 androidboot.hardware=qcom"
            hdr[28:28 + len(cl)] = cl
            struct.pack_into("<II", hdr, 2096, 2128, 0)
            struct.pack_into("<III", hdr, 2112, 2 * 108, 2, 108)
            img_v = bytearray(hdr) + b"\0" * (page - len(hdr)) + section
            img_v += b"\0" * (-len(img_v) % page)
            table = bytearray(2 * 108)
            struct.pack_into("<II", table, 0, len(frag1), 0)
            struct.pack_into("<II", table, 108, len(frag2), len(frag1))
            img_v += table
            vr, vcl = qboot.vendor_parts(bytes(img_v))
            self.assertEqual(vcl, "androidboot.hardware=qcom")
            self.assertEqual(vr[:4], qboot.LZ4_LEGACY)
            out = subprocess.run(["lz4", "-dc"], input=vr, stdout=subprocess.PIPE, check=True).stdout
            self.assertIn(b"a\0", out)
            self.assertIn(b"b\0", out)


if __name__ == "__main__":
    unittest.main()
