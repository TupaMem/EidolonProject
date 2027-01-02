"""The on-screen installer: eidolon-installer, eidolon-ui, the root and image parts (no phone)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts/arch/eidolon-installer.sh"
PROFILES = ROOT / "scripts/arch/install.profiles"
UI = ROOT / "ci/live/tools/eidolon-ui"


def lib(code: str, env: dict | None = None, stdin: str | None = None) -> subprocess.CompletedProcess:
    """Runs CODE after sourcing eidolon-installer's functions only."""
    e = dict(os.environ, EIDOLON_INSTALLER_LIB="1", EIDOLON_INSTALL_PROFILES=str(PROFILES))
    e.update(env or {})
    return subprocess.run(["bash", "-c", f'. "{INSTALLER}"\n{code}'], env=e, capture_output=True,
                          text=True, input=stdin, timeout=60)


def fake_nmcli(d: Path) -> dict:
    (d / "bin").mkdir()
    (d / "bin/nmcli").write_text('#!/bin/sh\necho "$*" >> "$NMLOG"\nexit 0\n')
    (d / "bin/nmcli").chmod(0o755)
    return {"PATH": f"{d / 'bin'}:{os.environ['PATH']}", "EIDOLON_NM_DIR": str(d / "nm"), "NMLOG": str(d / "log")}


class InstallerBackEndTests(unittest.TestCase):
    def test_scripts_parse_and_are_executable(self) -> None:
        for n in ("eidolon-installer", "eidolon-modem-auto"):
            p = ROOT / f"scripts/arch/{n}.sh"
            subprocess.run(["bash", "-n", str(p)], check=True)
            self.assertTrue(os.access(p, os.X_OK), p)

    def test_ssid_as_bytes_and_key_file_escapes(self) -> None:
        r = lib('ssid_bytes "home"; echo; ssid_bytes "Сосед 5G"; echo; kf_escape " a\\b"; echo')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.splitlines(), [
            "104;111;109;101;",
            "208;161;208;190;209;129;208;181;208;180;32;53;71;",
            "\\sa\\\\b"])

    def test_profiles_format(self) -> None:
        ids = []
        for line in PROFILES.read_text().splitlines():
            if not line or line.startswith("#"):
                continue
            f = line.split("\t")
            self.assertEqual(len(f), 6, line)  # the English title, the screen
            self.assertRegex(f[0], r"^[a-z0-9-]+$")
            self.assertRegex(f[4], r"^[ -~]+$")
            self.assertIn(f[5], ("pkgs", "desktop"))
            self.assertIn(f[1], ("0", "1"))
            self.assertRegex(f[3], r"^[a-z0-9@._+-]+( [a-z0-9@._+-]+)*$")
            ids.append(f[0])
        self.assertIn("base", ids)
        src = {"EIDOLON_PKG_SRC": str(ROOT / "packages")}
        r = lib("packages_for base dev", src)
        self.assertEqual(r.stdout.strip(), "sudo nano htop curl git eidolon-turnip-kgsl pipewire pipewire-audio pipewire-pulse pipewire-alsa wireplumber alsa-ucm-conf alsa-utils modemmanager libqmi libmbim bluez bluez-utils eidolon-rmnet eidolon-modemmanager chatty gnome-calls eidolon-calls eidolon-bluetooth eidolon-sensors firefox eidolon-mobile-config-firefox eidolon-android eidolon-android-window eidolon-update base-devel")
        for bad in ("nope", "../x", "a;b"):
            self.assertNotEqual(lib(f"packages_for '{bad}'", src).returncode, 0, bad)

    def test_join_writes_a_private_key_file(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            env = fake_nmcli(t)
            r = lib('join "My Net" WPA2', env, stdin=" pa\\ss word\n")
            self.assertEqual(r.returncode, 0, r.stderr)
            files = list((t / "nm").glob("eidolon-*.nmconnection"))
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
            kf = files[0].read_text()
            self.assertIn("id=eidolon My Net\n", kf)
            self.assertIn("ssid=77;121;32;78;101;116;\n", kf)
            self.assertIn("key-mgmt=wpa-psk\n", kf)
            self.assertIn("psk=\\spa\\\\ss word\n", kf)
            self.assertIn("connection up uuid", (t / "log").read_text())
            # A second try for the same network replaces the first one.
            r = lib('join "My Net" WPA3', env, stdin="password2\n")
            self.assertEqual(r.returncode, 0, r.stderr)
            files = list((t / "nm").glob("eidolon-*.nmconnection"))
            self.assertEqual(len(files), 1)
            self.assertIn("key-mgmt=sae\n", files[0].read_text())
            # The password is in the file only, never on nmcli's command line.
            self.assertNotIn("password2", (t / "log").read_text())

    def test_join_refuses_short_passwords_and_enterprise(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            env = fake_nmcli(t)
            short = lib("join net WPA2", env, stdin="short\n")
            self.assertNotEqual(short.returncode, 0)
            self.assertIn("8 to 63", short.stderr)
            eap = lib('join net "WPA2 802.1X"', env, stdin="longenough\n")
            self.assertNotEqual(eap.returncode, 0)
            self.assertIn("802.1X", eap.stderr)
            self.assertEqual(list(t.glob("nm/eidolon-*")), [])

    def test_state_lines(self) -> None:
        r = lib("state", {"PATH": "/usr/bin:/bin"})
        self.assertEqual(r.returncode, 0, r.stderr)
        keys = [line.split("=", 1)[0] for line in r.stdout.splitlines()]
        for k in ("modem", "wlan", "nm", "ip", "usb", "online", "install", "pct", "text", "sshpw", "bat", "bat_st", "ssh_clients"):
            self.assertIn(k, keys)
        for line in r.stdout.splitlines():
            self.assertNotIn("\t", line)

    def test_state_battery(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            b = Path(d, "battery")
            b.mkdir()
            (b / "type").write_text("Battery\n")
            (b / "capacity").write_text("59\n")
            (b / "status").write_text("Charging\n")
            r = lib("state", {"PATH": "/usr/bin:/bin", "PSY_DIR": d})
        self.assertIn("bat=59", r.stdout.splitlines())
        self.assertIn("bat_st=Charging", r.stdout.splitlines())

    def test_state_ssh_clients(self) -> None:
        head = "  sl  local_address rem_address   st tx_queue rx_queue tr tm->when retrnsmt   uid  timeout inode\n"
        with tempfile.TemporaryDirectory() as d:
            Path(d, "tcp").write_text(
                head
                + "   0: 00000000:0016 00000000:0000 0A 00000000:00000000 00:00000000 00000000     0        0 1\n"
                + "   1: 7F01A8C0:0016 0201A8C0:D431 01 00000000:00000000 00:00000000 00000000     0        0 2\n"
                + "   2: 7F01A8C0:1F90 0201A8C0:D432 01 00000000:00000000 00:00000000 00000000     0        0 3\n"
            )
            Path(d, "tcp6").write_text(head)
            r = lib("state", {"PATH": "/usr/bin:/bin", "PROC_NET": d})
            self.assertIn("ssh_clients=1", r.stdout.splitlines())
            Path(d, "tcp").write_text(head)
            r = lib("state", {"PATH": "/usr/bin:/bin", "PROC_NET": d})
            self.assertIn("ssh_clients=0", r.stdout.splitlines())

    def test_check_own_packages(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "bin").mkdir()
            # A fake pacman: vim is a package, base-devel a group, sh a provision.
            (d / "bin/pacman").write_text(
                "#!/bin/sh\n"
                'last=""; for a; do last=$a; done\n'
                'case "$1:$last" in\n'
                '  -Si:vim) printf "Repository      : extra\\nName            : vim\\nVersion         : 9.1-1\\n'
                'Description     : Vi Improved\\n" ;;\n'
                "  -Sgq:base-devel) printf 'gcc\\nmake\\n' ;;\n"
                "  -Sp:sh) echo bash ;;\n"
                "  -Ssq:vimm) echo vim ;;\n"
                "  -Si:*|-Sgq:*|-Sp:*) exit 1 ;;\n"
                "esac\n")
            (d / "bin/pacman").chmod(0o755)
            (d / "sync").mkdir()
            (d / "sync/core.db").write_text("")
            env = {"PATH": f"{d / 'bin'}:/usr/bin:/bin", "EIDOLON_PACMAN_SYNC": str(d / "sync")}
            r = lib("check vim base-devel sh vimm", env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(r.stdout.splitlines(), [
                "vim\tok\textra 9.1-1: Vi Improved", "base-devel\tgroup\t2", "sh\tprovided\tbash",
                "vimm\tmissing\tvim"])
            for bad in ("-Syu", "a;b", "x/y", "../x", "Vim"):
                r = lib(f"check '{bad}'", env)
                self.assertNotEqual(r.returncode, 0, bad)
                self.assertIn("bad package name", r.stderr)
            r = lib("own_names " + " ".join(f"p{i}" for i in range(17)), env)
            self.assertNotEqual(r.returncode, 0)

    def test_profiles_in_english(self) -> None:
        env = {"EIDOLON_PKG_SRC": str(ROOT / "packages")}
        ru = lib("profiles", env).stdout.splitlines()
        en = lib("profiles", dict(env, EIDOLON_LANG="en")).stdout.splitlines()
        self.assertEqual(len(ru), len(en))
        self.assertIn("base\t1\tBasics: system, sound, phone and Bluetooth, Firefox, Android apps\tpkgs", en)
        self.assertNotEqual(ru, en)

    def test_modem_message_in_the_screens_language(self) -> None:
        msg = Path("/run/eidolon-live/modem-auto.msg")
        code = (f'mkdir() {{ :; }}; RUN=$(mktemp -d); MSG="$RUN/m"; . /dev/stdin <<< "$(sed -n "/^say()/p" '
                f'"{ROOT / "scripts/arch/eidolon-modem-auto.sh"}")"; say "жду DSP" "waiting for DSP"; cat "$MSG"')
        r = subprocess.run(["bash", "-c", code], capture_output=True, text=True, timeout=30)
        self.assertEqual(r.stdout, "жду DSP\twaiting for DSP\n", r.stderr)
        src = INSTALLER.read_text()
        self.assertIn(str(msg), src)

    def test_search_packages(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "bin").mkdir()
            # A fake pacman -Ss: the regex words come as they are, escaped.
            (d / "bin/pacman").write_text(
                "#!/bin/sh\n"
                'last=""; for a; do last=$a; done\n'
                'echo "$*" >> "$(dirname "$0")/args"\n'
                'case "$1:$last" in\n'
                "  -Sgq:vim) exit 1 ;;\n"
                "  -Sgq:base-devel) printf 'gcc\\nmake\\n' ;;\n"
                "  -Ss:vim) printf 'extra/gvim 9.1-1\\n    Vi with a GUI\\n"
                "extra/vim 9.1-1 [installed]\\n    Vi Improved\\n"
                "extra/vim-runtime 9.1-1\\n    Runtime\\nextra/neovim 0.10-1\\n    Fork of vim\\n"
                "community/a-tool 1-1\\n    Works with vim\\n' ;;\n"
                "  -Ss:base-devel) printf 'core/base-devel 1-2\\n    Basic tools\\n' ;;\n"
                "  -Ss:*) exit 1 ;;\n"
                "esac\n")
            (d / "bin/pacman").chmod(0o755)
            (d / "sync").mkdir()
            (d / "sync/core.db").write_text("")
            env = {"PATH": f"{d / 'bin'}:/usr/bin:/bin", "EIDOLON_PACMAN_SYNC": str(d / "sync")}
            r = lib("search Vim", env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual([line.split("\t")[0] for line in r.stdout.splitlines()],
                             ["vim", "vim-runtime", "gvim", "neovim", "a-tool"])
            self.assertIn("vim\textra\t9.1-1\t1\tVi Improved", r.stdout.splitlines())
            r = lib("search base-devel", env)
            self.assertEqual(r.stdout.splitlines()[0], "base-devel\tgroup\t2\t0\t")
            self.assertEqual(r.stdout.splitlines()[1], "base-devel\tcore\t1-2\t0\tBasic tools")
            r = lib("search nothing-here", env)
            self.assertEqual((r.returncode, r.stdout), (0, ""))
            lib("search c++ 'qt5.base'", env)
            self.assertIn("-Ss -- c\\+\\+ qt5\\.base", (d / "bin/args").read_text())
            for bad in ("-Syu", "a;b", "x/y", "a b c d e", "", "$(id)"):
                r = lib(f"search '{bad}'", env)
                self.assertNotEqual(r.returncode, 0, bad)
                self.assertIn("search:", r.stderr)

    def test_search_says_how_many_more(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "bin").mkdir()
            (d / "bin/pacman").write_text(
                '#!/bin/sh\n[ "$1" = -Ss ] || exit 1\n'
                'i=0; while [ $i -lt 45 ]; do echo "extra/py$i 1-1"; echo "    p"; i=$((i+1)); done\n')
            (d / "bin/pacman").chmod(0o755)
            (d / "sync").mkdir()
            (d / "sync/core.db").write_text("")
            r = lib("search py", {"PATH": f"{d / 'bin'}:/usr/bin:/bin", "EIDOLON_PACMAN_SYNC": str(d / "sync")})
            lines = r.stdout.splitlines()
            self.assertEqual(len(lines), 41)
            self.assertEqual(lines[-1], "#more\t5")

    def test_screen_texts_in_english(self) -> None:
        r = lib('put() { echo "$3"; }; ST=/dev/null; put running 0 "$(L "Начинаю" "Starting")"',
                {"EIDOLON_LANG": "en"})
        self.assertEqual(r.stdout.strip(), "Starting")
        r = lib('echo "$(L "Начинаю" "Starting")"')
        self.assertEqual(r.stdout.strip(), "Начинаю")

    def test_every_russian_text_has_english(self) -> None:
        c = re.sub(r'"\s*\n\s*"', "", (UI / "eidolon-ui.c").read_text())  # "a" "b" -> "ab"
        table = c[c.index("static const char *const TR[][2] = {"):c.index("#define N_TR")]
        ru = set(re.findall(r'\{"([^"]*)"', table))
        body = c[c.index("#define N_TR"):c.index("drawing on a PC (checks)")]
        for lit in re.findall(r'"((?:[^"\\\n]|\\.)*)"', body):
            if re.search("[А-Яа-яЁё]", lit) and lit != "Русский":  # the language's own name stays
                self.assertIn(lit, ru, lit)

    def test_install_takes_own_packages_after_dashes(self) -> None:
        s = INSTALLER.read_text()
        self.assertIn('while [ "$#" -gt 0 ] && [ "$1" != -- ]; do ids+=("$1"); shift; done', s)
        self.assertIn("'Нет в репозиториях' 'Not in the repositories'):$missing", s)
        self.assertIn('pkgs="${pkgs:+$pkgs }${own[*]}"', s)

    def test_install_logs_speed_and_stage_time(self) -> None:
        s = INSTALLER.read_text()
        for want in ('logv() { printf', 'logv "install: start',
                     'logv "stage local-repo:', 'logv "stage pacman-init:',
                     'logv "stage pacman:', 'logv "stage setup:',
                     'logv "progress:', ' B/s now, ',
                     'logv "install: done in'):
            self.assertIn(want, s)
        fb = (ROOT / "scripts/arch/eidolon-firstboot.sh").read_text()
        self.assertIn('say "stage eidolon-pacman-init:', fb)
        self.assertIn('say "stage pacman -Syu:', fb)
        self.assertIn('say "stage online:', fb)
        pi = (ROOT / "scripts/arch/eidolon-pacman-init.sh").read_text()
        self.assertIn("mirror 128 KiB probe (KiB/s):", pi)
        self.assertIn("ParallelDownloads", pi)
        with tempfile.TemporaryDirectory() as t:
            r = lib(f'LOG="{t}/log"; logv "stage test: 1s"')
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertRegex((Path(t) / "log").read_text(),
                             r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ stage test: 1s\n$")

    def test_user_refuses_bad_names_and_short_passwords(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            # Nothing may run if a check fails: these fakes record any call.
            b = Path(t) / "bin"
            b.mkdir()
            for n in ("useradd", "usermod", "chpasswd", "install", "pkill"):
                (b / n).write_text(f'#!/bin/sh\necho {n} >> "{t}/calls"\n')
                (b / n).chmod(0o755)
            env = {"PATH": f"{b}:{os.environ['PATH']}"}
            for name, err in (("", "a name"), ("Isaac", "small latin"), ("9lives", "small latin"),
                              ("a b", "small latin"), ("root", "taken"), ("sshd", "taken"),
                              ("x" * 33, "too long")):
                r = lib(f'user "{name}"', env, stdin="longenough\n")
                self.assertNotEqual(r.returncode, 0, name)
                self.assertIn(err, r.stderr, name)
            r = lib("user isaac", env, stdin="\n")
            self.assertIn("a password", r.stderr)
            self.assertFalse((Path(t) / "calls").exists())

    def test_power_calls_eidolon_reboot(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            b = Path(t) / "bin"
            b.mkdir()
            (b / "eidolon-reboot").write_text(f'#!/bin/sh\necho "[$*]" >> "{t}/calls"\n')
            (b / "eidolon-reboot").chmod(0o755)
            env = {"PATH": f"{b}:{os.environ['PATH']}"}
            for how in ("off", "reboot", "bootloader"):
                self.assertEqual(lib(f"power {how}", env).returncode, 0, how)
            self.assertEqual((Path(t) / "calls").read_text(), "[poweroff]\n[]\n[bootloader]\n")
            r = lib("power recovery", env)
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("usage", r.stderr)

    def test_user_account_parts(self) -> None:
        s = INSTALLER.read_text()
        u = s[s.index("\nuser() {"):s.index("\npassword() {")]
        for want in ('useradd -m -G "$USER_GROUPS" -s /bin/bash "$name"', "chpasswd",
                     "/root/.ssh/authorized_keys", "%%wheel ALL=(ALL:ALL) ALL",
                     "chmod 0440 /etc/sudoers.d/10-eidolon-wheel", "/etc/eidolon/user",
                     ": > /etc/eidolon/ssh-password",
                     "pkill -f '^(sshd: )?/usr/bin/sshd -D' 2>/dev/null || true"):
            self.assertIn(want, u)
        self.assertNotIn("root-password", u)  # root stays key only
        self.assertIn('[ -s /etc/eidolon/user ] && pkgs="${pkgs:+$pkgs }sudo"', s)
        self.assertIn('kv user "$(head -n 1 /etc/eidolon/user 2>/dev/null)"', s)
        p = s[s.index("\npassword() {"):]
        self.assertIn(": > /etc/eidolon/root-password", p)
        self.assertIn("pkill -f '^(sshd: )?/usr/bin/sshd -D' 2>/dev/null || true", p)

    def test_password_and_safety(self) -> None:
        s = INSTALLER.read_text()
        self.assertIn('[ "$(id -u)" = 0 ] || die "run as root"', s)
        self.assertIn("chpasswd", s)
        self.assertIn(": > /etc/eidolon/ssh-password", s)
        self.assertNotRegex(s, r"\bof=/dev/")
        self.assertNotIn("mkfs", s)

    def test_ui_reads_touch_itself(self) -> None:
        # LVGL's evdev driver kept only the last state per poll (quick taps
        # were lost) and ignored multi-touch slots; the UI queues every event.
        c = (UI / "eidolon-ui.c").read_text()
        self.assertNotIn("lv_evdev_create", c)
        for want in ("ABS_MT_SLOT", "ABS_MT_TRACKING_ID", "BTN_TOUCH", "data->continue_reading",
                     "pthread_create(&t, NULL, touch_thread", "lv_indev_set_scroll_limit"):
            self.assertIn(want, c)
        self.assertIn("#define LV_USE_EVDEV 0", (UI / "lv_conf.h").read_text())

    def test_ui_screen_off_keeps_the_panel_powered(self):
        c = (ROOT / "ci/live/tools/eidolon-ui/eidolon-ui.c").read_text()
        body = c[c.index("static void display_power(int on)\n{"):]
        body = body[:body.index("\n}\n")]
        self.assertIn("EIDOLON_UI_DPMS", body)
        for line in body.splitlines():
            if "set_dpms(" in line:
                self.assertIn("if (use_dpms)", body[:body.index(line)].splitlines()[-1])

    def test_ui_buttons_and_power_menu(self) -> None:
        c = (UI / "eidolon-ui.c").read_text()
        for want in ("KEY_POWER", "KEY_VOLUMEUP", "EVIOCGBIT(EV_KEY", "#define IDLE_MS 15000",
                     "#define LONG_MS 500", "lv_display_get_inactive_time(NULL)", "idle >= IDLE_MS",
                     'BACKEND, "power", how', '"off"', '"reboot"', '"bootloader"',
                     "EVIOCSCLOCKID", "data->timestamp = e.ms", "set_text(sb_ip"):
            self.assertIn(want, c)
        # touches while the screen is off go nowhere
        self.assertIn("if (!screen_on) {  // off: nothing on the glass counts", c)

    def test_ui_fades_out_and_checks_touch_times(self) -> None:
        c = (UI / "eidolon-ui.c").read_text()
        timer = c[c.index("static void keys_timer(lv_timer_t *t)"):]
        timer = timer[:timer.index("\n}\n")]
        # 12 s untouched dims, 15 s fades out and ends in screen_sleep; the
        # power key fades out faster; activity on the way stops it.
        self.assertIn("#define DIM_AT_MS (IDLE_MS - 3000)", c)
        self.assertLess(timer.index("idle >= DIM_AT_MS"), timer.index("fade_go(F_DIM"))
        self.assertLess(timer.index("idle >= IDLE_MS"), timer.index("fade_go(F_OFF, 0, OFF_MS)"))
        self.assertIn("fade_go(F_OFF, 0, PW_OFF_MS)", timer)
        self.assertIn("fade == F_OFF && el >= fade_ms", timer)
        self.assertIn("fade_stop(1);", timer)
        self.assertIn("fade_stop(1);", c[c.index("static void screen_wake(void)"):])
        # the brightness the fade starts from is the one that comes back
        sb = c[c.index("static void set_backlight(int on)"):]
        sb = sb[:sb.index("\n}\n")]
        self.assertIn("if (!bl_have_saved)", sb)
        # a kernel time far off LVGL's clock is not used for a touch
        self.assertIn("if (!tq.mono || off > 1000)", c)

    def test_time_zone_step(self) -> None:
        c = (UI / "eidolon-ui.c").read_text()
        self.assertIn('"Далее", NULL, open_tz);', c)  # packages, then the zone
        self.assertIn('act_start(tz_done, NULL, "timezone", z_pick, NULL)', c)
        s = INSTALLER.read_text()
        tz = s[s.index("timezone() {"):]
        tz = tz[:tz.index("\n}\n")]
        self.assertIn('*..*|/*|*[!A-Za-z0-9_/+-]*', tz)
        self.assertIn('ln -sfn "../usr/share/zoneinfo/$z" /etc/localtime', tz)
        with tempfile.TemporaryDirectory() as t:
            # The function alone (EIDOLON_INSTALLER_LIB=1), so the check runs
            # without root, as in CI.
            r = subprocess.run(["bash", "-c", 'source "$1"; timezone "$2"', "-",
                                str(INSTALLER), "../../etc/passwd"],
                               capture_output=True, text=True,
                               env={"PATH": os.environ["PATH"], "EIDOLON_INSTALLER_LIB": "1"})
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("a zone like", r.stderr)

    def test_networkmanager_waits_for_the_supplicant(self) -> None:
        s = (ROOT / "scripts/arch/eidolon-netd.sh").read_text()
        nm = s[s.index("    nm)"):]
        self.assertIn("fi\\.w1\\.wpa_supplicant1", nm)
        self.assertLess(nm.index("wpa_supplicant1"), nm.index("exec /usr/bin/NetworkManager"))

    def test_ui_calls_only_commands_the_back_end_has(self) -> None:
        c = (UI / "eidolon-ui.c").read_text()
        used = set(re.findall(r'act_start\([a-z_]+, [^,]+, "([a-z]+)"', c)) | {"state"}
        # act_startv(done, input, LIST): the command is LIST's first entry.
        for var in re.findall(r'act_startv\([a-z_]+, [^,]+, ([a-z_]+)\)', c):
            used |= set(re.findall(var + r'\[\] = \{"([a-z]+)"', c))
            used |= set(re.findall(var + r'\[n\+\+\] = "([a-z]+)";', c))
        self.assertTrue({"scan", "join", "profiles", "search", "install", "user"} <= used, used)
        s = INSTALLER.read_text()
        main = s[s.rindex('case "${1:-}" in'):]
        for cmd in used:
            self.assertIn(f"    {cmd})", main, cmd)
        self.assertIn('#define BACKEND "eidolon-installer"', c)
        # Passwords go to the back end on stdin, never on a command line.
        self.assertIn('act_start(join_done, in, "join", cur_ssid, cur_sec, NULL)', c)
        self.assertIn('act_start(rootpw_done, in, "user", name, NULL)', c)


class InstallerImageTests(unittest.TestCase):
    def test_root_parts(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        for want in ('-o "AllowUsers \\$users" -o PermitRootLogin=\\$rl',
                     'sed -i "s/^#*PasswordAuthentication .*/PasswordAuthentication yes/" "$root/etc/ssh/sshd_config"',
                     "rl=prohibit-password", "[ -e /etc/eidolon/root-password ] && rl=yes",
                     "s/^root:[^:]*:/root:*:/",
                     "/usr/lib/eidolon-live/screen-run", '"once /usr/local/bin/eidolon-modem-auto"',
                     "eidolon-installer eidolon-modem-auto", "usr/lib/eidolon/install.profiles",
                     "usr/lib/eidolon/installer.on"):
            self.assertIn(want, s)
        self.assertNotIn("PasswordAuthentication=\\$pa", s)
        run = s[s.index("usr/lib/eidolon-live/sshd-run"):s.index("usr/lib/eidolon-live/screen-run")]
        self.assertNotIn("ListenAddress", run)

    def test_screen_run_prefers_the_root_copy(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        body = s[s.index('screen-run" <<RUN\n') + len('screen-run" <<RUN\n'):]
        body = body[:body.index("\nRUN\n")]
        self.assertIn('install -D -m 0755 "$EIDOLON_UI_BIN" "$root/usr/lib/eidolon/eidolon-ui"', s)
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            # The heredoc as the root build writes it, then the paths moved here.
            run = subprocess.run(["bash", "-c", f"cat <<RUN\n{body}\nRUN"], capture_output=True, text=True,
                                 check=True).stdout
            for old, new in (("/usr/lib/eidolon/eidolon-ui", d / "root-ui"), ("/usr/local/bin/eidolon-ui", d / "img-ui"),
                             ("/run/eidolon-ui.tries", d / "tries"), ("/var/log/eidolon/ui.log", d / "log"),
                             ("/run/eidolon-display.done", d / "dd"),
                             ("exec /usr/local/bin/eidolon-drm-test hold", "echo hold")):
                run = run.replace(old, str(new))
            for name in ("root-ui", "img-ui"):
                (d / name).write_text(f"#!/bin/sh\necho {name} >> {d / 'ran'}\n")
                (d / name).chmod(0o755)
            for _ in range(6):
                subprocess.run(["sh", "-c", run], check=True, capture_output=True, timeout=30)
            self.assertEqual((d / "ran").read_text().split(), ["root-ui"] * 5)
            (d / "root-ui").unlink()
            subprocess.run(["sh", "-c", run], check=True, capture_output=True, timeout=30)
            self.assertEqual((d / "ran").read_text().split()[-1], "img-ui")

    def test_host_script_builds_the_ui(self) -> None:
        a = (ROOT / "scripts/live/eidolon-live-arch.sh").read_text()
        self.assertIn('case "${EIDOLON_UI:-auto}" in', a)
        self.assertIn('CROSS_COMPILE=aarch64-linux-gnu- bash "$UI_SRC/build.sh"', a)
        self.assertIn('EIDOLON_UI_BIN="$UI_BIN"', a)
        self.assertIn("$QTAG$UTAG$PTAG.erofs", a)

    def test_stage2_runs_the_screen(self) -> None:
        s = (ROOT / "ci/live/stage2/init").read_text()
        self.assertIn("::respawn:/bin/busybox chroot /newroot /usr/lib/eidolon-live/screen-run", s)
        self.assertIn("cp /bin/eidolon-ui /newroot/usr/local/bin/", s)
        self.assertIn('KERNEL=="sd*", RUN+="/usr/bin/blockdev --setro /dev/%k"', s)

    def test_firstboot_waits_for_the_installer(self) -> None:
        fb = (ROOT / "scripts/arch/eidolon-firstboot.sh").read_text()
        self.assertIn("if [ -e /usr/lib/eidolon/installer.on ]; then", fb)
        self.assertIn('case "$extra" in *[!a-z0-9@._+\\ -]*)', fb)

    def test_template_builds_the_ui(self) -> None:
        t = (ROOT / "ci/live/build_live_template.sh").read_text()
        self.assertIn('bash "$HERE/tools/eidolon-ui/build.sh" "$TOOLS/eidolon-ui"', t)
        self.assertIn("file /eidolon/stage2/bin/eidolon-ui $TOOLS/eidolon-ui 0755 0 0", t)
        self.assertIn("file /bin/eidolon-ui $TOOLS/eidolon-ui 0755 0 0", t)
        self.assertIn('"$TOOLS/eidolon-drm-test" "$TOOLS/eidolon-ui"; do', t)
        b = (UI / "build.sh").read_text()
        self.assertIn("LVGL_COMMIT=a57f5f6880774798fed780267f0c7f7ed28e4973", b)
        for sha in ("56a45233d29f11b4dfb86d248e921939d115778f87325e7ae8cc108383d6664d",   # Roboto Regular
                    "2879a5ecb7fbfa13a7fc3e2cdd7fecbf73aa45e91b541dfdfa2c442eed0aac21",   # Roboto Medium
                    "ef149f08bdd2ff09a4e2c8573476b7b0f3fbb15b623954ade59899e7175bedda"):  # Material Icons
            self.assertIn(sha, b)
        self.assertIn("sha256sum -c", b)
        self.assertTrue(os.access(UI / "build.sh", os.X_OK))

    def test_workflow_builds_the_base(self) -> None:
        w = (ROOT / ".github/workflows/live-lineage.yml").read_text()
        self.assertIn("  arch-base:\n", w)
        self.assertIn("needs: [qcom-tools, arch-base]", w)
        self.assertIn("sudo -E bash ci/live/build_arch_base.sh", w)
        self.assertIn('"$RUNNER_TEMP/arch-base/eidolon-arch-base.tar.gz"', w)
        b = (ROOT / "ci/live/build_arch_base.sh").read_text()
        for want in ("68B3537F39A313B3E574D06777193F152BDBE6A6", "VALIDSIG",
                     'EXTRA_PKGS="networkmanager wpa_supplicant iw"', '"$R/etc/pacman.d/gnupg"',
                     "--numeric-owner -cpf", 'mount --bind "$R" "$R"'):
            self.assertIn(want, b)

    def test_host_script_takes_the_base_and_reads_efs_by_default(self) -> None:
        a = (ROOT / "scripts/live/eidolon-live-arch.sh").read_text()
        self.assertIn('TARBALL="$LIVE/eidolon-arch-base.tar.gz"', a)
        self.assertIn('case "${EIDOLON_EFS:-1}" in', a)
        rs = a[a.index("RS_SHA="):a.index("QCOM_TOOLS=")]
        # The whole of scripts/arch (installer, modem-auto, install.profiles)
        # and the package sources the phone builds from.
        self.assertIn("make_live_rootfs.sh scripts/arch -type f", rs)
        self.assertIn("-path 'packages/eidolon-*'", rs)
        # Something that is neither a run id nor an existing file is refused.
        r = subprocess.run(["bash", str(ROOT / "scripts/live/eidolon-live-arch.sh"), "12;x"],
                           env=dict(os.environ, EIDOLON_WORK=tempfile.mkdtemp(), EIDOLON_NO_PULL="1"),
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("No tarball", r.stderr)


@unittest.skipUnless(os.environ.get("EIDOLON_UI_WORK") and shutil.which("gcc"),
                     "set EIDOLON_UI_WORK to a folder with lvgl/ and font/ to compile eidolon-ui here")
class UiBuildTests(unittest.TestCase):
    def test_builds_and_draws(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "eidolon-ui"
            subprocess.run(["bash", str(UI / "build.sh"), str(out), os.environ["EIDOLON_UI_WORK"]],
                           env=dict(os.environ, EIDOLON_UI_STATIC="0"), check=True, capture_output=True, timeout=900)
            screens = ("welcome", "net", "netpass", "pkgs", "de", "own", "ownlist", "rootpw", "install", "done")
            for lang in ("ru", "en"):
                for screen in screens:
                    ppm = Path(t) / f"{lang}-{screen}.ppm"
                    r = subprocess.run([str(out), "--dump", str(ppm), screen], capture_output=True, timeout=120,
                                       env=dict(os.environ, EIDOLON_LANG=lang))
                    self.assertEqual(r.returncode, 0, r.stderr)
                    self.assertEqual(ppm.read_bytes()[:17], b"P6\n1440 3168\n255\n")
            # The languages differ on the screen (the English table is used).
            self.assertNotEqual((Path(t) / "ru-welcome.ppm").read_bytes(),
                                (Path(t) / "en-welcome.ppm").read_bytes())


if __name__ == "__main__":
    unittest.main()


class DesktopSetTests(unittest.TestCase):
    """The base set carries the GPU driver; desktop sets add the compositors."""
    DESKTOP = ROOT / "scripts/arch/eidolon-desktop.sh"

    def test_base_set_carries_the_gpu_driver(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            env = {"EIDOLON_LOCAL_PKGS": d, "EIDOLON_PKG_SRC": str(ROOT / "packages")}
            en = lib("profiles", dict(env, EIDOLON_LANG="en")).stdout
            self.assertIn("base\t1\tBasics: system, sound, phone and Bluetooth, Firefox, Android apps\tpkgs", en)
            self.assertIn("desktop\t0\tSway: tiling, light\tdesktop", en)
            self.assertIn("hyprland\t1\tHyprland: with the quickshell shell\tdesktop", en)
            r = lib("packages_for base", env)
            self.assertEqual(r.returncode, 0, r.stderr)
            for want in ("eidolon-turnip-kgsl", "git", "pipewire-audio", "pipewire-pulse", "pipewire-alsa",
                         "wireplumber", "alsa-ucm-conf", "alsa-utils"):
                self.assertIn(want, r.stdout.split())
            # Both graphics sets rely on the base set's GPU driver and sound.
            r = lib("packages_for desktop", env)
            self.assertEqual(r.returncode, 0, r.stderr)
            pkgs = r.stdout.split()
            for want in ("sway", "seatd", "uwsm"):
                self.assertIn(want, pkgs)
            self.assertNotIn("eidolon-turnip-kgsl", pkgs)
            self.assertNotIn("pipewire", pkgs)
            r = lib("packages_for hyprland", env)
            self.assertEqual(r.returncode, 0, r.stderr)
            pkgs = r.stdout.split()
            for want in ("hyprland", "quickshell", "matugen", "ttf-material-symbols-variable",
                         "seatd", "uwsm", "qt6-5compat",
                         # the status bar battery icon (D-Bus starts upowerd on demand)
                         "upower",
                         # night light; screenshots and drawing on them
                         "hyprsunset", "grim", "swappy", "eidolon-aquamarine",
                         # hyprphone's keyboard and the words it suggests
                         "eidolon-stevia", "hunspell-en_us", "hunspell-ru"):
                self.assertIn(want, pkgs)
            self.assertNotIn("pipewire", pkgs)
            # The compilers come only for hyprphone's build (eidolon-desktop).
            self.assertFalse({"rust", "base-devel"} & set(pkgs))
            self.assertNotIn("eidolon-turnip-kgsl", pkgs)

    def test_desktop_sets_always_show(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            env = {"EIDOLON_LOCAL_PKGS": d, "EIDOLON_PKG_SRC": str(Path(d) / "none")}
            en = lib("profiles", dict(env, EIDOLON_LANG="en")).stdout
            self.assertNotIn("base\t", en)
            self.assertIn("desktop\t0\tSway: tiling, light\tdesktop", en)
            self.assertIn("hyprland\t1\tHyprland: with the quickshell shell\tdesktop", en)
            # Without our packages in the image, hyprphone uses the keyboard it builds itself.
            pkgs = lib("packages_for hyprland", env).stdout.split()
            self.assertIn("quickshell", pkgs)
            self.assertFalse([p for p in pkgs if p.startswith(("eidolon-", "hunspell"))])

    def test_ci_builds_the_keyboard(self) -> None:
        ci = (ROOT / ".github/workflows/eidolon-packages.yml").read_text()
        self.assertIn("packages/eidolon-stevia/**", ci)
        self.assertRegex(ci, r"\$\{ONLY:-[^}]* eidolon-stevia ")

    def test_set_setup_runs_the_sets_tool(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p = Path(d)
            (p / "bin").mkdir()
            (p / "bin/eidolon-desktop").write_text('#!/bin/sh\necho "desktop $*" >> "$T"\n')
            (p / "bin/eidolon-desktop").chmod(0o755)
            env = {"PATH": f"{p / 'bin'}:{os.environ['PATH']}", "T": str(p / "t")}
            r = lib(f'LOG="{p}/log"; set_setup dev desktop', env)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual((p / "t").read_text(), "desktop setup desktop\n")
        self.assertIn('if ! set_setup "${ids[@]}"; then', INSTALLER.read_text())

    def test_files(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["bash", str(self.DESKTOP), "files", d], check=True, capture_output=True)
            q = (Path(d) / "usr/share/libinput/90-eidolon.quirks").read_text()
            self.assertIn("MatchName=touchpanel", q)
            self.assertIn("AttrEventCode=-ABS_PRESSURE;-ABS_MT_WIDTH_MAJOR;-ABS_MT_PRESSURE;", q)
            r = (Path(d) / "usr/lib/udev/rules.d/71-eidolon-desktop.rules").read_text()
            self.assertIn('KERNEL=="card*-Virtual-1", ATTR{status}="off"', r)
            self.assertIn('SUBSYSTEM=="dma_heap", KERNEL=="system|qcom,system|qcom,display", GROUP="video", MODE="0660"', r)
            self.assertIn('ACTION=="add", SUBSYSTEM=="backlight", RUN+="/usr/bin/chgrp video '
                          '/sys/class/backlight/%k/brightness", RUN+="/usr/bin/chmod 0660 '
                          '/sys/class/backlight/%k/brightness", RUN+="/usr/local/bin/eidolon-desktop backlight"', r)
            self.assertIn('SUBSYSTEM=="leds", ACTION=="add", KERNEL=="led:torch_*|led:switch_*", RUN+="/usr/bin/chgrp video '
                          '/sys/class/leds/%k/brightness"', r)
            # brightness 0 emits a change event; the backlight rule must not run then
            self.assertNotIn('\nSUBSYSTEM=="backlight"', r)
            self.assertFalse((Path(d) / "etc/systemd/system/eidolon-desktop.service").exists())
            self.assertFalse((Path(d) / "etc/systemd/user").exists())
            self.assertIn("exec foot", (Path(d) / "usr/share/eidolon/sway.conf").read_text())
        src = self.DESKTOP.read_text()
        self.assertEqual(src.count("# profile:"), 7)
        self.assertNotIn("cat > \"$root/etc/systemd/user", src)
        self.assertNotIn("Description=Wayland desktop on the phone screen", src)
        self.assertNotIn("default.target.wants/$comp.service", src)
        self.assertNotIn("PAMName=login", src)
        self.assertIn('dbus=(dbus-run-session --)', src)
        self.assertIn('exec "${dbus[@]}" start-hyprland -- "${args[@]}"', src)
        self.assertIn("--i-am-really-stupid", src)
        self.assertIn("https://github.com/TupaMem/hyprphone/archive/refs/heads/main.tar.gz", src)
        self.assertIn('bash "$src/install.sh" --yes --no-packages --no-autologin --scale "$PANEL_SCALE"', src)
        # The GPU driver is built with the base set (eidolon-build), not here.
        self.assertNotIn("gpu_setup", src)
        self.assertNotIn("GPU_REPO", src)
        self.assertNotIn("pacman_retry", src)
        self.assertIn("hyprphone_setup \"$user\"", src)
        self.assertIn("udev_refresh() {", src)
        session = src[src.index("session() {"):src.index("\nbacklight() {")]
        self.assertIn("/sys/class/leds/led:torch_* /sys/class/leds/led:switch_*", session)
        self.assertIn("udevadm control --reload-rules", src)
        self.assertIn("udevadm trigger --action=add --sysname-match=kgsl-3d0", src)
        self.assertIn("udevadm trigger --action=add --subsystem-match=dma_heap", src)
        self.assertIn("udevadm trigger --action=add --subsystem-match=input", src)
        self.assertNotIn("udevadm trigger --action=change /dev/kgsl-3d0", src)
        # No VT in this kernel: seatd refuses an inactive session, so the
        # desktop user needs the device groups, and a standard systemd user
        # session via linger starts uwsm's upstream units and PipeWire.
        self.assertIn("usermod -a -G seat,video,input,audio", src)
        self.assertNotIn("SupplementaryGroups=", src)
        self.assertIn("/var/lib/systemd/linger/$user", src)
        self.assertIn("command -v uwsm", src)
        self.assertIn("default.target.wants/wayland-session@$comp.desktop.target|/usr/lib/systemd/user/wayland-session@.target", src)
        self.assertIn("default.target.wants/pipewire.service|/usr/lib/systemd/user/pipewire.service", src)
        self.assertIn("pipewire.service.wants/wireplumber.service|/usr/lib/systemd/user/wireplumber.service", src)
        self.assertIn("$home/.config/uwsm/env", src)
        # No VT and no logind session for a lingering user: user-tmpfiles
        # supplies the session context uwsm's preloader would otherwise
        # deduce from tty0/logind.
        self.assertIn("basic.target.wants/systemd-tmpfiles-setup.service|/usr/lib/systemd/user/systemd-tmpfiles-setup.service", src)
        self.assertIn('printf \'XDG_SEAT=seat0\\000XDG_SESSION_ID=1\' > /etc/eidolon/uwsm-env-login', src)
        self.assertIn('printf \'XDG_SEAT=seat0\\nXDG_SESSION_ID=1\\n\' > /etc/eidolon/uwsm-env-session.conf', src)
        self.assertIn("C %t/uwsm/env_login 0600 - - - /etc/eidolon/uwsm-env-login", src)
        self.assertIn("C %t/uwsm/env_session.conf 0600 - - - /etc/eidolon/uwsm-env-session.conf", src)
        self.assertIn("WLR_DRM_DEVICES=", src)
        self.assertIn("udevadm trigger --action=add --subsystem-match=backlight", src)
        self.assertIn("[ -S /run/seatd.sock ] && [ -e /sys/class/tty/tty0 ]", src)
        # printf treats a format starting with -- as an option; setup failed
        # on the phone after installing the GPU driver and hyprphone.
        self.assertNotIn("printf '--", src)
        self.assertIn("printf '%s\\n' '-- Your ~/.config/hypr/hyprland.lua replaces this file.'", src)
        subprocess.run(["bash", "-n", str(self.DESKTOP)], check=True)
        self.assertTrue(os.access(self.DESKTOP, os.X_OK))

    def test_udev_refresh_triggers_gpu_heap_input_backlight(self) -> None:
        # 2026-12-20: the live root has udev coldplug masked; the GPU package
        # arrived after boot and its trigger ran before the new rule was
        # loaded, while eidolon-desktop passed a /dev path that matched nothing.
        # Default input permissions need action=add on existing devices; a
        # change event left /dev/input/event7 root-only (no touchpanel).
        src = self.DESKTOP.read_text()
        fn = src[src.index("udev_refresh() {"):src.index("\n}\n", src.index("udev_refresh() {")) + 3]
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "calls"
            fake = Path(d) / "udevadm"
            fake.write_text(f'#!/bin/sh\necho "$*" >> {log}\n')
            fake.chmod(0o755)
            script = "set -Eeuo pipefail\n" + fn + f"\nPATH={d}:$PATH\nudev_refresh\n"
            subprocess.run(["bash", "-c", script], check=True, capture_output=True)
            self.assertEqual(log.read_text().splitlines(), [
                "control --reload-rules",
                "trigger --action=add --sysname-match=kgsl-3d0",
                "trigger --action=add --subsystem-match=dma_heap",
                "trigger --action=add --subsystem-match=input",
                "trigger --action=add --subsystem-match=backlight",
                "trigger --action=add --subsystem-match=leds",
            ])

    def test_hyprphone_tree_belongs_to_the_desktop_user_before_its_installer(self) -> None:
        # 2026-12-21: the archive is unpacked as root, and hyprphone's install.sh
        # builds its Rust tools in it as the desktop user: cargo failed with
        # Permission denied at .../touch/targetXXXX and the setup failed.
        src = self.DESKTOP.read_text()
        fn = src[src.index("hyprphone_setup() {"):src.index("\nsetup() {")]
        self.assertIn('chown -R "$user" "$src"', fn)
        self.assertLess(fn.index('chown -R "$user" "$src"'),
                        fn.index('runuser -u "$user" -- env HOME="$home" USER="$user"'))

    def test_compilers_leave_after_the_shells_build(self) -> None:
        src = self.DESKTOP.read_text()
        fns = src[src.index("BUILD_TOOLS=("):src.index("# The shell is installed by hyprphone")]
        for have, want in ((False, ["-S --needed --noconfirm --asdeps rust pkgconf", "-Rs --noconfirm rust pkgconf"]), (True, [])):
            with tempfile.TemporaryDirectory() as d:
                r = subprocess.run(["bash", "-euc", 'command() { [ "$2" != cargo ] || return "$NO"; builtin command "$@"; }\n'
                                    'pacman() { echo "$*"; }\nrm() { :; }\ndie() { exit 1; }\n' + fns +
                                    "build_tools >&3; build_tools_off >&3"], env={"PATH": os.environ["PATH"], "NO": "0" if have else "1"},
                                   stdout=subprocess.PIPE, text=True, preexec_fn=lambda: os.dup2(1, 3), close_fds=False)
            self.assertEqual([l for l in r.stdout.splitlines() if l.startswith("-")], want)
        u = (ROOT / "packages/eidolon-update/eidolon-update").read_text()
        self.assertIn('TOOLS = ("rust", "pkgconf")', u)   # the same ones

    def test_root_and_host_carry_it(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        self.assertIn('bash "$ARCH_SCRIPTS/eidolon-desktop.sh" files "$root"', s)
        self.assertIn('"$root/usr/lib/eidolon/pkgs/"', s)
        a = (ROOT / "scripts/live/eidolon-live-arch.sh").read_text()
        self.assertIn("make_live_rootfs.sh scripts/arch -type f", a)
        self.assertIn('EIDOLON_LOCAL_PKGS="$LOCAL_PKGS"', a)
        m = (ROOT / "scripts/live/eidolon-phone-makepkg.sh").read_text()
        self.assertIn("--fetch", m)
        self.assertIn("$HOME/.cache/eidolon/pkgs", m)
