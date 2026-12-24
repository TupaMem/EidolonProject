from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LINUX_CI = ROOT / "ci/linux"
CHECKER = LINUX_CI / "check_kconfig.py"
FRAGMENT = LINUX_CI / "eidolon-linux.config"


def run_checker(fragment: str, config: str) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory(prefix="eidolon-kconfig-") as temp:
        frag = Path(temp) / "fragment.config"
        final = Path(temp) / ".config"
        frag.write_text(fragment, encoding="utf-8")
        final.write_text(config, encoding="utf-8")
        return subprocess.run(
            [sys.executable, str(CHECKER), "--fragment", str(frag), "--config", str(final)],
            text=True,
            capture_output=True,
            check=False,
        )


class KconfigCheckerTests(unittest.TestCase):
    def test_passes_when_every_option_survives(self) -> None:
        result = run_checker(
            "CONFIG_FHANDLE=y\n# CONFIG_VT is not set\n",
            "CONFIG_FHANDLE=y\n# CONFIG_VT is not set\nCONFIG_OTHER=m\n",
        )
        self.assertEqual(result.returncode, 0, result.stderr)

    def test_fails_when_kconfig_dropped_an_option(self) -> None:
        result = run_checker("CONFIG_FHANDLE=y\nCONFIG_PID_NS=y\n", "CONFIG_FHANDLE=y\n")
        self.assertEqual(result.returncode, 1)
        self.assertIn("CONFIG_PID_NS: wanted y, final .config has n", result.stderr)

    def test_fails_on_changed_value(self) -> None:
        result = run_checker("CONFIG_AUTOFS_FS=y\n", "CONFIG_AUTOFS_FS=m\n")
        self.assertEqual(result.returncode, 1)

    def test_empty_fragment_is_an_error(self) -> None:
        result = run_checker("# only a comment\n", "CONFIG_FHANDLE=y\n")
        self.assertEqual(result.returncode, 2)


class LinuxKernelBuildTests(unittest.TestCase):
    def test_fragment_has_systemd_requirements(self) -> None:
        text = FRAGMENT.read_text(encoding="utf-8")
        for option in ("CONFIG_FHANDLE=y", "CONFIG_DEVTMPFS=y", "CONFIG_USER_NS=y", "CONFIG_PID_NS=y"):
            self.assertIn(option, text.splitlines())

    def test_build_uses_rom_configs_without_editing_gki_defconfig(self) -> None:
        script = (LINUX_CI / "build_kernel.sh").read_text(encoding="utf-8")
        self.assertIn('source "$PROJECT_ROOT/ci/linux/pins-lineage-24.0.env"', script)
        self.assertIn('kmake "${CONFIGS[@]}" vendor/eidolon_linux.config', script)
        self.assertIn("TARGET_KERNEL_CONFIG", script)
        self.assertIn("TARGET_KERNEL_EXT_MODULES", script)
        self.assertIn("check_kconfig.py", script)
        self.assertNotRegex(script, r"(>|cp|sed|tee)[^\n]*configs/gki_defconfig")
        self.assertIn("flashable=no", script)
        self.assertNotIn("signing_key", script.replace("module signing key", ""))

    def test_pins_match_the_lineage_build(self) -> None:
        pins = dict(
            line.split("=", 1)
            for line in (LINUX_CI / "pins-lineage-24.0.env").read_text(encoding="utf-8").splitlines()
            if line and not line.startswith("#")
        )
        for key in ("KERNEL_COMMIT", "KERNEL_MODULES_COMMIT", "DEVICE_TREE_COMMIT",
                    "DEVICE_COMMON_COMMIT", "DEVICE_DODGE_COMMIT"):
            self.assertRegex(pins[key], r"^[0-9a-f]{40}$")
        # The official build's kernel release is 6.6.164-4k-g2d6daf0b0524.
        self.assertTrue(pins["KERNEL_COMMIT"].startswith("2d6daf0b0524"))
        self.assertRegex(pins["LINEAGE_BUILD_FILE"], r"^lineage-24\.0-\d{8}-nightly-dodge-signed\.zip$")

    def test_fragment_covers_what_lineage_kernel_lacks(self) -> None:
        lines = FRAGMENT.read_text(encoding="utf-8").splitlines()
        for option in ("FHANDLE", "DEVTMPFS", "AUTOFS_FS", "SYSVIPC", "POSIX_MQUEUE",
                       "PID_NS", "IPC_NS", "USER_NS", "TMPFS_POSIX_ACL", "TMPFS_XATTR",
                       "EROFS_FS_ZIP_LZMA", "EROFS_FS_ZIP_DEFLATE"):
            self.assertIn(f"CONFIG_{option}=y", lines)
        self.assertIn('CONFIG_LOCALVERSION="-4k-eidolon"', lines)

    def test_build_refuses_workspace_inside_project(self) -> None:
        env = os.environ.copy()
        env.update({"KERNEL_WORKSPACE": str(ROOT / "tmp-ws"), "ARTIFACT_DIR": str(ROOT / "tmp-art")})
        result = subprocess.run(
            ["bash", str(LINUX_CI / "build_kernel.sh")], env=env, text=True, capture_output=True, check=False
        )
        self.assertEqual(result.returncode, 2)
        self.assertFalse((ROOT / "tmp-ws").exists())

    def test_build_refuses_paths_with_predefined_macros(self) -> None:
        for name in ("eidolon-linux-kernel", "unix"):
            env = os.environ.copy()
            with tempfile.TemporaryDirectory(prefix="eidolon-ws-") as temp:
                env.update({"KERNEL_WORKSPACE": str(Path(temp) / name), "ARTIFACT_DIR": str(Path(temp) / "art")})
                result = subprocess.run(
                    ["bash", str(LINUX_CI / "build_kernel.sh")], env=env, text=True, capture_output=True, check=False
                )
                self.assertEqual(result.returncode, 2)
                self.assertIn("linux or unix", result.stderr)
                self.assertFalse((Path(temp) / name).exists())
        workflow = (ROOT / ".github/workflows/linux-kernel-build.yml").read_text(encoding="utf-8")
        self.assertIn("KERNEL_WORKSPACE: ${{ runner.temp }}/eidolon-kernel\n", workflow)

    def test_workflow_triggers_and_actions_are_pinned(self) -> None:
        workflow = (ROOT / ".github/workflows/linux-kernel-build.yml").read_text(encoding="utf-8")
        self.assertIn("  workflow_dispatch:\n\n", workflow)
        self.assertIn("  push:\n    paths:\n      - ci/linux/**\n", workflow)
        self.assertNotIn("pull_request", workflow)
        for uses in re.findall(r"uses: (\S+)", workflow):
            self.assertRegex(uses, r"@[0-9a-f]{40}$")
        self.assertIn("persist-credentials: false", workflow)


BOARD_COMMON = """\
TARGET_KERNEL_ADDITIONAL_FLAGS := CONFIG_OPLUS_DEVICE_DTBS=y
TARGET_KERNEL_CONFIG := \\
    gki_defconfig \\
    vendor/sun_perf.config  # comment
# TARGET_KERNEL_EXT_MODULES := ignored
TARGET_KERNEL_EXT_MODULES := \\
    qcom/opensource/mmrm-driver \\
    oplus/kernel/dfr:kbuild
TARGET_KERNEL_EXT_MODULES += \\
    qcom/opensource/bt-kernel
"""
BOARD_DEVICE = "include device/oneplus/sm8750-common/BoardConfigCommon.mk\nTARGET_KERNEL_ADDITIONAL_FLAGS += CONFIG_DODGE_DTB=y\n"


class BoardVarsTests(unittest.TestCase):
    def run_vars(self, variable: str, common: str = BOARD_COMMON) -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory(prefix="eidolon-board-") as temp:
            a = Path(temp) / "BoardConfigCommon.mk"
            b = Path(temp) / "BoardConfig.mk"
            a.write_text(common, encoding="utf-8")
            b.write_text(BOARD_DEVICE, encoding="utf-8")
            return subprocess.run(
                [sys.executable, str(LINUX_CI / "board_kernel_vars.py"), variable, str(a), str(b)],
                text=True, capture_output=True, check=False,
            )

    def test_reads_lists_in_lineage_order(self) -> None:
        self.assertEqual(self.run_vars("TARGET_KERNEL_CONFIG").stdout.split(), ["gki_defconfig", "vendor/sun_perf.config"])
        self.assertEqual(
            self.run_vars("TARGET_KERNEL_EXT_MODULES").stdout.split(),
            ["qcom/opensource/mmrm-driver", "oplus/kernel/dfr:kbuild", "qcom/opensource/bt-kernel"],
        )
        self.assertEqual(
            self.run_vars("TARGET_KERNEL_ADDITIONAL_FLAGS").stdout.split(),
            ["CONFIG_OPLUS_DEVICE_DTBS=y", "CONFIG_DODGE_DTB=y"],
        )

    def test_refuses_make_expressions(self) -> None:
        result = self.run_vars("TARGET_KERNEL_CONFIG", "TARGET_KERNEL_CONFIG := $(shell ls)\n")
        self.assertNotEqual(result.returncode, 0)


def fake_ko(path: Path, release: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x7fELF....license=GPL\0vermagic=" + release.encode() + b" SMP preempt mod_unload aarch64\0")


class CompareModulesTests(unittest.TestCase):
    def run_compare(self, rebuilt: dict[str, str], shipped: dict[str, list[str]]) -> tuple[int, str]:
        with tempfile.TemporaryDirectory(prefix="eidolon-cmp-") as temp:
            root = Path(temp)
            mods = root / "lib/modules/6.6.144-4k-eidolon-g01ee97578159"
            for name, release in rebuilt.items():
                fake_ko(mods / "extra" / name, release)
            for part, names in shipped.items():
                for name in names:
                    fake_ko(root / "lineage/modules" / part / name, "6.6.144-4k-g01ee97578159")
            report = root / "report.txt"
            result = subprocess.run(
                [sys.executable, str(LINUX_CI / "compare_modules.py"), "--lineage", str(root / "lineage"),
                 "--modules", str(mods), "--release", "6.6.144-4k-eidolon-g01ee97578159", "--report", str(report)],
                text=True, capture_output=True, check=False,
            )
            return result.returncode, report.read_text(encoding="utf-8")

    def test_complete_set_passes(self) -> None:
        rel = "6.6.144-4k-eidolon-g01ee97578159"
        code, report = self.run_compare({"msm_drm.ko": rel, "msm_kgsl.ko": rel},
                                        {"vendor_dlkm": ["msm_drm.ko", "msm_kgsl.ko"]})
        self.assertEqual(code, 0, report)

    def test_missing_module_fails(self) -> None:
        rel = "6.6.144-4k-eidolon-g01ee97578159"
        code, report = self.run_compare({"msm_drm.ko": rel}, {"vendor_dlkm": ["msm_drm.ko", "camera.ko"]})
        self.assertEqual(code, 1)
        self.assertIn("missing camera.ko", report)

    def test_module_for_other_kernel_fails(self) -> None:
        code, report = self.run_compare({"msm_drm.ko": "6.6.144-4k-g01ee97578159"}, {"vendor_dlkm": ["msm_drm.ko"]})
        self.assertEqual(code, 1)
        self.assertIn("vermagic msm_drm.ko", report)


if __name__ == "__main__":
    unittest.main()


class PdMapperPatchTests(unittest.TestCase):
    def test_build_kernel_adds_sun_to_the_pd_mapper(self):
        s = (LINUX_CI / "build_kernel.sh").read_text()
        self.assertIn("qcom_pd_mapper.c", s)
        for c in ("qcom,sm8750", "qcom,sun", "qcom,sunp"):
            self.assertIn(f'.compatible = "{c}", .data = sm8550_domains', s)
        self.assertIn("CONFIG_SECURITY_LANDLOCK=y", FRAGMENT.read_text())
