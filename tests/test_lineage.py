from __future__ import annotations

import bz2
import gzip
import hashlib
import importlib.util
import lzma
import os
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts/live"))
spec = importlib.util.spec_from_file_location("lineage_extract", ROOT / "scripts/lineage/lineage_extract.py")
lx = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(lx)

BS = 4096


# --- tiny protobuf writer ----------------------------------------------------
def _v(n: int) -> bytes:
    out = bytearray()
    while True:
        b = n & 0x7F
        n >>= 7
        out.append(b | (0x80 if n else 0))
        if not n:
            return bytes(out)


def fv(num: int, val: int) -> bytes:
    return _v(num << 3) + _v(val)


def fb(num: int, val: bytes) -> bytes:
    return _v(num << 3 | 2) + _v(len(val)) + val


def make_payload(parts: dict[str, bytes], op_types: dict[str, int] | None = None,
                 groups: list[tuple[str, int, list[str]]] | None = None) -> bytes:
    """Full payload: one operation per partition (type from op_types, default REPLACE_XZ)."""
    op_types = op_types or {}
    blobs = bytearray()
    manifest = fv(3, BS)
    for name, img in parts.items():
        img = img + b"\0" * ((-len(img)) % BS)
        kind = op_types.get(name, lx.OP_REPLACE_XZ)
        if kind == lx.OP_REPLACE_XZ:
            data = lzma.compress(img)
        elif kind == lx.OP_REPLACE_BZ:
            data = bz2.compress(img)
        elif kind in (lx.OP_ZERO,):
            data = b""
        else:
            data = img
        op = fv(1, kind) + fv(2, len(blobs)) + fv(3, len(data)) + fb(6, fv(1, 0) + fv(2, len(img) // BS))
        if data:
            op += fb(8, hashlib.sha256(data).digest())
        blobs += data
        final = img if kind != lx.OP_ZERO else b"\0" * len(img)
        info = fv(1, len(final)) + fb(2, hashlib.sha256(final).digest())
        manifest += fb(13, fb(1, name.encode()) + fb(7, info) + fb(8, op))
    if groups:
        dpm = b"".join(fb(1, fb(1, n.encode()) + fv(2, size) + b"".join(fb(3, m.encode()) for m in members))
                       for n, size, members in groups)
        manifest += fb(15, dpm)
    head = b"CrAU" + struct.pack(">QQI", 2, len(manifest), 0)
    return head + manifest + bytes(blobs)


def fake_kernel() -> bytes:
    head = bytearray(64)
    head[56:60] = b"ARM\x64"
    cfg = gzip.compress(b"CONFIG_IKCONFIG=y\n# CONFIG_PID_NS is not set\n", mtime=0)
    return bytes(head) + b"Linux version 6.6.99-android16-lineage (x) " + b"IKCFG_ST" + cfg + b"IKCFG_ED" + b"\0" * 4096


def boot_img(kernel: bytes) -> bytes:
    hdr = bytearray(4096)
    hdr[:8] = b"ANDROID!"
    struct.pack_into("<4I", hdr, 8, len(kernel), 0, 0, 1584)
    struct.pack_into("<I", hdr, 40, 4)
    return bytes(hdr) + kernel + b"\0" * ((-len(kernel)) % 4096)


def newc(files: dict[str, bytes]) -> bytes:
    out = bytearray()
    for i, (name, data) in enumerate(list(files.items()) + [("TRAILER!!!", b"")]):
        nb = name.encode() + b"\0"
        mode = 0o100644 if name != "TRAILER!!!" else 0
        out += ("070701" + "".join(f"{v:08X}" for v in (i + 1, mode, 0, 0, 1, 0, len(data), 0, 0, 0, 0, len(nb), 0))).encode()
        out += nb + b"\0" * ((-(110 + len(nb))) % 4)
        out += data + b"\0" * ((-len(data)) % 4)
    return bytes(out)


def vendor_boot(ramdisk: bytes) -> bytes:
    page = 4096
    hdr = bytearray(page)
    hdr[:8] = b"VNDRBOOT"
    struct.pack_into("<II", hdr, 8, 4, page)
    struct.pack_into("<I", hdr, 24, len(ramdisk))
    struct.pack_into("<II", hdr, 2096, 2128, 0)
    entry = struct.pack("<III", len(ramdisk), 0, 1) + b"default".ljust(32, b"\0") + b"\0" * 64
    struct.pack_into("<IIII", hdr, 2112, len(entry), 1, len(entry), 0)
    body = ramdisk + b"\0" * ((-len(ramdisk)) % page)
    table = entry + b"\0" * ((-len(entry)) % page)
    return bytes(hdr) + body + table


def lineage_zip(path: Path, payload: bytes, device: str = "OP5D0DL1,OP5D55L1", pre_build: bool = False,
                fingerprint: str = "OnePlus/CPH2653EEA/OP5D55L1:16/BP2A/x:user/release-keys") -> None:
    meta = f"ota-type=AB\npost-build={fingerprint}\npre-device={device}\n"
    if pre_build:
        meta += "pre-build=OnePlus/lineage_dodge/dodge:16/old/z:userdebug/k\n"
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("META-INF/com/android/metadata", meta)
        zf.writestr(zipfile.ZipInfo("payload.bin"), payload, compress_type=zipfile.ZIP_STORED)


def standard_parts() -> dict[str, bytes]:
    ramdisk = gzip.compress(newc({"lib/modules/a.ko": b"A" * 300, "lib/modules/modules.load": b"a.ko\n",
                                  "first_stage_ramdisk/fstab.qcom": b"x"}))
    modem = (b"\0" * 5000 + b"OEM_IMAGE_VERSION_STRING=build-host-1\0" +
             b"QC_IMAGE_VERSION_STRING=MPSS.SUN.1.0-00123-TEST-1\0" + b"\0" * 3000)
    return {"boot": boot_img(gzip.compress(fake_kernel(), mtime=0)), "vendor_boot": vendor_boot(ramdisk),
            "dtbo": b"DTBO" * 100, "modem": modem, "xbl": b"xbl-image" * 50}


class PayloadTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp)

    def test_full_build_is_split_into_os_parts_and_a_firmware_list(self) -> None:
        z = self.tmp / "lineage.zip"
        lineage_zip(z, make_payload(standard_parts(), {"dtbo": lx.OP_REPLACE, "xbl": lx.OP_REPLACE_BZ},
                                    [("qti_dynamic_partitions", 1 << 30, ["dtbo", "system"])]))
        out = self.tmp / "out"
        self.assertEqual(lx.main([str(z), str(out)]), 0)
        self.assertEqual((out / "kernel-release").read_text().strip(), "6.6.99-android16-lineage")
        self.assertIn("# CONFIG_PID_NS is not set", (out / "kernel.config").read_text())
        self.assertTrue((out / "images/boot.img").read_bytes().startswith(b"ANDROID!"))
        self.assertTrue((out / "images/dtbo.img").read_bytes().startswith(b"DTBO"))
        self.assertEqual((out / "modules/vendor_boot/a.ko").read_bytes(), b"A" * 300)
        self.assertEqual((out / "modules/vendor_boot/modules.load").read_text(), "a.ko\n")
        self.assertFalse((out / "modules/vendor_boot/fstab.qcom").exists())
        # Firmware partitions are listed, never extracted.
        self.assertFalse((out / "images/modem.img").exists())
        self.assertFalse((out / "images/xbl.img").exists())
        ref = {l.split()[0]: l.split() for l in (out / "firmware-reference.txt").read_text().splitlines()
               if l and not l.startswith("#")}
        self.assertEqual(sorted(ref), ["modem", "xbl"])
        self.assertEqual(ref["modem"][3], "MPSS.SUN.1.0-00123-TEST-1")
        self.assertEqual(ref["xbl"][3], "-")
        self.assertEqual(len(ref["modem"][2]), 64)
        self.assertIn("device=OP5D0DL1,OP5D55L1", (out / "MANIFEST.txt").read_text())
        layout = (out / "super-layout.txt").read_text().splitlines()[1]
        self.assertEqual(layout, f"qti_dynamic_partitions {1 << 30} 4096 dtbo,system")
        res = subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=out)
        self.assertEqual(res.returncode, 0)

    def test_refuses_an_incremental_update(self) -> None:
        z = self.tmp / "inc.zip"
        lineage_zip(z, make_payload(standard_parts()), pre_build=True)
        self.assertEqual(lx.main([str(z), str(self.tmp / "out")]), 1)

    def test_refuses_operations_that_need_the_old_image(self) -> None:
        z = self.tmp / "diff.zip"
        lineage_zip(z, make_payload(standard_parts(), {"boot": 4}))
        self.assertEqual(lx.main([str(z), str(self.tmp / "out")]), 1)

    def test_refuses_another_device(self) -> None:
        z = self.tmp / "other.zip"
        lineage_zip(z, make_payload(standard_parts()), device="husky")
        self.assertEqual(lx.main([str(z), str(self.tmp / "out")]), 1)

    def test_bad_data_hash_is_caught(self) -> None:
        payload = bytearray(make_payload(standard_parts()))
        payload[-10] ^= 0xFF
        z = self.tmp / "bad.zip"
        lineage_zip(z, bytes(payload))
        self.assertEqual(lx.main([str(z), str(self.tmp / "out")]), 1)

    def test_zero_operation(self) -> None:
        parts = standard_parts()
        parts["odm"] = b"\x55" * BS * 2
        with zipfile.ZipFile(self.tmp / "z.zip", "w") as zf:
            zf.writestr(zipfile.ZipInfo("payload.bin"), make_payload(parts, {"odm": lx.OP_ZERO}))
        with zipfile.ZipFile(self.tmp / "z.zip") as zf, zf.open("payload.bin") as fh:
            p = lx.Payload(fh)
            p.extract("odm", self.tmp / "odm.img")
        self.assertEqual((self.tmp / "odm.img").read_bytes(), b"\0" * BS * 2)

    def test_refuses_a_non_empty_output_folder(self) -> None:
        z = self.tmp / "l.zip"
        lineage_zip(z, make_payload(standard_parts()))
        out = self.tmp / "out"
        out.mkdir()
        (out / "keep").write_text("x")
        self.assertEqual(lx.main([str(z), str(out)]), 1)
        self.assertEqual((out / "keep").read_text(), "x")


class FirmwareCheckTests(unittest.TestCase):
    """installer/firmware_check.sh against fake by-name block files."""

    SCRIPT = ROOT / "installer/firmware_check.sh"

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.blocks = self.tmp / "by-name"
        self.blocks.mkdir()
        self.modem = b"\0" * 100 + b"QC_IMAGE_VERSION_STRING=MPSS.NEW-2\0" + b"\0" * 100
        ref = ("# Low-level firmware in lineage-24.0-20261208-nightly-dodge-signed.zip.\n"
               "# name size sha256 version\n"
               f"modem {len(self.modem)} {hashlib.sha256(self.modem).hexdigest()} MPSS.NEW-2\n"
               f"xbl 4 {hashlib.sha256(b'xbl!').hexdigest()} -\n")
        self.ref = self.tmp / "firmware-reference.txt"
        self.ref.write_text(ref)

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp)

    def run_check(self, *extra: str, prjname: str = "23893", android: str = "16",
                  more_props: str = "") -> subprocess.CompletedProcess:
        props = self.tmp / "build.prop"
        props.write_text(f"ro.build.version.release={android}\nro.build.display.full_id=TEST_16.0.1\n{more_props}")
        env = dict(os.environ, EIDOLON_BLOCK_DIR=str(self.blocks), EIDOLON_SLOT="_a",
                   EIDOLON_PRJNAME=prjname, EIDOLON_OS_PROPS=str(props))
        return subprocess.run(["sh", str(self.SCRIPT), str(self.ref), *extra], env=env,
                              capture_output=True, text=True)

    def test_matching_firmware(self) -> None:
        # Partitions are larger than the image; only the image's length counts.
        (self.blocks / "modem_a").write_bytes(self.modem + b"\xff" * 4096)
        (self.blocks / "xbl_a").write_bytes(b"xbl!" + b"\0" * 100)
        r = self.run_check("--strict")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("same: 2, different: 0", r.stdout)

    def test_older_firmware_warns_with_both_versions(self) -> None:
        old = self.modem.replace(b"MPSS.NEW-2", b"MPSS.OLD-1")
        (self.blocks / "modem_a").write_bytes(old)
        (self.blocks / "xbl").write_bytes(b"xbl!")
        r = self.run_check()
        self.assertEqual(r.returncode, 0)
        self.assertIn("phone has MPSS.OLD-1, LineageOS was made with MPSS.NEW-2", r.stdout)
        self.assertIn("WARNING", r.stdout)
        self.assertEqual(self.run_check("--strict").returncode, 1)
        self.assertEqual((self.blocks / "modem_a").read_bytes(), old)

    def test_china_model_difference_is_a_note_not_a_failure(self) -> None:
        (self.blocks / "modem_a").write_bytes(self.modem.replace(b"MPSS.NEW-2", b"MPSS.CN-2"))
        (self.blocks / "xbl_a").write_bytes(b"xbl?")
        r = self.run_check("--strict", prjname="23821")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("model: PJZ110 (China); installed OS: Android 16, TEST_16.0.1", r.stdout)
        self.assertIn("NOTE: on a PJZ110", r.stdout)

    def test_wrong_android_version_warns(self) -> None:
        (self.blocks / "modem_a").write_bytes(self.modem)
        (self.blocks / "xbl_a").write_bytes(b"xbl!")
        r = self.run_check("--strict", prjname="23821", android="17")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("installed OS is Android 17", r.stdout)

    def test_custom_rom_on_pjz110_goes_by_the_partitions(self) -> None:
        (self.blocks / "modem_a").write_bytes(self.modem.replace(b"MPSS.NEW-2", b"MPSS.OLD-1"))
        (self.blocks / "xbl_a").write_bytes(b"xbl!")
        r = self.run_check("--strict", prjname="23821", more_props="ro.evolution.version=11\n")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("(custom ROM)", r.stdout)
        self.assertIn("does not date the firmware", r.stdout)
        self.assertIn("phone has MPSS.OLD-1", r.stdout)
        self.assertNotIn("NOTE: on a PJZ110", r.stdout)

    def test_missing_partition_is_reported(self) -> None:
        r = self.run_check()
        self.assertIn("not present: 2", r.stdout)


class NoFirmwareWritesTests(unittest.TestCase):
    def test_check_script_only_reads(self) -> None:
        text = (ROOT / "installer/firmware_check.sh").read_text()
        for bad in ("of=", "> /dev", ">/dev/block", "--setrw", "blockdev", "flash", "remount", "rw,"):
            for line in text.splitlines():
                if line.lstrip().startswith("#"):
                    continue
                self.assertNotIn(bad, line)
        mounts = [l for l in text.splitlines() if " mount " in f" {l.strip()} " and not l.lstrip().startswith("#")]
        self.assertTrue(mounts)
        for line in mounts:
            self.assertRegex(line, r"mount -t (erofs -o ro|ext4 -o ro,noload) ")

    def test_workflow_uploads_no_firmware_or_vendor_files(self) -> None:
        text = (ROOT / ".github/workflows/live-lineage.yml").read_text()
        self.assertNotIn("vendor_firmware", text)
        self.assertNotIn("images/modem", text)
        self.assertIn("firmware_partitions_written=none", text)

    def test_extractor_never_keeps_firmware_images(self) -> None:
        self.assertIn("modem", lx.VERSION_PARTITIONS)
        self.assertNotIn("modem", lx.OS_PARTITIONS)
        self.assertTrue(set(lx.KEEP_IMAGES) <= lx.OS_PARTITIONS)


if __name__ == "__main__":
    unittest.main()


class FirmwareSearchTests(unittest.TestCase):
    """Firmware folders taken in the order the build's own ueventd.rc gives."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        v, o = self.tmp / "vendor", self.tmp / "odm"
        (v / "etc").mkdir(parents=True)
        (v / "firmware/wlan").mkdir(parents=True)
        (v / "etc/ueventd.rc").write_text("/dev/x 0660 root root\nfirmware_directories /vendor/firmware_mnt/image/\n")
        (o / "etc/wifi/peach").mkdir(parents=True)
        (o / "vendor/etc/wifi").mkdir(parents=True)
        (o / "firmware").mkdir()
        (o / "etc/ueventd.rc").write_text(
            "firmware_directories /mnt/vendor/persist/copy/ /odm/etc/wifi/ /mnt/vendor/persist/ /vendor/firmware_mnt/image/\n")
        (o / "etc/wifi/peach/bdwlan.elf").write_bytes(b"BDF")
        (o / "vendor/etc/wifi/WCNSS_qcom_cfg.ini").write_text("gEnableX=1\n")
        (o / "firmware/aw882xx_acf.bin").write_bytes(b"AW")
        (v / "firmware/wlan/WCNSS_qcom_cfg.ini").symlink_to("/odm/vendor/etc/wifi/WCNSS_qcom_cfg.ini")
        (v / "firmware/escape").symlink_to("/odm/../../etc/passwd")
        (v / "firmware/elsewhere").symlink_to("/data/vendor/x.bin")
        self.trees = {"vendor": v, "odm": o}

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp)

    def test_search_order_is_androids_then_vendor_then_odm(self) -> None:
        self.assertEqual(lx.ueventd_fw_dirs(self.trees), [
            "/etc/firmware", "/odm/firmware", "/vendor/firmware", "/firmware/image",
            "/vendor/firmware_mnt/image", "/mnt/vendor/persist/copy", "/odm/etc/wifi", "/mnt/vendor/persist"])

    def test_links_into_odm_become_files_and_others_stay(self) -> None:
        fw = self.tmp / "out/vendor_firmware"
        shutil.copytree(self.trees["vendor"] / "firmware", fw, symlinks=True)
        self.assertEqual(lx.resolve_links(fw, self.trees), 1)
        ini = fw / "wlan/WCNSS_qcom_cfg.ini"
        self.assertFalse(ini.is_symlink())
        self.assertEqual(ini.read_text(), "gEnableX=1\n")
        self.assertTrue((fw / "escape").is_symlink())
        self.assertTrue((fw / "elsewhere").is_symlink())

    def test_odm_folders_are_taken_and_persist_is_not(self) -> None:
        fw = self.tmp / "out"
        order = lx.take_fw_dirs(self.trees, fw)
        self.assertEqual(order, ["odm_firmware", "vendor_firmware", "vendor_firmware_mnt_image", "odm_etc_wifi"])
        self.assertEqual((fw / "search-order.txt").read_text().split(), order)
        self.assertEqual((fw / "odm_etc_wifi/peach/bdwlan.elf").read_bytes(), b"BDF")
        self.assertEqual((fw / "odm_firmware/aw882xx_acf.bin").read_bytes(), b"AW")
        self.assertFalse(any("persist" in p.name for p in fw.iterdir()))

    def test_odm_is_unpacked_but_not_kept_as_an_image(self) -> None:
        self.assertIn("odm", lx.WANTED)
        self.assertNotIn("odm", lx.KEEP_IMAGES)


class VendorInfoTests(unittest.TestCase):
    def test_props_and_vintf_hals(self) -> None:
        le = lx
        with tempfile.TemporaryDirectory() as temp:
            tree = Path(temp) / "vendor"
            (tree / "etc/vintf/manifest").mkdir(parents=True)
            (tree / "build.prop").write_text(
                "ro.board.api_level=202504\nro.vendor.build.version.sdk=36\nro.other=1\n# c\n")
            (tree / "etc/vintf/manifest.xml").write_text(
                '<manifest version="8.0" type="device">'
                '<hal format="aidl"><name>android.hardware.power</name><version>5</version>'
                '<fqname>IPower/default</fqname></hal>'
                '<hal format="hidl"><name>vendor.qti.hardware.x</name><transport>hwbinder</transport>'
                '<version>1.0</version><interface><name>IX</name><instance>default</instance></interface></hal>'
                '</manifest>')
            (tree / "etc/vintf/manifest/bad.xml").write_text("<manifest")
            self.assertEqual(le.read_props(tree / "build.prop", le.VENDOR_PROP_KEYS),
                             ["ro.board.api_level=202504", "ro.vendor.build.version.sdk=36"])
            self.assertEqual(le.vintf_hals(tree), [
                "aidl android.hardware.power IPower/default",
                "hidl vendor.qti.hardware.x 1.0 IX/default",
            ])
