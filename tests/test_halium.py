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
    (root / "system/bin/servicemanager").write_bytes(elf(machine))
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


def build_so(out: Path, source: str, needed: list[Path] = (), version_script: str | None = None) -> None:
    import shutil
    import subprocess
    if not shutil.which("clang") or not shutil.which("ld.lld"):
        raise unittest.SkipTest("clang and ld.lld are needed")
    out.parent.mkdir(parents=True, exist_ok=True)
    src = out.with_suffix(".c")
    src.write_text(source)
    cmd = ["clang", "--target=aarch64-linux-gnu", "-fuse-ld=lld", "-nostdlib", "-shared", "-fPIC",
           "-o", str(out), str(src), f"-Wl,-soname,{out.name}"]
    if version_script:
        vs = out.with_suffix(".map")
        vs.write_text(version_script)
        cmd.append(f"-Wl,--version-script={vs}")
    cmd += [str(p) for p in needed]
    subprocess.run(cmd, check=True, capture_output=True)
    src.unlink()


class AbiCheckTests(unittest.TestCase):
    def tree(self, temp: Path, with_bar: bool) -> tuple[Path, list[Path]]:
        sysdir = temp / "system"
        body = "int foo(void){return 1;}\n" + ("int bar(void){return 2;}\n" if with_bar else "")
        script = "LIBC { global: foo; local: *; };\n" + ("LIBC_W { global: bar; } LIBC;\n" if with_bar else "")
        build_so(sysdir / "lib64/libc.so", body, version_script=script)
        vendor = temp / "vendor"
        build_so(vendor / "lib64/libhalutil.so", "int foo(void); int util(void){return foo();}\n",
                 [sysdir / "lib64/libc.so"])
        # The HAL itself is linked against a libc that has bar@LIBC_W.
        stub = temp / "stub/libc.so"
        build_so(stub, "int foo(void){return 1;}\nint bar(void){return 2;}\n",
                 version_script="LIBC { global: foo; local: *; };\nLIBC_W { global: bar; } LIBC;\n")
        build_so(vendor / "bin/hw/hal", "int util(void); int bar(void); int run(void){return util()+bar();}\n",
                 [vendor / "lib64/libhalutil.so", stub])
        return sysdir, [vendor]

    def test_all_symbols_present(self):
        with tempfile.TemporaryDirectory() as temp:
            sysdir, trees = self.tree(Path(temp), with_bar=True)
            lines, ok = gsi.abi_check(sysdir, trees, Path(temp))
            self.assertTrue(ok, lines)
            self.assertIn("libc.so", lines[0])

    def test_missing_versioned_symbol(self):
        with tempfile.TemporaryDirectory() as temp:
            sysdir, trees = self.tree(Path(temp), with_bar=False)
            lines, ok = gsi.abi_check(sysdir, trees, Path(temp))
            self.assertFalse(ok)
            self.assertTrue(any("bar@LIBC_W" in line and "hal" in line for line in lines), lines)

    def test_missing_library(self):
        with tempfile.TemporaryDirectory() as temp:
            sysdir, trees = self.tree(Path(temp), with_bar=True)
            (sysdir / "lib64/libc.so").unlink()
            lines, ok = gsi.abi_check(sysdir, trees, Path(temp))
            self.assertFalse(ok)
            self.assertTrue(any("library libc.so not found" in line for line in lines), lines)


class ElfInfoTests(unittest.TestCase):
    def test_unversioned_provider_binds_versioned_reference(self):
        self.assertTrue(gsi.satisfied("foo@LIBX", {"foo", "foo@*"}))
        self.assertFalse(gsi.satisfied("foo@LIBX", {"foo", "foo@LIBY"}))
        self.assertTrue(gsi.satisfied("foo", {"foo"}))

    def test_ifunc_and_os_specific_types(self):
        with tempfile.TemporaryDirectory() as temp:
            so = Path(temp) / "libc.so"
            build_so(so, "static int real(void){return 0;}\n"
                         "static void *pick(void){return (void*)real;}\n"
                         "int memcpy_like(void) __attribute__((ifunc(\"pick\")));\n",
                     version_script="LIBC { global: memcpy_like; local: *; };\n")
            _, _, defined = gsi.elf_info(so)
            self.assertIn("memcpy_like@LIBC", defined)


class ServiceManagerTests(unittest.TestCase):
    def test_hidl_needs_hwservicemanager(self):
        with tempfile.TemporaryDirectory() as temp:
            root = system_tree(Path(temp), sdk="37")
            lines, ok = gsi.check(root, {"ro.board.api_level": "202604"}, hidl=3)
            self.assertFalse(ok)
            self.assertTrue(any("hwservicemanager: absent" in l for l in lines), lines)
            (root / "system/system_ext/bin").mkdir(parents=True)
            (root / "system/system_ext/bin/hwservicemanager").write_bytes(b"x")
            lines, ok = gsi.check(root, {"ro.board.api_level": "202604"}, hidl=3)
            self.assertTrue(any("hwservicemanager: system/system_ext/bin/hwservicemanager" in l for l in lines), lines)


_tspec = importlib.util.spec_from_file_location("trim_manifest", ROOT / "ci/halium/hwc2/trim_manifest.py")
trim = importlib.util.module_from_spec(_tspec)
_tspec.loader.exec_module(trim)
_cspec = importlib.util.spec_from_file_location("check_lib", ROOT / "ci/halium/hwc2/check_lib.py")
check_lib = importlib.util.module_from_spec(_cspec)
_cspec.loader.exec_module(check_lib)


class TrimManifestTests(unittest.TestCase):
    MANIFEST = """<manifest>
      <project path="packages/apps/Settings" name="LineageOS/android_packages_apps_Settings" />
      <project path="packages/modules/adb" name="platform/packages/modules/adb" />
      <project path="external/angle" name="platform/external/angle" />
      <project path="external/angle-tools" name="platform/external/angle-tools" />
      <project path="frameworks/native" name="LineageOS/android_frameworks_native" />
      <project path="device/google/a" name="dup" />
      <project path="device/kept/b" name="dup" />
    </manifest>"""

    def test_prefix_matches_whole_path_parts(self):
        names, kept = trim.plan(self.MANIFEST, ["packages", "external/angle", "device/google"], [], [])
        self.assertIn("LineageOS/android_packages_apps_Settings", names)
        self.assertIn("platform/external/angle", names)
        self.assertNotIn("platform/external/angle-tools", names)
        self.assertNotIn("LineageOS/android_frameworks_native", names)
        # Removal is by name: a name with one checkout outside the list stays.
        self.assertNotIn("dup", names)

    def test_patched_and_kept_projects_stay(self):
        names, kept = trim.plan(self.MANIFEST, ["packages", "external"], ["external/angle"],
                                ["packages/modules/adb"])
        self.assertNotIn("platform/packages/modules/adb", names)
        self.assertNotIn("platform/external/angle", names)
        self.assertEqual(kept, ["external/angle", "packages/modules/adb"])

    def test_trim_list_keeps_what_hybris_patches_change(self):
        prefs = trim.prefixes(ROOT / "ci/halium/hwc2/trim.txt")
        for path in ("bionic", "build/make", "build/soong", "frameworks/native", "frameworks/av",
                     "system/core", "vendor/halium/libhybris", "hardware/interfaces", "prebuilts/clang/host/linux-x86"):
            self.assertFalse(trim.matches(path, prefs), path)


class CheckLibTests(unittest.TestCase):
    def test_closure_reports_missing_libraries(self):
        index = {"libc.so": Path("/x/libc.so"), "libui.so": Path("/x/libui.so")}
        infos = {Path("/x/libc.so"): ([], set(), {"malloc", "malloc@LIBC"}),
                 Path("/x/libui.so"): (["libutils.so"], set(), {"_ZN7android12GraphicBuffer"})}
        defined, missing = check_lib.closure(["libui.so"], index, lambda p: infos[p])
        self.assertEqual(missing, ["libutils.so"])
        self.assertIn("malloc", defined)
        self.assertIn("_ZN7android12GraphicBuffer", defined)


_mspec = importlib.util.spec_from_file_location("missing_projects", ROOT / "ci/halium/hwc2/missing_projects.py")
missing = importlib.util.module_from_spec(_mspec)
_mspec.loader.exec_module(missing)


class MissingProjectsTests(unittest.TestCase):
    MERGED = """<manifest>
      <project path="frameworks/opt/net/wifi" name="LineageOS/android_frameworks_opt_net_wifi" />
      <project path="hardware/google/interfaces" name="platform/hardware/google/interfaces" />
      <project path="frameworks/native" name="LineageOS/android_frameworks_native" />
    </manifest>"""
    TRIM = """<manifest>
      <remove-project name="LineageOS/android_frameworks_opt_net_wifi" />
      <remove-project name="platform/hardware/google/interfaces" />
    </manifest>"""

    def test_soong_errors_name_the_projects(self):
        log = (
            'error: hardware/broadcom/wlan/bcmdhd/wifi_hal/Android.bp:25:9: module "x": from: failed to open '
            '"frameworks/opt/net/wifi/libwifi_hal/Android.bp": open /eidolon/aosp/frameworks/opt/net/wifi/'
            'libwifi_hal/Android.bp: no such file or directory\n'
            'error: hardware/lineage/interfaces/power-libperfmgr/Android.bp:7:1: module "soong_namespace": '
            'namespace hardware/google/interfaces does not exist\n'
            '[ 50% 1/2] compile frameworks/native/libs/ui/Gralloc.cpp\n')
        removed = missing.removed_paths(self.MERGED, self.TRIM)
        self.assertEqual(missing.asked_for(log, removed, "/eidolon/aosp"),
                         ["LineageOS/android_frameworks_opt_net_wifi", "platform/hardware/google/interfaces"])

    def test_other_failures_name_nothing(self):
        removed = missing.removed_paths(self.MERGED, self.TRIM)
        log = "FAILED: out/x.o\nframeworks/native/libs/ui/Gralloc.cpp:3: error: expected ';'\n"
        self.assertEqual(missing.asked_for(log, removed), [])
