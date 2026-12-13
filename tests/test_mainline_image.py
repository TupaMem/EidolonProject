from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAINLINE = ROOT / "ci/mainline"
HOST = ROOT / "scripts/host"


def lines(path: Path) -> list[str]:
    return path.read_text(encoding="utf-8").splitlines()


def run(cmd: list[str], env: dict[str, str] | None = None, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    full_env = os.environ.copy()
    full_env.update(env or {})
    return subprocess.run(cmd, env=full_env, cwd=cwd, text=True, capture_output=True, check=False)


class MainlineConfigTests(unittest.TestCase):
    def test_test_kernel_has_no_ufs_driver(self) -> None:
        text = lines(MAINLINE / "op13-mainline.config")
        self.assertIn("# CONFIG_SCSI_UFSHCD is not set", text)
        self.assertIn("# CONFIG_SCSI_UFS_QCOM is not set", text)
        self.assertFalse([line for line in text if line.startswith("CONFIG_SCSI_UFS")])

    def test_fragment_has_systemd_and_boot_chain_options(self) -> None:
        text = lines(MAINLINE / "op13-mainline.config")
        for option in (
            "CONFIG_FHANDLE=y",
            "CONFIG_PID_NS=y",
            "CONFIG_USER_NS=y",
            "CONFIG_KEXEC=y",
            "CONFIG_BLK_DEV_NBD=y",
            "CONFIG_USB_CONFIGFS_NCM=y",
            "CONFIG_USB_CONFIGFS_ACM=y",
        ):
            self.assertIn(option, text)

    def test_platform_fragment_keeps_only_qcom(self) -> None:
        enabled = [line for line in lines(MAINLINE / "op13-platforms.config") if re.match(r"^CONFIG_\w+=", line)]
        self.assertEqual(enabled, ["CONFIG_ARCH_QCOM=y"])

    def test_pins_are_full_commits(self) -> None:
        pins = dict(
            line.split("=", 1) for line in lines(MAINLINE / "pins.env") if line and not line.startswith("#")
        )
        commits = {key: value for key, value in pins.items() if key.endswith("_COMMIT")}
        self.assertEqual(len(commits), 5)
        for key, value in commits.items():
            self.assertRegex(value, r"^[0-9a-f]{40}$", key)
        for key, value in pins.items():
            if key.endswith("_URL"):
                self.assertTrue(value.startswith("https://github.com/"), key)
        self.assertEqual(pins["MAINLINE_KERNEL_COMMIT"], "6cc4b65df980355e00417df3d4b7b8109e7d0d21")


class MainlineBuildScriptTests(unittest.TestCase):
    def test_build_checks_fragments_and_stage2_and_size(self) -> None:
        script = (MAINLINE / "build_test_image.sh").read_text(encoding="utf-8")
        self.assertIn("check_kconfig.py", script)
        self.assertIn("CONFIG_CMDLINE_FORCE", script)
        self.assertIn("stage 2 Image has UFS support", script)
        self.assertIn("MAX_BOOT_IMG_BYTES", script)
        self.assertIn("--header_version 4", script)
        self.assertIn("flashable=no", script)
        self.assertIn("device_tested=no", script)
        self.assertNotIn("fastboot flash", script)

    def test_build_refuses_workspace_inside_project(self) -> None:
        result = run(
            ["bash", str(MAINLINE / "build_test_image.sh")],
            {"KERNEL_WORKSPACE": str(ROOT / "tmp-ws"), "ARTIFACT_DIR": str(ROOT / "tmp-art")},
        )
        self.assertEqual(result.returncode, 2)
        self.assertFalse((ROOT / "tmp-ws").exists())

    def test_workflow_is_manual_and_actions_are_pinned(self) -> None:
        text = (ROOT / ".github/workflows/mainline-test-image.yml").read_text(encoding="utf-8")
        self.assertRegex(text, r"on:\n  workflow_dispatch:\n\n")
        for uses in re.findall(r"uses: (\S+)", text):
            self.assertRegex(uses, r"@[0-9a-f]{40}$")
        self.assertIn("persist-credentials: false", text)


class InitScriptTests(unittest.TestCase):
    def test_init_scripts_parse(self) -> None:
        for path in (MAINLINE / "chain/init", MAINLINE / "initramfs/init"):
            result = run(["sh", "-n", str(path)])
            self.assertEqual(result.returncode, 0, f"{path}: {result.stderr}")

    def test_stage2_only_mounts_the_nbd_root(self) -> None:
        text = (MAINLINE / "initramfs/init").read_text(encoding="utf-8")
        block_mounts = re.findall(r"mount -t ext4[^\n]*", text)
        self.assertEqual(block_mounts, ["mount -t ext4 -o rw,noatime /dev/nbd0 /newroot || stay \"cannot mount /dev/nbd0 as ext4\""])
        self.assertNotRegex(text, r"/dev/(sd[a-z]|mmcblk|disk/by-)")
        self.assertIn("/etc/op13-rootfs", text)

    def test_stage1_never_opens_storage(self) -> None:
        text = (MAINLINE / "chain/init").read_text(encoding="utf-8")
        mounts = re.findall(r"\$B mount -t (\w+)", text)
        self.assertEqual(sorted(mounts), ["proc", "sysfs", "tmpfs"])
        self.assertIn("kexec -c -l", text)


@unittest.skipUnless(shutil.which("cc") and Path("/usr/include/libfdt.h").exists(), "needs cc and libfdt headers")
class FdtSetmemTests(unittest.TestCase):
    def test_sets_memory_reg(self) -> None:
        dtc = shutil.which("dtc")
        if not dtc:
            self.skipTest("needs dtc")
        with tempfile.TemporaryDirectory(prefix="op13-fdt-") as temp:
            t = Path(temp)
            tool = t / "fdt-setmem"
            build = run(["cc", "-O2", "-o", str(tool), str(MAINLINE / "chain/fdt-setmem.c"), "-lfdt"])
            self.assertEqual(build.returncode, 0, build.stderr)
            (t / "a.dts").write_text(
                '/dts-v1/;\n/ { #address-cells = <2>; #size-cells = <2>;\n'
                '  memory@a0000000 { device_type = "memory"; reg = <0 0xa0000000 0 0>; }; };\n',
                encoding="utf-8",
            )
            run([dtc, "-q", "-I", "dts", "-O", "dtb", "-o", str(t / "a.dtb"), str(t / "a.dts")])
            (t / "reg").write_bytes(bytes.fromhex("00000000a0000000" "0000000020000000"))
            ok = run([str(tool), str(t / "a.dtb"), str(t / "reg"), str(t / "b.dtb")])
            self.assertEqual(ok.returncode, 0, ok.stderr)
            dts = run([dtc, "-q", "-I", "dtb", "-O", "dts", str(t / "b.dtb")]).stdout
            self.assertIn("reg = <0x00 0xa0000000 0x00 0x20000000>;", dts)
            (t / "bad").write_bytes(b"abc")
            bad = run([str(tool), str(t / "a.dtb"), str(t / "bad"), str(t / "c.dtb")])
            self.assertEqual(bad.returncode, 1)


class HostScriptTests(unittest.TestCase):
    def test_host_scripts_parse(self) -> None:
        for path in sorted(HOST.glob("*.sh")):
            result = run(["bash", "-n", str(path)])
            self.assertEqual(result.returncode, 0, f"{path}: {result.stderr}")

    def test_rootfs_refuses_bad_checksum_and_existing_output(self) -> None:
        with tempfile.TemporaryDirectory(prefix="op13-rootfs-") as temp:
            t = Path(temp)
            (t / "alarm.tgz").write_bytes(b"not a tarball")
            (t / "mods.tgz").write_bytes(b"not a tarball")
            base = {
                "ARCH_TARBALL": str(t / "alarm.tgz"),
                "MODULES_TARBALL": str(t / "mods.tgz"),
                "OUT_IMG": str(t / "root.img"),
            }
            short = run(["bash", str(HOST / "make_rootfs_image.sh")], {**base, "ARCH_TARBALL_SHA256": "abc"})
            self.assertNotEqual(short.returncode, 0)
            self.assertIn("64 hex", short.stderr)
            wrong = run(["bash", str(HOST / "make_rootfs_image.sh")], {**base, "ARCH_TARBALL_SHA256": "0" * 64})
            self.assertNotEqual(wrong.returncode, 0)
            (t / "root.img").write_bytes(b"")
            exists = run(["bash", str(HOST / "make_rootfs_image.sh")], {**base, "ARCH_TARBALL_SHA256": "0" * 64})
            self.assertIn("already exists", exists.stderr)
            self.assertFalse(list(t.glob("op13-rootfs-staging.*")))

    def test_rootfs_refuses_modules_outside_usr_lib_modules(self) -> None:
        if not shutil.which("fakeroot") or not shutil.which("mkfs.ext4"):
            self.skipTest("needs fakeroot and mkfs.ext4")
        with tempfile.TemporaryDirectory(prefix="op13-rootfs-") as temp:
            t = Path(temp)
            (t / "src/etc").mkdir(parents=True)
            (t / "src/etc/x").write_text("x", encoding="utf-8")
            subprocess.run(["tar", "-C", str(t / "src"), "-czf", str(t / "evil.tgz"), "etc"], check=True)
            (t / "alarm.tgz").write_bytes(b"x")
            sha = subprocess.run(["sha256sum", str(t / "alarm.tgz")], text=True, capture_output=True, check=True)
            result = run(
                ["bash", str(HOST / "make_rootfs_image.sh")],
                {
                    "ARCH_TARBALL": str(t / "alarm.tgz"),
                    "ARCH_TARBALL_SHA256": sha.stdout.split()[0],
                    "MODULES_TARBALL": str(t / "evil.tgz"),
                    "OUT_IMG": str(t / "root.img"),
                },
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("outside usr/lib/modules", result.stderr)
            self.assertFalse((t / "root.img").exists())

    def test_serve_refuses_missing_image(self) -> None:
        result = run(["bash", str(HOST / "serve_rootfs.sh"), "/nonexistent/op13-root.img"])
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Image not found", result.stderr)

    def test_serve_binds_only_the_usb_address(self) -> None:
        text = (HOST / "serve_rootfs.sh").read_text(encoding="utf-8")
        self.assertIn('--bind="$PC_ADDR"', text)
        self.assertIn("PC_ADDR=172.16.42.2", text)

    def test_pull_firmware_only_reads(self) -> None:
        text = (HOST / "pull_firmware.sh").read_text(encoding="utf-8")
        adb_calls = re.findall(r"adb (\w+)", text)
        self.assertTrue(set(adb_calls) <= {"get", "shell", "pull"}, adb_calls)
        self.assertNotRegex(text, r"adb (push|install|reboot|root\b)")
        self.assertNotRegex(text, r"\b(rm|dd|mount|setprop)\b")


class DocsTests(unittest.TestCase):
    def test_doc_never_tells_to_flash(self) -> None:
        text = (ROOT / "docs/MAINLINE_RAM_BOOT.md").read_text(encoding="utf-8")
        for line in text.splitlines():
            if "fastboot flash" in line or "--set-active" in line:
                self.assertRegex(line, r"[Nn]ever")
        self.assertIn("fastboot boot op13-ramboot.img", text)
        self.assertIn("Martin Lund", text)
        self.assertIn("Derek Ross", text)


if __name__ == "__main__":
    unittest.main()
