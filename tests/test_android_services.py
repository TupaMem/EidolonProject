"""Android as services of Arch: its two levels, sound and Bluetooth (docs/ANDROID_APPS.md, SOUND.md, BLUETOOTH.md)."""
import array
import fcntl
import math
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import termios
import time
import tomllib
import unittest
from pathlib import Path
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packages/eidolon-android"


class ContainerCase(unittest.TestCase):
    """Runs eidolon-android-mini's functions on a made-up Android root."""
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
            EIDOLON_ANDROID_USERCONF=str(self.t / "etc/android-settings"),
            EIDOLON_ANDROID_CGROUP=str(self.t / "cg"), **env))


class LevelTests(ContainerCase):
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
        self.assertIn("start vendor.sensors\n", steps)   # the DSP's daemon, from boot on
        framework = (self.w / "rc/framework.rc").read_text()
        self.assertIn("start vendor.sensors-hal-multihal", framework)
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

    def test_the_adsp_restarts_once_a_boot(self):
        adsp = self.t / "rproc/remoteproc1"
        adsp.mkdir(parents=True)
        (adsp / "name").write_text("3000000.remoteproc-adsp\n")
        say = 'profile > /dev/null; restart_adsp; cat "$RPROC"/remoteproc1/state; rm "$RPROC"/remoteproc1/state; ! restart_adsp\n'
        r = self.lib(say, EIDOLON_ANDROID_RPROC=str(self.t / "rproc"), EIDOLON_ANDROID_REGISTRY_WAIT="0")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("start\n", r.stdout)
        self.assertFalse((adsp / "state").exists())   # not a second time
        (self.t / "adsp-restarted").unlink()
        self.lib("profile; ! restart_adsp\n", conf='HALS="thermal"\n', EIDOLON_ANDROID_RPROC=str(self.t / "rproc"))
        self.assertFalse((adsp / "state").exists())

    def test_the_nodes_open_again_after_udev(self):
        node = self.t / "heap"
        node.touch()
        (self.w / "modes").write_text(f"660 {node}\n")
        node.chmod(0o660)
        r = self.lib("reopen_nodes\n")
        self.assertEqual((r.returncode, node.stat().st_mode & 0o777), (0, 0o666), r.stderr)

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
        once, waits = once.split("on property:sys.cppreopt=requested\n")
        self.assertIn("setprop sys.cppreopt finished\n", waits)   # else PackageManager waits 100 s
        self.assertIn("setprop eidolon.apps 1\n", once)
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
        for s in ("vendor.sensors-hal-multihal", "surfaceflinger", "eidolon_composer", "keystore2", "eidolon_framework_stub",
                  "vendor.qti.hardware.display.allocator"):
            self.assertIn(s, stopped)
        self.assertNotIn("artd", stopped)   # never ran
        for s in ("vendor.sensors", "audioserver", "vendor.audio-hal-aidl", "vendor.bluetooth-aidl-qti", "vendor.thermal-hal", "servicemanager"):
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


class SettingsTests(ContainerCase):
    """What the desktop user may set (docs/ANDROID_APPS.md, Settings)."""
    UP = ('running() { true; }; booted() { true; }; frozen() { false; }; thaw() { :; }; awake_lock() { :; }\n'
          'prop() { echo 1; }; display_id() { echo "1$1"; }; inside() { shift; echo "$*" >> "$W/calls"; }; : > "$W/apps"\n')

    def conf(self):
        f = self.t / "etc/android-settings"
        return f.read_text() if f.exists() else ""

    def test_only_checked_values_are_kept(self):
        good = ("dpi 480", "font 115", "theme dark", "locale ru-RU", "locale zh-Hant-TW", "screen 1440x3168", "keep always", "keep 60")
        bad = ("dpi 40", "dpi 0480", "dpi 48000", "font 1.2", "theme '$(id)'", "locale ../x", "locale ru_RU", "locale 'ru\ndpi=1'", "screen 1440",
               "screen 1x1", "screen 1440x3168x2", "keep 1", "keep ''", "HALS thermal", "dpi_width 1", "PATH x")
        for g in good:
            self.assertEqual(self.lib(f"change {g}\n").returncode, 0, g)
        kept = self.conf()
        for b in bad:
            self.assertNotEqual(self.lib(f"change {b}\n").returncode, 0, b)
        self.assertEqual(self.conf(), kept)
        self.assertEqual(sorted(kept.split()), ["dpi=480", "dpi_width=1080", "font=115", "keep=60", "locale=zh-Hant-TW", "screen=1440x3168", "theme=dark"])
        self.lib("change dpi default\n")
        self.assertNotIn("dpi", self.conf())

    def test_a_file_changed_by_hand_is_not_run(self):
        (self.t / "etc").mkdir()
        (self.t / "etc/android-settings").write_text(f"dpi=$(touch {self.t}/ran)\nfont=9999\nscreen=1x1; id\ntheme=dark\n")
        r = self.lib("settings\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse((self.t / "ran").exists())
        for line in ("font=", "theme=dark", "screen=", "dpi=", "dpi_default=420", "screen_default=1080x2400"):
            self.assertIn(line, r.stdout.splitlines())

    def test_more_pixels_keep_the_size_of_things(self):
        self.lib("change dpi 315\n")
        r = self.lib("change screen 1440x3168\nprofile > /dev/null; rc_files; settings\n")
        self.assertIn("service eidolon_composer /data/local/tmp/eidolon-composer 1440x3168@560\n", (self.w / "init.rc").read_text(), r.stderr)
        self.assertIn("dpi=420\n", r.stdout)   # 315 at 1080 wide
        self.assertIn("dpi_default=560\n", r.stdout)

    def test_a_running_android_takes_dpi_font_and_theme_at_once(self):
        self.lib("profile; rc_files\n")
        (self.w / "slots").write_text("1 a.b\n3 c.d\n")
        r = self.lib(self.UP + "change dpi 500; change font 85; change theme dark; change theme default; change font default; change dpi default; change locale ru-RU\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.w / "calls").read_text().splitlines(), [
            "window density 500 -d 11", "window density 500 -d 13", "settings put system font_scale 0.85",
            "settings put system font_scale 0.85", "uimode night yes", "uimode night yes", "settings put system font_scale 1.0",
            "window density reset -d 11", "window density reset -d 13"])

    def test_android_wakes_whatever_the_proximity_sensor_says(self):
        r = self.lib('inside() { shift; echo "$*"; }\nprovision\n')
        self.assertIn("settings --lineage put system proximity_on_wake 0\n", r.stdout)

    def test_it_says_what_needs_a_restart(self):
        say = 'rm -f "$W/locale"; profile > /dev/null; rc_files; echo > "$W/locale"\n'
        r = self.lib(self.UP + say + "settings; change locale ru-RU; settings; change screen 720x1600; settings\n")
        self.assertEqual(re.findall("^restart=(.*)$", r.stdout, re.M), ["", "apps", "container"], r.stderr)

    def test_the_apps_stay_as_long_as_set(self):
        self.lib("profile; rc_files\n")
        go = self.UP + "apps_stop() { echo stopped; }; inside() { :; }; unload\n"
        (self.w / "closed").touch()
        self.assertIn("stopped", self.lib(go).stdout)
        for keep, minutes, stopped in (("30", 20, False), ("30", 40, True), ("always", 900, False)):
            self.assertEqual(self.lib(f"change keep {keep}\n").returncode, 0)
            os.utime(self.w / "closed", (time.time() - minutes * 60,) * 2)
            self.assertEqual("stopped" in self.lib(go).stdout, stopped, (keep, minutes))


SINK = PKG / "aaudio-sink/eidolon-aaudio-sink.c"
CC = shutil.which("cc") or shutil.which("gcc")


@unittest.skipUnless(CC and os.path.exists("/proc/sys/fs/pipe-max-size"), "needs a C compiler on Linux")
class SinkTests(unittest.TestCase):
    """The player with a stand-in for AAudio whose clock runs fast (tests/fake-aaudio)."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        subprocess.run([CC, "-O2", "-Wall", "-Wextra", "-Werror", "-Wno-unused-function", "-DIDLE_MS=300",
                        f"-I{ROOT}/tests/fake-aaudio", "-o", f"{cls.tmp.name}/sink", str(SINK), "-lm"], check=True)

    def feed(self, seconds, quantum=1024, speed=8, pauses=(), pause=0.6, **env):
        """Writes a tone as PipeWire's pipe-tunnel does; what was played, what waited in the FIFO, the player's messages.
        QUANTUM may be a list of (seconds, frames)."""
        out = Path(self.tmp.name) / self.id()
        r, w = os.pipe()
        os.set_blocking(w, False)
        p = subprocess.Popen([f"{self.tmp.name}/sink"], stdin=r, stderr=subprocess.PIPE, text=True,
                             env=dict(os.environ, OUT=str(out), SPEED=str(speed), **env))
        time.sleep(0.15)
        self.dropped = 0
        level, sent, start = [], 0, time.monotonic()
        plan = [(0, quantum)] if isinstance(quantum, int) else quantum
        self.woken = []   # (seconds, times the player went to sleep so far)
        while sent < seconds * 48000:
            at = sent / 48000
            quantum = [q for s, q in plan if s <= at][-1]
            self.woken.append((at, int(re.search(r"(?m)^voluntary_ctxt_switches:\s*(\d+)", Path(f"/proc/{p.pid}/status").read_text()).group(1))))
            block = array.array("h", [v for f in range(sent, sent + quantum) for v in (int(8000 * math.sin(f * 0.0576)),) * 2])
            try:
                os.write(w, block.tobytes())
            except BlockingIOError:   # the FIFO is full: pipe-tunnel drops the block too
                self.dropped += 1
            sent += quantum
            level.append(struct.unpack("i", fcntl.ioctl(r, termios.FIONREAD, b"0000"))[0] // 4)
            if sent // quantum in pauses:
                time.sleep(pause)
                start += pause
            time.sleep(max(0, start + sent / 48000 / speed - time.monotonic()))
        time.sleep(0.6)
        p.terminate()
        err = p.communicate()[1]
        os.close(r)
        os.close(w)
        p.stderr.close()
        played = array.array("h", out.read_bytes()) if out.exists() else array.array("h")
        self.assertEqual(played[::2], played[1::2], "left and right mixed up")
        return played[::2], sent, level, err

    def test_two_clocks_do_not_break_the_sound(self):
        for ppm in ("-500", "500"):
            played, sent, level, err = self.feed(24, PPM=ppm)
            self.assertEqual(self.dropped, 0)
            self.assertIn("underruns 0", err)
            self.assertAlmostEqual(len(played) / sent, 1, delta=0.01)
            self.assertLess(sum(level[-50:]) / 50, 6000, "the delay grew")
            # A tone of 8000 never moves more than 461 a frame: no clicks.
            self.assertLess(max(abs(a - b) for a, b in zip(played, played[1:])), 500)

    # What eidolon-sound-rest has PipeWire do: bigger blocks step by step, small ones at once.
    DARK = [(0, 1024), (3, 1536), (3.3, 2048), (3.6, 2560), (4, 3072), (4.4, 3584), (4.8, 4096), (14, 1024)]

    def dark(self, seconds=16, **more):
        played, sent, level, err = self.feed(seconds, **dict(dict(quantum=self.DARK, speed=4, STEP="1920"), **more))
        self.assertEqual(self.dropped, 0)
        at = lambda t: next(n for s, n in self.woken if s >= t)
        return played, sent, err, (at(13) - at(7)) / 6

    def test_big_blocks_go_in_whole(self):
        for ppm in ("-500", "500"):
            played, sent, err, wakeups = self.dark(PPM=ppm)
            self.assertIn("underruns 0", err)
            self.assertEqual((err.count(" big blocks"), err.count(" small blocks")), (1, 1), err)
            self.assertAlmostEqual(len(played) / sent, 1, delta=0.015)
            self.assertLess(max(abs(a - b) for a, b in zip(played, played[1:])), 500)
            self.assertLess(wakeups, 15)   # 11.7 blocks a second come

    def test_a_late_block_costs_one_gap(self):
        played, sent, err, _ = self.dark(pauses=(145,), pause=0.2)   # at 12.4 s
        self.assertEqual(err.count("stream 48000"), 1, err)
        self.assertIn("underruns 1,", err)
        self.assertEqual(err.count(" big blocks"), 2, err)   # from the start, with a reserve of silence

    def test_big_blocks_where_the_stream_cannot_hold_them(self):
        for more, big in (({"NO_ROOM": "1"}, 0), ({"NO_POSITION": "1"}, 1)):
            played, sent, err, _ = self.dark(**more)
            self.assertEqual(err.count(" big blocks"), big, err)
            self.assertIn("underruns 0", err)
            self.assertAlmostEqual(len(played) / sent, 1, delta=0.015)
            self.assertLess(max(abs(a - b) for a, b in zip(played, played[1:])), 500)

    def test_no_sound_closes_the_stream(self):
        played, sent, _, err = self.feed(4, pauses=(90,))
        self.assertEqual(self.dropped, 0)
        self.assertEqual(err.count("stream 48000"), 2, err)
        self.assertEqual(err.count("fake: closed"), 2, err)
        self.assertGreater(len(played) / sent, 0.98)   # nothing lost while it opened again

    def test_androids_sound_server_may_restart(self):
        played, sent, _, err = self.feed(4, DIE_AT="96000")
        self.assertIn("write: DISCONNECTED", err)
        self.assertEqual(err.count("stream 48000"), 2, err)
        self.assertGreater(len(played) / sent, 0.9)

    def test_it_waits_for_the_sound_server(self):
        played, _, _, err = self.feed(14, OPEN_FAILS="1")
        self.assertEqual(err.count("open: UNAVAILABLE"), 1, err)
        self.assertGreater(len(played), 48000)


    def test_the_microphone_is_open_only_while_it_is_read(self):
        r, w = os.pipe()
        p = subprocess.Popen([f"{self.tmp.name}/sink", "--record"], stdout=w, stderr=subprocess.PIPE, text=True,
                             env=dict(os.environ, OUT=os.devnull, OPEN_MS="0"))
        os.close(w)
        time.sleep(0.5)   # nobody reads: full of silence, not open
        heard, end = b"", time.monotonic() + 0.5
        while time.monotonic() < end:
            heard += os.read(r, 4096)
        time.sleep(0.8)
        p.terminate()
        err = p.communicate(timeout=10)[1]
        os.close(r)
        self.assertIn(struct.pack("h", 1000), heard)
        self.assertEqual((err.count("microphone on"), err.count("microphone off")), (1, 1), err)


class HeadsetVolumeTests(ContainerCase):
    def test_the_drivers_and_the_framework_get_the_same(self):
        self.assertEqual(self.lib("profile; rc_files\n").returncode, 0)
        self.assertIn("on early-init\n    setprop eidolon.headset_volume 9\n", (self.w / "rc/eidolon-steps.rc").read_text())
        self.lib("profile; rc_files\n", conf="HEADSET_VOLUME=12\n")
        self.assertIn("setprop eidolon.headset_volume 12\n", (self.w / "rc/eidolon-steps.rc").read_text())
        jack = self.t / "jack"
        # Says on 3 what cmd is asked; the sound of the others is as it was.
        fake = 'look() { :; }\ninside() { shift; case "$1" in -c) sh -c "$(echo "$2" | sed s,/system/bin/cmd,echo,)" "$3" "$4" "$5" >&3 ;; *) echo "$*" >&3 ;; esac; }\n'
        for volume, plugged, now in (("9", "", 30), ("9", "headset\n", 18), ("0", "", None)):
            jack.write_text(plugged)
            r = self.lib(fake + f"prop() {{ echo {volume}; }}\nexec 3>'{self.t}/said'\nprovision\n", EIDOLON_HEADSET=str(jack))
            self.assertEqual(r.returncode, 0, r.stderr)
            said = [x for x in (self.t / "said").read_text().splitlines() if x.startswith("audio")]
            self.assertEqual(said, ["audio set-volume 3 30"] if now is None else
                             [f"audio set-volume 3 {now}", "audio set-device-volume 3 30 2", "audio set-device-volume 3 18 4", "audio set-device-volume 3 18 8"])

    def test_java(self):
        r = self.lib('running() { :; }\ninside() { shift 2; printf "%s\\n" "$2"; }\n' + self.last_lines(), ARG="Headset")
        self.assertEqual((r.returncode, r.stdout), (0, "Headset\n"), r.stderr)
        self.assertEqual(self.lib(self.last_lines(), ARG="../x").returncode, 1)

    def last_lines(self):
        s = (PKG / "eidolon-android-mini").read_text()
        return 'set -- java "$ARG"\n' + s[s.rindex("by_hand() {"):]


class SoundServiceTests(unittest.TestCase):
    def test_both_ends_name_one_fifo_and_format(self):
        pw = (PKG / "eidolon-sound.pipewire.conf").read_text()
        fifo = re.search(r'pipe.filename = "(.*)"', pw).group(1)
        self.assertIn(f"exec 0<>{fifo};", (PKG / "eidolon-sound.service").read_text())
        self.assertRegex((PKG / "eidolon-sound.tmpfiles").read_text(), f"(?m)^p {fifo} 0660 root audio")
        c = SINK.read_text()
        for conf, code in (("audio.rate = 48000", "#define RATE 48000"), ("audio.channels = 2", "#define CHANNELS 2"),
                           ("audio.format = S16LE", "AAUDIO_FORMAT_PCM_I16")):
            self.assertIn(conf, pw)
            self.assertIn(code, c)
        self.assertIn("nofail", pw)   # no PipeWire at all would be worse than no phone speaker

    def test_the_microphone_has_its_own_fifo(self):
        fifo = "/run/eidolon-sound/in"
        self.assertIn(f'pipe.filename = "{fifo}"', (PKG / "eidolon-sound.pipewire.conf").read_text())
        self.assertIn(f"exec 1<>{fifo};", (PKG / "eidolon-mic.service").read_text())
        self.assertRegex((PKG / "eidolon-sound.tmpfiles").read_text(), f"(?m)^p {fifo} 0660 root audio")
        self.assertIn("ln -s ../eidolon-mic.service", (PKG / "PKGBUILD").read_text())

    def test_sound_lives_with_the_drivers(self):
        unit = (PKG / "eidolon-sound.service").read_text()
        self.assertIn("BindsTo=eidolon-android-mini.service\nAfter=eidolon-android-mini.service", unit)
        self.assertIn("eidolon-android-mini.service.wants", (PKG / "PKGBUILD").read_text())
        # What the unit stops is what it started.
        path = re.search(r"mini keep (\S+)'", unit).group(1)
        self.assertIn(f"pkill -f '^{path}$'", unit)


BT = ROOT / "packages/eidolon-bluetooth"


@unittest.skipUnless(shutil.which("javac"), "needs a JDK")
class BtBridgeTests(unittest.TestCase):
    """BtBridge with stand-ins for Android's binder and a HAL that sends everything back (tests/fake-android)."""
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        files = [str(f) for f in sorted((ROOT / "tests/fake-android").rglob("*.java"))] + [str(PKG / "apps/BtBridge.java")]
        subprocess.run(["javac", "-d", cls.tmp.name, *files], check=True, capture_output=True)

    def talk(self, data, **env):
        r = subprocess.run(["java", "-cp", self.tmp.name, "BtBridge"], input=data, capture_output=True,
                           env=dict(os.environ, **env), timeout=30)
        return r.returncode, r.stdout, r.stderr.decode()

    def test_packets_keep_their_type_and_length(self):
        command = bytes([1, 3, 12, 0])
        acl = bytes([2, 1, 32]) + struct.pack("<H", 1021) + bytes(range(256)) * 3 + bytes(253)
        sco = bytes([3, 1, 0, 60]) + b"s" * 60
        iso = bytes([5, 1, 0]) + struct.pack("<H", 0x4000 | 300) + b"i" * 300   # the two top bits are not length
        rc, out, err = self.talk(command + acl + sco + iso)
        self.assertEqual(out, bytes([4]) + command[1:] + acl + sco + iso)
        calls = [x for x in err.splitlines() if x.startswith(("initialized", "hal:"))]
        self.assertEqual(calls, ["initialized 0", "hal: 4 3", "hal: 3 1025", "hal: 6 63", "hal: 5 304", "hal: close"])
        self.assertEqual(rc, 0)

    def test_what_goes_wrong_ends_it(self):
        self.assertEqual(self.talk(b"", STATUS="3")[0], 1)
        rc, _, err = self.talk(bytes([1, 255, 255, 0]))
        self.assertEqual(rc, 1)
        self.assertIn("the HAL ended", err)
        rc, _, err = self.talk(b"\x09")
        self.assertEqual((rc, "type 9" in err), (1, True))


class BtDaemonTests(unittest.TestCase):
    """eidolon-bt.py with a pty that has no kernel adapter on it and a stand-in for the bridge."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = Path(tmp.name)
        shutil.copy(ROOT / "profiles/soc/sm8750.toml", self.t / "soc.toml")
        conf = (self.t / "soc.toml").read_text()
        (self.t / "soc.toml").write_text(conf.replace('["/dev/btpower", "/dev/ttyHS0"]', f'["{self.t}/node"]')
                                         .replace("start_timeout = 60", "start_timeout = 3"))
        (self.t / "node").touch()
        (self.t / "modprobe").write_text(f"#!/bin/sh\necho modprobe $1 >> {self.t}/log\n")
        (self.t / "mini").write_text(f"""#!/bin/sh
case "$*" in *setprop*) echo "$*" >> {self.t}/log; exit ;; esac
echo "$INIT" >&2
[ "$INIT" = "initialized 0" ] || exit 1
cat
echo closed >> {self.t}/log
""")
        for n in ("modprobe", "mini"):
            (self.t / n).chmod(0o755)

    def start(self, init="initialized 0"):
        code = f"""
import importlib.util, os, pty, tty
s = importlib.util.spec_from_file_location("bt", {str(BT / 'eidolon-bt.py')!r})
bt = importlib.util.module_from_spec(s); s.loader.exec_module(bt)
bt.PROFILE, bt.MINI = {str(self.t)!r}, {str(self.t / 'mini')!r}
real = bt.Bridge.run
def run(self, ours):   # the kernel's first command comes back
    real(self, ours)
    os.write(theirs[0], bytes([1, 3, 12, 0]))
    print("kernel got", os.read(theirs[0], 9).hex(), flush=True)
theirs = []
def opened():
    a, b = pty.openpty(); theirs.append(b); tty.setraw(b); return a, b
bt.attach = opened
bt.Bridge.run = run
bt.main()
"""
        env = dict(os.environ, INIT=init, PATH=f"{self.t}:{os.environ['PATH']}", NOTIFY_SOCKET=str(self.t / "notify"))
        self.ready = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(self.ready.close)
        self.ready.bind(str(self.t / "notify"))
        self.ready.settimeout(10)
        return subprocess.Popen([sys.executable, "-B", "-c", code], env=env, text=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)

    def test_an_unbound_uart_bus_is_bound(self):
        (self.t / "node").unlink()
        (self.t / "drivers/geni_se_qup").mkdir(parents=True)
        code = f"""
import importlib.util
s = importlib.util.spec_from_file_location("bt", {str(BT / 'eidolon-bt.py')!r})
bt = importlib.util.module_from_spec(s); s.loader.exec_module(bt)
bt.DRIVERS = {str(self.t / 'drivers')!r}
bt.open_uart({{"bind": ["geni_se_qup", "uart"], "nodes": [{str(self.t / 'node')!r}]}})
"""
        r = subprocess.run([sys.executable, "-B", "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual((self.t / "drivers/geni_se_qup/bind").read_text(), "uart")
        self.assertIn("driver is not loaded", r.stderr)   # nothing made the node here

    def log(self):
        return (self.t / "log").read_text().splitlines()

    def test_packets_go_through_and_a_stop_closes_the_hal(self):
        p = self.start()
        self.assertEqual(self.ready.recv(99), b"READY=1")
        p.terminate()
        out, err = p.communicate(timeout=10)
        self.assertEqual(p.returncode, 0, err)
        self.assertIn("kernel got 01030c00", out)
        self.assertEqual(self.log(), ["modprobe hci_uart", "modprobe rfcomm", "modprobe hidp", "closed"])

    def test_a_chip_that_does_not_start_gets_a_new_hal(self):
        p = self.start("initialized 3")
        _, err = p.communicate(timeout=15)
        self.assertEqual(p.returncode, 1, err)
        self.assertEqual(self.log()[-1], "keep /system/bin/setprop ctl.restart vendor.bluetooth-aidl-qti")

    def test_without_its_profile_it_says_so(self):
        (self.t / "soc.toml").write_text("[wifi]\n")
        _, err = (p := self.start()).communicate(timeout=10)
        self.assertEqual(p.returncode, 1)
        self.assertIn("no [bluetooth]", err)


class BtServiceTests(unittest.TestCase):
    def test_androids_own_stack_does_not_take_the_chip(self):
        s = (PKG / "eidolon-android-mini").read_text()
        xml = re.search(r"echo '(<permissions>.*</permissions>)'", s).group(1)
        self.assertEqual([x.get("name") for x in ElementTree.fromstring(xml).iter("unavailable-feature")],
                         ["android.hardware.bluetooth", "android.hardware.bluetooth_le"])

    def test_the_pieces_name_each_other_right(self):
        daemon, unit, pkg = ((BT / n).read_text() for n in ("eidolon-bt.py", "eidolon-bluetooth.service", "PKGBUILD"))
        self.assertIn("exec app_process / BtBridge", daemon)
        self.assertIn("pkill -f '^app_process / BtBridge'", unit)
        self.assertIn("/apps\"", (ROOT / "ci/android/build_apps.sh").read_text())
        self.assertIn("eidolon-apps.jar", (PKG / "android-tools.lock").read_text())
        for line in ("BindsTo=eidolon-android-mini.service\n", "After=eidolon-android-mini.service\n"):
            self.assertIn(line, unit)
        self.assertIn("eidolon-android-mini.service.wants", pkg)
        # Android sleeps without its windows: the bridge must not hold it awake.
        self.assertIn('[MINI, "keep",', daemon)
        self.assertNotIn('[MINI, "exec",', daemon)
        chip = tomllib.loads((ROOT / "profiles/soc/sm8750.toml").read_text())["bluetooth"]
        self.assertIn(f"start {chip['service']}", "start " + re.search(r'START_BOOT vendor[.]bluetooth\S*"',
                      (PKG / "profile-qcom.conf").read_text()).group(0).split()[1].strip('"'))
        for node in chip["nodes"]:
            self.assertIn(f"chown root bluetooth {node}\n", (PKG / "profile-qcom.conf").read_text())


class FrozenGroups(unittest.TestCase):
    def test_only_java_and_the_screen_sleep(self) -> None:
        source = (Path(__file__).resolve().parent.parent / "packages/eidolon-android/eidolon-android-mini").read_text()
        function = source[source.index("framework_groups() {"):source.index("unfreeze() {")]
        with tempfile.TemporaryDirectory() as d:
            t = Path(d)
            for pid, argv0 in enumerate(["system_server", "/system/bin/audioserver", "/system/bin/surfaceflinger", ""], 1):
                (t / f"cg/system/uid_0/pid_{pid}").mkdir(parents=True)
                (t / f"cg/system/uid_0/pid_{pid}/cgroup.procs").write_text(f"{pid}\n")
                (t / f"proc/{pid}").mkdir(parents=True)
                (t / f"proc/{pid}/cmdline").write_bytes(argv0.encode() + b"\0")
            out = subprocess.run(["sh", "-c", function + "framework_groups"], capture_output=True, text=True, check=True,
                                 env={**os.environ, "CG": f"{t}/cg", "EIDOLON_ANDROID_PROC": f"{t}/proc"}).stdout
            self.assertEqual([Path(line).name for line in out.split()], ["pid_1", "pid_3"])


if __name__ == "__main__":
    unittest.main()
