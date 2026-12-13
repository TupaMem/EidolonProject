from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path, PurePosixPath


ROOT = Path(__file__).resolve().parents[1]
MODULE_ZIP = ROOT / "modules/OP13-DualBoot-Manager-v2.1.0-preview.zip"


class ProjectArtifactTests(unittest.TestCase):
    def test_module_archive_integrity_paths_and_shell_syntax(self) -> None:
        self.assertTrue(MODULE_ZIP.is_file())
        with zipfile.ZipFile(MODULE_ZIP) as archive:
            self.assertIsNone(archive.testzip())
            shell_count = 0
            for info in archive.infolist():
                if info.is_dir():
                    continue
                path = PurePosixPath(info.filename)
                self.assertFalse(path.is_absolute(), info.filename)
                self.assertNotIn("..", path.parts, info.filename)
                self.assertNotIn("\\", info.filename)
                data = archive.read(info.filename)
                if data.startswith(b"#!"):
                    shell_count += 1
                    mode = (info.external_attr >> 16) & 0o777
                    self.assertTrue(mode & 0o111, f"script is not executable: {info.filename}")
                    check = subprocess.run(
                        ["sh", "-n"], input=data, capture_output=True, check=False
                    )
                    self.assertEqual(
                        check.returncode,
                        0,
                        f"shell syntax error in {info.filename}: {check.stderr.decode(errors='replace')}",
                    )
            self.assertGreaterEqual(shell_count, 8)

    def test_module_package_matches_source_reproducibly(self) -> None:
        with tempfile.TemporaryDirectory(prefix="op13-module-test-") as temp:
            generated = Path(temp) / "module.zip"
            result = subprocess.run(
                [sys.executable, str(ROOT / "scripts/package_module.py"), "--output", str(generated)],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            second = Path(temp) / "module-second.zip"
            second_result = subprocess.run(
                [sys.executable, str(ROOT / "scripts/package_module.py"), "--output", str(second)],
                cwd=ROOT,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(second_result.returncode, 0, second_result.stdout + second_result.stderr)
            self.assertEqual(generated.read_bytes(), second.read_bytes())
            with zipfile.ZipFile(generated) as archive:
                packaged = {name: archive.read(name) for name in archive.namelist()}
            source = {
                path.relative_to(ROOT / "module-src").as_posix(): path.read_bytes()
                for path in (ROOT / "module-src").rglob("*")
                if path.is_file()
            }
            self.assertEqual(packaged, source)

    def test_module_is_fail_closed_and_webui_is_static(self) -> None:
        module = ROOT / "module-src"
        engine = (module / "system/bin/op13-updater-engine").read_text(encoding="utf-8")
        guardian = (module / "system/bin/op13-slot-guardian").read_text(encoding="utf-8")
        post_fs = (module / "post-fs-data.sh").read_text(encoding="utf-8")
        service = (module / "service.sh").read_text(encoding="utf-8")
        action = (module / "action.sh").read_text(encoding="utf-8")
        page = (module / "webroot/index.html").read_text(encoding="utf-8").lower()

        for unsafe_token in ("dd if=", "blockdev --setrw", "blockdev --setro", "reboot"):
            self.assertNotIn(unsafe_token, engine.lower())
        self.assertIn("device_writes_enabled\": false", engine)
        self.assertIn("disabled in this preview build", engine)
        self.assertIn("disabled in this preview build", guardian)
        self.assertNotIn("blockdev", post_fs)
        self.assertNotIn("op13-slot-guardian\" auto", service)
        self.assertIn('"$ENGINE" status', action)
        self.assertNotIn("getevent", action)
        self.assertNotIn("flash-ota-safe", action)
        self.assertNotIn("<script", page)
        self.assertNotIn("https://", page)

    def test_module_uses_no_unverified_web_bridge(self) -> None:
        page = (ROOT / "module-src/webroot/index.html").read_text(encoding="utf-8").lower()
        self.assertNotIn("window.ksu", page)
        self.assertNotIn("setinterval", page)
        self.assertNotIn("root: granted", page)

    def test_glibc_stager_requires_complete_runtime_and_safe_target(self) -> None:
        with tempfile.TemporaryDirectory(prefix="op13-glibc-stage-") as temp:
            root = Path(temp)
            source = root / "source"
            lib64 = source / "lib64"
            lib64.mkdir(parents=True)
            loader = lib64 / "ld-linux-aarch64.so.1"
            loader.write_text("test loader placeholder\n", encoding="utf-8")
            loader.chmod(0o755)
            (lib64 / "libc.so.6").write_text("test libc placeholder\n", encoding="utf-8")

            fake_bin = root / "bin"
            fake_bin.mkdir()
            readelf = fake_bin / "readelf"
            readelf.write_text("#!/bin/sh\nprintf '  Machine: AArch64\\n'\n", encoding="utf-8")
            readelf.chmod(0o755)

            output = root / "out"
            env = {
                **os.environ,
                "GLIBC_SOURCE": str(source),
                "GLIBC_ROOT": str(output),
                "PATH": f"{fake_bin}:{os.environ['PATH']}",
            }
            result = subprocess.run(
                ["bash", str(ROOT / "runtime/setup_micro_glibc.sh")],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertEqual(
                (output / "lib64/ld-linux-aarch64.so.1").read_text(encoding="utf-8"),
                "test loader placeholder\n",
            )
            self.assertTrue((output / "bin/glibc-run").stat().st_mode & 0o111)

            unsafe = subprocess.run(
                ["bash", str(ROOT / "runtime/setup_micro_glibc.sh")],
                env={**env, "GLIBC_ROOT": "/system/"},
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(unsafe.returncode, 0)
            self.assertIn("Refusing unsafe GLIBC_ROOT", unsafe.stderr)

            occupied = subprocess.run(
                ["bash", str(ROOT / "runtime/setup_micro_glibc.sh")],
                env=env,
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertNotEqual(occupied.returncode, 0)
            self.assertIn("GLIBC_ROOT is not empty", occupied.stderr)

            overwrite = subprocess.run(
                ["bash", str(ROOT / "runtime/setup_micro_glibc.sh")],
                env={**env, "OVERWRITE": "1"},
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(overwrite.returncode, 0, overwrite.stdout + overwrite.stderr)

    def test_repository_shell_syntax(self) -> None:
        scripts = (
            ROOT / "runtime/setup_micro_glibc.sh",
            ROOT / "scripts/enter_headless.sh",
        )
        for script in scripts:
            interpreter = "bash" if "bash" in script.read_text(encoding="utf-8").splitlines()[0] else "sh"
            result = subprocess.run(
                [interpreter, "-n", str(script)], capture_output=True, text=True, check=False
            )
            self.assertEqual(result.returncode, 0, f"{script}: {result.stderr}")

    def test_headless_script_leaves_device_tuning_untouched(self) -> None:
        script = (ROOT / "scripts/enter_headless.sh").read_text(encoding="utf-8")
        self.assertNotIn("scaling_min_freq", script)
        self.assertNotIn("force_clk_on", script)
        self.assertNotIn("swapoff", script)
        self.assertNotIn("thermal-engine", script)
        self.assertIn("$0 restore", script)

    def test_android_preflight_is_read_only_and_reports_allowlisted_data(self) -> None:
        script = ROOT / "scripts/android_preflight.sh"
        source = script.read_text(encoding="utf-8")
        for command in ("dd ", "mkfs", "fastboot", "reboot", "blockdev --set", "mount ", "umount "):
            self.assertNotIn(command, source)
        self.assertNotIn("ro.serialno", source)
        self.assertNotIn("user_keys", source)
        self.assertNotIn("password", source.lower())

        with tempfile.TemporaryDirectory(prefix="op13-preflight-") as temp:
            root = Path(temp)
            fake_bin = root / "bin"
            fake_bin.mkdir()
            props = fake_bin / "getprop"
            props.write_text(
                "#!/bin/sh\n"
                "case \"${1:-}\" in\n"
                "  ro.product.device) echo dodge ;;\n"
                "  ro.board.platform) echo sm8750 ;;\n"
                "  ro.boot.slot_suffix) echo _b ;;\n"
                "  ro.crypto.state) echo encrypted ;;\n"
                "  ro.crypto.type) echo file ;;\n"
                "  ro.crypto.metadata.enabled) echo true ;;\n"
                "  *) echo ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            props.chmod(0o755)
            blockdev = fake_bin / "blockdev"
            blockdev.write_text(
                "#!/bin/sh\n"
                "case \"$1\" in\n"
                "  --getsize64) wc -c < \"$2\" | tr -d '[:space:]' ;;\n"
                "  --getro) echo 0 ;;\n"
                "  *) exit 2 ;;\n"
                "esac\n",
                encoding="utf-8",
            )
            blockdev.chmod(0o755)
            df = fake_bin / "df"
            df.write_text(
                "#!/bin/sh\n"
                "printf 'Filesystem 1024-blocks Used Available Capacity Mounted on\\n'\n"
                "printf '/dev/test 100000 10000 90000 10%% /data\\n'\n",
                encoding="utf-8",
            )
            df.chmod(0o755)

            partitions = root / "by-name"
            partitions.mkdir()
            boot_b = partitions / "boot_b"
            boot_b.write_bytes(b"boot image test fixture")
            mapper = root / "mapper"
            mapper.mkdir()
            (mapper / "system_a").symlink_to(boot_b)
            before = {path.name: path.read_bytes() for path in partitions.iterdir()}
            result = subprocess.run(
                ["sh", str(script)],
                env={
                    **os.environ,
                    "PATH": f"{fake_bin}:{os.environ['PATH']}",
                    "PARTITION_DIR": str(partitions),
                    "MAPPER_DIR": str(mapper),
                },
                text=True,
                capture_output=True,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
            self.assertIn("mode=read-only", result.stdout)
            self.assertIn("secrets_collected=false", result.stdout)
            self.assertIn("property.ro.boot.slot_suffix=_b", result.stdout)
            self.assertIn("property.ro.crypto.state=encrypted", result.stdout)
            self.assertIn("data.available_kb=90000", result.stdout)
            self.assertIn("partition.boot_b.size_bytes=23", result.stdout)
            self.assertIn("mapper.system_a.size_bytes=23", result.stdout)
            self.assertEqual(before, {path.name: path.read_bytes() for path in partitions.iterdir()})


if __name__ == "__main__":
    unittest.main()
