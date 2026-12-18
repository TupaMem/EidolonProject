"""The on-screen installer: op13-installer, op13-ui, the root and image parts (no phone)."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
INSTALLER = ROOT / "scripts/arch/op13-installer.sh"
PROFILES = ROOT / "scripts/arch/install.profiles"
UI = ROOT / "ci/live/tools/op13-ui"


def lib(code: str, env: dict | None = None, stdin: str | None = None) -> subprocess.CompletedProcess:
    """Runs CODE after sourcing op13-installer's functions only."""
    e = dict(os.environ, OP13_INSTALLER_LIB="1", OP13_INSTALL_PROFILES=str(PROFILES))
    e.update(env or {})
    return subprocess.run(["bash", "-c", f'. "{INSTALLER}"\n{code}'], env=e, capture_output=True,
                          text=True, input=stdin, timeout=60)


def fake_nmcli(d: Path) -> dict:
    (d / "bin").mkdir()
    (d / "bin/nmcli").write_text('#!/bin/sh\necho "$*" >> "$NMLOG"\nexit 0\n')
    (d / "bin/nmcli").chmod(0o755)
    return {"PATH": f"{d / 'bin'}:{os.environ['PATH']}", "OP13_NM_DIR": str(d / "nm"), "NMLOG": str(d / "log")}


class InstallerBackEndTests(unittest.TestCase):
    def test_scripts_parse_and_are_executable(self) -> None:
        for n in ("op13-installer", "op13-modem-auto"):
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
            self.assertEqual(len(f), 4, line)
            self.assertRegex(f[0], r"^[a-z0-9-]+$")
            self.assertIn(f[1], ("0", "1"))
            self.assertRegex(f[3], r"^[a-z0-9@._+-]+( [a-z0-9@._+-]+)*$")
            ids.append(f[0])
        self.assertIn("base", ids)
        r = lib("packages_for base dev")
        self.assertEqual(r.stdout.strip(), "sudo nano htop curl base-devel git")
        for bad in ("nope", "../x", "a;b"):
            self.assertNotEqual(lib(f"packages_for '{bad}'").returncode, 0, bad)

    def test_join_writes_a_private_key_file(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            env = fake_nmcli(t)
            r = lib('join "My Net" WPA2', env, stdin=" pa\\ss word\n")
            self.assertEqual(r.returncode, 0, r.stderr)
            files = list((t / "nm").glob("op13-*.nmconnection"))
            self.assertEqual(len(files), 1)
            self.assertEqual(files[0].stat().st_mode & 0o777, 0o600)
            kf = files[0].read_text()
            self.assertIn("id=op13 My Net\n", kf)
            self.assertIn("ssid=77;121;32;78;101;116;\n", kf)
            self.assertIn("key-mgmt=wpa-psk\n", kf)
            self.assertIn("psk=\\spa\\\\ss word\n", kf)
            self.assertIn("connection up uuid", (t / "log").read_text())
            # A second try for the same network replaces the first one.
            r = lib('join "My Net" WPA3', env, stdin="password2\n")
            self.assertEqual(r.returncode, 0, r.stderr)
            files = list((t / "nm").glob("op13-*.nmconnection"))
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
            self.assertEqual(list(t.glob("nm/op13-*")), [])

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

    def test_password_and_safety(self) -> None:
        s = INSTALLER.read_text()
        self.assertIn('[ "$(id -u)" = 0 ] || die "run as root"', s)
        self.assertIn("chpasswd", s)
        self.assertIn(": > /etc/op13/ssh-password", s)
        self.assertNotRegex(s, r"\bof=/dev/")
        self.assertNotIn("mkfs", s)

    def test_ui_calls_only_commands_the_back_end_has(self) -> None:
        c = (UI / "op13-ui.c").read_text()
        used = set(re.findall(r'act_start\([a-z_]+, [^,]+, "([a-z]+)"', c)) | {"state"}
        self.assertTrue({"scan", "join", "profiles", "install", "password"} <= used, used)
        s = INSTALLER.read_text()
        main = s[s.rindex('case "${1:-}" in'):]
        for cmd in used:
            self.assertIn(f"    {cmd})", main, cmd)
        self.assertIn('#define BACKEND "op13-installer"', c)
        # Passwords go to the back end on stdin, never on a command line.
        self.assertIn('act_start(join_done, in, "join", cur_ssid, cur_sec, NULL)', c)
        self.assertIn('act_start(rootpw_done, in, "password", NULL)', c)


class InstallerImageTests(unittest.TestCase):
    def test_root_parts(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        for want in ("-o PasswordAuthentication=no -o PermitRootLogin=prohibit-password",
                     "[ -e /etc/op13/ssh-password ]", "s/^root:[^:]*:/root:*:/",
                     "/usr/lib/op13-live/screen-run", '"once /usr/local/bin/op13-modem-auto"',
                     "op13-installer op13-modem-auto", "usr/lib/op13/install.profiles",
                     "usr/lib/op13/installer.on"):
            self.assertIn(want, s)
        run = s[s.index("usr/lib/op13-live/sshd-run"):s.index("usr/lib/op13-live/screen-run")]
        self.assertNotIn("ListenAddress", run)

    def test_screen_run_prefers_the_root_copy(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        body = s[s.index('screen-run" <<RUN\n') + len('screen-run" <<RUN\n'):]
        body = body[:body.index("\nRUN\n")]
        self.assertIn('install -D -m 0755 "$OP13_UI_BIN" "$root/usr/lib/op13/op13-ui"', s)
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            # The heredoc as the root build writes it, then the paths moved here.
            run = subprocess.run(["bash", "-c", f"cat <<RUN\n{body}\nRUN"], capture_output=True, text=True,
                                 check=True).stdout
            for old, new in (("/usr/lib/op13/op13-ui", d / "root-ui"), ("/usr/local/bin/op13-ui", d / "img-ui"),
                             ("/run/op13-ui.tries", d / "tries"), ("/var/log/op13/ui.log", d / "log"),
                             ("/run/op13-display.done", d / "dd"),
                             ("exec /usr/local/bin/op13-drm-test hold", "echo hold")):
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
        a = (ROOT / "scripts/live/op13-live-arch.sh").read_text()
        self.assertIn('case "${OP13_UI:-auto}" in', a)
        self.assertIn('CROSS_COMPILE=aarch64-linux-gnu- bash "$UI_SRC/build.sh"', a)
        self.assertIn('OP13_UI_BIN="$UI_BIN"', a)
        self.assertIn("$QTAG$UTAG.erofs", a)

    def test_stage2_runs_the_screen(self) -> None:
        s = (ROOT / "ci/live/stage2/init").read_text()
        self.assertIn("::respawn:/bin/busybox chroot /newroot /usr/lib/op13-live/screen-run", s)
        self.assertIn("cp /bin/op13-ui /newroot/usr/local/bin/", s)
        self.assertIn('KERNEL=="sd*", RUN+="/usr/bin/blockdev --setro /dev/%k"', s)

    def test_firstboot_waits_for_the_installer(self) -> None:
        fb = (ROOT / "scripts/arch/op13-firstboot.sh").read_text()
        self.assertIn("if [ -e /usr/lib/op13/installer.on ]; then", fb)
        self.assertIn('case "$extra" in *[!a-z0-9@._+\\ -]*)', fb)

    def test_template_builds_the_ui(self) -> None:
        t = (ROOT / "ci/live/build_live_template.sh").read_text()
        self.assertIn('bash "$HERE/tools/op13-ui/build.sh" "$TOOLS/op13-ui"', t)
        self.assertIn("file /op13/stage2/bin/op13-ui $TOOLS/op13-ui 0755 0 0", t)
        self.assertIn("file /bin/op13-ui $TOOLS/op13-ui 0755 0 0", t)
        self.assertIn('"$TOOLS/op13-drm-test" "$TOOLS/op13-ui"; do', t)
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
        self.assertIn('"$RUNNER_TEMP/arch-base/op13-arch-base.tar.gz"', w)
        b = (ROOT / "ci/live/build_arch_base.sh").read_text()
        for want in ("68B3537F39A313B3E574D06777193F152BDBE6A6", "VALIDSIG",
                     'EXTRA_PKGS="networkmanager wpa_supplicant iw"', '"$R/etc/pacman.d/gnupg"',
                     "--numeric-owner -cpf"):
            self.assertIn(want, b)

    def test_host_script_takes_the_base_and_reads_efs_by_default(self) -> None:
        a = (ROOT / "scripts/live/op13-live-arch.sh").read_text()
        self.assertIn('TARBALL="$LIVE/op13-arch-base.tar.gz"', a)
        self.assertIn('case "${OP13_EFS:-1}" in', a)
        rs = a[a.index("RS_SHA="):a.index("QCOM_TOOLS=")]
        for n in ("op13-installer.sh", "op13-modem-auto.sh", "install.profiles"):
            self.assertIn(n, rs)
        # Something that is neither a run id nor an existing file is refused.
        r = subprocess.run(["bash", str(ROOT / "scripts/live/op13-live-arch.sh"), "12;x"],
                           env=dict(os.environ, OP13_WORK=tempfile.mkdtemp(), OP13_NO_PULL="1"),
                           capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("No tarball", r.stderr)


@unittest.skipUnless(os.environ.get("OP13_UI_WORK") and shutil.which("gcc"),
                     "set OP13_UI_WORK to a folder with lvgl/ and font/ to compile op13-ui here")
class UiBuildTests(unittest.TestCase):
    def test_builds_and_draws(self) -> None:
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "op13-ui"
            subprocess.run(["bash", str(UI / "build.sh"), str(out), os.environ["OP13_UI_WORK"]],
                           env=dict(os.environ, OP13_UI_STATIC="0"), check=True, capture_output=True, timeout=900)
            for screen in ("welcome", "net", "netpass", "pkgs", "rootpw", "install", "done"):
                ppm = Path(t) / f"{screen}.ppm"
                r = subprocess.run([str(out), "--dump", str(ppm), screen], capture_output=True, timeout=120)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(ppm.read_bytes()[:17], b"P6\n1440 3168\n255\n")


if __name__ == "__main__":
    unittest.main()
