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
FRAGMENT = LINUX_CI / "op13-linux.config"


def run_checker(fragment: str, config: str) -> subprocess.CompletedProcess[str]:
    with tempfile.TemporaryDirectory(prefix="op13-kconfig-") as temp:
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
        self.assertIn(
            "gki_defconfig vendor/sun_perf.config vendor/oplus/sun_perf.config vendor/op13_linux.config",
            script,
        )
        self.assertIn('source "$PROJECT_ROOT/ci/kleaf/pins.env"', script)
        self.assertIn("check_kconfig.py", script)
        self.assertNotRegex(script, r"(>|cp|sed|tee)[^\n]*configs/gki_defconfig")
        self.assertIn("flashable=no", script)
        self.assertNotIn("signing_key", script.replace("module signing key", ""))

    def test_build_refuses_workspace_inside_project(self) -> None:
        env = os.environ.copy()
        env.update({"KERNEL_WORKSPACE": str(ROOT / "tmp-ws"), "ARTIFACT_DIR": str(ROOT / "tmp-art")})
        result = subprocess.run(
            ["bash", str(LINUX_CI / "build_kernel.sh")], env=env, text=True, capture_output=True, check=False
        )
        self.assertEqual(result.returncode, 2)
        self.assertFalse((ROOT / "tmp-ws").exists())

    def test_workflow_is_manual_and_actions_are_pinned(self) -> None:
        workflow = (ROOT / ".github/workflows/linux-kernel-build.yml").read_text(encoding="utf-8")
        self.assertRegex(workflow, r"on:\n  workflow_dispatch:\n\n")
        self.assertNotIn("push:", workflow)
        self.assertNotIn("pull_request", workflow)
        for uses in re.findall(r"uses: (\S+)", workflow):
            self.assertRegex(uses, r"@[0-9a-f]{40}$")
        self.assertIn("persist-credentials: false", workflow)


if __name__ == "__main__":
    unittest.main()
