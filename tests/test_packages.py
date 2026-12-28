"""packages/: Arch packages of the full OS, tested without a phone."""
from __future__ import annotations

import io
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
import zipfile
from xml.etree import ElementTree
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
LOADER = ROOT / "packages/eidolon-modules/eidolon-load-modules"


class ModuleLoaderTests(unittest.TestCase):
    def run_loader(self, lists: dict[str, str], fail: set[str] = frozenset()):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            for name, text in lists.items():
                (t / name).write_text(text)
            log = t / "log"
            fake = t / "modprobe"
            fake.write_text("#!/bin/sh\necho \"$2\" >> %s\ncase \" %s \" in *\" $2 \"*) exit 1 ;; esac\nexit 0\n"
                            % (log, " ".join(sorted(fail))))
            fake.chmod(0o755)
            env = dict(os.environ, EIDOLON_MODLIST_DIR=str(t), EIDOLON_MODPROBE=str(fake))
            r = subprocess.run(["sh", str(LOADER)], env=env, capture_output=True, text=True)
            calls = log.read_text().split() if log.exists() else []
            return r, calls

    def test_order_and_blocklist(self):
        r, calls = self.run_loader({
            "system_dlkm.load": "kernel/net/a-b.ko\nc.ko\n",
            "vendor_dlkm.load": "d.ko\ne.ko\n",
            "vendor_dlkm.blocklist": "blocklist e\n",
            "vendor_boot.load": "first.ko\n",
        })
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(calls, ["first", "a_b", "c", "d"])

    def test_failure_is_reported_and_rest_load(self):
        r, calls = self.run_loader({"vendor_dlkm.load": "x.ko\ny.ko\nz.ko\n"}, fail={"y"})
        self.assertEqual(r.returncode, 1)
        self.assertEqual(calls, ["x", "y", "z"])
        self.assertIn("y did not load", r.stderr)

    def test_no_lists(self):
        r, calls = self.run_loader({})
        self.assertEqual(r.returncode, 2)
        self.assertEqual(calls, [])

    def test_service_does_not_fail_the_boot_on_one_module(self):
        unit = (ROOT / "packages/eidolon-modules/eidolon-load-modules.service").read_text()
        self.assertIn("SuccessExitStatus=1", unit)


if __name__ == "__main__":
    unittest.main()


class ModuleListTests(unittest.TestCase):
    SCRIPT = ROOT / "ci/seed/install_module_lists.sh"

    def make(self, t: Path, have: list[str]):
        lists = t / "lists"
        for s, load in (("vendor_boot", "/lib/modules/a.ko\n"), ("system_dlkm", "b.ko\n\n"),
                        ("vendor_dlkm", "c-d.ko\n")):
            (lists / s).mkdir(parents=True)
            (lists / s / "modules.load").write_text(load)
        (lists / "vendor_dlkm/modules.blocklist").write_text("blocklist c_d\n# note\n")
        (lists / "vendor_dlkm/modules.options").write_text("options c_d x=1\n")
        mods = t / "root/usr/lib/modules/6.6.1-test/extra"
        mods.mkdir(parents=True)
        for m in have:
            (mods / m).write_bytes(b"")
        return lists

    def run_script(self, t: Path, lists: Path, release: str = "6.6.1-test"):
        env = dict(os.environ, ROOT=str(t / "root"), LISTS=str(lists), KERNEL_RELEASE=release)
        return subprocess.run(["bash", str(self.SCRIPT)], env=env, capture_output=True, text=True)

    def test_lists_and_modprobe_conf(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            r = self.run_script(t, self.make(t, ["a.ko", "b.ko.zst", "c-d.ko"]))
            self.assertEqual(r.returncode, 0, r.stderr)
            dest = t / "root/usr/lib/eidolon/modules"
            self.assertEqual((dest / "vendor_boot.load").read_text(), "a.ko\n")
            self.assertEqual((dest / "system_dlkm.load").read_text(), "b.ko\n")
            conf = (t / "root/usr/lib/modprobe.d/eidolon-vendor_dlkm.conf").read_text()
            self.assertEqual(conf, "blacklist c_d\noptions c_d x=1\n")

    def test_missing_module_stops_build(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            r = self.run_script(t, self.make(t, ["a.ko", "c-d.ko"]))
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("b.ko", r.stderr)


class AndroidMountTests(unittest.TestCase):
    SCRIPT = ROOT / "packages/eidolon-android/eidolon-android-mounts"

    def setUp(self):
        self.t = Path(tempfile.mkdtemp())
        t = self.t
        (t / "proc/self").mkdir(parents=True)
        (t / "proc/bootconfig").write_text('androidboot.slot_suffix = "_b"\n')
        (t / "proc/cmdline").write_text("console=ttyMSM0\n")
        (t / "proc/self/mounts").write_text("")
        for name, part in (("sda1", "xbl_a"), ("sda7", "super"), ("sda9", "dsp_b")):
            d = t / f"sys/class/block/{name}"
            d.mkdir(parents=True)
            (d / "uevent").write_text(f"DEVNAME={name}\nPARTNAME={part}\n")
            (d / "size").write_text("131072\n")
        self.log = t / "log"
        self.base = t / "run"
        self.dev = t / "dev"
        self.dev.mkdir()
        self.fake("eidolon-lp", 'echo "lp $*" >> {log}\n[ "$4" = "missing_b" ] && exit 2\n'
                  'echo "0 8 linear $2 2048"')
        # udev makes /dev/mapper/eidolon-NAME after dmsetup returns.
        self.fake("dmsetup", 'echo "dmsetup $* <$(cat)>" >> {log}\n'
                  'if [ "$1" = create ]; then\n'
                  '    mkdir -p "$FAKE_DEV/mapper"\n'
                  '    p="$FAKE_DEV/mapper/$3"\n'
                  '    if [ -n "$FAKE_DM_DELAY" ]; then\n'
                  '        (sleep "$FAKE_DM_DELAY"; : > "$p") >/dev/null 2>&1 &\n'
                  '    else : > "$p"; fi\n'
                  'elif [ "$1" = remove ]; then rm -f "$FAKE_DEV/mapper/$2"; fi')
        # The fake mount makes the directories a GSI root has.
        self.fake("mount", 'echo "mount $*" >> {log}\n'
                  'for a; do case "$a" in */mapper/eidolon-*) [ -e "$a" ] || exit 9 ;; esac; done\n'
                  'for a; do last="$a"; done\n'
                  'case "$last" in */rootfs) mkdir -p "$last/vendor/dsp" "$last/odm" "$last/vendor_dlkm" '
                  '"$last/system_dlkm" "$last/system/apex" "$last/system/lib64" "$last/data"; '
                  'touch "$last/system/lib64/libhwc2_compat_layer.so" ;; '
                  '*/eidolon_extra) mkdir -p "$last/apex"; touch "$last/apex/x.capex" ;; esac')

    def fake(self, name, body):
        p = self.t / name
        p.write_text("#!/bin/sh\n" + body.format(log=self.log) + "\n")
        p.chmod(0o755)

    def run_mounts(self, *args, **extra):
        env = dict(os.environ, EIDOLON_ANDROID_BASE=str(self.base), EIDOLON_ANDROID_DATA=str(self.t / "data"),
                   EIDOLON_LP=str(self.t / "eidolon-lp"), EIDOLON_DMSETUP=str(self.t / "dmsetup"),
                   EIDOLON_MOUNT=str(self.t / "mount"), EIDOLON_UMOUNT=str(self.t / "mount"),
                   EIDOLON_SYSFS=str(self.t / "sys"), EIDOLON_PROC=str(self.t / "proc"), EIDOLON_DEV=str(self.dev),
                   FAKE_DEV=str(self.dev), EIDOLON_ANDROID_OVERLAY=str(self.t / "overlay"), **extra)
        # The stand-in dmsetup reads its table from stdin; without one it must not wait for this process's.
        r = subprocess.run(["sh", str(self.SCRIPT), *args], env=env, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL)
        return r, (self.log.read_text().splitlines() if self.log.exists() else [])

    def test_start_maps_read_only_and_builds_root(self):
        r, log = self.run_mounts("start")
        self.assertEqual(r.returncode, 0, r.stderr)
        maps = [l for l in log if l.startswith("dmsetup")]
        self.assertEqual(len(maps), 7)
        for m in maps:
            self.assertIn("create --readonly eidolon-", m)
        self.assertEqual(sum(f"linear {self.dev}/sda7 2048" in m for m in maps), 6)
        self.assertIn(f"dmsetup create --readonly eidolon-dsp <0 131072 linear {self.dev}/sda9 0>", log)
        self.assertIn(f"mount --bind -o ro {self.base / 'dsp'} {self.base / 'rootfs/vendor/dsp'}", log)
        self.assertIn(f"lp table {self.dev}/sda7 1 system_b", log)
        for l in log:
            if l.startswith("mount ") and f"--bind {self.t / 'data'}" not in l:
                self.assertRegex(l, r" -o ro[ ,]")
        self.assertTrue(any("overlay" in l and "eidolon_extra/apex:" in l for l in log))
        self.assertIn(f"mount --bind {self.t / 'data'} {self.base / 'rootfs/data'}", log)

    def test_mount_waits_for_delayed_mapper_nodes(self):
        # No CONFIG_SYSVIPC: dmsetup returns before udev makes /dev/mapper/eidolon-*.
        r, log = self.run_mounts("start", FAKE_DM_DELAY="0.2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(sum("/mapper/eidolon-" in l for l in log if l.startswith("mount ")), 7)

    def test_overlay_replaces_gsi_file_read_only(self):
        lib = self.t / "overlay/system/lib64/libhwc2_compat_layer.so"
        lib.parent.mkdir(parents=True)
        lib.write_text("ours")
        r, log = self.run_mounts("start")
        self.assertEqual(r.returncode, 0, r.stderr)
        target = self.base / "rootfs/system/lib64/libhwc2_compat_layer.so"
        line = f"mount --bind -o ro {lib} {target}"
        self.assertIn(line, log)
        # After the APEX overlay, before /data.
        self.assertLess(next(i for i, l in enumerate(log) if "overlay" in l and "apex" in l), log.index(line))
        self.assertLess(log.index(line), next(i for i, l in enumerate(log) if l.endswith("rootfs/data")))
        self.log.unlink()
        (self.t / "proc/self/mounts").write_text(f"/x {target} ext4 ro 0 0\n/y {self.base / 'rootfs'} erofs ro 0 0\n")
        r, log = self.run_mounts("stop")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(log[:2], [f"mount {target}", f"mount {self.base / 'rootfs'}"])

    def test_overlay_file_missing_in_gsi_stops(self):
        lib = self.t / "overlay/system/lib64/libnot_there.so"
        lib.parent.mkdir(parents=True)
        lib.write_text("ours")
        r, _ = self.run_mounts("start")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("libnot_there.so", r.stderr)

    def test_missing_partition_stops(self):
        (self.t / "proc/bootconfig").write_text('androidboot.slot_suffix = "_a"\n')
        self.fake("eidolon-lp", 'echo "lp $*" >> {log}\n[ "$4" = "odm_a" ] && exit 2\necho "0 8 linear $2 0"')
        r, log = self.run_mounts("start")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("odm_a", r.stderr)

    def test_without_eidolon_extra(self):
        # A phone still on LineageOS: no eidolon_extra in super, its own system.
        self.fake("eidolon-lp", 'echo "lp $*" >> {log}\n[ "$4" = "eidolon_extra_b" ] && exit 2\necho "0 8 linear $2 2048"')
        r, log = self.run_mounts("start")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(any("eidolon-eidolon_extra" in l for l in log))
        self.assertFalse(any("overlay" in l for l in log))

    def test_never_writes_super(self):
        text = self.SCRIPT.read_text()
        self.assertNotIn("losetup", text)
        self.assertEqual(text.count("create --readonly"), 2)
        self.assertNotRegex(text, r'"\$DMSETUP" create (?!--readonly)')
        self.assertNotRegex(text, r"\bdd\b|mkfs|mke2fs|-o rw")


class AndroidBinderLinkTests(unittest.TestCase):
    SCRIPT = ROOT / "packages/eidolon-android/eidolon-android-binder"

    def run_script(self, t, *args):
        env = dict(os.environ, EIDOLON_DEV=str(t / "dev"), EIDOLON_HOST_ROOT=str(t / "host"),
                   EIDOLON_PROC=str(t / "proc"), EIDOLON_LXC_INFO=str(t / "lxc-info"), EIDOLON_BINDER_WAIT="1")
        return subprocess.run(["sh", str(self.SCRIPT), *args], env=env, capture_output=True, text=True)

    def setup_tree(self, t):
        (t / "dev").mkdir()
        (t / "host").mkdir()
        (t / "proc/4242/root/dev/binderfs").mkdir(parents=True)
        (t / "proc/4242/root/dev/binderfs/hwbinder").touch()
        (t / "lxc-info").write_text("#!/bin/sh\necho 4242\n")
        (t / "lxc-info").chmod(0o755)

    def test_links_binder_and_android_paths_then_removes_only_its_own(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            self.setup_tree(t)
            (t / "dev/console").touch()
            r = self.run_script(t, "link")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(os.readlink(t / "dev/hwbinder"), "/proc/4242/root/dev/binderfs/hwbinder")
            self.assertEqual(os.readlink(t / "dev/__properties__"), "/proc/4242/root/dev/__properties__")
            for n in ("system", "vendor", "odm", "apex", "linkerconfig"):
                self.assertEqual(os.readlink(t / "host" / n), f"/proc/4242/root/{n}")
            r = self.run_script(t, "unlink")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(sorted(os.listdir(t / "dev")), ["console"])
            self.assertEqual(os.listdir(t / "host"), [])

    def test_leaves_a_real_path_alone(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            self.setup_tree(t)
            (t / "host/system").mkdir()
            r = self.run_script(t, "link")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("system exists and is not our link", r.stderr)
            self.assertTrue((t / "host/system").is_dir())


class WaydroidBinderTests(unittest.TestCase):
    """eidolon-waydroid: its own binderfs plus the host_binder mount (fakes only)."""
    SCRIPT = ROOT / "packages/eidolon-waydroid/eidolon-waydroid-binder"

    def run_script(self, t, *args):
        env = dict(os.environ, EIDOLON_DEV=str(t / "dev"), EIDOLON_WAYDROID_BINDERFS=str(t / "wfs"),
                   EIDOLON_WAYDROID_LXC_CONFIG=str(t / "lxc/config"),
                   EIDOLON_WAYDROID_SNIPPET="/usr/lib/eidolon/waydroid-host-binder.conf",
                   EIDOLON_MOUNTPOINT=str(t / "bin/mountpoint"), EIDOLON_MOUNT=str(t / "bin/mount"),
                   EIDOLON_UMOUNT=str(t / "bin/umount"))
        return subprocess.run(["sh", str(self.SCRIPT), *args], env=env, capture_output=True, text=True)

    def setup_tree(self, t, nodes=("binder", "hwbinder", "vndbinder")):
        (t / "dev").mkdir()
        (t / "dev/binder").touch()  # on the phone, a link into the Halium container
        (t / "lxc").mkdir()
        (t / "lxc/config").write_text("lxc.rootfs.path = /var/lib/waydroid/rootfs\n")
        b = t / "bin"
        b.mkdir()
        mounted = t / "mounted"
        made = " ".join(f'"$4/{n}"' for n in nodes)
        scripts = {
            "mountpoint": f'[ -e "{mounted}" ]',
            "mount": f'[ "$1 $2 $3" = "-t binder binder" ] || exit 2\ntouch {made} "{mounted}"',
            "umount": f'rm -f "{mounted}"; echo "umount $1" >> "{t}/log"',
        }
        for n, body in scripts.items():
            (b / n).write_text("#!/bin/sh\n" + body + "\n")
            (b / n).chmod(0o755)

    def test_link_then_unlink(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            self.setup_tree(t)
            for _ in range(2):  # a second link changes nothing
                r = self.run_script(t, "link")
                self.assertEqual(r.returncode, 0, r.stderr)
            for n in ("binder", "hwbinder", "vndbinder"):
                self.assertEqual(os.readlink(t / f"dev/anbox-{n}"), str(t / "wfs" / n))
            cfg = (t / "lxc/config").read_text().splitlines()
            self.assertEqual(cfg.count("lxc.include = /usr/lib/eidolon/waydroid-host-binder.conf"), 1)
            r = self.run_script(t, "unlink")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(os.listdir(t / "dev"), ["binder"])
            self.assertEqual((t / "lxc/config").read_text(), "lxc.rootfs.path = /var/lib/waydroid/rootfs\n")
            self.assertIn("umount", (t / "log").read_text())

    def test_needs_the_halium_binder(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            self.setup_tree(t)
            (t / "dev/binder").unlink()
            r = self.run_script(t, "link")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("start eidolon-android first", r.stderr)

    def test_missing_node_and_foreign_link_stop(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            self.setup_tree(t, nodes=("binder", "hwbinder"))
            r = self.run_script(t, "link")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("has no vndbinder", r.stderr)
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            self.setup_tree(t)
            (t / "dev/anbox-binder").touch()
            r = self.run_script(t, "link")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("not our link", r.stderr)
            self.assertTrue((t / "dev/anbox-binder").is_file())

    def test_without_waydroid_init(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            self.setup_tree(t)
            (t / "lxc/config").unlink()
            r = self.run_script(t, "link")
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("not initialised", r.stdout)
            self.assertFalse((t / "lxc/config").exists())

    def test_snippet_mounts_the_host_binder(self):
        text = (ROOT / "packages/eidolon-waydroid/waydroid-host-binder.conf").read_text()
        self.assertIn("lxc.mount.entry = /dev/binder dev/host_binder none bind,create=file,optional 0 0", text)


class RefreshPolicyTests(unittest.TestCase):
    def test_policy_unit_tests(self):
        import shutil
        cc = shutil.which("cc") or shutil.which("gcc")
        if not cc:
            self.skipTest("no C compiler")
        src = ROOT / "packages/eidolon-refreshd"
        with tempfile.TemporaryDirectory() as temp:
            exe = Path(temp) / "test_policy"
            subprocess.run([cc, "-std=c11", "-Wall", "-Wextra", "-Wpedantic", "-Werror", "-o", str(exe),
                            str(src / "tests/test_policy.c"), str(src / "daemon/policy.c")], check=True)
            r = subprocess.run([str(exe)], capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)

    def test_pkgbuild_ships_every_source(self):
        src = ROOT / "packages/eidolon-refreshd"
        text = (src / "PKGBUILD").read_text()
        for f in ("meson.build", "meson_options.txt", "eidolon-refreshd.service", "daemon", "tests"):
            self.assertIn(f'"$startdir"/{f}', text)
            self.assertTrue((src / f).exists(), f)


class BuildOrderTests(unittest.TestCase):
    SCRIPT = ROOT / "ci/seed/build_packages_chroot.sh"

    def test_local_dependencies_build_first_and_build_only_packages_go(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            b = t / "build"
            (b / "out").mkdir(parents=True)
            infos = {
                "hfd": ["depends = deviceinfo", "depends = qt6-base", "makedepends = cmake",
                        "makedepends = systemd>=252"],
                "deviceinfo": ["depends = yaml-cpp", "makedepends = cmake"],
                "solo": ["depends = kmod"],
            }
            for n, info in infos.items():
                (b / n).mkdir()
                (b / n / "SRCINFO").write_text("".join(f"\t{l}\n" for l in info))
            fb = t / "bin"
            fb.mkdir()
            log = t / "log"
            scripts = {
                "useradd": "exit 0", "userdel": "exit 0", "chown": "exit 0",
                "runuser": 'while [ "$1" != -- ]; do shift; done; shift; exec "$@"',
                "makepkg": f'if [ "$1" = --printsrcinfo ]; then cat SRCINFO; exit 0; fi\n'
                           f'echo "makepkg $(basename "$PWD")" >> {log}\n'
                           'touch "$PKGDEST/$(basename "$PWD")-0.1-1-any.pkg.tar.zst"',
                "pacman": f'echo "pacman $*" >> {log}\n'
                          'if [ "$1" = -Q ]; then case "$2" in systemd) exit 0 ;; *) exit 1 ;; esac; fi',
            }
            for n, body in scripts.items():
                (fb / n).write_text("#!/bin/bash\n" + body + "\n")
                (fb / n).chmod(0o755)
            env = dict(os.environ, PATH=f"{fb}:{os.environ['PATH']}", EIDOLON_BUILD_DIR=str(b))
            r = subprocess.run(["bash", str(self.SCRIPT), "hfd", "solo", "deviceinfo"],
                               env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            lines = log.read_text().splitlines()
            builds = [l.split()[1] for l in lines if l.startswith("makepkg")]
            self.assertEqual(sorted(builds), ["deviceinfo", "hfd", "solo"])
            self.assertLess(builds.index("deviceinfo"), builds.index("hfd"))
            self.assertIn("pacman -S --noconfirm --needed --asdeps qt6-base", lines)
            self.assertIn("pacman -S --noconfirm --needed --asdeps cmake systemd", lines)
            self.assertNotIn("deviceinfo", " ".join(l for l in lines if l.startswith("pacman -S")))
            removal = [l for l in lines if l.startswith("pacman -Rnsu")]
            self.assertEqual(len(removal), 1)
            self.assertIn("cmake", removal[0])
            self.assertIn("base-devel", removal[0])
            self.assertNotIn("systemd", removal[0])


class TurnipKgslTests(unittest.TestCase):
    """eidolon-turnip-kgsl: Turnip on KGSL beside Arch's mesa (2026-12-19)."""
    PKG = ROOT / "packages/eidolon-turnip-kgsl/PKGBUILD"

    def test_kgsl_only_and_own_prefix(self):
        t = self.PKG.read_text()
        self.assertIn("-D vulkan-drivers=freedreno -D freedreno-kmds=kgsl", t)
        self.assertIn("_prefix=/opt/eidolon-turnip-kgsl", t)
        self.assertIn('--prefix="$_prefix"', t)
        self.assertIn('"$pkgdir/usr/share/vulkan/icd.d/eidolon_turnip_kgsl.${CARCH}.json"', t)
        self.assertRegex(t, r"sha256sums=\('[0-9a-f]{64}'")
        import hashlib, re
        sums = re.findall(r"'([0-9a-f]{64})'", t[t.index("sha256sums="):])
        for f, h in zip(("eidolon-vk-smoke.c", "70-eidolon-kgsl.rules", "eidolon-vk-drm-node.c", "50-eidolon-msm-drm-zink.conf"), sums[1:]):
            self.assertEqual(hashlib.sha256((self.PKG.parent / f).read_bytes()).hexdigest(), h, f)
        self.assertIn("install=eidolon-turnip-kgsl.install", t)
        inst = (self.PKG.parent / "eidolon-turnip-kgsl.install").read_text()
        self.assertIn("udevadm control --reload-rules", inst)
        self.assertIn("udevadm trigger --action=add --sysname-match=kgsl-3d0", inst)
        self.assertEqual(len(sums), 5)
        self.assertNotIn("SKIP", t)
        self.assertIn('"disable_environment": { "EIDOLON_NO_DRM_NODE_LAYER": "1" }', t)

    def test_drm_node_layer_compiles(self):
        # Checked against lavapipe on a PC on 2026-12-19 (vendor "any").
        src = (self.PKG.parent / "eidolon-vk-drm-node.c").read_text()
        self.assertIn("vkNegotiateLoaderLayerInterfaceVersion", src)
        self.assertIn("if (d->hasPrimary || d->hasRender) return;", src)
        self.assertIn("0x5143", src)

    def test_kgsl_presents_on_the_display(self):
        t = self.PKG.read_text()
        self.assertIn("return wsi_common_drm_devices_equal(fd, pdevice->local_fd);", t)
        self.assertIn("is_kgsl(pdevice->instance)", t)
        self.assertLess(t.index("prepare() {"), t.index("build() {"))
        self.assertIn("props->drmHasPrimary = true;", t)
        self.assertIn(".EXT_physical_device_drm = true, /* eidolon: KGSL too */", t)
        self.assertIn("info->image_type == WSI_IMAGE_TYPE_CPU", t)

    def test_kgsl_build_has_libdrm(self):
        # Without HAVE_LIBDRM the WSI has no DRM image path (fd -1 to the
        # compositor), so the build must turn it on and check it.
        t = self.PKG.read_text()
        self.assertIn("dep_libdrm = dependency(\\x27libdrm\\x27) # eidolon", t)
        self.assertIn("grep -q -- '-DHAVE_LIBDRM' build/compile_commands.json", t)
        self.assertLess(t.index("-DHAVE_LIBDRM' build/compile_commands.json"), t.index("meson compile -C build"))
        self.assertIn("major(eidolon_st.st_rdev) != 226", t)

    def test_zink_takes_the_display_node(self):
        conf = (self.PKG.parent / "50-eidolon-msm-drm-zink.conf").read_text()
        self.assertIn('<device driver="msm_drm">', conf)
        self.assertIn('<option name="dri_driver" value="zink" />', conf)
        self.assertIn('"$pkgdir/usr/share/drirc.d/50-eidolon-msm-drm-zink.conf"', self.PKG.read_text())

    def test_pkgbuild_sources_in_bash(self):
        r = subprocess.run(["bash", "-c", f"source {self.PKG}; echo \"$pkgname $pkgver ${{#source[@]}}\""],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.split()[0], "eidolon-turnip-kgsl")

    def test_phone_makepkg_never_builds_as_root(self):
        s = (ROOT / "scripts/live/eidolon-phone-makepkg.sh").read_text()
        self.assertIn("runuser -u eidolonbuild -- env SRCDEST=\"$B/sources\" makepkg", s)
        self.assertNotIn("makepkg -s", s)
        r = subprocess.run(["bash", "-n", str(ROOT / "scripts/live/eidolon-phone-makepkg.sh")],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        r = subprocess.run(["bash", str(ROOT / "scripts/live/eidolon-phone-makepkg.sh"), "../etc"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)


class PackageLayoutTests(unittest.TestCase):
    def test_no_directory_makepkg_wipes(self):
        for pkgbuild in (ROOT / "packages").glob("*/PKGBUILD"):
            for name in ("src", "pkg"):
                self.assertFalse((pkgbuild.parent / name).exists(),
                                 f"{pkgbuild.parent.name}/{name} would be deleted by makepkg")


class DebugAccessTests(unittest.TestCase):
    """eidolon-debug: USB gadget and the SSH key from eidolon_extra (fakes only)."""
    PKG = ROOT / "packages/eidolon-debug"

    def setUp(self):
        self.t = Path(tempfile.mkdtemp())
        self.log = self.t / "log"

    def fake(self, name, body):
        p = self.t / name
        p.write_text("#!/bin/sh\n" + body.format(log=self.log) + "\n")
        p.chmod(0o755)

    def test_gadget_binds_ncm_and_acm_then_stops(self):
        t = self.t
        (t / "cfg/usb_gadget").mkdir(parents=True)
        (t / "udc/a600000.usb").mkdir(parents=True)
        env = dict(os.environ, EIDOLON_CONFIGFS=str(t / "cfg"), EIDOLON_UDC_DIR=str(t / "udc"), EIDOLON_UDC_WAIT="0")
        run = lambda a: subprocess.run(["sh", str(self.PKG / "eidolon-usb-gadget"), a], env=env,
                                       capture_output=True, text=True)
        r = run("start")
        self.assertEqual(r.returncode, 0, r.stderr)
        g = t / "cfg/usb_gadget/eidolon"
        self.assertEqual((g / "UDC").read_text().strip(), "a600000.usb")
        self.assertEqual((g / "idProduct").read_text().strip(), "0x0104")
        self.assertTrue((g / "configs/c.1/ncm.usb0").is_symlink())
        self.assertTrue((g / "configs/c.1/acm.GS0").is_symlink())
        self.assertIn("already bound", run("start").stdout)
        self.assertEqual(run("stop").returncode, 0)
        self.assertFalse((g / "configs/c.1/ncm.usb0").exists())

    def test_gadget_without_controller_fails(self):
        (self.t / "cfg/usb_gadget").mkdir(parents=True)
        (self.t / "udc").mkdir()
        env = dict(os.environ, EIDOLON_CONFIGFS=str(self.t / "cfg"), EIDOLON_UDC_DIR=str(self.t / "udc"),
                   EIDOLON_UDC_WAIT="0")
        r = subprocess.run(["sh", str(self.PKG / "eidolon-usb-gadget"), "start"], env=env,
                           capture_output=True, text=True)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no USB device controller", r.stderr)

    def _key_env(self, with_key=True):
        t = self.t
        (t / "proc").mkdir()
        (t / "proc/bootconfig").write_text('androidboot.slot_suffix = "_a"\n')
        (t / "proc/cmdline").write_text("")
        d = t / "sys/class/block/sda7"
        d.mkdir(parents=True)
        (d / "uevent").write_text("DEVNAME=sda7\nPARTNAME=super\n")
        self.fake("eidolon-lp", 'echo "lp $*" >> {log}\necho "0 8 linear $2 2048"')
        self.fake("dmsetup", 'echo "dmsetup $*" >> {log}\n[ "$1" = create ] && cat > /dev/null; exit 0')
        key = "mkdir -p \"$last/ssh\"; echo 'ssh-ed25519 AAAA test' > \"$last/ssh/authorized_keys\"" \
            if with_key else ":"
        self.fake("mount", 'echo "mount $*" >> {log}\nfor a; do last="$a"; done\n' + key.replace("{", "{{").replace("}", "}}"))
        self.fake("umount", 'echo "umount $*" >> {log}')
        return dict(os.environ, EIDOLON_LP=str(t / "eidolon-lp"), EIDOLON_DMSETUP=str(t / "dmsetup"),
                    EIDOLON_MOUNT=str(t / "mount"), EIDOLON_UMOUNT=str(t / "umount"), EIDOLON_SYSFS=str(t / "sys"),
                    EIDOLON_PROC=str(t / "proc"), EIDOLON_DEV="/dev", EIDOLON_ROOT_HOME=str(t / "root"),
                    EIDOLON_DEBUG_MNT=str(t / "mnt"))

    def test_debug_key_installed_read_only_and_released(self):
        env = self._key_env()
        r = subprocess.run(["sh", str(self.PKG / "eidolon-debug-key")], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        keys = self.t / "root/.ssh/authorized_keys"
        self.assertIn("ssh-ed25519", keys.read_text())
        self.assertEqual(keys.stat().st_mode & 0o777, 0o600)
        log = self.log.read_text()
        self.assertIn("lp table /dev/sda7 0 eidolon_extra_a", log)
        self.assertIn("dmsetup create --readonly eidolon-debug-extra", log)
        self.assertIn("mount -o ro,nodev,nosuid,noexec", log)
        self.assertIn("dmsetup remove eidolon-debug-extra", log)

    def test_debug_key_keeps_existing_keys(self):
        env = self._key_env()
        (self.t / "root/.ssh").mkdir(parents=True)
        (self.t / "root/.ssh/authorized_keys").write_text("mine\n")
        r = subprocess.run(["sh", str(self.PKG / "eidolon-debug-key")], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.t / "root/.ssh/authorized_keys").read_text(), "mine\n")
        self.assertFalse(self.log.exists())

    def test_debug_key_absent_in_package(self):
        env = self._key_env(with_key=False)
        r = subprocess.run(["sh", str(self.PKG / "eidolon-debug-key")], env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("carries no SSH key", r.stdout)
        self.assertFalse((self.t / "root/.ssh/authorized_keys").exists())


class AndroidMiniTests(unittest.TestCase):
    """The small Android (init second stage with our init.rc), statically."""
    PKG = ROOT / "packages/eidolon-android"

    def test_script(self):
        s = (self.PKG / "eidolon-android-mini").read_text()
        subprocess.run(["sh", "-n", str(self.PKG / "eidolon-android-mini")], check=True)
        self.assertTrue(os.access(self.PKG / "eidolon-android-mini", os.X_OK))
        # Second stage only: first stage would mount the phone's partitions
        # and load an SELinux policy into the shared kernel.
        self.assertIn("/system/bin/init second_stage", s)
        self.assertNotIn("selinux_setup", s)
        self.assertIn("unshare -m $ns --propagation private", s)
        self.assertIn('ns="-p -f"; [ "$PIDNS" != 0 ] || ns=""', s)
        self.assertIn('androidboot.init_rc = \\"/mnt/eidolon/init.rc\\"'.replace('\\"', '"'), s)
        # init starts with no selinuxfs (its property checks would fail).
        self.assertIn('mount -t tmpfs -o ro noselinux "$N/sys/fs/selinux"', s)
        # Android 15+ init binds /bootstrap-apex over /apex; the read-only
        # Lineage root has no such dir, so / is our tmpfs.
        self.assertIn('losetup -f --show -r', s)
        # A crash of the ADSP is a kernel panic until recovery is on.
        self.assertRegex(s, r"open_nodes\n    recover_dsps\n")
        self.assertIn('-w "$r" ] && [ "$(cat "$r")" != enabled ] && echo enabled > "$r"',
                      (ROOT / "scripts/arch/eidolon-coproc.sh").read_text())
        # init labels its property files and ends if it cannot; the stock
        # kernel's tmpfs has no xattrs, so they are on an ext4 image in RAM.
        self.assertIn('mount -t ext4 -o nosuid,nodev,noatime "$LIVE$PROPS_DEV" "$N/dev/__properties__"', s)
        self.assertEqual(s.count('"$BOOTCONFIG" "$PIDNS" "$PROPS_DEV"'), 2)
        # Services need a seclabel: with no selinuxfs init cannot compute one.
        self.assertIn('sed -e "/^service /a seclabel $LABEL"', s)
        self.assertIn("critical/d", s)
        # What the vendor needs is the profile's, not this script's.
        for fact in ("kgsl", "fastrpc", "qti", "1080x2400", "vendor.gralloc"):
            self.assertNotIn(fact, s)
        # Nothing is given time and hoped for: what is waited for is named.
        self.assertNotRegex(s, r"^ *sleep [1-9]")
        # The vendor audio HAL finds its configs by sku; our boot passes none.
        self.assertIn('echo "androidboot.product.vendor.sku = \\"$sku\\""', s)
        # binderfs makes its devices root-only; Android's init.rc opens them.
        self.assertIn('chmod 0666 "$N/dev/binderfs/$b"', s)
        self.assertIn('mount -t binder binder "$N/dev/binderfs"', s)
        # The window side runs as the desktop user, outside root-only /run/eidolon.
        self.assertIn("chmod 1777 /run/eidolon-android-sock", s)
        self.assertIn('mount --bind "$LIVE/run/eidolon-android-sock" "$N/mnt/eidolon/sock"', s)
        self.assertIn("perform_apex_config", s)
        # init setns()es back into its bootstrap namespace, which resets its
        # root to that namespace's own root (mnt_ns->root). Start the namespace
        # at PID 1's root, then move $N onto /: chroot alone leaves the
        # namespace root at the old root (no /bootstrap-apex).
        self.assertIn('chroot /proc/1/root /usr/bin/unshare -m $ns', s)
        self.assertIn('/bin/busybox unshare -m $ns --propagation private', s)
        self.assertRegex(s, r'cd "\$N"\nstat .*\nmount --move \. /\n')
        self.assertIn('exec chroot . /system/bin/init second_stage', s)
        self.assertNotRegex(s, r"mkfs|\bdd\b|-o rw")

    def test_init_rc(self):
        rc = (self.PKG / "init.eidolon.rc").read_text()
        for imp in ("servicemanager.rc", "android.system.suspend-service.rc", "audioserver.rc", "surfaceflinger.rc",
                    "/mnt/eidolon/rc/eidolon-steps.rc"):
            self.assertIn(imp, rc)
        self.assertNotRegex(rc, r"/vendor/etc/init|qti|1080x2400")
        self.assertIn("setprop ro.cold_boot_done true", rc)
        self.assertIn("setprop sys.use_memfd true", rc)
        self.assertIn("symlink /odm/lib/rfsa/adsp /data/vendor/audio_dsp/adsp", rc)
        av = self.PKG / "eidolon-audio-volume"
        subprocess.run(["sh", "-n", str(av)], check=True)
        self.assertTrue(os.access(av, os.X_OK))
        self.assertIn("service call media.audio_policy 19 i32 3 i32 0 i32 15", av.read_text())
        self.assertIn("service call media.audio_policy 20 i32 3 i32 1 i32 16 i32 140 i32 0 i32 0 i32 12 i32 0",
                      av.read_text())
        # By number only where the numbers were checked, and only as the way out.
        self.assertLess(av.read_text().index("eidolon-audio-init"), av.read_text().index("service call"))
        self.assertIn("36|37) ;;", av.read_text())
        # Services get the real selinuxfs, with no way to load a policy.
        self.assertIn("mount selinuxfs selinuxfs /sys/fs/selinux", rc)
        self.assertIn("/sys/fs/selinux/deny_unknown bind", rc)
        for f in ("load", "enforce", "disable", "checkreqprot"):
            self.assertIn("mount none none /sys/fs/selinux/%s remount bind ro" % f, rc)
        # apex.rc (written at start) mounts the APEXes in init's own
        # namespace; it is imported first so its early-init runs before
        # any service's.
        self.assertIn("enter_default_mount_ns", rc)
        self.assertNotIn("perform_apex_config", rc)
        self.assertTrue(rc.index("import /mnt/eidolon/apex.rc") < rc.index("import /system/etc/init/logd.rc"))
        for never in ("zygote", "ueventd", "class_start"):
            self.assertNotIn(never, rc)
        p = (self.PKG / "PKGBUILD").read_text()
        self.assertIn('install -Dm644 init.eidolon.rc "$pkgdir/usr/lib/eidolon/android/init.eidolon.rc"', p)
        self.assertIn('install -Dm755 eidolon-audio-volume "$pkgdir/usr/lib/eidolon/android/eidolon-audio-volume"', p)

    def lib(self, code, env):
        """Runs shell code with eidolon-android-mini's functions, without its last lines (the command)."""
        s = (self.PKG / "eidolon-android-mini").read_text()
        s = s[:s.rindex('case "${1:-}" in')]
        return subprocess.run(["sh", "-c", s + code], env=dict(os.environ, **env), capture_output=True, text=True)

    def test_freeze_sleeps_android_and_thaw_wakes_it(self):
        with tempfile.TemporaryDirectory() as d:
            code = """
W="$EIDOLON_ANDROID_CGROUP"
running() { true; }
prop() { echo 1; }
inside() { echo "$*" >&2; }
g="$CG/system/uid_0/pid_1"; mkdir -p "$g" "$CG/proc/1"; echo 1 > "$g/cgroup.procs"; printf 'system_server\\0' > "$CG/proc/1/cmdline"
export EIDOLON_ANDROID_PROC="$CG/proc"
freeze; cat "$g/cgroup.freeze"; thaw; cat "$g/cgroup.freeze"
freeze; thaw
awake_lock -s; ( exec 9>&-; freeze )   # held by this shell: not now
"""
            r = self.lib(code, {"EIDOLON_ANDROID_CGROUP": d, "EIDOLON_ANDROID_WATCHDOG_WAIT": "0",
                                "EIDOLON_ANDROID_SLEEP_WAIT": "0"})
            self.assertEqual(r.stdout.split(), ["1", "0"], r.stderr)
            self.assertEqual(r.stderr.count("watchdog_timeout_millis"), 1, "put off once")
            self.assertIn("in use", r.stderr)

    def test_screen_on_wakes_the_app_displays_too(self):
        with tempfile.TemporaryDirectory() as d:
            code = """
running() { true; }
prop() { echo 1; }
inside() { case "$*" in *"dumpsys display"*) echo 'DisplayInfo{"eidolon 2", displayId 10, x}' ;; *) echo "$*" >&2 ;; esac; }
screen off; screen on
"""
            r = self.lib(code, {"EIDOLON_ANDROID_CGROUP": d})
            keys = [line.split("cmd input ")[1] for line in r.stderr.splitlines() if "cmd input " in line]
            self.assertEqual(keys, ["keyevent KEYCODE_SLEEP", "keyevent KEYCODE_WAKEUP", "-d 10 keyevent KEYCODE_WAKEUP"], r.stderr)

    def test_drivers_start_by_themselves_and_apps_do_not(self):
        def steps(unit):
            return [line.split()[-1] for line in unit.splitlines() if line.startswith("ExecStart=")]

        hal, apps = ((self.PKG / f"eidolon-android-{n}.service").read_text() for n in ("mini", "apps"))
        self.assertIn("Conflicts=eidolon-android.service", hal)
        self.assertEqual(steps(hal), ["start"])
        self.assertEqual(steps(apps), ["graphics", "keys", "framework"])
        self.assertIn("BindsTo=eidolon-android-mini.service\nAfter=eidolon-android-mini.service\n", apps)
        # systemd follows Android's init by the file that start writes.
        self.assertIn("PIDFile=/run/eidolon/android/mini/main.pid", hal)
        self.assertIn('> "$W/main.pid"', (self.PKG / "eidolon-android-mini").read_text())
        package = (self.PKG / "PKGBUILD").read_text()
        self.assertIn("ln -s ../eidolon-android-mini.service", package)
        self.assertNotIn("ln -s ../eidolon-android-apps.service", package)
        # Android's network: netd in a network of its own, zygote in the same one
        mini = (ROOT / "packages/eidolon-android/eidolon-android-mini").read_text()
        self.assertIn("unshare -n /system/bin/netd", mini)
        self.assertIn('nsenter -t "$netd" -n -- /system/bin/app_process64', mini)
        self.assertIn("netd=*|dnsresolver=*", mini)
        self.assertIn("libeidolon-netd.so", package)
        # the menu has the image's apps although the apps level has not run
        seeds = sorted((ROOT / "packages/eidolon-android").glob("eidolon-android-*.desktop"))
        self.assertTrue(seeds)
        for seed in seeds:
            app = seed.stem.removeprefix("eidolon-android-")
            self.assertIn(f"Exec=eidolon-android-app {app}\n", seed.read_text())
            self.assertIn(f"Icon=/usr/share/eidolon/android-apps/{app}.png\n", seed.read_text())
            self.assertTrue(seed.with_name(f"{app}.png").is_file())
            self.assertIn(f"{seed.name} {app}.png", package)

    def test_trim_list_stays_inside_android(self):
        lines = [x for x in (self.PKG / "trim.list").read_text().splitlines() if x and not x.startswith("#")]
        self.assertTrue(lines)
        for x in lines:   # the images script removes these: never outside its folders
            self.assertRegex(x, r"^(system|system_ext|product|vendor|odm)/[A-Za-z0-9_./*-]+$")
            self.assertNotIn("..", x)
            self.assertGreaterEqual(len(x.split("/")), 3, x)

    def android_root(self, t):
        """A stand-in for the mounted Android root and the package's folders."""
        r = t / "android/rootfs"
        for f, body in {
            "system/etc/init/logd.rc": "service logd /system/bin/logd\n    critical\n",
            "system/etc/init/servicemanager.rc": "service servicemanager /system/bin/servicemanager\n",
            "system/etc/init/audioserver.rc": "service audioserver /system/bin/audioserver\n",
            "system/etc/init/surfaceflinger.rc": "service surfaceflinger /system/bin/surfaceflinger\n",
            "vendor/etc/init/vndservicemanager.rc": "service vndservicemanager /vendor/bin/vndservicemanager\n",
            "vendor/etc/init/vendor.qti.hardware.display.allocator-service.rc":
                "service vendor.qti.hardware.display.allocator /vendor/bin/hw/allocator\n",
        }.items():
            (r / f).parent.mkdir(parents=True, exist_ok=True)
            (r / f).write_text(body)
        prof = t / "profiles"
        prof.mkdir()
        for c in self.PKG.glob("profile-*.conf"):
            shutil.copy(c, prof / c.name[len("profile-"):])
        (t / "android/mini").mkdir(parents=True)
        return {"EIDOLON_ANDROID_BASE": str(t / "android"), "EIDOLON_ANDROID_PROFILES": str(prof),
                "EIDOLON_ANDROID_RC": str(self.PKG / "init.eidolon.rc"), "EIDOLON_ANDROID_CONF": str(t / "android.conf")}

    def test_a_check_names_each_service_and_leaves_sound_for_last(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            env = self.android_root(t)
            (t / "android/rootfs/vendor/etc/init/vndservicemanager.rc").write_text(
                "service vndservicemanager /vendor/bin/vndservicemanager\n\non early-init\n    start vndservicemanager\n")
            r = self.lib("profile; rc_files\n", dict(env, EIDOLON_ANDROID_PAUSE="2", EIDOLON_ANDROID_HOLD="1"))
            self.assertEqual(r.returncode, 0, r.stderr)
            steps = (t / "android/mini/rc/eidolon-steps.rc").read_text()
            order = ["2 --next logd\n    start logd", "60 boot\n", "on property:eidolon.services=1",
                     "2 --next vendor.audio-hal-aidl\n    start vendor.audio-hal-aidl", "60 held\n",
                     "on property:eidolon.graphics=1", "2 --next surfaceflinger\n    start surfaceflinger"]
            at = [steps.index(o) for o in order]
            self.assertEqual(at, sorted(at), steps)
            # Every service is named before it starts, also by the vendor's own files.
            lines = steps.splitlines() + (t / "android/mini/rc/vndservicemanager.rc").read_text().splitlines()
            for before, line in zip(lines, lines[1:]):
                if line.startswith("    start "):
                    self.assertTrue(before.endswith("--next " + line.split()[1]), line)
            self.assertIn("on property:eidolon.services=1", lines[-3:][0])
            self.assertNotIn("on early-init", "\n".join(lines[-3:]))

    def test_stop_takes_off_every_loop_device(self):
        s = (self.PKG / "eidolon-android-mini").read_text()
        # What runs inside must not leave a loop device over a file of the
        # container's /data: that kept all of /data in RAM after stop. The
        # APEX ones go with their mounts (losetup -d while mounted).
        inside = s[s.index('apex-active.sh" <<'):]
        inside = inside[:inside.index("\nEND\n")]
        self.assertEqual(inside.count('losetup -r -o'), 1)
        self.assertEqual(len(re.findall(r'^\s*losetup ', inside, re.M)), 2)
        self.assertIn('losetup -d "$dev"', inside)
        # Android's block device nodes are not made in the shared /dev.
        self.assertIn('mount -t tmpfs -o mode=0755 block "$N/dev/block"\n', s)
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            env = self.android_root(t)
            (t / "android/mini").mkdir(parents=True, exist_ok=True)
            fake = ('losetup() { case "$1" in -d) echo "detached $2" ;; *) echo "$3" >&3; echo /dev/loop0 ;; esac; }\n'
                    'inside() { case "$3" in "[ -e"*) return "$THERE" ;; esac; echo "node $5 $6:$7"; }\n'
                    'prop() { echo "$FRP"; }\ncat() { case "$1" in /sys/block/loop0/dev) echo 7:0 ;; *) command cat "$@" ;; esac; }\n')
            made = self.lib(fake + "exec 3>&1\nfrp; echo rc=$?; cat \"$W/loops\"\n",
                            dict(env, FRP="/dev/block/by-name/frp", THERE="1"))
            self.assertIn("frp.img", made.stdout, made.stderr)
            self.assertIn("node /dev/block/by-name/frp 7:0\nrc=0\n/dev/loop0\n", made.stdout)
            gone = self.lib("losetup() { echo \"$1 $2\"; }\ndetach\n", env)
            self.assertEqual(gone.stdout, "-d /dev/loop0\n", gone.stderr)
            # Nothing named, or the node is there already: nothing is made.
            for more in (dict(FRP="", THERE="1"), dict(FRP="/dev/block/by-name/frp", THERE="0")):
                r = self.lib(fake + "exec 3>&1\nfrp; echo rc=$?\n", dict(env, **more))
                self.assertEqual(r.stdout, "rc=0\n", r.stderr)
            self.assertFalse((t / "android/mini/loops").exists())

    def test_a_crash_of_a_dsp_is_not_one_of_the_phone(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            for n in ("remoteproc0", "remoteproc1"):
                (t / n).mkdir()
                (t / n / "recovery").write_text("disabled\n")
            r = self.lib("recover_dsps\n", dict(EIDOLON_ANDROID_RPROC=str(t)))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual({(t / n / "recovery").read_text() for n in ("remoteproc0", "remoteproc1")}, {"enabled\n"})

    def test_the_check_brings_the_kernel_log_to_the_pc(self):
        s = (ROOT / "scripts/host/eidolon-android-try.sh").read_text()
        subprocess.run(["bash", "-n", str(ROOT / "scripts/host/eidolon-android-try.sh")], check=True)
        # The logs come first, then recovery for the DSPs, then anything that starts or stops Android.
        main = s[s.index('"${SSH[@]}" true || die'):]
        self.assertLess(main.index("    watch\n"), main.index("eidolon-android-mini stop"))
        self.assertIn("stream kernel 'while cat /dev/kmsg; echo;", s)
        order = ["step container", "step graphics", "step window", "step keys", "step sound"]
        at = [s.index(o) for o in order]
        self.assertEqual(at, sorted(at))
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "kernel").write_text("6,1,1000000,-;old\n6,2,2000000,-;eidolon: check X\n\n"
                                            "6,2,2000000,-;eidolon: check X\n3,3,2500000,-;oops\n SUBSYSTEM=x\n")
            f = s[s.index("kernel_log() {"):s.index("\njoin() {")]
            r = subprocess.run(["bash", "-c", f"STAMP=X PARTS={temp}\n{f}\nkernel_log"], capture_output=True, text=True)
            self.assertEqual(r.stdout, "[    2.000000] <6> eidolon: check X\n[    2.500000] <3> oops\n", r.stderr)

    def test_steps_come_from_the_profile_in_one_order(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            env = self.android_root(t)
            r = self.lib("profile; rc_files\n", env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("profile qcom", r.stdout)
            steps = (t / "android/mini/rc/eidolon-steps.rc").read_text()
            order = ["start logd", "start servicemanager", "start vndservicemanager", "60 servicemanager manager",
                     "start eidolon_binder_stub", "60 stubs activity sensor_privacy", "start vendor.audio-hal-aidl",
                     "start audioserver", "60 services media.audio_flinger media.audio_policy",
                     "60 --run audio_volume", "60 boot\n", "on property:eidolon.graphics=1",
                     "setprop vendor.gralloc.disable_ubwc 1", "start vendor.qti.hardware.display.allocator",
                     "--stride 1080x2400@420", "start eidolon_composer", "60 composer ", "start surfaceflinger",
                     "60 graphics SurfaceFlinger", "on property:eidolon.keys=1", "start eidolon_keymint",
                     "60 keymint android.hardware.security.keymint.IKeyMintDevice/default", "start keystore2",
                     "60 keys android.system.keystore2.IKeystoreService/default"]
            at = [steps.index(o) for o in order]
            self.assertEqual(at, sorted(at), steps)
            rc = (t / "android/mini/init.rc").read_text()
            self.assertIn("service eidolon_composer /data/local/tmp/eidolon-composer 1080x2400@420\n", rc)
            self.assertIn("eidolon-binder-stub activity=android.app.IActivityManager sensor_privacy="
                          "android.hardware.ISensorPrivacyManager "
                      "vendor.oplus.hardware.touch.IOplusTouch/default=vendor.oplus.hardware.touch.IOplusTouch "
                      "vold=android.os.IVold netd=android.net.INetd dnsresolver=android.net.IDnsResolver "
                      "android.service.gatekeeper.IGateKeeperService=android.service.gatekeeper.IGateKeeperService\n", rc)
            self.assertIn("import /mnt/eidolon/rc/vndservicemanager.rc", rc)
            self.assertNotIn("critical", (t / "android/mini/rc/logd.rc").read_text())
            # The same again gives the same files.
            before = {p.name: p.read_bytes() for p in (t / "android/mini/rc").iterdir()}
            self.assertEqual(self.lib("profile; rc_files\n", env).returncode, 0)
            self.assertEqual({p.name: p.read_bytes() for p in (t / "android/mini/rc").iterdir()}, before)

    def test_no_way_to_the_tee_in_the_hal_manifests(self):
        def hals(f):
            return [h.find("name").text for h in ElementTree.parse(f).getroot().iter("hal")]

        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            env = self.android_root(t)
            v = t / "android/rootfs/vendor/etc/vintf"
            (v / "manifest").mkdir(parents=True)
            (t / "android/rootfs/odm/etc/vintf").mkdir(parents=True)
            hal = "    <hal format=\"aidl\">\n        <name>%s</name>\n        <fqname>IX/default</fqname>\n    </hal>\n"
            tee = ["android.hardware.security.keymint", "android.hardware.security.sharedsecret",
                   "android.hardware.keymaster", "android.hardware.gatekeeper", "android.hardware.weaver"]
            kept = ["android.hardware.audio.core", "vendor.qti.hardware.agm", "android.hardware.securityx"]
            head = "<!--\n  a comment\n-->\n<manifest version=\"1.0\" type=\"device\">\n"
            (v / "manifest.xml").write_text(head + "".join(hal % n for n in (tee[0], kept[0], tee[2], tee[3], kept[1]))
                                            + "</manifest>\n")
            (v / "manifest/tee.xml").write_text(head + hal % tee[1] + "</manifest>\n")
            one = "<manifest version=\"1.0\" type=\"device\">" + "".join(
                f"<hal format=\"aidl\"><name>{n}</name></hal>" for n in (tee[4], kept[2])) + "</manifest>"
            (t / "android/rootfs/odm/etc/vintf/manifest.xml").write_text(one)
            r = self.lib("vintf\n", env)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = t / "android/mini/vintf"
            self.assertEqual(hals(out / "vendor/manifest.xml"), kept[:2])
            self.assertEqual(hals(out / "vendor/manifest/tee.xml"), [])
            self.assertEqual(hals(out / "odm/manifest.xml"), kept[2:])
            # Our KeyMint is the only one.
            self.assertEqual(set(hals(out / "vendor/manifest/eidolon-keymint.xml")),
                             {"android.hardware.security.keymint", "android.hardware.security.secureclock",
                              "android.hardware.security.sharedsecret"})
        s = (self.PKG / "eidolon-android-mini").read_text()
        self.assertIn('mount --bind "$W/vintf/$p" "$N/$p/etc/vintf"', s)

    def test_an_apex_goes_by_its_modules_name(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            env = self.android_root(t)
            for folder, name in (("com.android.vndk.current", b"com.android.vndk.v33"), ("com.android.art", b"bad name")):
                d = t / "android/rootfs/system/apex" / folder
                d.mkdir(parents=True)
                (d / "apex_manifest.pb").write_bytes(b"\n" + bytes([len(name)]) + name + b"\x10\x01")
            r = self.lib("apexes\n", env)
            self.assertEqual([l.split("\t")[0] for l in r.stdout.splitlines()],
                             ["com.android.art", "com.android.vndk.v33"], r.stderr)

    @unittest.skipUnless(shutil.which("bsdtar"), "apexes() unpacks with bsdtar")
    def test_a_product_apex_is_found_too(self):   # Google's Play services are one
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            env = self.android_root(t)
            d = t / "android/rootfs/product/apex"
            d.mkdir(parents=True)
            with zipfile.ZipFile(d / "gms.apex", "w") as z:
                z.writestr("apex_manifest.pb", b"\n\x0ecom.google.gms\x10\x01")
                z.writestr("apex_payload.img", b"image")
            r = self.lib("apexes\n", env)
            name, file, path, part = r.stdout.strip().split("\t")
            self.assertEqual((name, path, part), ("com.google.gms", "/product/apex/gms.apex", "PRODUCT"), r.stderr)
            self.assertEqual(file, str(d / "gms.apex"))   # mounted out of itself, no copy in RAM

    @unittest.skipUnless(shutil.which("bsdtar"), "apexes() unpacks with bsdtar")
    def test_an_apex_is_in_ram_once_at_most(self):
        image = bytes(range(256)) * 64
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            env = self.android_root(t)
            d = t / "android/rootfs/system/apex"
            d.mkdir(parents=True, exist_ok=True)
            inner = io.BytesIO()
            with zipfile.ZipFile(inner, "w") as z:
                z.writestr("apex_manifest.pb", b"\n\x03art\x10\x01", zipfile.ZIP_DEFLATED)
                info = zipfile.ZipInfo("apex_payload.img")
                info.extra = b"\x35\xd9\x05\x00\x00\x10\x00\x00\x00"   # zipalign's padding
                z.writestr(info, image)
            with zipfile.ZipFile(d / "x.capex", "w", zipfile.ZIP_DEFLATED) as z:
                z.writestr("apex_manifest.pb", b"\n\x03art\x10\x01")
                z.writestr("original_apex", inner.getvalue())
            old = t / "android/mini/apex/x.img"
            old.parent.mkdir(parents=True, exist_ok=True)
            old.touch()
            r = self.lib('apexes\napex_payload "$W/apex/x.apex"\napex_payload "$R/system/apex/x.capex" || echo none\n', env)
            line, at, none = r.stdout.splitlines()
            unpacked = t / "android/mini/apex/x.apex"
            self.assertEqual(line.split("\t"), ["art", str(unpacked), "/system/apex/x.capex", "SYSTEM"], r.stderr)
            self.assertEqual(unpacked.read_bytes(), inner.getvalue())
            self.assertFalse(old.exists())
            offset, size = map(int, at.split())
            self.assertEqual(unpacked.read_bytes()[offset:offset + size], image)
            self.assertEqual(none, "none")
        s = (self.PKG / "eidolon-android-mini").read_text()
        self.assertNotIn("unzip -p", s)   # Android takes the copy that start made
        self.assertIn("mount -o bind /mnt/eidolon/apex /data/apex/eidolon", s)

    def test_the_machines_own_settings_win(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            env = self.android_root(t)
            (t / "android.conf").write_text('SCREEN="1440x3168@560"\n')
            r = self.lib('profile; echo "$PROFILE $SCREEN"\n', env)
            self.assertEqual(r.stdout.splitlines()[-1], "qcom 1440x3168@560")
            (t / "android.conf").write_text('SCREEN="big"\n')
            self.assertNotEqual(self.lib("profile\n", env).returncode, 0)
            (t / "android.conf").write_text("PROFILE=nothing\n")
            r = self.lib("profile\n", env)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("nothing.conf", r.stderr)

    def test_device_nodes_get_their_modes_back(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            env = self.android_root(t)
            node = t / "node"
            node.write_text("")
            node.chmod(0o640)
            r = self.lib('NODES="%s/no*"; open_nodes; stat -c %%a "%s"; close_nodes; stat -c %%a "%s"\n'
                         % (t, node, node), env)
            self.assertEqual(r.stdout.split(), ["666", "640"], r.stderr)

    def test_a_dead_or_reused_pid_is_not_running(self):
        with tempfile.TemporaryDirectory() as temp:
            env = self.android_root(Path(temp))
            r = self.lib('sleep 5 & p=$!; echo "$p $(born "$p")" > "$W/pid"; running && echo alive\n'
                         'kill -9 "$p"; sleep 0.2; running || echo gone\n'   # a zombie of this shell
                         'echo "$$ 1" > "$W/pid"; running || echo other\n', env)
            self.assertEqual(r.stdout.split(), ["alive", "gone", "other"], r.stderr)

    def test_android_cannot_reboot_or_crash_the_phone(self):
        s = (self.PKG / "eidolon-android-mini").read_text()
        start = s[s.index("\nstart() {"):s.index("\nkill_rest() {")]
        # Both ways in go through setpriv; init then ends instead of rebooting.
        self.assertEqual(start.count("setsid "), 2)
        self.assertEqual(start.count("setsid setpriv --bounding-set=-sys_boot,-sys_time chroot /proc/1/root"), 2)
        self.assertIn('mount --bind "$LIVE/dev/null" "$N/proc/sysrq-trigger"', start)
        self.assertLess(start.index("sysrq-trigger\"; fi"), start.index("exec chroot"))

    def test_a_kernel_without_pid_namespaces(self):
        with tempfile.TemporaryDirectory() as temp:
            env = self.android_root(Path(temp))
            # There init has the PID that start wrote down; no nsenter -p, which would fail.
            r = self.lib('nsenter() { echo "$@"; }\nsleep 5 & p=$!; echo "$p $(born "$p")" > "$W/pid"\n'
                         'echo 0 > "$W/pidns"; [ "$(initpid)" = "$p" ] && echo same; inside true; kill $p\n', env)
            self.assertRegex(r.stdout, r"^same\n-t \d+ -m -r true\n$", r.stderr)
            r = self.lib('echo "$PIDNS"\n', dict(env, EIDOLON_ANDROID_PIDNS="0"))
            self.assertEqual(r.stdout, "0\n", r.stderr)

    @unittest.skipUnless(os.geteuid() == 0, "needs chroot")
    def test_stop_ends_what_outlived_init(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            env = self.android_root(t)
            r = self.lib('mkdir "$W/root"; mount -t tmpfs x "$W/root" 2>/dev/null || { echo skip; exit 0; }\n'
                         'for d in bin lib lib64 usr; do [ -e /$d ] && mkdir -p "$W/root/$d" && mount --bind /$d "$W/root/$d"; done\n'
                         'stat -c %d:%i "$W/root" > "$W/rootid"\n'
                         'sleep 30 & other=$!\nchroot "$W/root" /bin/sleep 30 & in=$!\nsleep 0.5; kill_rest; sleep 0.2\n'
                         '[ -z "$(born $in)" ] && echo ended; [ -n "$(born $other)" ] && echo untouched; kill $other\n'
                         '[ -e "$W/rootid" ] || echo forgotten\n'
                         # Never the root that everything here runs in.
                         'stat -Lc %d:%i /proc/self/root > "$W/rootid"; kill_rest; echo alive\n'
                         'umount -R "$W/root"\n', env)
            if "skip" not in r.stdout:
                self.assertEqual(r.stdout.split(), ["ended", "untouched", "forgotten", "alive"], r.stderr)

    def run_wait(self, t, *args, found=""):
        """eidolon-wait with stand-ins for Android's getprop, setprop, service and log."""
        b = t / "bin"
        if not b.exists():
            b.mkdir()
            (t / "props").mkdir()
            for n, body in {
                "getprop": f'cat "{t}/props/$1" 2>/dev/null; exit 0',
                "setprop": f'printf %s "$2" > "{t}/props/$1"',
                "service": 'case " $FOUND " in *" $2 "*) echo "Service $2: found" ;; *) echo "Service $2: not found" ;; esac',
                "log": "exit 0",
            }.items():
                (b / n).write_text("#!/bin/sh\n" + body + "\n")
                (b / n).chmod(0o755)
        s = (self.PKG / "eidolon-wait").read_text()
        self.assertIn("\nPATH=/system/bin\n", s)
        s = s.replace("\nPATH=/system/bin\n", f"\nPATH={b}:$PATH\n")
        r = subprocess.run(["sh", "-c", s, "eidolon-wait", *args], env=dict(os.environ, FOUND=found),
                           capture_output=True, text=True)
        return r.returncode, {p.name: p.read_text() for p in (t / "props").iterdir()}

    def test_a_step_waits_then_reports(self):
        with tempfile.TemporaryDirectory() as temp:
            t = Path(temp)
            self.assertEqual(self.run_wait(t, "1", "one", "a", "b", found="a b")[0], 0)
            rc, props = self.run_wait(t, "1", "--run", "two", "sh", "-c", "echo no sound; exit 1")
            self.assertEqual((rc, props["eidolon.warning"]), (0, "two: no sound"))
            rc, props = self.run_wait(t, "1", "three", "a", "gone", found="a")
            self.assertEqual(rc, 1)
            self.assertEqual(props["eidolon.failed"], "step three: no gone in 1s")
            self.assertEqual(props["eidolon.steps"], "one")
            self.assertEqual(props["eidolon.one.ready"], "1")
            self.assertNotIn("eidolon.three.ready", props)
            # Nothing after a failed step counts as done.
            rc, props = self.run_wait(t, "1", "boot")
            self.assertEqual(rc, 1)
            self.assertNotIn("eidolon.boot.ready", props)

    def test_a_touch_server_of_an_old_display_is_replaced(self) -> None:
        s = (ROOT / "packages/eidolon-android/eidolon-android-mini").read_text()
        body = s[s.index("input_server() {"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("scid=0000000$1 display_id=$2 ", body)
        self.assertLess(body.index("display_id=$2 "), body.index("pkill -f"))

    def test_checksums_of_the_sources(self):
        r = subprocess.run([sys.executable, str(ROOT / "tools/pkg-sums.py"), "--check"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
