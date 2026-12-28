"""Updates on the running phone (docs/UPDATES.md), with a stand-in for pacman and for GitHub."""
import fcntl
import functools
import hashlib
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packages/eidolon-update"

PACMAN = r"""#!/bin/sh
echo "pacman $*" >> "$T/calls"
case "$1" in
    -Q) cat "$T/installed" ;;
    -Qu) echo "hyprland 0.57-1 -> 0.58-1"; echo "linux-aarch64 6.1-1 -> 6.2-1 [ignored]"; echo "eidolon-android 0.1-1 -> 0.1-2" ;;
    -Sup) printf '100\n20\n' ;;
    -Syu) [ ! -e "$T/broken" ] || { echo "error: failed to prepare transaction"; exit 1; }
        ls "$T/repo" 2>/dev/null | sed 's/^/repo: /'
        printf 'Packages (2) hyprland eidolon-android\nupgrading hyprland...\nupgrading eidolon-android...\n'
        sed -i -e 's/^hyprland .*/hyprland 0.58-1/' -e 's/^eidolon-android .*/eidolon-android 0.1-2/' "$T/installed" ;;
    -S) echo "rust 1-1" >> "$T/installed"; echo "pkgconf 1-1" >> "$T/installed"; touch "$T/cache/rust.pkg.tar.xz" ;;
    -Rs) sed -i -e '/^rust /d' -e '/^pkgconf /d' "$T/installed" ;;
esac
"""


class Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def translate_path(self, path):
        return super().translate_path(path.split("?")[0])


class UpdateTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.t = t = Path(tmp.name)
        for d in ("bin", "web/rel", "web/api/compare", "db/local", "cache"):
            (t / d).mkdir(parents=True)
        for name, body in (("pacman", PACMAN), ("vercmp", '#!/bin/sh\n[ "$1" = "$2" ] && echo 0 && exit\n'
                            '[ "$(printf "%s\\n" "$1" "$2" | sort -V | tail -n 1)" = "$1" ] && echo 1 || echo -1\n'),
                           ("repo-add", '#!/bin/sh\necho "repo-add $*" >> "$T/calls"\n'), ("fetch", '#!/bin/sh\necho fetch >> "$T/calls"\n')):
            (t / "bin" / name).write_text(body)
            (t / "bin" / name).chmod(0o755)
        (t / "installed").write_text("eidolon-android 0.1-1\neidolon-rmnet 0.1-1\nhyprland 0.57-1\n")
        (t / "release").write_text("EIDOLON_IMAGE_COMMIT=ffffffffffff\nEIDOLON_KERNEL=6.6.164\nEIDOLON_ROOT_COMMIT=0123456789ab-dirty\nEIDOLON_ROOT_BUILT=2026-12-27T00:00:00Z\n")
        (t / "live").touch()
        (t / "pacman.conf").write_text("[options]\n")
        (t / "cache/x.pkg.tar.xz").touch()
        self.new = b"new package"
        self.put_release(hashlib.sha256(self.new).hexdigest())
        (t / "web/api/compare/0123456789ab...main").write_text(json.dumps({
            "ahead_by": 3, "files": [{"filename": "scripts/arch/eidolon-power.sh"}, {"filename": "docs/POWER.md"}, {"filename": "packages/eidolon-android/x"}],
            "commits": [{"sha": "a" * 40, "commit": {"message": "power: one\n\nmore", "committer": {"date": "2026-12-27T01:00:00Z"}}}]}))
        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(Quiet, directory=str(t / "web")))
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        self.url = f"http://127.0.0.1:{srv.server_port}"

    def put_release(self, digest):
        (self.t / "web/rel/SHA256SUMS").write_text(
            f"{digest}  eidolon-android-0.1-2-aarch64.pkg.tar.xz\n{digest}  eidolon-rmnet-0.1-1-aarch64.pkg.tar.xz\n"
            f"{digest}  eidolon-lp-0.1-9-aarch64.pkg.tar.xz\n{digest}  ../eidolon-rmnet-0.1-9-any.pkg.tar.xz\n")
        (self.t / "web/rel/eidolon-android-0.1-2-aarch64.pkg.tar.xz").write_bytes(self.new)

    def go(self, what):
        t = self.t
        return subprocess.run([sys.executable, str(PKG / "eidolon-update"), what], capture_output=True, text=True, env={
            **os.environ, "T": str(t), "PATH": f"{t}/bin:{os.environ['PATH']}", "EIDOLON_UPDATE_TEST": "1",
            "EIDOLON_PKG_RELEASE": f"{self.url}/rel", "EIDOLON_GH_API": f"{self.url}/api", "EIDOLON_UPDATE_RUN": f"{t}/run",
            "EIDOLON_RELEASE_FILE": f"{t}/release", "EIDOLON_LIVE_MARK": f"{t}/live", "EIDOLON_LOCAL_PKGS": f"{t}/pkgs",
            "EIDOLON_LOCAL_REPO": f"{t}/repo", "EIDOLON_PACMAN_CONF": f"{t}/pacman.conf", "EIDOLON_PACMAN_DB": f"{t}/db",
            "EIDOLON_PACMAN_CACHE": f"{t}/cache", "EIDOLON_ANDROID_FETCH": f"{t}/bin/fetch", "EIDOLON_PACMAN_INIT": "/nonexistent",
            "EIDOLON_ANDROID_BASE": f"{t}/android", "XDG_RUNTIME_DIR": f"{t}/user"})

    def status(self):
        return json.loads(self.go("status").stdout)

    def calls(self):
        return (self.t / "calls").read_text()

    def test_status_works_before_any_check(self):
        d = self.status()
        self.assertEqual(d["release"], {"commit": "0123456789ab-dirty", "branch": "", "built": "2026-12-27T00:00:00Z", "kernel": "6.6.164", "ram": True})
        self.assertEqual([p["name"] for p in d["ours"]], ["eidolon-android", "eidolon-rmnet"])
        self.assertEqual((d["busy"], d["packages"], d["arch"]), ("", [], []))

    def test_check_finds_the_three_kinds_and_changes_nothing(self):
        r = self.go("check")
        self.assertEqual(r.returncode, 0, r.stderr)
        d = self.status()
        self.assertEqual([(p["name"], p["new"]) for p in d["packages"]], [("eidolon-android", "0.1-2")])   # only what is installed
        self.assertEqual([p["name"] for p in d["arch"]], ["hyprland"])
        self.assertEqual((d["download"], d["errors"]), (120, []))
        self.assertEqual({k: d["image"][k] for k in ("known", "ahead", "parts")}, {"known": True, "ahead": 3, "parts": ["tools"]})
        self.assertEqual(d["image"]["commits"][0]["subject"], "power: one")
        self.assertNotIn("-Syu", self.calls())
        for line in self.calls().splitlines():   # pacman's own lists stay as they are
            self.assertTrue(line == "pacman -Q" or f"--dbpath {self.t}/run/db" in line, line)

    def test_one_source_away_leaves_the_others(self):
        (self.t / "web/rel/SHA256SUMS").unlink()
        (self.t / "web/api/compare/0123456789ab...main").unlink()
        self.go("check")
        d = self.status()
        self.assertEqual([e["part"] for e in d["errors"]], ["packages"])
        self.assertEqual(d["image"], {"known": False})   # an image from work that was not pushed
        self.assertEqual(len(d["arch"]), 1)

    def test_install_is_one_transaction(self):
        for f in ("android/mini/main.pid", "user/wayland-1"):   # both run since long ago
            (self.t / f).parent.mkdir(parents=True)
            (self.t / f).touch()
            os.utime(self.t / f, (1000, 1000))
        self.go("check")
        r = self.go("install")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.t / "pkgs/eidolon-android-0.1-2-aarch64.pkg.tar.xz").read_bytes(), self.new)
        log = (self.t / "run/log").read_text()
        self.assertIn("repo: eidolon-android-0.1-2-aarch64.pkg.tar.xz", log)
        self.assertEqual(self.calls().count("-Syu"), 1)
        self.assertIn("\n[eidolon]\n", (self.t / "pacman.conf").read_text())
        self.assertTrue(self.calls().rstrip().endswith("fetch"))   # the binaries of the new eidolon-android
        self.assertEqual(list((self.t / "cache").iterdir()), [])
        d = self.status()
        self.assertEqual((d["packages"], d["arch"], d["failed"], d["busy"]), ([], [], "", ""))
        self.assertEqual((d["last"]["count"], d["last"]["restart"]), (2, ["android", "session"]))
        os.utime(self.t / "user/wayland-1", (2e9, 2e9))   # a new session
        self.assertEqual(self.status()["last"]["restart"], ["android"])

    def test_the_compilers_come_and_go(self):
        before = (self.t / "installed").read_text()
        self.assertEqual(self.go("tools-off").returncode, 0)
        self.assertNotIn("-Rs", self.calls() if (self.t / "calls").exists() else "")
        self.assertEqual(self.go("tools").returncode, 0)
        self.assertIn("rust 1-1", (self.t / "installed").read_text())
        self.assertEqual(list((self.t / "cache").iterdir()), [])
        self.assertEqual(self.go("tools-off").returncode, 0)
        self.assertEqual((self.t / "installed").read_text(), before)
        # Rust that the owner installed stays.
        (self.t / "installed").write_text(before + "rust 1-1\n")
        self.go("tools")
        self.go("tools-off")
        self.assertIn("rust 1-1", (self.t / "installed").read_text())

    def test_a_wrong_file_is_not_installed(self):
        self.put_release("0" * 64)
        r = self.go("install")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("-Syu", self.calls())
        self.assertEqual(list((self.t / "pkgs").iterdir()), [])
        self.assertIn("SHA256SUMS", self.status()["failed"])

    def test_pacmans_refusal_is_told(self):
        (self.t / "broken").touch()
        self.assertEqual(self.go("install").returncode, 1)
        self.assertEqual(self.status()["failed"], "error: failed to prepare transaction")

    def test_one_at_a_time_and_a_killed_one_is_not_at_work(self):
        self.go("check")
        f = self.t / "run/status.json"
        f.write_text(json.dumps({**json.loads(f.read_text()), "busy": "install"}))
        self.assertEqual(self.status()["busy"], "")
        with open(self.t / "run/lock", "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            self.assertEqual(self.status()["busy"], "install")
            self.assertEqual(self.go("check").returncode, 1)

    def test_only_two_words_reach_root(self):
        (self.t / "bin/systemctl").write_text('#!/bin/sh\necho "$@" >> "$T/asked"\n')
        (self.t / "bin/systemctl").chmod(0o755)
        for line, answer in (("check", "ok"), ("install", "ok"), ("install hyprland", "error"), ("status", "error"), ("", "error"), ("check;id", "error")):
            r = subprocess.run(["sh", str(PKG / "eidolon-update-ctl")], input=line + "\n", capture_output=True, text=True,
                               env={"T": str(self.t), "PATH": f"{self.t}/bin:/usr/bin:/bin"})
            self.assertEqual(r.stdout.strip(), answer, line)
        self.assertEqual((self.t / "asked").read_text().splitlines(),
                         ["start --no-block eidolon-update@check.service", "start --no-block eidolon-update@install.service"])

    def test_the_socket_starts_the_one_that_reads_it(self):
        # systemd names the service of an Accept=yes socket after the socket
        for sock in PKG.parent.glob("*/*.socket"):
            if "Accept=yes" in sock.read_text():
                service = sock.with_name(sock.stem + "@.service").read_text()
                self.assertIn("StandardInput=socket", service, sock.name)


if __name__ == "__main__":
    unittest.main()
