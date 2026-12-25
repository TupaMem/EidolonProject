"""Android as services of Arch: its two levels, sound and Bluetooth (docs/ANDROID_APPS.md, SOUND.md, BLUETOOTH.md)."""
import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packages/eidolon-android"


class LevelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        self.w = self.t / "android/mini"
        r = self.t / "android/rootfs"
        alloc = "vendor/etc/init/vendor.qti.hardware.display.allocator-service.rc"
        for f, name in {alloc: "vendor.qti.hardware.display.allocator",
                        "vendor/etc/init/android.hardware.bluetooth@aidl-service-qti.rc": "vendor.bluetooth-aidl-qti",
                        "vendor/etc/init/android.hardware.thermal-service.qti.rc": "vendor.thermal-hal",
                        "vendor/etc/init/vendor.sensors.sscrpcd.rc": "vendor.sensors"}.items():
            (r / f).parent.mkdir(parents=True, exist_ok=True)
            (r / f).write_text(f"service {name} /vendor/bin/x\n")
        (self.t / "profiles").mkdir()
        shutil.copy(PKG / "profile-qcom.conf", self.t / "profiles/qcom.conf")
        self.w.mkdir(parents=True)

    def lib(self, code, conf="", **env):
        (self.t / "android.conf").write_text(conf)
        s = (PKG / "eidolon-android-mini").read_text()
        s = s[:s.rindex("by_hand() {")]
        return subprocess.run(["sh", "-c", s + code], capture_output=True, text=True, env=dict(
            os.environ, EIDOLON_ANDROID_BASE=str(self.t / "android"), EIDOLON_ANDROID_PROFILES=str(self.t / "profiles"),
            EIDOLON_ANDROID_RC=str(PKG / "init.eidolon.rc"), EIDOLON_ANDROID_CONF=str(self.t / "android.conf"),
            EIDOLON_ANDROID_CGROUP=str(self.t / "cg"), **env))

    def test_hals_for_arch_start_with_the_drivers(self):
        r = self.lib("profile; rc_files\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        steps = (self.w / "rc/eidolon-steps.rc").read_text()
        boot = steps[steps.index("\non boot\n"):steps.index("\non property:eidolon.graphics=1")]
        self.assertIn("    chown root bluetooth /dev/btpower\n    chmod 0660 /dev/btpower\n", boot)
        for a, b in (("chmod 0660 /dev/ttyHS0", "start vendor.bluetooth-aidl-qti"),
                     ("start vendor.thermal-hal", "start vendor.bluetooth-aidl-qti"),
                     ("start audioserver", "60 services media.audio_flinger")):
            self.assertLess(boot.index(a), boot.index(b))
        self.assertNotIn("bluetooth", boot[boot.index("60 services"):])   # sound does not wait for it
        framework = (self.w / "rc/framework.rc").read_text()
        self.assertIn("start vendor.sensors", framework)
        self.assertNotRegex(framework, "start vendor[.](bluetooth|thermal)")

    def test_a_hal_can_be_turned_off(self):
        say = 'profile > /dev/null; rc_files; echo "$KEEP_HALS"\n'
        both, one = self.lib(say), self.lib(say, conf='HALS="thermal"\n')
        self.assertIn("|android[.]hardware[.]bluetooth", both.stdout)
        self.assertNotIn("|android[.]hardware[.]bluetooth\n", one.stdout, one.stderr)
        self.assertIn("|android[.]hardware[.]thermal", one.stdout)
        self.assertNotIn("bluetooth", (self.w / "rc/eidolon-steps.rc").read_text())
        for bad in ("nothing", "a;b"):
            self.assertNotEqual(self.lib("profile\n", conf=f'HALS="{bad}"\n').returncode, 0, bad)

    def test_the_bluetooth_address_stays(self):
        one, two, other = (self.lib(f"phone_address {n}\n").stdout.strip() for n in ("bluetooth", "bluetooth", "x"))
        self.assertRegex(one, "^([0-9a-f]{2}:){5}[0-9a-f]{2}$")
        self.assertEqual((one, int(one[:2], 16) & 3), (two, 2))   # made here, for one device
        self.assertNotEqual(one, other)
        r = self.lib("profile; rc_files\n", conf="BT_ADDRESS=00:11:22:33:44:55\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("setprop ro.vendor.bt.boot.macaddr 00:11:22:33:44:55\n", (self.w / "rc/eidolon-steps.rc").read_text())

    def test_only_the_first_start_of_the_framework_sets_it_up(self):
        self.lib("profile; rc_files\n")
        rc = (self.w / "rc/framework.rc").read_text()
        once, each = rc.split("on property:eidolon.framework=1\n")[1].split("on property:eidolon.apps=1\n")
        for line in ("mount tmpfs tmpfs /metadata", "apex-active.sh", "derive_classpath"):
            self.assertIn(line, once)
            self.assertNotIn(line, each)
        self.assertNotIn("mount", each)
        self.assertTrue(once.rstrip().endswith("setprop eidolon.apps 1"))
        self.assertTrue(each.rstrip().endswith("start zygote"))
        code = ('running() { true; }; frp() { :; }; bpf_load() { :; }; inside() { shift; echo "$*"; }\n'
                'touch "$W/isolated"\nprop() { case $1 in eidolon.framework) echo "$AGAIN" ;; *) echo 1 ;; esac; }\nframework\n')
        self.assertIn("eidolon.framework 1\n", self.lib(code).stdout)
        self.assertIn("eidolon.apps 1\n", self.lib(code, AGAIN="1").stdout)
        self.assertTrue((self.w / "apps").exists())   # eidolon-power looks at it

    def test_apps_stop_leaves_the_drivers_alone(self):
        self.lib("profile; rc_files\n")
        (self.w / "apps").touch()
        r = self.lib('running() { true; }; initpid() { echo $$; }; in_container() { :; }\n'
                     'prop() { case $1 in eidolon.steps) echo "stubs services boot stride composer graphics keymint keys" ;;'
                     ' init.svc.artd) ;; *) echo running ;; esac; }\n'
                     'inside() { shift; echo "$*"; }; pkill() { :; }\napps_stop\n')
        self.assertEqual(r.returncode, 0, r.stderr)
        stopped = re.findall(r"ctl.stop (\S+)", r.stdout)
        self.assertEqual(stopped[0], "zygote")
        for s in ("vendor.sensors", "surfaceflinger", "eidolon_composer", "keystore2", "eidolon_framework_stub",
                  "vendor.qti.hardware.display.allocator"):
            self.assertIn(s, stopped)
        self.assertNotIn("artd", stopped)   # never ran
        for s in ("audioserver", "vendor.audio-hal-aidl", "vendor.bluetooth-aidl-qti", "vendor.thermal-hal", "servicemanager"):
            self.assertNotIn(s, stopped)
        self.assertLess(r.stdout.index("ctl.stop eidolon_framework_stub"), r.stdout.index("ctl.start eidolon_binder_stub"))
        self.assertIn(" sh stubs services boot\n", r.stdout)
        self.assertFalse((self.w / "apps").exists())

    @unittest.skipUnless(os.geteuid() == 0, "needs network namespaces")
    def test_apps_stop_ends_what_zygote_left(self):
        (self.w / "apps.services").write_text("zygote\n")
        r = self.lib('unshare -n true 2>/dev/null || { echo skip; exit 0; }\n'
                     'running() { true; }; prop() { :; }; inside() { :; }; pkill() { :; }\n'
                     'stat -Lc %d:%i /proc/self/root > "$W/rootid"\n'
                     'sleep 30 & hal=$!; unshare -n sleep 30 & app=$!; sleep 0.5\n'
                     'initpid() { echo "$hal"; }; in_container() { echo "$hal $app"; }\n'
                     'apps_stop > /dev/null; sleep 0.2\n'
                     '[ -z "$(born $app)" ] && echo ended; [ -n "$(born $hal)" ] && echo stays; kill $hal\n')
        if "skip" not in r.stdout:
            self.assertEqual(r.stdout.split(), ["ended", "stays"], r.stderr)


if __name__ == "__main__":
    unittest.main()
