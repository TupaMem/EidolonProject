"""./install.sh in the root, the phone building our packages itself, and the
android-tools release the phone downloads from."""
import hashlib
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
BUILD = ROOT / "scripts/arch/eidolon-build.sh"
FETCH = ROOT / "scripts/arch/eidolon-android-fetch.sh"
INSTALLER = ROOT / "scripts/arch/eidolon-installer.sh"
PROFILES = ROOT / "scripts/arch/install.profiles"


def run(cmd, env=None, **kw) -> subprocess.CompletedProcess:
    e = dict(os.environ)
    e.update(env or {})
    return subprocess.run(cmd, env=e, capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL, **kw)


def fake_tree(d: Path) -> Path:
    """install.sh and the profiles in a copy, with an engine that only reports."""
    t = d / "repo"
    (t / "scripts/live").mkdir(parents=True)
    shutil.copy(ROOT / "install.sh", t / "install.sh")
    shutil.copytree(ROOT / "profiles", t / "profiles")
    (t / "scripts/live/eidolon-live-arch.sh").write_text(
        '#!/bin/sh\necho "engine device=$EIDOLON_DEVICE kernel=${EIDOLON_KERNEL:-} '
        'nopull=$EIDOLON_NO_PULL args=$*"\n')
    return t


def bin_dir(d: Path, **tools: str) -> dict:
    b = d / "bin"
    b.mkdir(exist_ok=True)
    for name, body in tools.items():
        (b / name).write_text("#!/bin/sh\n" + body)
        (b / name).chmod(0o755)
    return {"PATH": f"{b}:/usr/bin:/bin", "EIDOLON_NO_PULL": "1"}


class InstallShTests(unittest.TestCase):
    def test_it_is_in_the_root_and_executable(self) -> None:
        p = ROOT / "install.sh"
        self.assertTrue(p.is_file())
        self.assertTrue(os.access(p, os.X_OK))
        r = run(["bash", str(p), "--help"], {"EIDOLON_NO_PULL": "1"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("./install.sh", r.stdout)

    def test_bad_arguments_are_refused(self) -> None:
        for args in (["--what"], ["--device", "../x"], ["--run", "12;x"], ["--kernel", "x;y"]):
            r = run(["bash", str(ROOT / "install.sh"), *args], {"EIDOLON_NO_PULL": "1"})
            self.assertNotEqual(r.returncode, 0, args)

    def test_phone_in_fastboot_picks_its_profile(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            t = fake_tree(Path(d))
            env = bin_dir(Path(d), fastboot='case "$1" in devices) echo "abc fastboot";; '
                                            'getvar) echo "product: dodge" >&2;; esac\n')
            r = run(["bash", str(t / "install.sh"), "--kernel", "50287829427", "--run", "123"], env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("engine device=oneplus-dodge kernel=50287829427 nopull=1 args=123", r.stdout)

    def test_google_s_services_can_be_refused(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            t = fake_tree(Path(d))
            (t / "scripts/live/eidolon-live-arch.sh").write_text('echo "gapps=${EIDOLON_GAPPS-unset}"\n')
            env = bin_dir(Path(d), fastboot="exit 0\n")
            for args, want in ((["--no-gapps"], "gapps=0"), ([], "gapps=unset")):
                r = run(["bash", str(t / "install.sh"), "--device", "oneplus-dodge", *args], env)
                self.assertEqual((r.returncode, r.stdout.strip()), (0, want), r.stderr)

    def test_unknown_phone_is_not_booted(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            t = fake_tree(Path(d))
            env = bin_dir(Path(d), fastboot='case "$1" in devices) echo "abc fastboot";; '
                                            'getvar) echo "product: kona" >&2;; esac\n')
            r = run(["bash", str(t / "install.sh")], env)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn('"kona"', r.stderr)
            self.assertNotIn("engine", r.stdout)
            # Named by hand, it goes.
            r = run(["bash", str(t / "install.sh"), "--device", "oneplus-dodge"], env)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_android_device_name_and_no_phone(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            t = fake_tree(Path(d))
            env = bin_dir(Path(d), adb='case "$1" in get-state) echo device;; shell) echo dodge;; esac\n')
            r = run(["bash", str(t / "install.sh")], env)
            self.assertIn("device=oneplus-dodge", r.stdout, r.stderr)
        with tempfile.TemporaryDirectory() as d:
            t = fake_tree(Path(d))
            r = run(["bash", str(t / "install.sh")], bin_dir(Path(d)))
            self.assertIn("device=oneplus-dodge", r.stdout, r.stderr)
            self.assertIn("only profile", r.stderr)

    def test_profile_names_an_engine_that_exists(self) -> None:
        s = (ROOT / "profiles/device/oneplus-dodge.toml").read_text()
        self.assertIn('engine = "scripts/live/eidolon-live-arch.sh"', s)
        self.assertTrue((ROOT / "scripts/live/eidolon-live-arch.sh").is_file())

    def test_readme_starts_with_it(self) -> None:
        r = (ROOT / "README.md").read_text()
        self.assertIn("./install.sh", r[r.index("## Quick start"):])


def write_pkg(src: Path, name: str, ver: str = "1.0", rel: str = "1", deps: str = "") -> None:
    (src / name).mkdir(parents=True)
    (src / name / "PKGBUILD").write_text(
        f"pkgname={name}\npkgver={ver}\npkgrel={rel}\narch=(any)\ndepends=({deps})\nmakedepends=(gcc)\n")


class PhoneBuildTests(unittest.TestCase):
    def lib(self, code: str, env: dict) -> subprocess.CompletedProcess:
        return run(["bash", "-c", f'. "{BUILD}"\n{code}'], dict(env, EIDOLON_BUILD_LIB="1"))

    def test_pacman_retry_tries_again_after_a_stall(self) -> None:
        src = BUILD.read_text()
        fn = src[src.index("pacman_retry() {"):src.index("\n}\n", src.index("pacman_retry() {")) + 3]
        with tempfile.TemporaryDirectory() as t:
            counter = Path(t) / "n"
            fake = Path(t) / "pacman"
            fake.write_text("#!/bin/sh\n"
                            f"echo x >> {counter}\n"
                            f'[ "$(wc -l < {counter})" -ge 3 ]\n')
            fake.chmod(0o755)
            script = ("set -Eeuo pipefail\nsay() { echo \"$*\" >&2; }\nsleep() { :; }\n" + fn +
                      f"\nPATH={t}:$PATH\npacman_retry pacman try\n")
            r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
            self.assertEqual(r.stderr.count("trying again"), 2)
        self.assertIn("pacman_retry pacman -S --needed --noconfirm base-devel", src)
        self.assertIn("pacman_retry pacman -S --needed --noconfirm --asdeps $repo_deps", src)

    def test_list_and_versions(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src, out = Path(d) / "src", Path(d) / "out"
            out.mkdir()
            write_pkg(src, "eidolon-lp")
            write_pkg(src, "eidolon-android", "0.1", "3", "lxc eidolon-lp 'glibc>=2'")
            (out / "eidolon-lp-1.0-1-aarch64.pkg.tar.zst").write_bytes(b"x")
            # An older build does not count.
            (out / "eidolon-android-0.1-2-any.pkg.tar.zst").write_bytes(b"x")
            env = {"EIDOLON_PKG_SRC": str(src), "EIDOLON_LOCAL_PKGS": str(out)}
            r = run(["bash", str(BUILD), "list"], env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(sorted(r.stdout.splitlines()),
                             ["eidolon-android\t0.1-3\t0", "eidolon-lp\t1.0-1\t1"])
            r = self.lib("our_deps eidolon-android", env)
            self.assertEqual(r.stdout.split(), ["eidolon-lp"])

    def test_build_with_its_own_dependency_first(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            src, out = p / "src", p / "out"
            write_pkg(src, "eidolon-lp")
            write_pkg(src, "eidolon-android", "0.1", "3", "lxc eidolon-lp")
            log = p / "log"
            env = bin_dir(p,
                id='[ "$1" = -u ] && echo 0 || exit 0\n',
                useradd="exit 0\n", chown="exit 0\n", fakeroot="exit 0\n",
                runuser='while [ "$1" != -- ]; do shift; done; shift; exec "$@"\n',
                # pacman -T: everything is missing; -S/-U: logged.
                pacman=f'echo "pacman $*" >> {log}\n'
                       'if [ "$1" = -T ]; then shift; for a; do echo "$a"; done; exit 127; fi\n',
                makepkg='exec bash -c \'. ./PKGBUILD; echo x > "$pkgname-$pkgver-$pkgrel-any.pkg.tar.zst"\'\n')
            env.update({"EIDOLON_PKG_SRC": str(src), "EIDOLON_LOCAL_PKGS": str(out),
                        "EIDOLON_BUILD_DIR": str(p / "b"), "EIDOLON_BUILD_LOGS": str(p / "logs"),
                        "EIDOLON_BUILD_PREBUILT": "0"})
            r = run(["bash", str(BUILD), "eidolon-android"], env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.split(), [str(out / "eidolon-lp-1.0-1-any.pkg.tar.zst"),
                                                str(out / "eidolon-android-0.1-3-any.pkg.tar.zst")])
            calls = log.read_text()
            self.assertIn("pacman -U --needed --noconfirm --asdeps " + str(out / "eidolon-lp-1.0-1-any.pkg.tar.zst"), calls)
            self.assertIn("pacman -S --needed --noconfirm --asdeps lxc gcc", calls)
            # A second call builds nothing.
            r = run(["bash", str(BUILD), "eidolon-android"], env)
            self.assertIn("built already", r.stderr)

    def test_ci_build_is_downloaded_when_the_version_matches(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            src, out, rel = p / "src", p / "out", p / "rel"
            rel.mkdir()
            write_pkg(src, "eidolon-turnip-kgsl", "26.3.2", "9")
            good = rel / "eidolon-turnip-kgsl-26.3.2-9-aarch64.pkg.tar.zst"
            good.write_bytes(b"pkg")
            old = rel / "eidolon-turnip-kgsl-26.3.2-8-aarch64.pkg.tar.zst"
            old.write_bytes(b"old")
            (rel / "SHA256SUMS").write_text("".join(
                f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n" for f in (old, good)))
            env = bin_dir(p, curl=f'out=""; while [ $# -gt 1 ]; do [ "$1" = -o ] && out="$2"; shift; done\n'
                                  f'f="{rel}/${{1##*/}}"; [ -f "$f" ] || exit 22\n'
                                  'if [ -n "$out" ]; then cp "$f" "$out"; else cat "$f"; fi\n')
            env.update({"EIDOLON_PKG_SRC": str(src), "EIDOLON_LOCAL_PKGS": str(out)})
            r = self.lib("fetch_prebuilt eidolon-turnip-kgsl", env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.strip(), str(out / good.name))
            self.assertEqual((out / good.name).read_bytes(), b"pkg")
            # Another version in the PKGBUILD: nothing to download.
            (src / "eidolon-turnip-kgsl/PKGBUILD").write_text(
                "pkgname=eidolon-turnip-kgsl\npkgver=26.3.2\npkgrel=10\n")
            r = self.lib("fetch_prebuilt eidolon-turnip-kgsl", env)
            self.assertNotEqual(r.returncode, 0)
            # A file that does not match its sum is refused.
            (src / "eidolon-turnip-kgsl/PKGBUILD").write_text(
                "pkgname=eidolon-turnip-kgsl\npkgver=26.3.2\npkgrel=9\n")
            good.write_bytes(b"changed")
            r = self.lib("fetch_prebuilt eidolon-turnip-kgsl", env)
            self.assertNotEqual(r.returncode, 0)

    def test_packages_workflow(self) -> None:
        w = yaml.safe_load((ROOT / ".github/workflows/eidolon-packages.yml").read_text())
        self.assertEqual(w["jobs"]["build"]["runs-on"], "ubuntu-24.04-arm")
        self.assertIn("eidolon-turnip-kgsl", w["jobs"]["build"]["steps"][1]["run"])
        # The phone cannot package (no System V IPC for fakeroot): these come from CI.
        self.assertIn("eidolon-lp eidolon-android eidolon-android-window", w["jobs"]["build"]["steps"][1]["run"])
        rel = w["jobs"]["release"]
        self.assertIn("inputs.release", rel["if"])
        self.assertIn("gh release create eidolon-packages", rel["steps"][0]["run"])
        self.assertIn("releases/download/eidolon-packages", BUILD.read_text())

    def test_jobs_and_temperatures(self) -> None:
        r = self.lib("build_jobs", {"EIDOLON_BUILD_JOBS": "3"})
        self.assertEqual(r.stdout.strip(), "3")
        want = max(1, (os.cpu_count() or 1) - (2 if (os.cpu_count() or 1) > 4 else 1))
        r = self.lib("build_jobs", {"EIDOLON_BUILD_JOBS": ""})
        self.assertEqual(r.stdout.strip(), str(want))
        with tempfile.TemporaryDirectory() as d:
            for i, (typ, t) in enumerate((("cpu-0-0-0", "71500"), ("cpuss-1", "83000"), ("battery", "39100"),
                                          ("pm8550-tz", "95000"), ("bogus", "-5"))):
                z = Path(d) / f"thermal_zone{i}"
                z.mkdir()
                (z / "type").write_text(typ + "\n")
                (z / "temp").write_text(t + "\n")
            r = self.lib("zone_temps", {"EIDOLON_THERMAL": d})
            self.assertEqual(r.stdout.split(), ["83", "39"])

    def test_heat_stops_and_resumes_the_build(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            z = Path(d) / "thermal_zone0"
            z.mkdir()
            (z / "type").write_text("cpu-0-0-0\n")
            (z / "temp").write_text("90000\n")
            log = Path(d) / "log"
            code = ('setsid sleep 30 & g=$!\n'
                    'thermal_guard "$g" "$LOG" & t=$!\n'
                    'sleep 1; ps -o stat= -p "$g"\n'
                    'echo 50000 > "$Z/temp"; sleep 1.5; ps -o stat= -p "$g"\n'
                    'kill "$g"; wait "$t"\n')
            r = self.lib(code, {"EIDOLON_THERMAL": d, "LOG": str(log), "Z": str(z),
                                "EIDOLON_BUILD_TEMP_EVERY": "0.3"})
            states = r.stdout.split()
            self.assertTrue(states[0].startswith("T"), r.stdout + r.stderr)
            self.assertFalse(states[1].startswith("T"), r.stdout)
            self.assertIn("build paused", log.read_text())
            self.assertIn("build goes on", log.read_text())

    def test_a_build_left_stopped_is_resumed(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            code = ('setsid sleep 30 & g=$!\n'
                    'thermal_guard "$g" "$LOG" & t=$!\n'
                    'sleep 0.5; kill -STOP -- "-$g"; sleep 1; ps -o stat= -p "$g"\n'
                    'kill "$g"; wait "$t"\n')
            r = self.lib(code, {"EIDOLON_THERMAL": d, "LOG": str(Path(d) / "log"),
                                "EIDOLON_BUILD_TEMP_EVERY": "0.3"})
            self.assertFalse(r.stdout.split()[0].startswith("T"), r.stdout + r.stderr)

    def test_makepkg_runs_niced_in_its_own_group(self) -> None:
        s = BUILD.read_text()
        self.assertIn("setsid nice -n 19 ionice -c 3 runuser", s)
        self.assertIn('NINJA="$B/.bin/ninja"', s)
        self.assertIn('MAKEFLAGS="-j$jobs"', s)

    def test_it_refuses_odd_names_and_needs_root(self) -> None:
        r = run(["bash", str(BUILD), "../x"], {"EIDOLON_PKG_SRC": "/nonexistent"})
        self.assertNotEqual(r.returncode, 0)

    def test_root_carries_sources_and_tools(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        self.assertIn('"$root/usr/share/eidolon/packages"', s)
        self.assertIn("tar -chf -", s)
        for t in ("eidolon-build", "eidolon-android-fetch"):
            self.assertIn(f"{t}.sh", s)
        # The link of eidolon-lp's source points at a file that is there.
        self.assertTrue((ROOT / "packages/eidolon-lp/eidolon-lp.c").resolve().is_file())

    def test_second_try_restarts_the_bootloader(self) -> None:
        a = (ROOT / "scripts/live/eidolon-live-arch.sh").read_text()
        self.assertIn('ROOT_IN_IMAGE="${EIDOLON_ROOT_IN_IMAGE:-0}"', a)
        i = a.index("booting the one without it")
        self.assertLess(a.index("fresh_bootloader", i), a.index('fastboot boot "$IMG"', i))
        self.assertIn("fastboot reboot bootloader", a[a.index("fresh_bootloader() {"):])
        # A first boot refused by a bootloader left from an earlier try.
        self.assertIn('if ! fastboot boot "$IMG"; then\n        fresh_bootloader', a)

    def test_built_packages_come_back_to_the_pc(self) -> None:
        a = (ROOT / "scripts/live/eidolon-live-arch.sh").read_text()
        self.assertIn("pull_pkgs()", a)
        self.assertIn("/usr/lib/eidolon/pkgs", a)

    def test_a_ci_build_brings_its_repository_deps(self) -> None:
        # pacman -U (the installer) fetches nothing: lxc and our own dep must be installed here.
        r = self.lib(r"""
pacman() { if [ "$1" = -T ]; then echo lxc; echo eidolon-lp; return 0; fi; echo "pacman $*" >&2; }
pacman_retry() { "$@"; }
pkg_field() { echo "lxc eidolon-lp"; }
buildable() { case "$1" in eidolon-*) ;; *) return 1 ;; esac; }
our_deps() { :; }
built_file() { case "$1" in eidolon-lp) echo /x/eidolon-lp.pkg ;; *) return 1 ;; esac; }
fetch_prebuilt() { echo /x/eidolon-android.pkg; }
say() { :; }
FORCE=0
build_one eidolon-android
""", {})
        self.assertEqual(r.returncode, 0, r.stderr)
        # The installs go to stderr (the build path sends pacman's stdout to /dev/null).
        self.assertEqual(r.stderr.splitlines(), [
            "pacman -U --needed --noconfirm --asdeps /x/eidolon-lp.pkg",
            "pacman -S --needed --noconfirm --asdeps lxc"])
        self.assertEqual(r.stdout.strip(), "/x/eidolon-android.pkg")


def installer(code: str, env: dict) -> subprocess.CompletedProcess:
    e = dict(env, EIDOLON_INSTALLER_LIB="1", EIDOLON_INSTALL_PROFILES=str(PROFILES))
    return run(["bash", "-c", f'. "{INSTALLER}"\n{code}'], e)


class InstallerBuildsTests(unittest.TestCase):
    def test_sets_show_with_sources_and_build_what_is_missing(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            src, out = p / "src", p / "out"
            out.mkdir()
            for n in ("eidolon-turnip-kgsl", "eidolon-rmnet", "eidolon-modemmanager", "eidolon-calls", "eidolon-bluetooth", "eidolon-sensors",
                      "eidolon-mobile-config-firefox", "eidolon-android", "eidolon-android-window", "eidolon-update"):
                write_pkg(src, n)
            (out / "eidolon-android-1.0-1-any.pkg.tar.zst").write_bytes(b"x")
            (p / "bin").mkdir()
            shutil.copy(BUILD, p / "bin/eidolon-build")
            env = {"EIDOLON_PKG_SRC": str(src), "EIDOLON_LOCAL_PKGS": str(out),
                   "PATH": f"{p / 'bin'}:{os.environ['PATH']}", "EIDOLON_LANG": "en"}
            r = installer("profiles", env)
            self.assertIn("base\t1\tBasics: system, sound, phone and Bluetooth, Firefox, Android apps\tpkgs", r.stdout)
            self.assertIn("desktop\t0\tSway: tiling, light\tdesktop", r.stdout)
            r = installer("to_build $(packages_for base) sway", env)
            self.assertEqual(r.stdout.split(), ["eidolon-turnip-kgsl", "eidolon-rmnet", "eidolon-modemmanager", "eidolon-calls", "eidolon-bluetooth", "eidolon-sensors",
                                                "eidolon-mobile-config-firefox", "eidolon-android-window", "eidolon-update"])
            # No sources and no package: sets naming our packages are not offered.
            r = installer("profiles", dict(env, EIDOLON_PKG_SRC=str(p / "none")))
            self.assertNotIn("base\t", r.stdout)
            self.assertIn("desktop\t0\tSway: tiling, light\tdesktop", r.stdout)

    def test_one_desktop_at_a_time(self) -> None:
        env = {"EIDOLON_PKG_SRC": str(ROOT / "packages")}
        r = installer("packages_for base hyprland", env)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = installer("packages_for desktop hyprland", env)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("one desktop at a time", r.stderr)

    def test_sets_share_no_package(self) -> None:
        seen = {}
        for line in PROFILES.read_text().splitlines():
            if not line or line.startswith("#"):
                continue
            f = line.split("\t")
            if f[5] != "pkgs":
                continue
            for p in f[3].split():
                self.assertNotIn(p, seen, f"{p} in {seen.get(p)} and {f[0]}")
                seen[p] = f[0]

    def test_android_set_fetches_the_binaries(self) -> None:
        r = installer('echo "$SET_SETUP"', {})
        self.assertIn("base:eidolon-android-fetch", r.stdout)

    def test_install_builds_after_the_upgrade(self) -> None:
        s = INSTALLER.read_text()
        i = s.index("install_bg() {")
        body = s[i:s.index("\nhandover() {", i)]
        self.assertLess(body.index("eidolon-firstboot --now"), body.index('eidolon-build "$p"'))
        # base-devel only when eidolon-build has to build (no CI build).
        self.assertNotIn('pkgs="${line# } base-devel"', body)
        self.assertIn("pacman -U --needed --noconfirm $built_files", body)


class AndroidFetchTests(unittest.TestCase):
    def setup_release(self, d: Path, good: bool = True) -> dict:
        rel = d / "rel"
        rel.mkdir()
        sums = []
        for n in ("eidolon-composer", "eidolon-binder-stub"):
            (rel / n).write_bytes(n.encode())
            h = hashlib.sha256(n.encode()).hexdigest()
            sums.append(f"sha256 {h if good else '0' * 64} {n}")
        (rel / "scrcpy-server-v1.0").write_bytes(b"server")
        h = hashlib.sha256(b"server").hexdigest()
        (d / "lock").write_text(f"# x\nVERSION=7\nNDK=1\nSCRCPY=1.0\nSCRCPY_SHA256={h}\n" + "\n".join(sums) + "\n")
        # curl: copies from the folder; -o FILE ... URL last.
        env = bin_dir(d, curl=f'out=""; while [ $# -gt 1 ]; do [ "$1" = -o ] && out="$2"; shift; done\n'
                              f'f="{rel}/${{1##*/}}"; [ -f "$f" ] || exit 22; cp "$f" "$out"\n')
        env["EIDOLON_ANDROID_BIN"] = str(d / "dest")
        env["EIDOLON_ANDROID_LOCK"] = str(d / "lock")
        return env

    def test_downloads_and_checks(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            env = self.setup_release(Path(d))
            r = run(["bash", str(FETCH), "setup", "base"], env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual((Path(d) / "dest/eidolon-composer").read_bytes(), b"eidolon-composer")
            self.assertTrue(os.access(Path(d) / "dest/eidolon-binder-stub", os.X_OK))
            self.assertIn("releases/download/android-tools-7", r.stderr)
            self.assertEqual((Path(d) / "dest/scrcpy-server").read_bytes(), b"server")

    def test_all_or_none(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            env = self.setup_release(Path(d))
            (Path(d) / "rel/eidolon-binder-stub").unlink()
            r = run(["bash", str(FETCH)], env)
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse((Path(d) / "dest").exists())

    def test_wrong_checksum_is_refused(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            env = self.setup_release(Path(d), good=False)
            r = run(["bash", str(FETCH)], env)
            self.assertNotEqual(r.returncode, 0)
            self.assertFalse((Path(d) / "dest/eidolon-composer").exists())

    def test_only_https(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            env = dict(self.setup_release(Path(d)), EIDOLON_ANDROID_RELEASE="http://example.org/x")
            r = run(["bash", str(FETCH)], env)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("https", r.stderr)


class ReleaseWorkflowTests(unittest.TestCase):
    def test_release_job(self) -> None:
        w = yaml.safe_load((ROOT / ".github/workflows/android-tools.yml").read_text())
        job = w["jobs"]["release"]
        self.assertEqual(job["needs"], ["build"])
        self.assertIn("refs/heads/main", job["if"])
        self.assertIn("inputs.release", job["if"])
        self.assertEqual(job["permissions"]["contents"], "write")
        self.assertEqual(w["permissions"]["contents"], "read")
        run_ = job["steps"][1]["run"]
        for want in ('tag="android-tools-$(pin VERSION)"', "gh release create", "SHA256SUMS", "NOTICE", "LICENSE",
                     "--prerelease"):
            self.assertIn(want, run_)
        # A published version is never replaced.
        self.assertNotIn("gh release delete", run_)
        # The fetch on the phone reads the same tag.
        self.assertIn("releases/download/android-tools-$VERSION", FETCH.read_text())

    def test_every_input_is_pinned(self) -> None:
        lock = (ROOT / "packages/eidolon-android/android-tools.lock").read_text()
        pins = dict(l.split("=", 1) for l in lock.splitlines() if "=" in l and not l.startswith("#"))
        self.assertRegex(pins["NDK"], r"^\d+\.\d+\.\d+$")
        self.assertRegex(pins["BUILD_TOOLS"], r"^\d+\.\d+\.\d+$")
        self.assertRegex(pins["AOSP_TAG"], r"^android-[\d.]+_r\d+$")
        self.assertRegex(pins["RUST"], r"^\d+\.\d+\.\d+$")
        for c in ("INTERFACES_COMMIT", "NATIVE_COMMIT", "BUILD_COMMIT", "KEYMINT_COMMIT", "AIDL_COMMIT",
                  "LINEAGE_INTERFACES_COMMIT", "LINEAGE_NATIVE_COMMIT"):
            self.assertRegex(pins[c], r"^[0-9a-f]{40}$")
        names = [l.split()[2] for l in lock.splitlines() if l.startswith("sha256 ")]
        self.assertEqual(names, ["eidolon-aaudio-sink", "eidolon-apps.jar", "eidolon-audio-init", "eidolon-binder-stub", "eidolon-composer",
                                 "eidolon-input.apk", "eidolon-keymint"])
        # The release carries every file that the phone looks for.
        release = (ROOT / ".github/workflows/android-tools.yml").read_text()
        for n in names:
            self.assertIn(f" a/{n}", release)
        build = (ROOT / "ci/android/build_tools.sh").read_text() + (ROOT / "ci/android/build_keymint.sh").read_text()
        self.assertIn("cargo build --release --locked", build)
        for loose in ("LATEST", "ls-remote", "build-tools/*"):
            self.assertNotIn(loose, build)


DESKTOP = ROOT / "scripts/arch/eidolon-desktop.sh"


class DesktopAutostartTests(unittest.TestCase):
    """The picked desktop starts by itself, under busybox too (screen-run)."""

    def test_session_needs_autostart_and_stops_after_five_tries(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            env = {"EIDOLON_DESKTOP_CONF": str(p / "desktop"), "EIDOLON_DESKTOP_TRIES": str(p / "tries")}
            r = run(["bash", str(DESKTOP), "session"], env)
            self.assertEqual(r.returncode, 3)
            (p / "desktop").write_text("COMPOSITOR=sway\nAUTOSTART=1\n")
            (p / "tries").write_text("5\n")
            r = run(["bash", str(DESKTOP), "session"], env)
            self.assertEqual(r.returncode, 3)
            self.assertIn("failed 5 times", r.stderr)

    def test_session_gives_the_panel_light_to_video_before_the_desktop(self) -> None:
        s = DESKTOP.read_text()
        s = s[s.index("session() {"):s.index("backlight() {")]
        self.assertIn('chgrp video "$b/brightness"', s)
        self.assertLess(s.index('chgrp video "$b/brightness"'), s.index("exec runuser"))

    def test_session_sets_the_panel_spr_before_the_desktop(self) -> None:
        s = DESKTOP.read_text()
        s = s[s.index("session() {"):s.index("backlight() {")]
        self.assertIn('timeout 10 "$ui" --spr', s)
        self.assertLess(s.index('"$ui" --spr'), s.index("exec runuser"))

    def test_screen_run_and_installer_hand_the_screen_over(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        i = s.index('cat > "$root/usr/lib/eidolon-live/screen-run"')
        sr = s[i:s.index("\nRUN\n", i)]
        self.assertLess(sr.index("eidolon-desktop session"), sr.index('exec "\\$ui"'))
        self.assertIn("[ \\$? = 3 ] || exit 0", sr)
        inst = INSTALLER.read_text()
        self.assertIn("grep -q '^AUTOSTART=1' /etc/eidolon/desktop", inst)
        self.assertIn("pkill -x eidolon-ui", inst)
        self.assertIn("screen:eidolon-desktop", inst)
        d = DESKTOP.read_text()
        self.assertIn("printf 'COMPOSITOR=%s\\nAUTOSTART=1\\n' \"cage -- foot\"", d)
        self.assertIn("printf 'COMPOSITOR=%s\\nAUTOSTART=1\\n' \"$comp\"", d)
        self.assertIn('exec runuser -u "$user"', d)


if __name__ == "__main__":
    unittest.main()
