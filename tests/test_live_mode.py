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
LIVE = ROOT / "ci/live"
SCRIPTS = ROOT / "scripts/live"

spec = importlib.util.spec_from_file_location("eidolon_live_patch", SCRIPTS / "eidolon_live_patch.py")
patcher = importlib.util.module_from_spec(spec)
assert spec.loader is not None
spec.loader.exec_module(patcher)

SLOT = 1 << 20


def fake_image(tag: bytes = b"stock") -> bytes:
    head = bytearray(64)
    head[56:60] = b"ARM\x64"
    return bytes(head) + b"Linux version 6.6.144-android15-test (x) " + tag + b"\0" * 4096


def boot_img(kernel: bytes, version: int = 4) -> bytes:
    hdr = bytearray(4096)
    hdr[:8] = b"ANDROID!"
    struct.pack_into("<4I", hdr, 8, len(kernel), 0, 0, 1584 if version == 4 else 1580)
    struct.pack_into("<I", hdr, 40, version)
    pad = b"\0" * ((-len(kernel)) % 4096)
    return bytes(hdr) + kernel + pad


def template(slot: int = SLOT) -> bytes:
    marker = patcher.SLOT_MAGIC + str(slot).rjust(20).encode()
    kernel = fake_image(b"stage1") + b"cpio-before" + marker + b"\0" * (slot - len(marker)) + b"cpio-after"
    return boot_img(kernel)


SHA = "ab" * 32


class PatcherTests(unittest.TestCase):
    def test_patch_round_trip(self) -> None:
        tpl = template()
        out, release = patcher.patch(tpl, boot_img(fake_image()), SHA, patcher.DEFAULT_ROOT_URL)
        self.assertEqual(release, "6.6.144-android15-test")
        self.assertEqual(len(out), len(tpl))
        off = tpl.find(patcher.SLOT_MAGIC)
        self.assertEqual(out[:off], tpl[:off])
        self.assertEqual(out[off + SLOT:], tpl[off + SLOT:])
        slot = out[off:off + SLOT]
        self.assertEqual(slot[:16], patcher.PAYLOAD_MAGIC)
        length = int(slot[16:36].decode().strip())
        digest = slot[36:100].decode()
        cpio = slot[128:128 + length]
        self.assertEqual(hashlib.sha256(cpio).hexdigest(), digest)
        self.assertFalse(any(slot[128 + length:]))
        self.assertIn(b"stock/Image.gz", cpio)
        self.assertIn(b"ROOT_SHA256=" + SHA.encode(), cpio)
        self.assertIn(b"TRAILER!!!", cpio)

    def test_cpio_unpacks_with_cpio_tool(self) -> None:
        if not shutil.which("cpio"):
            self.skipTest("cpio not installed")
        image = fake_image()
        payload = patcher.build_payload(image, b"ROOT_SHA256=x\n", SLOT)
        length = int(payload[16:36].decode().strip())
        with tempfile.TemporaryDirectory() as tmp:
            subprocess.run(["cpio", "-idm", "--quiet"], input=payload[128:128 + length], cwd=tmp, check=True)
            got = gzip.decompress((Path(tmp) / "stock/Image.gz").read_bytes())
            self.assertEqual(got, image)
            self.assertEqual((Path(tmp) / "stock/meta.env").read_bytes(), b"ROOT_SHA256=x\n")

    def test_patched_template_cannot_be_patched_again(self) -> None:
        out, _ = patcher.patch(template(), boot_img(fake_image()), SHA, patcher.DEFAULT_ROOT_URL)
        with self.assertRaises(patcher.PatchError):
            patcher.patch(out, boot_img(fake_image()), SHA, patcher.DEFAULT_ROOT_URL)

    def test_rejects_double_marker(self) -> None:
        tpl = template() + patcher.SLOT_MAGIC
        with self.assertRaises(patcher.PatchError):
            patcher.find_slot(tpl)

    def test_rejects_non_arm64_kernel(self) -> None:
        with self.assertRaises(patcher.PatchError):
            patcher.patch(template(), boot_img(b"\0" * 8192), SHA, patcher.DEFAULT_ROOT_URL)

    def test_gzip_stock_kernel_is_unpacked(self) -> None:
        image = fake_image()
        self.assertEqual(patcher.decompress_kernel(gzip.compress(image)), image)

    def test_rejects_old_header(self) -> None:
        with self.assertRaises(patcher.PatchError):
            patcher.boot_kernel(boot_img(fake_image(), version=2))

    def test_rejects_kernel_bigger_than_slot(self) -> None:
        big = fake_image() + bytes(range(256)) * 8192
        with self.assertRaises(patcher.PatchError):
            patcher.patch(template(slot=4096), boot_img(big), SHA, patcher.DEFAULT_ROOT_URL)

    def test_meta_only_accepts_the_usb_link_address(self) -> None:
        for url in ("http://10.0.0.1:8000/x", "http://172.16.42.2:8000/a b", "https://172.16.42.2:8000/x"):
            with self.assertRaises(patcher.PatchError):
                patcher.make_meta(SHA, url, "r")
        with self.assertRaises(patcher.PatchError):
            patcher.make_meta("AB" * 32, patcher.DEFAULT_ROOT_URL, "r")
        self.assertIn(b"SHELL_ONLY=1", patcher.make_meta(SHA, patcher.DEFAULT_ROOT_URL, "r", True))

    def test_probe_goes_into_meta_and_both_stages_read_it(self) -> None:
        for probe in patcher.PROBES:
            self.assertIn(f"PROBE={probe}\n".encode(),
                          patcher.make_meta(SHA, patcher.DEFAULT_ROOT_URL, "r", True, probe))
        with self.assertRaises(patcher.PatchError):
            patcher.make_meta(SHA, patcher.DEFAULT_ROOT_URL, "r", True, "x; reboot")
        s1 = (LIVE / "stage1/init").read_text()
        s2 = (LIVE / "stage2/init").read_text()
        self.assertIn('"$PROBE" = stage1', s1)
        self.assertIn('    kexec|init) probe_restart', s2)
        self.assertIn('[ "$PROBE" = modules ] && probe_restart', s2)
        # With no USB controller, stage 2 powers off (default) or restarts, except under QEMU.
        tail = s2.split("no USB device controller came up")[1].split("\nfi\n")[0]
        self.assertIn("/bin/eidolon-reboot poweroff", tail)
        self.assertIn("/bin/eidolon-reboot recovery", tail)
        self.assertIn('left=$((T0 + USB_BASE + 30 * code - $(cut -d. -f1 /proc/uptime)))', tail)
        self.assertLess(s2.index('T0="$(cut -d. -f1 /proc/uptime)"'), s2.index("load_list /lib/modules\n"))
        slow = s2.split('SLOW_MODULES="')[1].split('"')[0].split()
        self.assertEqual(len(slow), 132)
        self.assertEqual(len(set(slow)), 132)
        self.assertEqual(slow[slow.index("secure_buffer") - 1], "qcom_ice")
        self.assertLess(slow.index("secure_buffer"), slow.index("dwc3-msm"))
        self.assertEqual(slow.index("rpmh-regulator") + 1, 40)
        self.assertIn('DEBUG_BIND="rpmh-regulator"', s2)
        self.assertIn('DEBUG_SKIP_RAIL="ldob5"', s2)
        self.assertIn('DEBUG_LATE_RAIL="ldob5"', s2)
        self.assertLess(s2.index('log "binding rail $DEBUG_LATE_RAIL'), s2.index('UDC=""\ni=0'))
        # No long pauses left in the module walk (builds 17 to 22 had 5 s each).
        walk = s2[s2.index("bind_one_at_a_time() {"):s2.index("# Anything else either list still has.")]
        self.assertEqual(walk.count("sleep"), 1)
        self.assertIn("sleep 1", walk)
        self.assertIn('log "binding rail $DEBUG_LATE_RAIL in 3 s"\n    sleep 3', s2)
        self.assertIn("/sys/bus/platform/drivers/qcom,rpmh-regulator", s2)
        blk = s2[s2.index("is_blocked() {"):s2.index("\n}\n", s2.index("is_blocked() {")) + 3]
        for name, want in (("rpmh-regulator", 1), ("ufshcd-core", 0), ("pmic-pon-log", 1)):
            rc = subprocess.run(["sh", "-c", 'DEBUG_BLOCK=""\n' + blk + f'is_blocked {name}'])
            self.assertEqual(rc.returncode, want, name)
        self.assertIn('USB_FAIL) case "$v" in signal|poweroff|restart) USB_FAIL="$v"', s2)
        self.assertIn("USB_FAIL=signal\n", s2)
        self.assertIn("fw_devlink=permissive", s1)
        self.assertIn("fw_devlink.strict=*|", s1)
        # dwc3-msm only starts its gadget once "peripheral" is written to its mode
        # file, as LineageOS's recovery does (init.qcom.recovery.rc).
        self.assertIn('for m in /sys/bus/platform/devices/*.ssusb/mode; do', s2)
        self.assertIn('echo peripheral > "$m"', s2)

    def test_efs_goes_into_meta_only_when_asked(self) -> None:
        self.assertNotIn(b"EFS=", patcher.make_meta(SHA, patcher.DEFAULT_ROOT_URL, "r"))
        self.assertIn(b"EFS=1\n", patcher.make_meta(SHA, patcher.DEFAULT_ROOT_URL, "r", efs=True))
        s2 = (LIVE / "stage2/init").read_text()
        self.assertIn('EFS) [ "$v" = 1 ] && EFS=1', s2)
        self.assertIn('[ "$EFS" = 1 ] && copy_efs_modules', s2)

    def test_usb_fail_goes_into_meta(self) -> None:
        meta = patcher.make_meta(SHA, patcher.DEFAULT_ROOT_URL, "r", True)
        self.assertIn(b"USB_FAIL=signal\n", meta)
        meta = patcher.make_meta(SHA, patcher.DEFAULT_ROOT_URL, "r", True, None, "restart")
        self.assertIn(b"USB_FAIL=restart\n", meta)
        with self.assertRaises(patcher.PatchError):
            patcher.make_meta(SHA, patcher.DEFAULT_ROOT_URL, "r", True, None, "halt; x")
        c = (LIVE / "tools/eidolon-reboot.c").read_text()
        self.assertIn("LINUX_REBOOT_CMD_POWER_OFF", c)
        restart2 = c.index("LINUX_REBOOT_CMD_RESTART2")
        restart = c.index("LINUX_REBOOT_CMD_RESTART,")
        self.assertLess(restart2, restart)
        self.assertIn("perror(\"eidolon-reboot: restart2\")", c[restart2:restart])
        self.assertIn("return 1;", c[restart2:restart])

    def test_cli_refuses_to_overwrite(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "tpl.img").write_bytes(template())
            (t / "boot.img").write_bytes(boot_img(fake_image()))
            (t / "out.img").write_bytes(b"keep")
            rc = patcher.main(["patch", "--template", str(t / "tpl.img"), "--stock-boot", str(t / "boot.img"),
                               "--root-sha256", SHA, "-o", str(t / "out.img")])
            self.assertEqual(rc, 1)
            self.assertEqual((t / "out.img").read_bytes(), b"keep")


class BootconfigToolTests(unittest.TestCase):
    def setUp(self) -> None:
        if not shutil.which("cc"):
            self.skipTest("no C compiler")
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)
        self.tool = self.dir / "eidolon-bootconfig"
        subprocess.run(["cc", "-O2", "-Wall", "-Werror", "-o", str(self.tool),
                        str(LIVE / "tools/eidolon-bootconfig.c")], check=True)

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_trailer_matches_kernel_format(self) -> None:
        initrd = self.dir / "initrd"
        initrd.write_bytes(b"CPIO")
        text = self.dir / "bc.txt"
        text.write_text('androidboot.hardware = "qcom"\nandroidboot.slot_suffix = "_a"\n')
        subprocess.run([str(self.tool), str(initrd), str(text)], check=True)
        data = initrd.read_bytes()
        self.assertEqual(data[-12:], b"#BOOTCONFIG\n")
        self.assertEqual(len(data) % 4, 0)
        size, csum = struct.unpack("<II", data[-20:-12])
        body = data[-20 - size:-20]
        self.assertEqual(sum(body) & 0xFFFFFFFF, csum)
        self.assertTrue(body.startswith(text.read_bytes() + b"\0"))
        self.assertEqual(data[:-20 - size], b"CPIO")

    def test_refuses_second_trailer(self) -> None:
        initrd = self.dir / "initrd"
        initrd.write_bytes(b"CPIO")
        text = self.dir / "bc.txt"
        text.write_text("a = 1\n")
        subprocess.run([str(self.tool), str(initrd), str(text)], check=True)
        second = subprocess.run([str(self.tool), str(initrd), str(text)], capture_output=True)
        self.assertNotEqual(second.returncode, 0)


class LiveScriptTests(unittest.TestCase):
    def test_stage1_has_no_slot_marker_or_payload_magic_literally(self) -> None:
        for name in ("stage1/init", "stage2/init"):
            text = (LIVE / name).read_bytes()
            self.assertNotIn(patcher.SLOT_MAGIC, text, name)
            self.assertNotIn(patcher.PAYLOAD_MAGIC, text, name)

    def test_build_script_uses_the_patcher_slot_marker(self) -> None:
        text = (LIVE / "build_live_template.sh").read_text()
        self.assertIn('SLOT_MAGIC="' + patcher.SLOT_MAGIC.decode() + '"', text)
        self.assertIn("INITRAMFS_COMPRESSION_NONE", text)

    def test_stage1_kernel_drives_no_phone_storage(self) -> None:
        lines = (LIVE / "stage1.config").read_text().splitlines()
        on = {l.split("=")[0] for l in lines if l.startswith("CONFIG_") and not l.endswith("=n")}
        for bad in ("CONFIG_SCSI_UFSHCD", "CONFIG_MMC", "CONFIG_USB", "CONFIG_BLOCK", "CONFIG_DRM"):
            self.assertNotIn(bad, on)
        self.assertIn("CONFIG_KEXEC", on)
        self.assertIn("CONFIG_RANDOMIZE_BASE", on)

    def test_stage2_never_mounts_phone_storage_writable(self) -> None:
        text = (LIVE / "stage2/init").read_text()
        self.assertIn("*ufs*|*rpmb*|*sdhci*|*mmc*", text)
        self.assertIn("blockdev --setro", text)
        self.assertNotIn("/dev/block/by-name", text)
        self.assertNotIn("userdata", text)
        for line in text.splitlines():
            if line.strip().startswith("mount ") and "/dev/sd" in line:
                self.fail(line)

    def test_no_phone_pull_script_is_needed(self) -> None:
        self.assertFalse((SCRIPTS / "pull_stock.sh").exists())
        for doc in ("docs/LIVE_MODE.md", "README.md"):
            self.assertNotIn("pull_stock.sh", (ROOT / doc).read_text(), doc)

    def test_payload_modules_win_over_the_bootloader_ones(self) -> None:
        text = (LIVE / "stage1/init").read_text()
        self.assertLess(text.index("stock/modules.cpio.gz"), text.index("for f in /lib/modules/*"))

    def test_first_stage_modules_round_trip(self) -> None:
        if not shutil.which("cpio"):
            self.skipTest("cpio not installed")
        with tempfile.TemporaryDirectory() as tmp:
            mods = Path(tmp) / "m"
            mods.mkdir()
            (mods / "a.ko").write_bytes(b"A" * 100)
            (mods / "modules.load").write_text("a.ko\n")
            archive = patcher.modules_archive(mods)
            payload = patcher.build_payload(fake_image(), b"X=1\n", SLOT, archive)
            length = int(payload[16:36].decode().strip())
            out = Path(tmp) / "o"
            out.mkdir()
            subprocess.run(["cpio", "-idm", "--quiet"], input=payload[128:128 + length], cwd=out, check=True)
            unpacked = Path(tmp) / "u"
            unpacked.mkdir()
            subprocess.run(["cpio", "-idm", "--quiet"],
                           input=gzip.decompress((out / "stock/modules.cpio.gz").read_bytes()), cwd=unpacked, check=True)
            self.assertEqual((unpacked / "lib/modules/a.ko").read_bytes(), b"A" * 100)
            self.assertEqual((unpacked / "lib/modules/modules.load").read_text(), "a.ko\n")

    def test_loader_follows_dependency_chains_in_any_order(self) -> None:
        # Same order as LineageOS's modules.load.recovery: secure_buffer needs
        # qcom-scm, which needs gh_rm_drv, and both come after it.
        init = (LIVE / "stage2/init").read_text()
        start = init.index("is_loaded() {")
        end = init.index("\n}\n", init.index("load_list() {")) + 3
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            (t / "run").mkdir()
            (t / "sys").mkdir()
            (t / "m").mkdir()
            deps = {"secure_buffer": "qcom_scm", "qcom-scm": "gh_rm_drv", "gh_rm_drv": "", "broken": "missing"}
            for name in deps:
                (t / "m" / f"{name}.ko").write_text(deps[name])
            (t / "m/modules.load").write_text("secure_buffer.ko\nqcom-scm.ko\ngh_rm_drv.ko\nbroken.ko\n")
            fn = init[start:end].replace("/sys/module", f"{t}/sys").replace("/run/", f"{t}/run/")
            script = (
                f"insmod() {{ d=$(cat \"$1\"); n=$(basename \"$1\" .ko | tr - _); "
                f"if [ -n \"$d\" ] && [ ! -d {t}/sys/$d ]; then echo \"$n: Unknown symbol\" >&2; return 1; fi; "
                f"mkdir {t}/sys/$n; }}\n"
                "is_blocked() { return 1; }\nlog() { echo \"$*\"; }\n"
                f"{fn}\n: > {t}/run/eidolon-modules.err\nload_list {t}/m\n"
            )
            out = subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout
            self.assertEqual(sorted(p.name for p in (t / "sys").iterdir()), ["gh_rm_drv", "qcom_scm", "secure_buffer"])
            self.assertIn("3 loaded, 1 failed", out)
            err = (t / "run/eidolon-modules.err").read_text()
            self.assertIn("broken: Unknown symbol", err)
            self.assertNotIn("secure_buffer", err)

    def test_usb_code_names_the_first_missing_step(self) -> None:
        init = (LIVE / "stage2/init").read_text()
        fns = init[init.index("is_bound() {"):init.index("\n}\n", init.index("usb_code() {")) + 3]
        rep = "c42d000.qcom,spmi:qcom,pmih010x@7:eusb2-repeater@fd00"
        before = ["88e0000.qcom,msm-eud", "16500000.rsc:drv@2:rpmh-regulator-ldob5",
                  "16500000.rsc:drv@2:rpmh-regulator-ldob15"]
        after = ["88e3000.hsphy", "88e8000.ssphy", "a600000.ssusb", "a600000.dwc3"]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            def code(module=True, bound_before=3, device=True, driver=True,
                     deferred=False, rep_bound=False, bound_after=0) -> str:
                for d in list(root.iterdir()):
                    shutil.rmtree(d)
                mods, devs, drvs, dbg = (root / n for n in ("module", "devices", "drivers", "debug"))
                for d in (mods, devs, drvs, dbg):
                    d.mkdir()
                if module:
                    (mods / "dwc3_msm").mkdir()
                for i, n in enumerate(before):
                    (devs / n).mkdir()
                    if i < bound_before:
                        (devs / n / "driver").mkdir()
                for i, n in enumerate(after):
                    (devs / n).mkdir()
                    if i < bound_after:
                        (devs / n / "driver").mkdir()
                if device:
                    (devs / rep).mkdir()
                    if rep_bound:
                        (devs / rep / "driver").mkdir()
                if driver:
                    (drvs / "eusb2-repeater").mkdir()
                (dbg / "devices_deferred").write_text(rep + "\tvdd3\n" if deferred else "")
                script = fns.replace("/sys/module", str(mods)).replace(
                    "/sys/bus/platform/devices", str(devs)).replace(
                    "/sys/bus/platform/drivers", str(drvs)).replace(
                    "/sys/kernel/debug", str(dbg)) + "\nusb_code\n"
                return subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=True).stdout.strip()
            self.assertEqual(code(module=False), "1")
            for n in range(3):
                self.assertEqual(code(bound_before=n), str(n + 2))
            self.assertEqual(code(device=False), "5")
            self.assertEqual(code(driver=False), "6")
            self.assertEqual(code(deferred=True), "7")
            self.assertEqual(code(), "8")
            for n in range(5):
                self.assertEqual(code(rep_bound=True, bound_after=n), str(n + 9))
        self.assertIn("USB_BASE=180\n", init)
        # The USB chain gets probed again, after the late rail and before the wait.
        self.assertLess(init.index('sleep 5\nfi\n'), init.index("\nreprobe_usb_chain\n"))
        self.assertLess(init.index("\nreprobe_usb_chain\n"), init.index('UDC=""\ni=0'))
        self.assertIn('echo "${d##*/}" > /sys/bus/platform/drivers_probe', init)
        # The code also goes out on the camera flash, while stage 2 waits.
        tail = init.split("no USB device controller came up")[1]
        self.assertLess(tail.index('blink_code "$code" &'), tail.index('sleep "$left"'))
        blink = init[init.index("torch() {"):init.index("\n}\n", init.index("blink_code() {")) + 3]
        with tempfile.TemporaryDirectory() as tmp:
            leds = Path(tmp)
            (leds / "led:torch_0").mkdir()
            (leds / "led:torch_0/max_brightness").write_text("500\n")
            (leds / "led:torch_0/brightness").write_text("0\n")
            (leds / "led:switch_0").mkdir()
            (leds / "led:switch_0/brightness").write_text("0\n")
            log = leds / "log"
            script = blink.replace("/sys/class/leds", str(leds)).replace(
                "torch on; sleep", f'torch on; echo on >> {log}; sleep').replace(
                'sleep "$1"', "true").replace('sleep "$2"', "true").replace(
                "sleep 4", "exit 0") + "\n( blink_code 12 )\n"
            subprocess.run(["sh", "-c", script], check=True)
            self.assertEqual(log.read_text().count("on"), 3)
            self.assertEqual((leds / "led:torch_0/brightness").read_text().strip(), "0")
        self.assertNotIn('eidolon-rails-seen', init)

    def test_modules_archive_needs_modules_load(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "a.ko").write_bytes(b"x")
            with self.assertRaises(patcher.PatchError):
                patcher.modules_archive(Path(tmp))


def direct_base() -> bytes:
    return patcher.newc([("eidolon", 0o040755, b""), ("init", 0o100755, b"#!/bin/busybox sh\n")])


def read_newc(data: bytes) -> dict[str, bytes]:
    """Files of concatenated newc archives, later ones overwriting earlier."""
    files: dict[str, bytes] = {}
    i = 0
    while i < len(data):
        if data[i:i + 6] != b"070701":
            i += 1
            continue
        f = [int(data[i + 6 + 8 * n:i + 14 + 8 * n], 16) for n in range(13)]
        size, namesize = f[6], f[11]
        name = data[i + 110:i + 110 + namesize - 1].decode()
        start = (i + 110 + namesize + 3) & ~3
        files[name] = data[start:start + size]
        i = (start + size + 3) & ~3
    return files


def read_lz4_literal(data: bytes) -> bytes:
    """Decode the literal-only lz4 legacy frame that the patcher writes
    without the lz4 tool (the tests turn the tool off)."""
    assert data[:4] == patcher.LZ4_LEGACY_MAGIC
    out, i = bytearray(), 4
    while i < len(data):
        size = struct.unpack_from("<I", data, i)[0]
        block, i = data[i + 4:i + 4 + size], i + 4 + size
        n, j = block[0] >> 4, 1
        if n == 15:
            while True:
                n += block[j]
                j += 1
                if block[j - 1] != 255:
                    break
        assert j + n == len(block), "not a literal-only block"
        out += block[j:]
    return bytes(out)


class DirectBootTests(unittest.TestCase):
    def setUp(self) -> None:
        real = patcher.shutil.which
        patcher.shutil.which = lambda name: None if name == "lz4" else real(name)
        self.addCleanup(setattr, patcher.shutil, "which", real)

    def stock(self) -> bytes:
        img = bytearray(boot_img(fake_image(b"lineage")))
        img[44:44 + 9] = b"stock=one"
        struct.pack_into("<I", img, 16, 0x1234)
        return bytes(img)

    def test_header_v3_keeps_the_kernel_and_names_our_init(self) -> None:
        stock = self.stock()
        img, release = patcher.direct_image(direct_base(), stock, SHA, patcher.DEFAULT_ROOT_URL, probe="init")
        self.assertEqual(release, "6.6.144-android15-test")
        self.assertEqual(img[:8], b"ANDROID!")
        ksize, rsize, osv, hsize = struct.unpack_from("<4I", img, 8)
        self.assertEqual(struct.unpack_from("<I", img, 40)[0], 3)
        self.assertEqual((hsize, osv), (1580, 0x1234))
        self.assertEqual(img[4096:4096 + ksize], patcher.boot_kernel(stock))
        cmdline = img[44:44 + 1536].split(b"\0")[0].decode()
        self.assertTrue(cmdline.startswith("stock=one "))
        for flag in ("eidolon.direct=1", "rdinit=/init", "deferred_probe_timeout=30"):
            self.assertIn(flag, cmdline.split())
        rstart = 4096 + ((ksize + 4095) & ~4095)
        ramdisk = img[rstart:rstart + rsize]
        files = read_newc(read_lz4_literal(ramdisk))
        self.assertIn("init", files)
        meta = files["eidolon/meta.env"]
        self.assertIn(b"PROBE=init\n", meta)
        self.assertIn(b"BOOT=direct\n", meta)
        self.assertEqual(len(img) % 4096, 0)

    def test_carried_modules_go_into_the_one_stream(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "modules.load").write_text("a.ko\n")
            (Path(d) / "a.ko").write_bytes(b"ko")
            mods = patcher.modules_archive(Path(d))
        img, _ = patcher.direct_image(direct_base(), self.stock(), SHA, patcher.DEFAULT_ROOT_URL, modules=mods)
        ksize, rsize = struct.unpack_from("<2I", img, 8)
        rstart = 4096 + ((ksize + 4095) & ~4095)
        files = read_newc(read_lz4_literal(img[rstart:rstart + rsize]))
        self.assertEqual(files["lib/modules/a.ko"], b"ko")
        self.assertIn("eidolon/meta.env", files)

    def test_refuses_bad_inputs(self) -> None:
        with self.assertRaises(patcher.PatchError):
            patcher.direct_image(b"junk", self.stock(), SHA, patcher.DEFAULT_ROOT_URL)
        with self.assertRaises(patcher.PatchError):
            patcher.direct_image(patcher.newc([("eidolon/init", 0o100644, b"")]), self.stock(), SHA,
                                 patcher.DEFAULT_ROOT_URL)
        with self.assertRaises(patcher.PatchError):
            patcher.direct_image(direct_base(), self.stock(), SHA, patcher.DEFAULT_ROOT_URL, probe="stage1")
        with self.assertRaises(patcher.PatchError):
            patcher.make_boot_v3(b"k", b"r", 0, b"x" * 1536)

    def ramdisk_files(self, img: bytes) -> dict[str, bytes]:
        ksize, rsize = struct.unpack_from("<2I", img, 8)
        rstart = 4096 + ((ksize + 4095) & ~4095)
        return read_newc(read_lz4_literal(img[rstart:rstart + rsize]))

    def test_stage2_root_commit_and_coproc(self) -> None:
        root = b"erofs root"
        sha = hashlib.sha256(root).hexdigest()
        img, _ = patcher.direct_image(direct_base(), self.stock(), sha, patcher.DEFAULT_ROOT_URL,
                                      stage2=b"#!/bin/busybox sh\n# branch\n", root=root,
                                      commit="648e0105f678-dirty", coproc=False)
        files = self.ramdisk_files(img)
        self.assertEqual(files["init"], b"#!/bin/busybox sh\n# branch\n")
        self.assertEqual(files["eidolon/root.erofs"], root)
        meta = files["eidolon/meta.env"]
        self.assertIn(b"IMAGE_COMMIT=648e0105f678-dirty\n", meta)
        self.assertIn(b"COPROC=0\n", meta)

    def test_extras_refuse_bad_inputs(self) -> None:
        with self.assertRaises(patcher.PatchError):
            patcher.direct_image(direct_base(), self.stock(), SHA, patcher.DEFAULT_ROOT_URL, root=b"other")
        with self.assertRaises(patcher.PatchError):
            patcher.direct_image(direct_base(), self.stock(), SHA, patcher.DEFAULT_ROOT_URL, commit="x;y")
        with self.assertRaises(patcher.PatchError):
            patcher.direct_image(direct_base(), self.stock(), SHA, patcher.DEFAULT_ROOT_URL, stage2=b"#!/bin/sh\n")

    def test_overlay_upper_on_ext2(self) -> None:
        s2 = (ROOT / "ci/live/stage2/init").read_text()
        self.assertIn("mke2fs -F -m 0 -i 65536 -I 256", s2)
        self.assertLess(s2.index("if ! upper_on_ext2; then"), s2.index("mount -t overlay overlay"))
        self.assertIn("MKE2FS", (ROOT / "ci/live/build_live_template.sh").read_text())
        self.assertIn("$OVL,override_creds=on", s2)

    def test_stage2_extras(self) -> None:
        s2 = (LIVE / "stage2/init").read_text()
        for want in ('COPROC) [ "$v" = 0 ] && COPROC=0', 'RESCUE_INPUT="gpio-keys"', "rescue_key_held",
                     '[ -f /eidolon/root.erofs ] && EMBEDDED=1', "write_release /newroot/etc/eidolon-release",
                     "/newroot/usr/lib/eidolon/inittab", "syslogd -n -O /newroot/var/log/messages"):
            self.assertIn(want, s2)
        # The rescue check comes before the root is fetched.
        self.assertLess(s2.index("rescue_key_held; then"), s2.index('log "fetching $ROOT_URL"'))
        subprocess.run(["bash", "-n", str(LIVE / "stage2/init")], check=True)

    def test_stage2_knows_the_direct_boot(self) -> None:
        s2 = (LIVE / "stage2/init").read_text()
        self.assertIn("has_flag eidolon.direct=1 && DIRECT=1", s2)
        self.assertIn("PROBE) case \"$v\" in kexec|init|modules)", s2)
        b = (LIVE / "build_live_template.sh").read_text()
        self.assertIn("file /init $HERE/stage2/init", b)
        self.assertIn("eidolon-direct-base.cpio", b)


if __name__ == "__main__":
    unittest.main()


class RebuiltKernelPatchTests(unittest.TestCase):
    def payload_meta(self, out: bytes) -> str:
        i = out.index(b"ROOT_SHA256=")
        return out[i:out.index(b"\0", i)].decode()

    def test_kernel_image_and_systemd_init(self) -> None:
        out, release = patcher.patch(template(), None, SHA, patcher.DEFAULT_ROOT_URL,
                                     kernel=gzip.compress(fake_image(b"rebuilt")), init="systemd")
        meta = self.payload_meta(out)
        self.assertIn("INIT=systemd\n", meta)

    def test_handover_init(self) -> None:
        out, _ = patcher.patch(template(), None, SHA, patcher.DEFAULT_ROOT_URL,
                               kernel=gzip.compress(fake_image(b"rebuilt")), init="handover")
        self.assertIn("INIT=handover\n", self.payload_meta(out))

    def test_default_init_writes_nothing(self) -> None:
        out, _ = patcher.patch(template(), boot_img(fake_image()), SHA, patcher.DEFAULT_ROOT_URL)
        self.assertNotIn("INIT=", self.payload_meta(out))

    def test_exactly_one_kernel_source(self) -> None:
        with self.assertRaises(patcher.PatchError):
            patcher.patch(template(), None, SHA, patcher.DEFAULT_ROOT_URL)
        with self.assertRaises(patcher.PatchError):
            patcher.patch(template(), boot_img(fake_image()), SHA, patcher.DEFAULT_ROOT_URL,
                          kernel=fake_image())
        with self.assertRaises(patcher.PatchError):
            patcher.make_meta(SHA, patcher.DEFAULT_ROOT_URL, "r", init="openrc")

    def test_smmu_hold(self) -> None:
        out, _ = patcher.patch(template(), boot_img(fake_image()), SHA, patcher.DEFAULT_ROOT_URL,
                               smmu="hold")
        self.assertIn("SMMU=hold\n", self.payload_meta(out))
        out, _ = patcher.patch(template(), boot_img(fake_image()), SHA, patcher.DEFAULT_ROOT_URL)
        self.assertNotIn("SMMU=", self.payload_meta(out))
        with self.assertRaises(patcher.PatchError):
            patcher.make_meta(SHA, patcher.DEFAULT_ROOT_URL, "r", smmu="off")
