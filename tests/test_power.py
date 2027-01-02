"""eidolon-power on a fake /sys: limits only ever get stricter than the kernel's, and go again."""
import os
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/arch/eidolon-power.sh"
SOC = ROOT / "profiles/soc/sm8750.toml"
DEVICE = ROOT / "profiles/device/oneplus-dodge.toml"
TOP = {"policy0": 3532800, "policy6": 4320000}


class Phone:
    def __init__(self, t: Path) -> None:
        self.t = t
        for n, top in TOP.items():
            d = f"sys/devices/system/cpu/cpufreq/{n}"
            self.put(f"{d}/cpuinfo_max_freq", top)
            self.put(f"{d}/scaling_max_freq", top)
            self.put(f"{d}/scaling_cur_freq", 384000)
            self.put(f"{d}/scaling_governor", "schedutil")
        for i, (typ, c) in enumerate({"cpu-0-0-0": 50, "cpu-1-0-0": 50, "gpuss-0": 45, "pm8550-bcl-lvl0": 90}.items()):
            self.put(f"sys/class/thermal/thermal_zone{i}/type", typ)
            self.put(f"sys/class/thermal/thermal_zone{i}/temp", c * 1000)
        self.put("sys/class/power_supply/battery/type", "Battery")
        self.put("sys/class/power_supply/battery/capacity", 80)
        self.put("sys/class/power_supply/battery/temp", 300)
        self.put("sys/class/power_supply/battery/current_now", -250)
        self.put("sys/class/power_supply/battery/voltage_now", 4000)
        self.put("sys/class/power_supply/usb/type", "USB")
        self.put("sys/class/power_supply/usb/online", 0)
        self.put("sys/class/backlight/panel0/brightness", 1000)
        self.put("sys/class/kgsl/kgsl-3d0/max_pwrlevel", 0)
        self.put("sys/class/kgsl/kgsl-3d0/num_pwrlevels", 5)
        self.put("sys/power/wakeup_count", 7)
        self.put("sys/power/state", "")
        self.put("proc/uptime", "1000.00 5000.00")
        self.put("proc/stat", "cpu  10 0 10 1000 0 0 0 0 0 0")
        self.put("proc/net/tcp", "  sl  local_address rem_address   st")
        self.put("proc/net/tcp6", "  sl  local_address rem_address   st")
        self.put("profile/soc.toml", SOC.read_text())
        self.put("profile/device.toml", DEVICE.read_text())

    def put(self, path: str, value: object) -> None:
        p = self.t / path
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"{value}\n")

    def get(self, path: str) -> str:
        return (self.t / path).read_text().strip()

    def env(self, **extra: str) -> dict:
        t = self.t
        return {**os.environ, "EIDOLON_POWER_SYS": f"{t}/sys", "EIDOLON_POWER_PROC": f"{t}/proc",
                "EIDOLON_POWER_RUN": f"{t}/run", "EIDOLON_POWER_PROFILE": f"{t}/profile", "EIDOLON_POWER_KMSG": "/dev/null",
                "EIDOLON_POWER_PACMAN_LOCK": f"{t}/db.lck", "EIDOLON_POWER_NO_UDEV": "1", "EIDOLON_POWER_TICK": "0.05",
                "EIDOLON_POWER_WAIT": "0", "EIDOLON_POWER_USERS": f"{t}/users",
                "EIDOLON_POWER_APPS": f"{t}/eidolon-apps", **extra}

    def max(self, policy: str) -> int:
        return int(self.get(f"sys/devices/system/cpu/cpufreq/{policy}/scaling_max_freq"))

    def gpu(self) -> int:
        return int(self.get("sys/class/kgsl/kgsl-3d0/max_pwrlevel"))


class PowerTests(unittest.TestCase):
    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.p = Phone(Path(d.name))

    def daemon(self, **env: str) -> subprocess.Popen:
        log = open(self.p.t / "log", "w")
        self.addCleanup(log.close)
        d = subprocess.Popen(["bash", str(SCRIPT), "daemon"], env=self.p.env(**env), stdout=log, stderr=log)
        self.addCleanup(lambda: (d.poll() is None and d.kill(), d.wait()))
        return d

    def until(self, what, why: str) -> None:
        end = time.monotonic() + 20
        while time.monotonic() < end:
            try:
                if what():
                    return
            except (ValueError, FileNotFoundError):   # a file caught while it is written
                pass
            time.sleep(0.03)
        self.fail(f"{why}\n{(self.p.t / 'log').read_text()}")

    def end(self, d: subprocess.Popen) -> None:
        d.send_signal(signal.SIGTERM)
        self.assertEqual(d.wait(20), 0)
        self.assertEqual({n: self.p.max(n) for n in TOP}, TOP)
        self.assertEqual(self.p.gpu(), 0)

    def test_cable_event_is_reported_without_waiting_for_the_loop(self) -> None:
        self.p.put("bin/udevadm", '#!/bin/sh\ncase "$*" in *power_supply*) while [ ! -e "$EV" ]; do sleep 0.05; done; echo KERNEL;; esac\nexec sleep 30')
        (self.p.t / "bin/udevadm").chmod(0o755)
        uevent = self.p.t / "sys/class/power_supply/usb/uevent"
        uevent.write_text("")
        d = self.daemon(EIDOLON_POWER_NO_UDEV="0", EIDOLON_POWER_TICK="15", EV=f"{self.p.t}/ev",
                        PATH=f"{self.p.t}/bin:{os.environ['PATH']}")
        self.until(lambda: "limits from" in (self.p.t / "log").read_text(), "not started")
        time.sleep(1)
        self.p.put("sys/class/power_supply/usb/online", 1)
        (self.p.t / "ev").touch()
        end = time.monotonic() + 5
        while uevent.read_text().strip() != "change" and time.monotonic() < end:
            time.sleep(0.1)
        self.assertEqual(uevent.read_text().strip(), "change")
        d.kill()

    def test_profile_is_sane(self) -> None:
        prof = tomllib.loads(SOC.read_text())
        cap = prof["power"]["cap"]
        self.assertEqual(cap["gpu"][0], 0)
        self.assertEqual(cap["gpu"], sorted(cap["gpu"]))
        for n in TOP:
            self.assertEqual(cap[n][0], 100)
            self.assertEqual(cap[n], sorted(cap[n], reverse=True))
        self.assertEqual(prof["power"]["suspend"], "on")
        # Below the kernel's own first limit (95 C), or ours would come too late.
        self.assertLess(prof["power"]["cpu_hot"], 95)

    def test_android_sleeps_without_window_or_light(self) -> None:
        t = self.p.t
        mini = t / "mini"
        mini.write_text(f"#!/bin/sh\necho $1 >> {t}/calls\ncase $1 in freeze) : > {t}/android/mini/frozen;; thaw) rm -f {t}/android/mini/frozen;; esac\n")
        (t / "bin").mkdir()
        (t / "bin/pgrep").write_text(f'#!/bin/sh\ntest -e {t}/window\n')
        # Workspace 1 is on screen; the Android window is on the one in $t/ws.
        (t / "bin/hyprctl").write_text(f'#!/bin/sh\ncase "$3" in monitors) echo "active workspace: 1 (1)"; echo "special workspace:  ()";;\n'
                                       f'*) echo " workspace: $(cat {t}/ws) (x)"; echo " class: eidolon-android-org.example";; esac\n')
        (t / "run-user/1000/hypr").mkdir(parents=True)
        (t / "android/mini").mkdir(parents=True)
        self.p.put("ws", 1)
        (t / "bin/iptables-legacy").write_text(f'#!/bin/sh\necho "$(cat {t}/packets) 0 tcp -- * eidolon0 length 80:65535"\n')
        self.p.put("packets", 0)
        for f in (mini, t / "bin/pgrep", t / "bin/hyprctl", t / "bin/iptables-legacy"):
            f.chmod(0o755)
        self.p.put("cg/cgroup.freeze", 0)
        self.p.put("window", "")
        d = self.daemon(EIDOLON_POWER_ANDROID=str(mini), EIDOLON_ANDROID_CGROUP=f"{t}/cg",
                        EIDOLON_POWER_ANDROID_AFTER="1", EIDOLON_ANDROID_BASE=f"{t}/android",
                        EIDOLON_POWER_USERS=f"{t}/run-user", PATH=f"{t}/bin:{os.environ['PATH']}")
        clock = [1000]

        def frozen(v):   # the phone's clock is a file here: it moves while we wait
            def look():
                clock[0] += 1
                self.p.put("proc/uptime", f"{clock[0]}.00 0.00")
                return str(int((t / "android/mini/frozen").exists())) == v
            self.until(look, f"freeze not {v}")
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        time.sleep(0.3)
        self.assertFalse((t / "android/mini/frozen").exists())
        self.p.put("ws", 2)   # its window is left on another workspace
        frozen("1")
        self.p.put("packets", 1)   # data for it: awake, then asleep again
        frozen("0")
        frozen("1")
        self.p.put("ws", 1)
        frozen("0")
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        frozen("1")
        self.end(d)
        self.assertFalse((t / "android/mini/frozen").exists(), "left asleep by a stopped daemon")

    def test_android_is_not_put_to_sleep_by_default_but_told_about_the_screen(self) -> None:
        t = self.p.t
        mini = t / "mini"
        mini.write_text(f"#!/bin/sh\necho $* >> {t}/calls\n")
        mini.chmod(0o755)
        self.p.put("cg/cgroup.freeze", 0)
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        d = self.daemon(EIDOLON_POWER_ANDROID=str(mini), EIDOLON_ANDROID_CGROUP=f"{t}/cg")

        def calls() -> list[str]:
            return (t / "calls").read_text().splitlines() if (t / "calls").exists() else []
        self.until(lambda: calls() == ["screen off"], "not told that the screen is dark")
        self.p.put("sys/class/backlight/panel0/brightness", 500)
        self.until(lambda: calls() == ["screen off", "screen on"], "not told about the light")
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        self.until(lambda: calls()[-1:] == ["screen off"] and len(calls()) == 3, "not told again")
        self.end(d)
        self.assertEqual(calls()[3:], ["screen on"], "left dark by a stopped daemon")

    def test_apps_are_unloaded_without_a_window(self) -> None:
        t = self.p.t
        mini = t / "mini"
        mini.write_text(f"#!/bin/sh\necho $1 >> {t}/calls\n")
        (t / "bin").mkdir()
        (t / "bin/pgrep").write_text(f'#!/bin/sh\ntest -e {t}/window\n')
        for f in (mini, t / "bin/pgrep"):
            f.chmod(0o755)
        self.p.put("cg/cgroup.freeze", 0)
        self.p.put("android/mini/apps", "")
        self.p.put("window", "")
        d = self.daemon(EIDOLON_POWER_ANDROID=str(mini), EIDOLON_ANDROID_CGROUP=f"{t}/cg",
                        EIDOLON_POWER_ANDROID_UNLOAD="3", EIDOLON_POWER_ANDROID_AFTER="0", EIDOLON_ANDROID_BASE=f"{t}/android", PATH=f"{t}/bin:{os.environ['PATH']}")
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        clock = [1000]

        def later() -> bool:
            clock[0] += 2
            self.p.put("proc/uptime", f"{clock[0]}.00 0.00")
            return (t / "calls").exists()

        for _ in range(10):
            self.assertFalse(later(), "unloaded with its window open")
            time.sleep(0.05)
        (t / "window").unlink()
        # Music with the window closed: the apps stay.
        self.p.put("proc/asound/card0/pcm0p/sub0/status", "state: RUNNING")
        for _ in range(10):
            self.assertFalse(later(), "unloaded while sound plays")
            time.sleep(0.05)
        self.p.put("proc/asound/card0/pcm0p/sub0/status", "closed")
        self.until(later, "not unloaded")
        self.assertEqual((t / "calls").read_text().split()[0], "unload")
        # Bluetooth and sound hold only the drivers, not the apps level.
        (t / "android/mini/apps").unlink()
        (t / "calls").unlink()
        for _ in range(10):
            self.assertFalse(later(), "unloaded again without its apps level")
            time.sleep(0.05)
        self.end(d)

    def test_partial_sleep_freezes_apps_and_keeps_usb(self) -> None:
        user = "sys/fs/cgroup/user.slice/user-1001.slice/user@1001.service"
        apps = [f"{user}/background.slice/x.service", f"{user}/app.slice/app-x.scope"]
        stay = [f"{user}/background.slice", f"{user}/app.slice/hyprphone-screen.service", "android", "android/apps",
                f"{user}/app.slice/eidolon-org.gnome.Calls.scope", f"{user}/app.slice/eidolon-sm.puri.Chatty-2.scope"]
        for g in apps + stay:
            self.p.put(f"{g}/cgroup.freeze", 0)
        self.p.put("sys/class/udc/a600000.dwc3/state", "configured")
        self.p.put("proc/asound/card0/pcm0p/sub0/status", "state: RUNNING")
        conf = self.p.t / "profile/soc.toml"
        conf.write_text(conf.read_text().replace("partial_sleep = 30", "partial_sleep = 1"))
        frozen = lambda: [self.p.get(f"{g}/cgroup.freeze") for g in apps]
        d = self.daemon(EIDOLON_ANDROID_CGROUP=f"{self.p.t}/android", EIDOLON_POWER_ANDROID="/nonexistent")
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        self.p.put("proc/uptime", "1100.00 5000.00")
        time.sleep(0.8)
        self.assertEqual(frozen(), ["0"] * 2)   # sound is playing
        self.p.put("proc/asound/card0/pcm0p/sub0/status", "closed")
        self.p.put("proc/uptime", "1130.00 5000.00")
        time.sleep(0.5)
        self.assertEqual(frozen(), ["0"] * 2)   # between two songs
        self.p.put("proc/uptime", "1200.00 5000.00")
        self.until(lambda: frozen() == ["1"] * 2, "apps not frozen")
        self.p.put("proc/asound/card0/pcm0p/sub0/status", "state: RUNNING")
        self.until(lambda: frozen() == ["0"] * 2, "apps frozen though sound plays")
        self.p.put("proc/asound/card0/pcm0p/sub0/status", "closed")
        self.p.put("proc/uptime", "1290.00 5000.00")
        self.until(lambda: frozen() == ["1"] * 2, "apps not frozen after the sound")
        self.assertEqual([self.p.get(f"{g}/cgroup.freeze") for g in stay], ["0"] * 6)
        self.p.put("sys/class/backlight/panel0/brightness", 500)
        self.until(lambda: frozen() == ["0"] * 2, "apps not thawed by the light")
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        self.p.put("proc/uptime", "1310.00 5000.00")
        time.sleep(0.3)
        self.p.put("proc/uptime", "1400.00 5000.00")
        self.until(lambda: frozen() == ["1"] * 2, "apps not frozen again")
        self.end(d)
        self.assertEqual(frozen(), ["0"] * 2)

    def locked_phone(self, **env: str) -> tuple:
        """In the dark behind the lock of a shell with the PID 77, its app asleep."""
        app = "sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/app-x.scope/cgroup.freeze"
        self.p.put(app, 0)
        self.p.put("proc/77/comm", "quickshell")
        self.p.put("users/1000/eidolon-apps-covered", 77)
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        d = self.daemon(**env)
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("proc/uptime", "1031.00 1")
        self.until(lambda: self.p.get(app) == "1", "not frozen")
        return d, app

    def thaw(self) -> None:   # as the shell does at the unlock
        self.p.put("users/1000/eidolon-apps-covered", "")
        subprocess.run(["bash", str(SCRIPT), "thaw"], env=self.p.env(), check=True, timeout=10)

    def test_apps_and_android_sleep_on_behind_a_lit_lock_screen(self) -> None:
        t = self.p.t
        calls = t / "calls"
        self.p.put("mini", f"#!/bin/sh\necho $* >> {calls}")
        (t / "mini").chmod(0o755)
        self.p.put("cg/cgroup.freeze", 0)
        d, app = self.locked_phone(EIDOLON_POWER_ANDROID=f"{t}/mini", EIDOLON_ANDROID_CGROUP=f"{t}/cg")
        self.until(lambda: calls.read_text() == "screen off\n", "Android not told")
        self.p.put("sys/class/backlight/panel0/brightness", 500)
        time.sleep(0.6)
        self.assertEqual(self.p.get(app), "1", "a look at the time woke the apps")
        self.assertEqual(calls.read_text(), "screen off\n", "a look at the time woke Android")
        # Music, a call, an alarm: whatever needs the apps in the dark needs them here too.
        self.p.put("proc/asound/card0/pcm0p/sub0/status", "state: RUNNING")
        self.p.put("proc/uptime", "1040.00 1")
        self.until(lambda: self.p.get(app) == "0", "frozen though sound plays")
        self.p.put("proc/asound/card0/pcm0p/sub0/status", "closed")
        self.p.put("proc/uptime", "1120.00 1")
        self.until(lambda: self.p.get(app) == "1", "not asleep again after the sound")
        self.thaw()
        self.assertEqual(self.p.get(app), "0")
        self.until(lambda: calls.read_text() == "screen off\nscreen on\n", "Android not told of the unlock")
        time.sleep(0.3)
        self.assertEqual(self.p.get(app), "0", "frozen again after the unlock")
        self.assertFalse((t / "eidolon-apps/asleep").exists())
        self.end(d)

    def test_unlock_does_not_wait_for_the_daemon(self) -> None:
        # In its nap of 10 s or more, as on the phone.
        d, app = self.locked_phone(PATH=self.fake(udevadm="exec sleep 60", gdbus="exec sleep 60", iw=":", mmcli=":"),
                                   EIDOLON_POWER_NO_UDEV="0", EIDOLON_POWER_TICK="")
        self.p.put("sys/class/backlight/panel0/brightness", 500)
        self.thaw()
        self.assertEqual(self.p.get(app), "0", "still asleep")
        # The word reaches the daemon, which forgets its list.
        end = time.monotonic() + 3
        while (self.p.t / "eidolon-apps/asleep").exists() and time.monotonic() < end:
            time.sleep(0.05)
        self.assertFalse((self.p.t / "eidolon-apps/asleep").exists(), "the daemon did not look at once")
        # Without the daemon the apps still wake, and nothing hangs.
        self.end(d)
        self.p.put(app, 1)
        self.p.put("eidolon-apps/asleep", self.p.t / app)
        start = time.monotonic()
        self.thaw()
        self.assertLess(time.monotonic() - start, 3)
        self.assertEqual(self.p.get(app), "0")

    def test_a_dead_shell_does_not_keep_the_apps_asleep(self) -> None:
        d, app = self.locked_phone()
        self.p.put("sys/class/backlight/panel0/brightness", 500)
        time.sleep(0.4)
        self.assertEqual(self.p.get(app), "1")
        (self.p.t / "proc/77/comm").unlink()
        (self.p.t / "proc/77").rmdir()
        self.until(lambda: self.p.get(app) == "0", "asleep for a shell that is gone")
        self.end(d)

    def test_a_new_daemon_wakes_what_a_killed_one_left(self) -> None:
        d, app = self.locked_phone()
        d.kill()
        d.wait()
        self.p.put("users/1000/eidolon-apps-covered", "")
        self.p.put("sys/class/backlight/panel0/brightness", 500)
        d = self.daemon()
        self.until(lambda: self.p.get(app) == "0", "left asleep")
        self.end(d)

    def test_an_app_frozen_after_the_unlock_wakes_again(self) -> None:
        # The unlock comes while the daemon asks around whether the apps are needed.
        t = self.p.t
        app = "sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/app-x.scope/cgroup.freeze"
        self.p.put(app, 0)
        self.p.put("users/1000/eidolon-apps-covered", 77)
        self.p.put("proc/77/comm", "quickshell")
        path = self.fake(mmcli=f'[ "$3" != --voice-list-calls ] || {{ touch "{t}/asked"; until [ -e "{t}/go" ]; do sleep 0.02; done; }}')
        d = self.daemon(PATH=path, EIDOLON_POWER_TICK="5")
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("proc/uptime", "1031.00 1")
        self.until(lambda: (t / "asked").exists(), "not asked")
        self.thaw()
        self.p.put("go", "")
        time.sleep(1.5)   # it freezes them by now, and its next look is far
        self.assertEqual(self.p.get(app), "0", "frozen in the user's hands")
        d.kill()

    @unittest.skipIf(Path("/run/systemd/system").is_dir(), "would suspend this machine")
    def test_a_look_at_the_lock_screen_does_not_start_the_wait_for_the_sleep_anew(self) -> None:
        state = lambda: self.p.get("sys/power/state")
        for shell, at, asleep in ((77, 1061, True), ("", 1061, False), ("", 1101, True)):
            with self.subTest(shell=shell, at=at):
                self.p.put("sys/power/state", "")
                self.p.put("proc/uptime", "1000.00 1")
                self.p.put("proc/77/comm", "quickshell")
                self.p.put("users/1000/eidolon-apps-covered", shell)
                self.p.put("sys/class/backlight/panel0/brightness", 0)
                d = self.daemon(PATH=self.fake(iw=":", mmcli=":", dmesg=":"))
                self.until(lambda: self.p.get("run/level") == "0", "no level 0")
                self.p.put("sys/class/backlight/panel0/brightness", 500)
                self.p.put("proc/uptime", "1040.00 1")
                time.sleep(0.4)
                self.p.put("sys/class/backlight/panel0/brightness", 0)
                time.sleep(0.4)
                self.assertEqual(state(), "", "asleep at once")
                for now in (1045, 1051, at):   # the limits of the dark come first
                    self.p.put("proc/uptime", f"{now}.00 1")
                    time.sleep(0.15)
                if asleep:
                    self.until(lambda: state() == "mem", "no sleep")
                else:
                    time.sleep(0.4)
                    self.assertEqual(state(), "")
                self.end(d)

    def test_cool_phone_has_no_limit(self) -> None:
        d = self.daemon()
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.assertEqual({n: self.p.max(n) for n in TOP}, TOP)
        self.end(d)

    def test_a_pulled_cable_is_told_to_upower(self) -> None:
        event = "sys/class/power_supply/usb/uevent"
        self.p.put("sys/class/power_supply/usb/online", 1)
        self.p.put(event, "")
        self.daemon()
        for online in (1, 0):
            self.p.put("sys/class/power_supply/usb/online", online)
            self.until(lambda: self.p.get(event) == "change", f"an event with online={online}")
            self.p.put(event, "")

    def test_heat_steps_down_and_back(self) -> None:
        d = self.daemon()
        self.p.put("sys/class/thermal/thermal_zone1/temp", 80000)
        self.until(lambda: self.p.get("run/level") == "4", "not limited")
        self.until(lambda: self.p.max("policy6") == 43200 * 35, "policy6")
        self.assertEqual(self.p.max("policy0"), 35328 * 45)
        self.assertEqual(self.p.gpu(), 4)   # 6 steps asked, 5 levels there
        # Between cool and hot it holds.
        self.p.put("sys/class/thermal/thermal_zone1/temp", 70000)
        time.sleep(0.5)
        self.assertEqual(self.p.get("run/level"), "4")
        self.p.put("sys/class/thermal/thermal_zone1/temp", 50000)
        self.until(lambda: self.p.get("run/level") == "0" and self.p.max("policy6") == TOP["policy6"], "not released")
        self.end(d)

    def test_battery_steps_once_a_minute(self) -> None:
        d = self.daemon()
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("sys/class/power_supply/battery/temp", 410)
        self.until(lambda: self.p.get("run/level") == "1", "not limited")
        time.sleep(0.5)
        self.assertEqual(self.p.get("run/level"), "1")
        self.p.put("proc/uptime", "1061.00 1")
        self.until(lambda: self.p.get("run/level") == "2", "no second step")
        self.end(d)

    def test_dark_screen_limits_on_battery_and_on_a_pc_not_on_a_charger(self) -> None:
        d = self.daemon()
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("sys/class/power_supply/usb/online", 1)
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        time.sleep(0.4)
        self.p.put("proc/uptime", "1020.00 1")
        time.sleep(0.4)
        self.assertEqual(self.p.get("run/level"), "0")
        self.p.put("sys/class/power_supply/usb/online", 0)
        self.until(lambda: self.p.get("run/level") == "3", "not limited in the dark")
        self.p.put("sys/class/backlight/panel0/brightness", 500)
        self.until(lambda: self.p.get("run/level") == "0", "still limited with the screen on")
        # A PC feeds 500 mA: the dark phone saves as on battery.
        self.p.put("sys/class/power_supply/usb/online", 1)
        self.p.put("sys/class/udc/a600000.dwc3/state", "configured")
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        self.p.put("proc/uptime", "1040.00 1")
        time.sleep(0.4)
        self.p.put("proc/uptime", "1060.00 1")
        self.until(lambda: self.p.get("run/level") == "3", "not limited on a PC")
        self.end(d)

    def test_a_backlight_event_ends_the_wait_and_stop_releases(self) -> None:
        # As on the phone: udevadm monitor, waits of 10 s, and a stop in the middle of one.
        fake = self.p.t / "bin/udevadm"
        self.p.put("bin/udevadm", "#!/bin/sh\necho header\nuntil [ -e %s/event ]; do sleep 0.05; done\necho change\nexec sleep 60"
                   % self.p.t)
        fake.chmod(0o755)
        env = {"PATH": f"{fake.parent}:{os.environ['PATH']}", "EIDOLON_POWER_NO_UDEV": "0", "EIDOLON_POWER_TICK": ""}
        d = self.daemon(**env)
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        time.sleep(0.5)
        self.p.put("sys/class/thermal/thermal_zone1/temp", 80000)
        start = time.monotonic()
        self.p.put("event", "")
        self.until(lambda: self.p.max("policy6") == 43200 * 75, "no reaction")
        self.assertLess(time.monotonic() - start, 5)
        time.sleep(0.3)
        self.end(d)
        self.assertEqual(subprocess.run(["pgrep", "-f", str(fake)], capture_output=True).returncode, 1)

    def suspend_profile(self, extra: str = "") -> None:
        self.p.put("profile/device.toml", DEVICE.read_text() + '\n[power]\nsuspend = "on"\n' + extra)

    @unittest.skipIf(Path("/run/systemd/system").is_dir(), "would suspend this machine")
    def test_suspend_waits_for_ssh_and_pacman(self) -> None:
        self.suspend_profile()   # the phone's own value wins over the chip's
        ssh = "  sl\n 0: 0100007F:0016 0100007F:9999 01 0"
        self.p.put("proc/net/tcp", ssh)
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        d = self.daemon()
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("proc/uptime", "1100.00 1")
        self.until(lambda: "an SSH session" in (self.p.t / "log").read_text(), "SSH did not keep it awake")
        self.p.put("db.lck", "")
        self.p.put("proc/net/tcp", "  sl")
        time.sleep(0.4)
        self.assertEqual(self.p.get("sys/power/state"), "")
        (self.p.t / "db.lck").unlink()
        self.until(lambda: self.p.get("sys/power/state") == "mem", "no suspend")
        self.end(d)

    def fake(self, **cmds: str) -> str:   # programs in a folder of their own; returns the PATH
        for n, body in cmds.items():
            self.p.put(f"bin/{n}", "#!/bin/sh\n" + body)
            (self.p.t / "bin" / n).chmod(0o755)
        return f"{self.p.t / 'bin'}:{os.environ['PATH']}"

    @unittest.skipIf(Path("/run/systemd/system").is_dir(), "would suspend this machine")
    def test_suspend_waits_for_sound_and_calls(self) -> None:
        t = self.p.t
        self.p.put("users/1000/pulse/native", "")
        self.p.put("sinks", "1 bluez_output s16le RUNNING")   # Bluetooth: no sound card
        self.p.put("calls", "")
        path = self.fake(pactl=f'case "$*" in *sinks) cat "{t}/sinks" ;; esac', mmcli=f'cat "{t}/calls"')
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        d = self.daemon(PATH=path)
        said = lambda what: self.until(lambda: what in (t / "log").read_text(), f"not said: {what}")
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("proc/uptime", "1100.00 1")
        said("staying awake: sound is playing")
        self.p.put("calls", "/org/freedesktop/ModemManager1/Call/0 incoming (ringing-in)")
        self.p.put("sinks", "1 bluez_output s16le SUSPENDED")
        said("staying awake: a phone call")
        self.p.put("calls", "/org/freedesktop/ModemManager1/Call/0 incoming (terminated)")
        time.sleep(0.4)
        self.assertEqual(self.p.get("sys/power/state"), "", "asleep between two songs")
        self.p.put("proc/uptime", "1161.00 1")
        self.until(lambda: self.p.get("sys/power/state") == "mem", "no suspend")
        self.end(d)

    def test_alarm_is_a_timer_that_wakes(self) -> None:
        path = self.fake(id="echo 1000", systemctl='echo "ctl $@"', **{"systemd-run": 'echo "run $@"'})
        run = lambda *a: subprocess.run(["bash", str(SCRIPT), "alarm", *a], env=self.p.env(PATH=path), capture_output=True, text=True)
        stop, start = run("clock", "2026-12-26 07:30:00", "ring", "$x").stdout.splitlines()
        self.assertEqual(stop, "ctl --user stop eidolon-alarm-clock-*.timer")
        for part in ("--user", "--unit=eidolon-alarm-clock-", "--on-calendar=2026-12-26 07:30:00", "WakeSystem=yes", "-- ring $x"):
            self.assertIn(part, start)
        self.assertEqual(run("clock", "off").stdout.splitlines(), [stop])
        for bad in (("../x", "07:30", "ring"), ("a*", "off"), ("clock", "07:30"), ("clock",)):
            self.assertNotEqual(run(*bad).returncode, 0, bad)

    def test_wifi_sleep_gives_way_to_the_light(self) -> None:
        self.suspend_profile()
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        self.p.put("sys/class/net/wlan0/operstate", "up")
        self.p.put("sys/class/net/wlan0/phy80211/name", "phy0")
        d = self.daemon(PATH=self.fake(iw=":"))
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("proc/uptime", "1100.00 1")
        self.until(lambda: "suspend\n" in (self.p.t / "log").read_text(), "no try")
        self.p.put("sys/class/backlight/panel0/brightness", 500)   # within its 2 s
        self.until(lambda: "awake" in (self.p.t / "log").read_text(), "still at it")
        self.assertEqual(self.p.get("sys/power/state"), "")
        self.end(d)

    def asleep(self, wifi: bool, **env: str) -> subprocess.Popen:   # dark, and about to suspend
        self.suspend_profile()
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        if wifi:
            self.p.put("sys/class/net/wlan0/operstate", "up")
            self.p.put("sys/class/net/wlan0/phy80211/name", "phy0")
        d = self.daemon(**env)
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("proc/uptime", "1100.00 1")
        return d

    def log(self) -> str:
        return (self.p.t / "log").read_text()

    def test_the_modem_stays_in_every_sleep(self) -> None:
        # logind's signal makes ModemManager drop the modem: never through systemd, and never "deep".
        self.assertNotIn("systemctl suspend ||", SCRIPT.read_text())
        self.p.put("sys/power/mem_sleep", "s2idle [deep]")
        self.p.put("called", "")
        path = self.fake(iw=":", systemctl=f'echo "$@" >> "{self.p.t}/called"', dmesg=":")
        mem = []
        d = self.asleep(False, PATH=path)
        self.until(lambda: mem.append(self.p.get("sys/power/mem_sleep")) or self.p.get("sys/power/state") == "mem", "no suspend")
        self.assertIn("s2idle", mem)
        self.until(lambda: "awake" in self.log(), "not awake")
        self.assertEqual(self.p.get("sys/power/mem_sleep"), "deep")
        self.assertEqual(self.p.get("sys/power/wakeup_count"), "7")
        self.end(d)
        self.assertEqual(self.p.get("called"), "")

    def test_the_reason_decides_how_long_it_stays_up(self) -> None:
        begin = "PM: suspend entry (s2idle)\n"
        qmi = "qrtr: qrtr_print_wakeup_reason: src[0x{}:0x9] dst[0x1:0x4001] [00000004 00000000] service[0x{}]\n".format
        wlan = "[1.2] wlan: [1:F:WMA] WLAN triggered wakeup: {} (12), vdev: 0 (STA)\n".format
        run = 'eval "$(sed -n "/^rd()/,/^}/p;/^like()/,/^}/p;/^because()/,/^modem_packets/p" "$1" | sed "\\$d")"; woke; echo "$STAY $QUICK $REASON"'
        for irqs, log, want in (
                ("214 pm8xxx_rtc_alarm\n", "", "10 0 alarm"),
                ("99 pmic_pwrkey\n", "", "10 0 power key"),
                ("301 synaptics_tcm\n", "", "3 0 synaptics_tcm"),
                ("120 ipa\n", "", "20 0 mobile data"),
                ("", begin + qmi("0", "9"), "20 0 modem: call"),
                ("", begin + qmi("0", "5"), "20 0 modem: SMS"),
                ("", begin + qmi("0", "3"), "3 1 modem: network report"),
                ("", begin + qmi("0", "1"), "20 0 modem: service 0x1"),
                ("", begin + qmi("5", "190"), "3 0 coprocessor 5"),
                ("", qmi("0", "9") + begin + qmi("0", "3"), "3 1 modem: network report"),   # an older sleep's
                ("214 pm8xxx_rtc_alarm\n", begin + qmi("0", "9"), "20 0 alarm, modem: call"),
                ("", begin + wlan("RECV_MAGIC_PATTERN"), "20 0 Wi-Fi: magic packet"),
                ("", begin + wlan("PATTERN_MATCH_FOUND"), "3 1 Wi-Fi: PATTERN_MATCH_FOUND"),
                ("", begin + wlan("DEAUTH_RECVD"), "20 0 Wi-Fi: DEAUTH_RECVD"),
                ("55 msm_pcie_wake\n", begin, "20 0 Wi-Fi"),
                ("", begin + "x: wake interrupt received on irq 5\n", "20 0 Wi-Fi"),
                ("", begin + "PMIC_RTR_ADSP_APPS[4:4] qcom_glink_rx_data: wakeup packet size:64\n", "3 0 PMIC_RTR_ADSP_APPS"),
                ("", begin, "20 0 unknown")):
            with self.subTest(want=want, irqs=irqs):
                f = self.p.t / "sys/kernel/wakeup_reasons/last_resume_reason"
                f.parent.mkdir(parents=True, exist_ok=True)
                f.write_text(irqs)
                (self.p.t / "dmesg").write_text(log)
                w = tomllib.loads(SOC.read_text())["power"]["wake"]
                arr = "".join(f"WAKE_{k.upper()}=({' '.join(map(repr, w[k]))}); " for k in ("key", "alarm", "wifi", "data"))
                r = subprocess.run(["bash", "-uc", f"WAKE_STAY=20 WAKE_STRAY=3 MODEM_NODE=0 SUSPEND_PUSH=off SYS={self.p.t}/sys; {arr}{run}", "x", str(SCRIPT)],
                                   env=self.p.env(PATH=self.fake(dmesg=f'cat "{self.p.t}/dmesg"')), capture_output=True, text=True)
                self.assertEqual((r.stdout.strip(), r.stderr), (want, ""))

    def test_each_sleep_is_written_down(self) -> None:
        # The phone's /sys/power/state gives no answer until it wakes: here a pipe.
        state = self.p.t / "sys/power/state"
        state.unlink()
        os.mkfifo(state)
        stats = "Count: 3\nLast Entered At: 1\nLast Exited At: 2\nAccumulated Duration: {}".format
        for f in ("modem", "aosd"):
            self.p.put(f"sys/kernel/debug/qcom_stats/{f}", stats(19200000 * 100))
        self.p.put("sys/class/power_supply/battery/charge_counter", 4000000)
        d = self.asleep(False, PATH=self.fake(iw=":", dmesg=":"))
        self.until(lambda: "suspend\n" in self.log(), "no try")
        time.sleep(3)   # 2 s of settling, then the daemon hangs in its write
        self.p.put("proc/uptime", "1700.50 1")
        self.p.put("sys/kernel/debug/qcom_stats/modem", stats(19200000 * 400))
        self.p.put("sys/kernel/debug/qcom_stats/aosd", stats(19200000 * 160))
        self.p.put("sys/kernel/wakeup_reasons/last_resume_reason", "214 pm8xxx_rtc_alarm")
        self.p.put("sys/class/power_supply/battery/charge_counter", 3990000)
        self.assertEqual(state.read_text(), "mem\n")
        self.until(lambda: self.p.get("run/sleep.log"), "nothing written down")
        line = self.p.get("run/sleep.log").split("\t")
        self.assertAlmostEqual(int(line[0]), time.time(), delta=5)
        self.assertIn(line[1], ("1000", "1100"))
        self.assertEqual(line[2:], ["110000", "170050", "5760000000", "1152000000", "-", "4000000", "3990000", "alarm", "0"])
        d.kill()

    def report(self, *lines: tuple, hours: str = "12") -> str:
        self.p.put("run/sleep.log", "\n".join("\t".join(map(str, x)) for x in lines))
        r = subprocess.run(["bash", str(SCRIPT), "report", hours], env=self.p.env(), capture_output=True, text=True, timeout=20)
        self.assertEqual((r.returncode, r.stderr), (0, ""))
        return r.stdout

    def test_report_of_a_night(self) -> None:
        now, hz = int(time.time()), 19200000
        out = self.report(
            (now - 90000, 5, 100, 200, "-", "-", "-", 1, 1, "unknown"),                 # yesterday's
            (now - 5000, 1000, 100000, 200000, 250 * hz, 500 * hz, "-", 4000000, 3980000, "modem: network report"),
            (now - 4995, 1000, 200500, 200600, 0, 0, "-", 3980000, 3980000, "refused"),
            (now - 4000, 1000, 200900, 300000, 991 * hz, 991 * hz, "-", 3980000, 3960000, "modem: network report"),
            (now - 3900, 1000, 301100, 400000, 989 * hz, 989 * hz, "-", 3960000, 3940000, "alarm"),
            # Used for an hour in between: not a cost of the alarm.
            (now - 10, 7600, 760000, 860000, 1000 * hz, 1000 * hz, "-", 3000000, 2980000, "modem: call"))
        self.assertIn("in the dark: 66 min 40 s, asleep 66 min 20 s (100 %) in 4 sleeps, 1 refused\n", out)
        self.assertIn("modem asleep: 81 % of that\nwhole chip asleep: 87 % of that\n", out)
        self.assertNotIn("cx rail", out)
        self.assertIn("battery: 80 mAh in 66 min 40 s, 72 mA on average\n", out)
        # Then what the modem says of itself: also here, if the PC has the programs that ask it.
        rows = [" ".join(x.split()) for x in out.split("awake after it:\n")[1].splitlines() if x.startswith(" ")]
        self.assertEqual(rows, ["modem: network report 2 16 s", "refused 1 3 s", "alarm 1 0 s", "modem: call 1 0 s"])
        self.assertIn("no sleep in the last 1 h", self.report((now - 9000, 1, 1, 2, "-", "-", "-", 1, 1, "x"), hours="1"))

    def test_report_says_how_often_the_modem_slept(self) -> None:
        now, hz = int(time.time()), 19200000
        path = self.fake(
            mmcli='echo "modem.generic.state : registered"; echo "modem.generic.access-technologies.value[1] : lte"',
            qmicli="""case "$*" in
                *imsa*) printf "[qrtr://0] IMS registration:\\n\\t    Status: 'registering'\\n\\tTechnology: 'wwan'\\n" ;;
                *slot*) printf "  Physical slot 1:\\n     Card status: present\\n     Slot status: active\\n    Logical slot: 1\\n           ICCID: 8970123\\n  Physical slot 2:\\n     Card status: absent\\n     Slot status: inactive\\n" ;; esac""")
        old = os.environ["PATH"]
        self.addCleanup(os.environ.__setitem__, "PATH", old)
        os.environ["PATH"] = path
        out = self.report(
            (now - 900, 1000, 100000, 160000, 200 * hz, 0, "-", 1, 1, "alarm"),               # before there was a count
            (now - 100, 1000, 200000, 260000, 192 * hz, 0, "-", 1, 1, "alarm", 480))
        self.assertIn("modem asleep: 33 % of that\n  48.0 times a minute: 0.40 s asleep, 0.85 s awake each time\n", out)
        self.assertTrue(out.endswith("modem, IMS: registering\nmodem, slots: 1: SIM present, active, 2: SIM absent, inactive\n"
                                     "modem, network: registered, lte\n"), out)
        self.assertNotIn("8970123", out)

    def network(self, rest: int) -> str:
        """A phone in the dark with Wi-Fi and mobile data that comes up 2 looks after it was asked for; returns the PATH."""
        t = self.p.t
        with open(t / "profile/device.toml", "a") as f:
            f.write(f"\n[power]\nmobile_data_rest = {rest}\n")
        self.p.put("sys/class/net/wlan0/operstate", "up")
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        self.p.put("gsm", "activated")
        self.p.put("wifi", "4 (full)")
        self.p.put("calls", "")
        return self.fake(iw=":", mmcli=":", nmcli=f"""
            case "$*" in
                *show*--active) s="$(cat {t}/gsm)"; [ -z "$s" ] || echo "u-1:gsm:$s"; [ "$s" != activating ] || echo activated > {t}/gsm ;;
                *GENERAL*) echo "GENERAL.IP4-CONNECTIVITY:$(cat {t}/wifi)"; echo "GENERAL.IP6-CONNECTIVITY:1 (none)" ;;
                *down*) echo "$*" >> {t}/calls; echo > {t}/gsm ;;
                *up*) echo "$*" >> {t}/calls; [ -e {t}/no-network ] || echo activating > {t}/gsm ;;
            esac""")

    def test_mobile_data_rests_in_the_dark_and_comes_back(self) -> None:
        path, note = self.network(300), self.p.t / "run/mobile-data"
        d = self.daemon(PATH=path, EIDOLON_POWER_NO_SUSPEND="1")
        self.until(lambda: self.p.get("run/level") == "0", "not started")
        time.sleep(0.3)
        self.assertEqual(self.p.get("calls"), "", "too early")
        for how in ("light", "no Wi-Fi", "the daemon ends", "a new daemon"):
            with self.subTest(how):
                self.p.put("calls", "")
                if how != "a new daemon":
                    self.p.put("proc/uptime", "9000.00 1")
                    self.until(lambda: "down uuid u-1" in self.p.get("calls") and note.exists(), "mobile data still on")
                    self.assertEqual(self.p.get("gsm"), "")
                if how == "light":
                    self.p.put("sys/class/backlight/panel0/brightness", 500)
                elif how == "no Wi-Fi":
                    self.p.put("sys/class/net/wlan0/operstate", "down")
                elif how == "the daemon ends":
                    self.end(d)
                    self.assertIn("up uuid u-1", self.p.get("calls"))
                    # Killed for good this time, with nobody to ask for the data again.
                    self.p.put("gsm", "")
                    note.write_text("u-1\n")
                    self.p.put("sys/class/net/wlan0/operstate", "up")
                    self.p.put("sys/class/backlight/panel0/brightness", 500)
                    continue
                else:
                    d = self.daemon(PATH=path, EIDOLON_POWER_NO_SUSPEND="1")
                self.until(lambda: "up uuid u-1" in self.p.get("calls"), "not asked for")
                self.p.put("proc/uptime", "9100.00 1")   # the next look
                self.until(lambda: self.p.get("gsm") == "activated", "not on its way")
                self.p.put("proc/uptime", "9200.00 1")
                self.until(lambda: not note.exists(), "not back")
                # Light, then dark again: the next round.
                self.p.put("sys/class/net/wlan0/operstate", "up")
                self.p.put("sys/class/backlight/panel0/brightness", 500)
                time.sleep(0.3)
                self.p.put("proc/uptime", "1000.00 1")
                time.sleep(0.3)
                self.p.put("sys/class/backlight/panel0/brightness", 0)
                time.sleep(0.3)
        self.end(d)

    def test_mobile_data_stays_when_wifi_leads_nowhere_and_by_default(self) -> None:
        for rest, wifi in ((300, "2 (portal)"), (0, "4 (full)")):
            with self.subTest(rest=rest):
                path = self.network(rest)
                self.p.put("wifi", wifi)
                d = self.daemon(PATH=path, EIDOLON_POWER_NO_SUSPEND="1")
                self.until(lambda: self.p.get("run/level") == "0", "not started")
                self.p.put("proc/uptime", "9000.00 1")
                self.until(lambda: self.p.get("run/level") == "3", "not dark")
                time.sleep(0.5)
                self.assertEqual(self.p.get("calls"), "")
                self.end(d)
                self.p.put("profile/device.toml", DEVICE.read_text())
                self.p.put("proc/uptime", "1000.00 1")
                (self.p.t / "run/level").unlink()

    def test_a_sleep_ends_when_mobile_data_is_needed_again(self) -> None:
        self.network(300)
        (self.p.t / "run").mkdir(exist_ok=True)
        self.p.put("run/mobile-data", "u-1")   # it rests
        self.p.put("gsm", "")
        self.p.put("no-network", "")
        path = self.fake(dmesg='echo "PM: suspend entry (s2idle)"; echo "qrtr_print_wakeup_reason: src[0x0:0x9] dst[0x1:0x1] [0 0] service[0x3]"')
        d = self.asleep(True, PATH=path)
        self.until(lambda: "woken: modem: network report" in self.log(), "not asleep")
        self.p.put("calls", "")
        self.p.put("sys/class/net/wlan0/operstate", "down")
        self.p.put("proc/uptime", "1200.00 1")
        self.until(lambda: "up uuid u-1" in self.p.get("calls"), "asleep without a network")
        self.end(d)

    def wifi(self, busy: str = "[64, 40]", hold: int = 30) -> str:
        """A phone with the screen on, on battery, and a quiet Wi-Fi; `ps` holds what the chip was told. Returns the PATH."""
        t = self.p.t
        with open(t / "profile/device.toml", "a") as f:
            f.write(f"\n[power]\nwifi_busy = {busy}\nwifi_full = {hold}\n")
        self.p.put("sys/class/net/wlan0/operstate", "up")
        self.p.put("sys/class/net/wlan0/carrier_changes", 2)
        self.p.put("ps", "")
        self.traffic(0, 0)
        return self.fake(mmcli=":", iw=f'case "$*" in *"set power_save"*) echo "$5" > {t}/ps; echo "$5" >> {t}/calls ;; *"get power_save") echo "Power save: $(cat {t}/ps)" ;; esac')

    def traffic(self, kib: int, packets: int) -> None:
        for way in ("rx", "tx"):
            self.p.put(f"sys/class/net/wlan0/statistics/{way}_bytes", 10**9 + kib * 512)
            self.p.put(f"sys/class/net/wlan0/statistics/{way}_packets", 10**6 + packets // 2)

    def at(self, second: int) -> None:
        self.p.put("proc/uptime", f"{second}.00 1")

    def test_wifi_saves_power_in_the_light_but_not_while_loading(self) -> None:
        path = self.wifi()
        d = self.daemon(PATH=path, EIDOLON_POWER_NO_SUSPEND="1")
        self.until(lambda: self.p.get("ps") == "off", "no full speed at the start")
        self.at(1031)
        self.until(lambda: self.p.get("ps") == "on", "no power save when nothing loads")
        # A little is no reason: 60 KiB and 30 packets a second.
        self.traffic(600, 300)
        self.at(1041)
        time.sleep(0.4)
        self.assertEqual(self.p.get("ps"), "on")
        for what, kib, packets in (("a download", 600 + 700, 300), ("a call", 1300, 300 + 500)):
            with self.subTest(what):
                now = int(float(self.p.get("proc/uptime").split()[0]))
                self.traffic(kib, packets)
                self.at(now + 10)
                self.until(lambda: self.p.get("ps") == "off", "slow")
                self.at(now + 35)
                time.sleep(0.3)
                self.assertEqual(self.p.get("ps"), "off", "too early")
                self.at(now + 41)
                self.until(lambda: self.p.get("ps") == "on", "stays at full speed")
        # The counters start again at 0 with the driver.
        self.traffic(-10**6, -10**6)
        self.at(2000)
        time.sleep(0.3)
        self.assertEqual(self.p.get("ps"), "on")
        self.end(d)
        self.assertEqual(self.p.get("ps"), "off", "left behind")

    def test_wifi_full_speed_whatever_the_traffic(self) -> None:
        path = self.wifi()
        d = self.daemon(PATH=path, EIDOLON_POWER_NO_SUSPEND="1")
        self.until(lambda: self.p.get("ps") == "off", "not started")
        self.at(1031)
        self.until(lambda: self.p.get("ps") == "on", "no power save")
        now = 1031
        asker = subprocess.Popen(["sleep", "60"])
        self.addCleanup(lambda: (asker.kill(), asker.wait()))
        (self.p.t / f"proc/{asker.pid}").mkdir()
        ways = {
            "a charger": (lambda: self.p.put("sys/class/power_supply/usb/online", 1), lambda: self.p.put("sys/class/power_supply/usb/online", 0)),
            "pacman": (lambda: self.p.put("db.lck", ""), lambda: (self.p.t / "db.lck").unlink()),
            "who asked": (lambda: self.p.put("run/wifi-full", asker.pid), lambda: (self.p.t / f"proc/{asker.pid}").rmdir()),
            # NetworkManager switched it off meanwhile, and the chip has to be told again.
            "a new connection": (lambda: (self.p.put("ps", "off"), self.p.put("sys/class/net/wlan0/carrier_changes", 4)), lambda: None),
        }
        for what, (start, end) in ways.items():
            with self.subTest(what):
                start()
                now += 10
                self.at(now)
                self.until(lambda: self.p.get("ps") == "off", "slow")
                end()
                time.sleep(0.2)
                now += 31
                self.at(now)
                self.until(lambda: self.p.get("ps") == "on", "stays at full speed")
        self.end(d)

    def test_wifi_saves_in_the_dark_as_before(self) -> None:
        path = self.wifi()
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        d = self.daemon(PATH=path, EIDOLON_POWER_NO_SUSPEND="1")
        self.until(lambda: self.p.get("ps") == "off", "not started")
        self.at(1011)
        self.until(lambda: self.p.get("ps") == "on", "no power save in the dark")
        self.traffic(10**5, 10**5)
        self.at(1100)
        time.sleep(0.3)
        self.assertEqual(self.p.get("ps"), "on", "the dark has its own rule")
        # NetworkManager connects anew and switches it off.
        self.p.put("ps", "off")
        self.p.put("sys/class/net/wlan0/carrier_changes", 4)
        self.until(lambda: self.p.get("ps") == "on", "off for the rest of the night")
        self.p.put("sys/class/backlight/panel0/brightness", 500)
        self.until(lambda: self.p.get("ps") == "off", "slow when the light comes")
        self.end(d)

    def test_wifi_stays_at_full_speed_without_the_key(self) -> None:
        path = self.wifi()
        with open(self.p.t / "profile/device.toml", "a") as f:
            f.write('wifi_save_lit = "off"\n')
        d = self.daemon(PATH=path, EIDOLON_POWER_NO_SUSPEND="1")
        self.until(lambda: self.p.get("run/level") == "0", "not started")
        self.at(1100)
        time.sleep(0.4)
        self.assertEqual(self.p.get("ps"), "")
        self.end(d)

    def test_a_download_does_not_wait_for_the_end_of_the_nap(self) -> None:
        path = self.wifi(hold=0)
        path = self.fake(udevadm="exec sleep 60")
        d = self.daemon(PATH=path, EIDOLON_POWER_NO_SUSPEND="1", EIDOLON_POWER_NO_UDEV="0", EIDOLON_POWER_TICK="")
        self.until(lambda: self.p.get("ps") == "on", "no power save")
        time.sleep(0.5)   # now in its nap of 10 s
        start = time.monotonic()
        self.traffic(5000, 0)
        self.at(1003)
        self.until(lambda: self.p.get("ps") == "off", "slow")
        self.assertLess(time.monotonic() - start, 6)
        d.kill()

    MODEM = """
import os, socket, struct, sys
class Modem:   # what a QRTR socket and an IMS service answer
    def __init__(self, *a): self.queue = []
    def settimeout(self, t): pass
    def getsockname(self): return (1, 0)
    def sendto(self, data, to):
        f = os.environ["IMS"]
        if to == (1, 0xfffffffe):
            assert data == struct.pack("<5I", 10, 0x12, 0, 0, 0)
            servers = [(0x12, 1, 7, 9), (0x12, 1, 0, 40), (0, 0, 0, 0)]
            self.queue += [(struct.pack("<5I", 4, *x), to) for x in servers]
            return
        assert to == (0, 40), to
        kind, txn, message, size = struct.unpack("<BHHH", data[:7])
        assert kind == 0 and size == len(data) - 7
        ok, more = 0, b""
        if message == 0x90: more = struct.pack("<BHB", 0x11, 1, 1) + struct.pack("<BHB", 0x19, 1, int(open(f).read()))
        elif message == 0x8f:
            tlv, n, value = struct.unpack("<BHB", data[7:])
            assert (tlv, n) == (0x18, 1)
            open(f, "w").write(str(value))
        body = struct.pack("<BHHH", 2, 4, 0, 0) + more
        self.queue.append((struct.pack("<BHHH", 4, 1, message, 0), to))   # an indication first
        self.queue.append((struct.pack("<BHHH", 2, txn, message, len(body)) + body, to))
    def recvfrom(self, n): return self.queue.pop(0)
socket.AF_QIPCRTR = 42
socket.socket = Modem
sys.argv = sys.argv[2:]
exec(compile(sys.stdin.read(), "ims", "exec"))
"""

    def test_calls_leave_lte_by_the_profile_and_come_back(self) -> None:
        t = self.p.t
        self.p.put("voice", 3)
        path = self.fake(python3=f'if [ $# = 5 ]; then echo "$5" > "{t}/voice"; else cat "{t}/voice"; fi', mmcli=":", iw=":")
        with open(t / "profile/device.toml", "a") as f:
            f.write('\n[power]\nmodem_voice = "cs"\n')
        d = self.daemon(PATH=path, EIDOLON_POWER_NO_SUSPEND="1")
        self.until(lambda: self.p.get("voice") == "0", "still over LTE")
        self.end(d)
        self.assertEqual(self.p.get("voice"), "3")

    def test_calls_stay_as_they_are_while_one_is_on(self) -> None:
        t = self.p.t
        self.p.put("voice", 3)
        self.p.put("ring", 1)
        path = self.fake(python3=f'if [ $# = 5 ]; then echo "$5" > "{t}/voice"; else cat "{t}/voice"; fi', iw=":",
                         mmcli=f'case "$*" in *voice-list*) [ ! -e "{t}/ring" ] || echo "/x/Call/0 incoming (active)" ;; esac')
        with open(t / "profile/device.toml", "a") as f:
            f.write('\n[power]\nmodem_voice = "cs"\n')
        env = {"PATH": path, "EIDOLON_POWER_NO_SUSPEND": "1"}
        d = self.daemon(**env)
        self.until(lambda: self.p.get("run/level") == "0", "not started")
        time.sleep(0.5)
        self.assertEqual(self.p.get("voice"), "3")
        self.end(d)
        (t / "ring").unlink()
        d = self.daemon(**env)
        self.until(lambda: self.p.get("voice") == "0", "still over LTE")
        self.p.put("ring", 1)
        self.end(d)   # under a call: left as it is, and not forgotten
        self.assertEqual((self.p.get("voice"), self.p.get("run/voice-was")), ("0", "3"))

    def test_ims_goes_off_by_the_profile_and_comes_back(self) -> None:
        t = self.p.t
        self.p.put("modem.py", self.MODEM)
        self.p.put("ims", 1)
        path = self.fake(python3=f'exec "{sys.executable}" "{t}/modem.py" "$@"', mmcli=":", iw=":")
        env = {"PATH": path, "IMS": f"{t}/ims", "EIDOLON_POWER_NO_SUSPEND": "1"}
        d = self.daemon(**env)
        self.until(lambda: self.p.get("run/level") == "0", "not started")
        time.sleep(0.5)
        self.assertEqual(self.p.get("ims"), "1", "off without being asked")
        self.end(d)
        with open(t / "profile/device.toml", "a") as f:
            f.write('\n[power]\nmodem_ims = "off"\n')
        d = self.daemon(**env)
        self.until(lambda: "IMS in the modem: off\n" in self.log(), "still on")
        self.assertEqual(self.p.get("ims"), "0")
        d.kill()
        d.wait()
        # Killed: the next one knows, also with the key back at "keep".
        self.p.put("profile/device.toml", DEVICE.read_text())
        d = self.daemon(**env)
        self.until(lambda: self.p.get("ims") == "1", "not on again")
        self.until(lambda: not (t / "run/ims-was-on").exists(), "not forgotten")
        self.end(d)

    def test_a_stray_wakeup_costs_no_new_start(self) -> None:
        log = self.p.t / "dmesg"
        log.write_text("PM: suspend entry (s2idle)\nqrtr_print_wakeup_reason: src[0x0:0x9] dst[0x1:0x4001] [0 0] service[0x3]\n")
        self.p.put("sys/kernel/config/usb_gadget/eidolon/UDC", "a600000.dwc3")
        d = self.asleep(True, PATH=self.fake(iw=":", dmesg=f'cat "{log}"'))
        self.until(lambda: self.log().count("woken: modem: network report") == 2, "not asleep again")
        self.assertEqual(self.log().count("suspend\n"), 1)
        self.assertEqual(self.p.get("sys/kernel/config/usb_gadget/eidolon/UDC"), "", "USB back in between")
        self.p.put("sys/class/backlight/panel0/brightness", 500)
        self.until(lambda: self.p.get("sys/kernel/config/usb_gadget/eidolon/UDC") == "a600000.dwc3", "USB not back")
        self.end(d)

    def test_a_call_ends_the_wait(self) -> None:
        t = self.p.t
        self.p.put("calls", "")
        path = self.fake(iw=":", dmesg=":", udevadm="exec sleep 60", mmcli=f'cat "{t}/calls"', gdbus=f"""
            while [ ! -e "{t}/ring" ]; do sleep 0.05; done
            echo "/org/freedesktop/ModemManager1/Modem/0: org.freedesktop.DBus.Properties.PropertiesChanged ('x',)"
            echo "/org/freedesktop/ModemManager1/Modem/0: org.freedesktop.ModemManager1.Modem.Voice.CallAdded (objectpath '/org/freedesktop/ModemManager1/Call/0',)"
            exec sleep 60""")
        app = "sys/fs/cgroup/user.slice/user-1001.slice/user@1001.service/app.slice/app-x.scope/cgroup.freeze"
        self.p.put(app, 0)
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        d = self.daemon(PATH=path, EIDOLON_POWER_NO_UDEV="0", EIDOLON_POWER_TICK="")
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("proc/uptime", "1050.00 1")
        self.until(lambda: self.p.get(app) == "1", "apps not frozen")
        time.sleep(0.5)   # in its nap of 10 s or more
        self.p.put("calls", "/org/freedesktop/ModemManager1/Call/0 incoming (ringing-in)")
        self.p.put("ring", "")
        end = time.monotonic() + 3
        while self.p.get(app) == "1" and time.monotonic() < end:
            time.sleep(0.05)
        self.assertEqual(self.p.get(app), "0", "the call was not noticed at once")
        d.send_signal(signal.SIGTERM)
        self.assertEqual(d.wait(20), 0)
        left = subprocess.run(["pgrep", "-f", f"{t}/bin/"], capture_output=True, text=True).stdout
        self.assertEqual(left, "", "a watcher outlived the daemon")

    def test_an_alarms_command_keeps_it_awake_for_ten_minutes_at_most(self) -> None:
        unit = "sys/fs/cgroup/user.slice/user-1000.slice/user@1000.service/app.slice/eidolon-alarm-x-1.service"
        self.p.put(f"{unit}/cgroup.procs", 5)
        d = self.asleep(False, PATH=self.fake(dmesg=":"))
        self.until(lambda: "staying awake: an alarm's command" in self.log(), "asleep while it runs")
        self.p.put("proc/uptime", "1650.00 1")
        time.sleep(0.4)
        self.assertEqual(self.p.get("sys/power/state"), "")
        self.p.put("proc/uptime", "1701.00 1")
        self.until(lambda: self.p.get("sys/power/state") == "mem", "a hung command holds it for ever")
        self.end(d)

    def trial_phone(self) -> str:
        """A phone that sleeps for half a minute at a time and a modem that sleeps better on LTE; returns the PATH."""
        t = self.p.t
        with open(t / "profile/device.toml", "a") as f:
            f.write("\n[power]\nwake_stray = 0\n")
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        self.p.put("sys/class/rtc/rtc0/wakealarm", "")
        self.p.put("sys/power/mem_sleep", "s2idle [deep]")
        self.p.put("allowed", "2g, 3g, 4g; preferred: 4g")
        (t / "sys/power/state").unlink()
        os.mkfifo(t / "sys/power/state")
        for f in ("modem", "aosd"):
            self.p.put(f"sys/kernel/debug/qcom_stats/{f}", "Accumulated Duration: 0")
        self.stop_sleeping = threading.Event()
        self.addCleanup(self.stop_sleeping.set)

        def sleeper() -> None:
            up, modem = 1000, 0
            while not self.stop_sleeping.wait(0.02):
                left = self.p.get("sys/class/rtc/rtc0/wakealarm")
                if not left.startswith("+"):
                    continue
                time.sleep(0.05)   # the write to "state" waits by now
                n = min(30, int(left))
                up += n
                modem += n * 19200000 // (1 if self.p.get("allowed").startswith("4g") else 3)
                self.p.put("proc/uptime", f"{up}.00 1")
                self.p.put("sys/kernel/debug/qcom_stats/modem", f"Accumulated Duration: {modem}")
                self.p.put("sys/class/rtc/rtc0/wakealarm", "")
                (t / "sys/power/state").read_text()
        threading.Thread(target=sleeper, daemon=True).start()
        return self.fake(
            iw=":", qmicli='echo "IMEI: 123456789012345"; echo "  Cell ID: 77"; echo "IMS: 98765432109876 $3"',
            dmesg='echo "PM: suspend entry (s2idle)"; echo "qrtr_print_wakeup_reason: src[0x0:0x9] dst[0x1:0x1] [0 0] service[0x3]"',
            nmcli=f'echo "nmcli $@" >> "{t}/calls"; case "$*" in *--active) echo "u-1:gsm";; esac',
            mmcli=f"""
                case "$*" in
                    *-K) echo "modem.generic.state                      : connected"
                         echo "modem.generic.access-technologies.value[1] : lte"
                         echo "modem.generic.current-modes              : allowed: $(cat {t}/allowed)"
                         echo "modem.generic.supported-modes.value[1]   : allowed: 4g; preferred: none"
                         echo "modem.generic.supported-modes.value[2]   : allowed: 2g, 3g; preferred: 3g" ;;
                    *set-allowed*) echo "$@" >> "{t}/calls"
                         a="${{3#*=}}"; p="${{4#*=}}"; echo "$a; preferred: ${{p:-none}}" | sed 's/|/, /g' > {t}/allowed ;;
                    *) echo "$@" >> "{t}/calls" ;;
                esac""")

    def trial(self, path: str, *args: str) -> subprocess.Popen:
        return subprocess.Popen(["bash", str(SCRIPT), "modem-trial", *args], stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                env=self.p.env(PATH=path, EIDOLON_POWER_TRIAL="here", EIDOLON_POWER_SETTLE="0", EIDOLON_POWER_STEP="0.1", EIDOLON_POWER_UNPLUG="1"))

    def test_modem_trial_changes_one_thing_at_a_time_and_puts_it_back(self) -> None:
        r = self.trial(self.trial_phone(), "1")
        out = r.communicate(timeout=60)[0]
        self.assertEqual(r.returncode, 0, out)
        table = [x.split() for x in out.split("woken\n")[-1].splitlines()]
        self.assertEqual([x[0] for x in table[:6]], ["as-is", "lte", "3g", "no-data", "reports", "as-is"])
        self.assertEqual(" ".join(table[0]), "as-is connected, lte 20 s, 33 % 0 % 60 of 60 s 1")
        self.assertEqual(" ".join(table[1]), "lte connected, lte 60 s, 100 % 0 % 60 of 60 s 1")
        calls = [x for x in self.p.get("calls").splitlines() if "active" not in x]
        back = "-m any --set-allowed-modes=2g|3g|4g --set-preferred-mode=4g"
        quiet, loud = ("-m any --signal-setup-thresholds=rssi-threshold=" + x for x in ("100", "0"))
        self.assertEqual([c.replace("-m any --voice-list-calls", "") for c in calls if "voice" not in c], [
            quiet, "-m any --set-allowed-modes=4g", back, "-m any --set-allowed-modes=2g|3g --set-preferred-mode=3g", back,
            "nmcli connection down uuid u-1", "nmcli connection up uuid u-1", loud, quiet, loud])
        self.assertEqual(self.p.get("sys/power/mem_sleep"), "deep")
        self.assertEqual(self.p.get("run/modem-trial.undo"), "")
        for private in ("123456789012345", "98765432109876", "Cell"):
            self.assertNotIn(private, out)
        self.assertIn("IMS: (number) --imsa-get-ims-registration-status", out)

    def test_modem_trial_without_the_second_slot(self) -> None:
        path = self.trial_phone()
        self.fake(qmicli=f'echo "qmicli $3" >> "{self.p.t}/calls"')
        out = self.trial(path, "1", "sim2").communicate(timeout=60)[0]
        self.assertIn("\nsim2      connected, lte", out)
        self.assertEqual([x for x in self.p.get("calls").splitlines() if "sim-power" in x],
                         ["qmicli --uim-sim-power-off=2", "qmicli --uim-sim-power-on=2"])

    def test_modem_trial_changes_the_voice_and_usage_preference_and_puts_them_back(self) -> None:
        path = self.trial_phone()
        self.fake(python3=f'shift 3; echo "nas $*" >> "{self.p.t}/calls"; [ $# = 2 ] || case "$1" in voice) echo 3 ;; usage) echo 1 ;; esac')
        out = self.trial(path, "1", "csvoice", "datacentric").communicate(timeout=60)[0]
        self.assertIn("\ncsvoice   connected, lte", out)
        self.assertIn("\ndatacentric connected, lte", out)
        self.assertEqual([x for x in self.p.get("calls").splitlines() if x.startswith("nas")],
                         ["nas voice", "nas voice 0", "nas voice 3", "nas usage", "nas usage 2", "nas usage 1"])

    def test_modem_trial_puts_calls_back_only_after_the_call(self) -> None:
        t = self.p.t
        path = self.trial_phone()
        self.assertIn('later "call_over; nas_pref $1 $V"', SCRIPT.read_text())
        self.p.put("run/modem-trial.undo", "call_over; nas_pref voice 3")
        self.p.put("ring", 2)   # asked so many times before it is over
        self.fake(python3=f'shift 3; echo "nas $*" >> "{t}/calls"', mmcli=f"""n=$(cat "{t}/ring")
            if [ "$n" = 0 ]; then echo over; else echo $((n - 1)) > "{t}/ring"; echo "/x/Call/0 incoming (active)"; fi >> "{t}/calls"
            [ "$n" = 0 ] || echo "/x/Call/0 incoming (active)"
""")
        subprocess.run(["bash", str(SCRIPT), "modem-trial", "undo"], check=True, timeout=30, capture_output=True,
                       env=self.p.env(PATH=path, EIDOLON_POWER_STEP="0"))
        call = "/x/Call/0 incoming (active)"
        self.assertEqual([x for x in self.p.get("calls").splitlines() if x], [call, call, "over", "nas voice 3"])

    def test_modem_trial_without_ims(self) -> None:
        path = self.trial_phone()
        self.p.put("modem.py", self.MODEM)
        self.p.put("ims", 1)
        self.fake(python3=f'echo "ims $3" >> "{self.p.t}/calls"; exec "{sys.executable}" "{self.p.t}/modem.py" "$@"')
        os.environ["IMS"] = f"{self.p.t}/ims"
        self.addCleanup(os.environ.pop, "IMS")
        out = self.trial(path, "1", "ims").communicate(timeout=60)[0]
        self.assertIn("\nims       connected, lte", out)
        self.assertEqual([x for x in self.p.get("calls").splitlines() if x.startswith("ims")], ["ims off", "ims on"])
        self.assertEqual(self.p.get("ims"), "1")

    def test_modem_trial_ends_with_the_light_and_undoes_after_a_crash(self) -> None:
        path = self.trial_phone()
        for how in ("light", "kill"):
            with self.subTest(how):
                self.p.put("sys/class/backlight/panel0/brightness", 0)
                r = self.trial(path, "60", "lte")
                self.until_quiet(lambda: self.p.get("allowed").startswith("4g"))
                time.sleep(0.3)
                if how == "light":
                    self.p.put("sys/class/backlight/panel0/brightness", 300)
                    self.assertIn("done, early: the screen came on", r.communicate(timeout=30)[0])
                else:
                    r.kill()
                    r.communicate()
                    self.assertTrue(self.p.get("allowed").startswith("4g"))
                    subprocess.run(["bash", str(SCRIPT), "modem-trial", "undo"], env=self.p.env(PATH=path, EIDOLON_POWER_STEP="0.1"), check=True, timeout=30)
                self.assertEqual(self.p.get("allowed"), "2g, 3g, 4g; preferred: 4g")
                self.assertEqual(self.p.get("sys/power/mem_sleep"), "deep")

    def until_quiet(self, what) -> None:
        end = time.monotonic() + 20
        while not what():
            self.assertLess(time.monotonic(), end)
            time.sleep(0.02)

    def test_wda_message_has_what_the_driver_reads(self) -> None:
        # The driver takes IFLA_LINK without looking whether it is there.
        import struct
        import sys
        self.p.put("sys/class/net/qmapmux0.0/x", "")
        path = self.fake(python3=f"""cat > "{self.p.t}/code"; shift 2; exec {sys.executable} -c '
import socket, sys
class S:
    def __init__(self, *a): pass
    def settimeout(self, t): pass
    def send(self, b): print(b.hex())
    def recv(self, n): return bytes(20)
socket.socket = S
socket.if_nametoindex = lambda n: {{"qmapmux0.0": 9, "rmnet_ipa0": 4}}[n]
exec(open("{self.p.t}/code").read())' "$@" """)
        fn = SCRIPT.read_text()
        for word, message in (("on", 4), ("off", 5)):
            code = fn[fn.index("wda() {"):fn.index("modem_snapshot() {")]
            r = subprocess.run(["bash", "-c", f'prof() {{ echo "$3"; }}; SYS={self.p.t}/sys; {code}\nwda {word}'], env=self.p.env(PATH=path), capture_output=True, text=True)
            self.assertEqual((r.returncode, r.stderr), (0, ""))
            b = bytes.fromhex(r.stdout.strip())
            self.assertEqual(struct.unpack_from("IHH", b), (len(b), 16, 5))
            self.assertEqual(struct.unpack_from("i", b, 20)[0], 9)
            attrs, at = {}, 32
            while at < len(b):
                n, kind = struct.unpack_from("HH", b, at)
                attrs[kind] = b[at + 4:at + n]
                at += (n + 3) & ~3
            self.assertEqual(attrs[5], struct.pack("I", 4))
            self.assertIn(b"rmnet\0", attrs[18])
            self.assertTrue(attrs[18].endswith(struct.pack("HH", 24, 3) + struct.pack("BBHiIII", message, 0, 0, 16, 0, 1, 4)))

    def test_real_time_threads_get_no_clock_boost_while_it_runs(self) -> None:
        rt = "proc/sys/kernel/sched_util_clamp_min_rt_default"
        self.p.put(rt, 1024)
        d = self.daemon()
        self.until(lambda: self.p.get(rt) == "0", "boost not off")
        self.end(d)
        self.assertEqual(self.p.get(rt), "1024")

    SWITCH = "sys/devices/system/cpu/qcom_lpm/parameters/sleep_disabled"

    def deep_cores(self, on: bool = True) -> subprocess.Popen:
        if on:
            self.p.put("profile/device.toml", DEVICE.read_text() + '\n[power]\ncpu_sleep = "on"\n')
        d = self.daemon()
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        return d

    def test_cores_sleep_deeply_while_it_runs_and_not_at_once(self) -> None:
        self.p.put(self.SWITCH, 1)
        self.p.put("proc/uptime", "60.00 1")
        d = self.deep_cores()
        time.sleep(0.3)
        self.assertEqual(self.p.get(self.SWITCH), "1", "before there was time to log in")
        self.p.put("proc/uptime", "200.00 1")
        self.until(lambda: "deep sleep of the cores: on" in self.log(), "not switched")
        self.assertEqual(self.p.get(self.SWITCH), "0")
        self.end(d)
        self.assertEqual(self.p.get(self.SWITCH), "1")

    def test_cores_are_left_alone_unless_the_profile_asks(self) -> None:
        self.p.put(self.SWITCH, 1)
        d = self.deep_cores(False)
        time.sleep(0.3)
        self.assertEqual(self.p.get(self.SWITCH), "1")
        self.end(d)

    def test_a_kernel_without_the_switch_goes_on_as_before(self) -> None:
        d = self.deep_cores()
        self.until(lambda: "this kernel has no switch" in self.log(), "not said")
        self.end(d)
        self.assertFalse((self.p.t / self.SWITCH).exists())
        self.assertEqual(self.log().count("no switch"), 1)

    def test_a_switch_on_already_is_not_turned_off(self) -> None:
        self.p.put(self.SWITCH, 0)
        d = self.deep_cores()
        self.until(lambda: "on already" in self.log(), "not said")
        self.end(d)
        self.assertEqual(self.p.get(self.SWITCH), "0")

    def test_measure_shows_how_the_cores_slept(self) -> None:
        cpu = "sys/devices/system/cpu"
        self.p.put(self.SWITCH, 1)
        self.p.put(f"{cpu}/cpuidle/current_governor", "qcom-cpu-lpm")
        def states(wfi: int, deep: int, n: int) -> None:
            for c in (0, 1):
                for i, (name, us) in enumerate((("WFI", wfi), (f"cluster{c}-c4", deep))):
                    self.p.put(f"{cpu}/cpu{c}/cpuidle/state{i}/name", name)
                    self.p.put(f"{cpu}/cpu{c}/cpuidle/state{i}/time", us)
                    self.p.put(f"{cpu}/cpu{c}/cpuidle/state{i}/usage", n)
        states(0, 0, 0)
        self.p.put("users/1000/eidolon-sound-rest", "blocks of 4096 frames, 12 a second")
        (self.p.t / "log").write_text("")
        tmp = self.p.t / "tmp"
        tmp.mkdir()
        with subprocess.Popen(["bash", str(SCRIPT), "measure", "10"], env=self.p.env(TMPDIR=str(tmp)), stdout=subprocess.PIPE, text=True) as m:
            self.until(lambda: sum(len(f.read_text().splitlines()) for f in tmp.glob("*/ia")) == 4, "not begun")
            states(6_000_000, 3_000_000, 500)
            self.p.put("proc/uptime", "1010.00 1")
            out, _ = m.communicate(timeout=20)
        self.assertIn("cores asleep: deep sleep off (governor qcom-cpu-lpm)", out)
        self.assertIn("  WFI, 2 cores: 60.0 % of the time, 100 times a second", out)
        self.assertIn("  cluster1-c4, 1 cores: 30.0 % of the time, 50 times a second", out)
        self.assertIn("  all cores together woke 200 times a second\nsound: blocks of 4096 frames, 12 a second\n", out)

    def test_memory_bus_is_not_pinned_at_top_while_it_runs(self) -> None:
        d = "sys/devices/system/cpu/bus_dcvs/DDR"
        self.p.put(f"{d}/boost_freq", 4761000)
        self.p.put(f"{d}/hw_min_freq", 547000)
        qos = "sys/devices/system/cpu/bus_dcvs/DDRQOS"   # two levels, 0 and 1
        self.p.put(f"{qos}/boost_freq", 1)
        self.p.put(f"{qos}/hw_min_freq", 0)
        daemon = self.daemon()
        self.until(lambda: self.p.get(f"{d}/boost_freq") == "547000", "bus still pinned")
        self.until(lambda: self.p.get(f"{qos}/boost_freq") == "0", "memory priority still pinned")
        self.end(daemon)
        self.assertEqual(self.p.get(f"{d}/boost_freq"), "4761000")
        self.assertEqual(self.p.get(f"{qos}/boost_freq"), "1")

    def test_wifi_sleep_drops_usb_and_puts_it_back(self, push: str = "off") -> None:
        self.suspend_profile(f'suspend_push = "{push}"\n' if push == "on" else "")
        self.p.put("sys/class/power_supply/usb/online", 1)   # a cable does not keep it awake
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        self.p.put("sys/class/net/wlan0/operstate", "up")
        self.p.put("sys/class/net/wlan0/phy80211/name", "phy0")
        self.p.put("sys/kernel/config/usb_gadget/eidolon/UDC", "a600000.dwc3")
        self.p.put("sys/class/usb_role/dwc3/role", "device")
        self.p.put("proc/sys/net/ipv6/conf/wlan0/disable_ipv6", 0)
        self.p.put("sys/power/mem_sleep", "s2idle [deep]")
        self.p.put("sys/power/wakeup_count", 7)
        self.p.put("sys/power/state", "")
        seen = self.p.t / "seen"
        self.p.put("bin/iw", '#!/bin/sh\necho "$@" >> "%s"' % seen)
        (self.p.t / "bin/iw").chmod(0o755)
        self.p.put("sys/class/net/wlan0/address", "02:00:00:00:00:01")
        self.daemon(PATH=f"{self.p.t / 'bin'}:{os.environ['PATH']}")
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("proc/uptime", "1100.00 1")
        self.until(lambda: self.p.get("sys/power/state") == "mem", "no suspend")
        # "awake" comes after everything is put back; USB returns before mem_sleep does.
        self.until(lambda: "awake" in self.log(), "not awake")
        self.assertEqual(self.p.get("sys/kernel/config/usb_gadget/eidolon/UDC"), "a600000.dwc3")
        self.assertEqual(self.p.get("sys/class/usb_role/dwc3/role"), "device")
        self.assertEqual(self.p.get("proc/sys/net/ipv6/conf/wlan0/disable_ipv6"), "0")
        self.assertEqual(self.p.get("sys/power/mem_sleep"), "deep")
        self.assertIn("wowlan enable magic-packet", seen.read_text())
        self.assertEqual("patterns 02:00:00:00:00:01:-:-:-:-:-:-:08:00:" in seen.read_text(), push == "on")

    def test_wifi_sleep_wakes_for_tcp_only_when_asked(self) -> None:
        self.test_wifi_sleep_drops_usb_and_puts_it_back(push="on")

    def filtered(self, apf: str, extra: str = "") -> tuple[subprocess.Popen, list[str]]:
        """One sleep over Wi-Fi with this eidolon-apf: what it was asked, and the state written."""
        t = self.p.t
        self.suspend_profile(extra)
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        self.p.put("sys/class/net/wlan0/operstate", "up")
        self.p.put("sys/class/net/wlan0/phy80211/name", "phy0")
        path = self.fake(iw=":", **{"eidolon-apf": f'echo "$* [$(cat "{t}/sys/power/state")]" >> "{t}/apf"; {apf}'})
        d = self.daemon(PATH=path)
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("proc/uptime", "1100.00 1")
        self.until(lambda: "awake" in self.log(), "not awake")
        self.assertEqual(self.p.get("sys/power/state"), "mem")
        return d, self.p.get("apf").splitlines()

    def test_the_wifi_filter_is_there_for_the_sleep_only(self) -> None:
        d, asked = self.filtered('[ "$3" != count ] || echo "9 frames seen, 7 dropped"')
        self.assertEqual(asked, ["--interface wlan0 --no-ipv6 on []", "--interface wlan0 count [mem]", "--interface wlan0 off [mem]"])
        self.assertIn("Wi-Fi filter: 9 frames seen, 7 dropped", self.log())
        self.assertFalse((self.p.t / "run/wifi-filter").exists())
        self.end(d)

    def test_a_filter_that_does_not_load_changes_nothing(self) -> None:
        d, asked = self.filtered('echo "eidolon-apf: no such command" >&2; exit 1')
        self.assertEqual(asked, ["--interface wlan0 --no-ipv6 on []", "--interface wlan0 off []"])
        self.assertIn("no Wi-Fi filter for this sleep: eidolon-apf: no such command", self.log())
        self.assertFalse((self.p.t / "run/wifi-filter").exists())
        self.end(d)

    def test_tcp_only_from_the_push_server_when_asked(self) -> None:
        d, asked = self.filtered(":", 'suspend_push = "on"\nsuspend_push_from = [2586, 443]\n')
        self.assertEqual(asked[0], "--interface wlan0 --no-ipv6 --tcp-from 2586 --tcp-from 443 on []")
        self.end(d)

    def test_a_filter_left_behind_comes_out_when_wifi_is_back(self) -> None:
        apf = self.p.t / "apf"
        self.p.put("run/wifi-filter", "wlan0")
        self.p.put("sys/class/net/wlan0/operstate", "down")
        d = self.daemon(PATH=self.fake(**{"eidolon-apf": f'echo "$3" >> "{apf}"'}))
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        time.sleep(0.3)
        self.assertFalse(apf.exists(), "asked without Wi-Fi")
        self.p.put("sys/class/net/wlan0/operstate", "up")
        self.until(lambda: not (self.p.t / "run/wifi-filter").exists(), "still there")
        self.assertEqual(self.p.get("apf").split(), ["count", "off"])
        self.end(d)

    def test_a_download_goes_on_and_the_modem_is_quiet_in_the_dark(self) -> None:
        self.p.put("profile/device.toml", DEVICE.read_text() + "\n[power]\npartial_sleep = 30\n")
        user = "sys/fs/cgroup/user.slice/user-1001.slice/user@1001.service"
        get, idle = f"{user}/app.slice/eidolon-get.scope", f"{user}/app.slice/eidolon-idle.scope"
        for g, pid in ((get, 11), (idle, 12)):
            self.p.put(f"{g}/cgroup.freeze", 0)
            self.p.put(f"{g}/cgroup.procs", pid)
        fd = self.p.t / "proc/11/fd"
        fd.mkdir(parents=True)
        (fd / "7").symlink_to("/home/u/file.iso.part")
        seen = self.p.t / "mmcli"
        self.p.put("bin/mmcli", '#!/bin/sh\necho "$3" >> "%s"' % seen)
        (self.p.t / "bin/mmcli").chmod(0o755)
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        d = self.daemon(PATH=f"{self.p.t / 'bin'}:{os.environ['PATH']}")
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("proc/uptime", "1100.00 1")
        self.until(lambda: self.p.get(f"{idle}/cgroup.freeze") == "1", "not frozen")
        self.assertEqual(self.p.get(f"{get}/cgroup.freeze"), "0", "frozen while downloading")
        self.until(lambda: seen.exists() and "rssi-threshold=100" in seen.read_text(), "modem not quiet")
        self.p.put("sys/class/backlight/panel0/brightness", 100)
        self.until(lambda: seen.read_text().split()[-1].endswith("=0"), "modem still quiet")
        self.end(d)

    def test_no_suspend_unless_the_profile_says_so(self) -> None:
        self.p.put("profile/device.toml", DEVICE.read_text() + '\n[power]\nsuspend = "off"\n')
        self.p.put("sys/class/backlight/panel0/brightness", 0)
        d = self.daemon()
        self.until(lambda: self.p.get("run/level") == "0", "no level 0")
        self.p.put("proc/uptime", "5000.00 1")
        self.until(lambda: self.p.get("run/level") == "3", "not dark")
        time.sleep(0.4)
        self.assertEqual(self.p.get("sys/power/state"), "")
        self.end(d)

    def test_a_killed_daemon_does_not_lower_the_gpu_for_good(self) -> None:
        self.p.put("sys/class/thermal/thermal_zone1/temp", 80000)
        d = self.daemon()
        self.until(lambda: self.p.gpu() == 4, "gpu not limited")
        d.kill()
        d.wait()
        self.p.put("sys/class/thermal/thermal_zone1/temp", 50000)
        self.end_after_cool = self.daemon()
        self.until(lambda: self.p.gpu() == 0, "gpu still limited")
        self.end(self.end_after_cool)

    def test_never_touches_the_kernels_protection(self) -> None:
        s = SCRIPT.read_text()
        for word in ("thermal_pwrlevel", "cooling_device", "trip_point", "cur_state", "max_gpuclk", "input_current", "charge_control"):
            self.assertNotIn(word, s)
        for line in s.splitlines():
            if "put " in line and "$" in line and not line.lstrip().startswith("#"):
                self.assertNotIn("thermal", line)

    def test_no_profile_no_limits(self) -> None:
        for f in ("soc", "device"):
            (self.p.t / f"profile/{f}.toml").unlink()
        r = subprocess.run(["bash", str(SCRIPT), "daemon"], env=self.p.env(), capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 1)
        self.assertIn("no [power.cap]", r.stderr)
        self.assertEqual({n: self.p.max(n) for n in TOP}, TOP)

    def test_measure_reads_only(self) -> None:
        before = {f: f.read_bytes() for f in self.p.t.rglob("*") if f.is_file()}
        env = self.p.env()
        with subprocess.Popen(["bash", str(SCRIPT), "measure", "1"], env=env, stdout=subprocess.PIPE, text=True) as m:
            # The clock moves on until the script is done: it may start measuring late.
            for now in range(1002, 1062, 2):
                time.sleep(0.3)
                if m.poll() is not None:
                    break
                self.p.put("proc/uptime", f"{now}.00 1")
            else:
                m.kill()
            out, _ = m.communicate(timeout=20)
        self.assertIn("battery draw: average 1000 mW", out)   # 250 mA at 4 V
        self.assertIn("highest 50 C", out)
        after = {f: f.read_bytes() for f in self.p.t.rglob("*") if f.is_file()}
        before.pop(self.p.t / "proc/uptime"), after.pop(self.p.t / "proc/uptime")
        self.assertEqual(before, after)

    def test_trial_gives_the_screen_and_the_clocks_back(self) -> None:
        done = threading.Event()

        def clock() -> None:   # ten times real time
            t = 1000
            while not done.wait(0.1):
                self.p.put("proc/uptime", f"{t}.00 1")
                t += 1
        th = threading.Thread(target=clock, daemon=True)   # a failure must not hang the run
        th.start()
        dark = []
        env = self.p.env(EIDOLON_POWER_SETTLE="0", EIDOLON_POWER_UNPLUG="2")
        for stop_early in (False, True):
            with subprocess.Popen(["bash", str(SCRIPT), "trial", "3", "2", "4"], env=env, stdout=subprocess.PIPE,
                                  stderr=subprocess.STDOUT, text=True) as x:
                if stop_early:
                    self.until_dark()
                    x.terminate()
                out, _ = x.communicate(timeout=60)
            dark.append(out)
            self.assertIn("trial: done", out, f"stop_early={stop_early} rc={x.returncode}")
            self.assertNotIn("unbound", out)
            self.assertEqual(self.p.get("sys/class/backlight/panel0/brightness"), "1000")
            self.assertEqual({n: self.p.max(n) for n in TOP}, TOP)
        done.set()
        th.join()
        self.assertEqual(dark[0].count("== with"), 4)
        self.assertIn("eidolon-power: level 2 ", dark[0])
        self.assertIn("eidolon-power: level 4 ", dark[0])
        self.assertIn("screen off", dark[0])

    def until_dark(self) -> None:
        for _ in range(400):
            if self.p.get("sys/class/backlight/panel0/brightness") == "0":
                return
            time.sleep(0.02)
        self.fail("the trial did not switch the screen off")

    def suspend_test(self, stage: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(SCRIPT), "suspend-test", stage], capture_output=True, text=True, timeout=20,
                              env=self.p.env(PATH=self.fakes(), EIDOLON_ANDROID_BASE=str(self.p.t / "android")))

    def test_suspend_test_goes_only_as_far_as_asked(self) -> None:
        self.p.put("sys/power/pm_test", "[none] core processors platform devices freezer")
        self.p.put("sys/power/mem_sleep", "[s2idle]")
        r = self.suspend_test("devices")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.p.get("sys/power/state"), "mem")
        self.assertEqual(self.p.get("sys/power/pm_test"), "none")   # put back, or no suspend would ever be real
        self.p.put("sys/power/state", "")
        self.p.put("sys/power/pm_test", "[none] core processors platform devices freezer")
        self.assertIn("skipped", self.suspend_test("core").stdout)
        # Without a clock to wake it, or with the container running, it does not try.
        self.assertIn("no clock", self.suspend_test("real").stderr)
        self.p.put("sys/class/rtc/rtc0/wakealarm", "")
        self.p.put("android/mini/pid", "1 2")
        self.assertIn("container", self.suspend_test("real").stderr)
        self.assertEqual(self.p.get("sys/power/state"), "")
        (self.p.t / "android/mini/pid").unlink()
        self.assertEqual(self.suspend_test("real").returncode, 0)
        self.assertEqual(self.p.get("sys/power/state"), "mem")
        # The kernel counted no sleep: not a success.
        self.p.put("sys/power/suspend_stats/success", 3)
        self.assertEqual(self.suspend_test("real").returncode, 1)

    def fakes(self) -> str:
        # Never the real ones: they would change the Wi-Fi of the PC the tests run on.
        for n in ("iw", "nmcli"):
            self.p.put(f"bin/{n}", f'#!/bin/sh\necho "{n} $*" >> "{self.p.t}/calls"\n[ ! -e "{self.p.t}/{n}-fails" ]')
            (self.p.t / "bin" / n).chmod(0o755)
        self.p.put("sys/class/net/wlan0/phy80211/name", "phy0")
        self.p.put("calls", "")
        return f"{self.p.t}/bin:{os.environ['PATH']}"

    def suspend_trial(self, **env: str) -> str:
        env = {"PATH": self.fakes(), "EIDOLON_POWER_ENDED": "0", **env}
        r = subprocess.run(["bash", str(SCRIPT), "suspend-trial"], capture_output=True, text=True, timeout=30,
                           env=self.p.env(EIDOLON_ANDROID_BASE=str(self.p.t / "android"), EIDOLON_POWER_UNPLUG="1",
                                          EIDOLON_POWER_STEP="0", EIDOLON_POWER_BLINK="0.01", **env))
        self.assertIn("trial: done", r.stdout)
        self.assertEqual(self.p.get("sys/class/backlight/panel0/brightness"), "1000")
        return r.stdout

    def test_suspend_trial_only_without_the_cable(self) -> None:
        usb = "sys/bus/platform/devices/a600000.dwc3/power/runtime_status"
        self.p.put(usb, "active")
        self.p.put("sys/class/power_supply/usb/online", 1)
        self.assertIn("still on external power", self.suspend_trial())
        self.p.put("sys/class/power_supply/usb/online", 0)
        self.assertIn("USB stays awake", self.suspend_trial())
        self.assertEqual(self.p.get("sys/power/state"), "")

    def test_suspend_trial_stops_at_the_first_failure(self) -> None:
        self.p.put("sys/power/pm_test", "[none] core platform freezer")   # no "devices" here
        self.p.put("sys/power/mem_sleep", "s2idle [deep]")
        out = self.suspend_trial()
        self.assertIn("######## 2 devices", out)
        self.assertIn("devices failed, stopping here", out)
        self.assertNotIn("######## 3", out)
        self.assertEqual(out.count("-- devices, try"), 3)
        calls = self.p.get("calls").splitlines()   # Wi-Fi off for the last try only, and back on
        self.assertEqual([c for c in calls if c.startswith("nmcli")], ["nmcli radio wifi off", "nmcli radio wifi on"])

    def test_wifi_stays_connected_asleep(self) -> None:
        self.p.put("sys/power/pm_test", "[none] core processors platform devices freezer")
        self.p.put("sys/power/mem_sleep", "s2idle [deep]")
        self.assertIn("stays connected", self.suspend_test("devices").stdout)
        self.assertEqual(self.p.get("calls"), "iw phy phy0 wowlan enable any")
        self.p.put("iw-fails", "")
        self.p.put("sys/power/pm_test", "[none] core processors platform devices freezer")
        r = self.suspend_test("devices")   # no trigger is no reason not to test
        self.assertIn("no wake trigger", r.stdout)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.p.get("calls").splitlines()[1:], ["iw phy phy0 wowlan enable magic-packet"])

    def test_sleep_trial_measures_the_battery(self) -> None:
        self.p.put("sys/class/rtc/rtc0/wakealarm", "")
        self.p.put("sys/power/suspend_stats/success", 3)
        self.p.put("sys/class/power_supply/battery/charge_counter", 3000000)
        self.p.put("sys/kernel/debug/qcom_stats/cxsd", "Count: 5")
        r = subprocess.run(["bash", str(SCRIPT), "sleep-trial", "1"], capture_output=True, text=True, timeout=30,
                           env=self.p.env(PATH=self.fakes(), EIDOLON_ANDROID_BASE=str(self.p.t / "android"), EIDOLON_POWER_UNPLUG="1",
                                          EIDOLON_POWER_STEP="0", EIDOLON_POWER_SETTLE="0", EIDOLON_POWER_ENDED="0", EIDOLON_POWER_TRIES="2"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("sleep 2: called off", r.stdout)     # the count of the kernel did not grow
        self.assertIn("battery charge: 3000000 -> 3000000, 4000 mV", r.stdout)
        self.assertEqual(r.stdout.count("Count: 5"), 2)
        self.assertIn("trial: done", r.stdout)
        self.assertEqual(self.p.get("sys/power/state"), "mem")
        self.assertEqual(self.p.get("sys/class/rtc/rtc0/wakealarm"), "0")
        self.assertEqual(self.p.get("sys/class/backlight/panel0/brightness"), "1000")

    def test_wakeups_of_one_name_are_kept_apart(self) -> None:
        for i, n in enumerate((13000, 5, 7)):
            self.p.put(f"sys/class/wakeup/wakeup{i}/name", "qrtr_ws")
            self.p.put(f"sys/class/wakeup/wakeup{i}/event_count", n)
        with subprocess.Popen(["bash", str(SCRIPT), "measure", "1"], env=self.p.env(), stdout=subprocess.PIPE, text=True) as m:
            time.sleep(0.5)
            self.p.put("sys/class/wakeup/wakeup1/event_count", 9)
            self.p.put("proc/uptime", "1002.00 1")
            out, _ = m.communicate(timeout=20)
        self.assertEqual(out.split("most wakeup events:\n")[1], "  4 qrtr_ws (wakeup1)\n")

    def test_trial_measures_nothing_on_the_cable(self) -> None:
        self.p.put("sys/class/power_supply/usb/online", 1)
        r = subprocess.run(["bash", str(SCRIPT), "trial", "1"], env=self.p.env(EIDOLON_POWER_UNPLUG="1"),
                           capture_output=True, text=True, timeout=20)
        self.assertIn("still on external power", r.stdout)
        self.assertEqual(self.p.get("sys/class/backlight/panel0/brightness"), "1000")

    def test_status(self) -> None:
        r = subprocess.run(["bash", str(SCRIPT), "status"], env=self.p.env(), capture_output=True, text=True, timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("the daemon is not running", r.stdout)
        self.assertIn("3 zones", r.stdout)

    def test_in_the_root(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        self.assertIn('"once /usr/local/bin/eidolon-power daemon"', s)
        self.assertIn("multi-user.target.wants/eidolon-power.service", s)
        self.assertIn("After=eidolon-governor.service", s)
        self.assertIn('"$root/usr/lib/eidolon/profile/soc.toml"', s)


if __name__ == "__main__":
    unittest.main()
