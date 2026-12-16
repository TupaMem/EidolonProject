"""scripts/live/op13-live-arch.sh and the camera-block hold in stage 2 (no phone)."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/live/op13-live-arch.sh"
INIT = ROOT / "ci/live/stage2/init"


class LiveArchScriptTests(unittest.TestCase):
    def run_it(self, *args, path=None):
        env = dict(os.environ, OP13_WORK=tempfile.mkdtemp())
        if path is not None:
            env["PATH"] = path
        return subprocess.run(["bash", str(SCRIPT), *args], env=env, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=60)

    def test_syntax(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)

    def test_needs_the_signature_next_to_the_tarball(self):
        with tempfile.TemporaryDirectory() as t:
            tb = Path(t) / "ArchLinuxARM-aarch64-latest.tar.gz"
            tb.write_bytes(b"x")
            r = self.run_it(str(tb))
            self.assertNotEqual(r.returncode, 0)
            self.assertIn(".sig", r.stderr)

    def test_rejects_a_run_id_that_is_not_a_number(self):
        with tempfile.TemporaryDirectory() as t:
            tb = Path(t) / "a.tar.gz"
            tb.write_bytes(b"x")
            (Path(t) / "a.tar.gz.sig").write_bytes(b"x")
            r = self.run_it(str(tb), "12;rm")
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("RUN_ID", r.stderr)

    def test_checks_the_build_key_and_never_flashes(self):
        s = SCRIPT.read_text()
        self.assertIn("ALARM_KEY=68B3537F39A313B3E574D06777193F152BDBE6A6", s)
        self.assertIn('VALIDSIG .*$ALARM_KEY', s)
        self.assertIn('fastboot boot "$IMG"', s)
        self.assertNotIn("fastboot flash", s)
        self.assertNotIn("actions/upload", s)  # the SSH key stays on the PC


    def test_pulls_once_and_names_packages(self):
        s = SCRIPT.read_text()
        self.assertIn('git -C "$REPO" pull --ff-only', s)
        self.assertIn('OP13_PULLED=1 exec bash "$0" "$@"', s)
        self.assertIn("mkfs.erofs:erofs-utils:erofs-utils", s)
        self.assertIn('sudo pacman -S --needed $arch_pkgs', s)


class CameraHoldTests(unittest.TestCase):
    def test_held_from_the_start_and_bound_once_usb_is_up(self):
        init = INIT.read_text()
        self.assertIn('HOLD_DEVICES="adcb000.crm adc8000.rsc"', init)
        hold = init.index("echo op13-hold > \"$f\"")
        self.assertLess(hold, init.index("load_list /lib/modules\n"))
        # Build 29 reset the phone when they were bound at boot: by hand now.
        self.assertNotIn("\n    release_held\n", init)
        self.assertLess(init.index('log "USB gadget on $UDC'),
                        init.index("write_camera_on /bin/op13-camera-on"))
        self.assertIn("write_camera_on /newroot/usr/local/bin/op13-camera-on", init)
        # The power manager before the RSC that uses it.
        self.assertLess(init.index("adcb000.crm"), init.index("adc8000.rsc"))

    def test_camera_on_script_is_valid_shell(self):
        init = INIT.read_text()
        a = init.index("write_camera_on() {")
        b = init.index("\n}\n", init.index('chmod 0755 "$1"')) + 3
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "bin/op13-camera-on"
            script = 'HOLD_DEVICES="adcb000.crm adc8000.rsc"\n' + init[a:b] + f"write_camera_on {out}\n"
            subprocess.run(["sh", "-c", script], check=True)
            text = out.read_text()
            self.assertIn("for d in adcb000.crm adc8000.rsc; do", text)
            self.assertIn('echo > "$p/driver_override"', text)
            subprocess.run(["sh", "-n", str(out)], check=True)
            self.assertTrue(os.access(out, os.X_OK))

    def test_release_clears_the_override_and_probes(self):
        with tempfile.TemporaryDirectory() as t:
            dev = Path(t) / "devices"
            for d in ("adcb000.crm", "adc8000.rsc"):
                (dev / d).mkdir(parents=True)
                (dev / d / "driver_override").write_text("op13-hold\n")
            probe = Path(t) / "drivers_probe"
            init = INIT.read_text()
            start = init.index("HOLD_DEVICES=")
            end = init.index("\n}\n", init.index("release_held() {")) + 3
            block = init[start:end].replace("/sys/bus/platform/devices", str(dev)).replace(
                "/sys/bus/platform/drivers_probe", str(probe))
            script = "log() { echo \"$*\"; }\n" + block + "release_held\n"
            out = subprocess.run(["sh", "-c", script], check=True, capture_output=True,
                                 text=True).stdout
            self.assertEqual((dev / "adcb000.crm/driver_override").read_text(), "\n")
            self.assertEqual(probe.read_text(), "adc8000.rsc\n")  # the last write
            self.assertIn("still unbound: adcb000.crm", out)


if __name__ == "__main__":
    unittest.main()


class DlkmLoaderTests(unittest.TestCase):
    """load_dlkm with chroot, depmod and modprobe stubbed out."""

    def run_loader(self, chains, loaded=()):
        init = INIT.read_text()
        a = init.index("load_dlkm() {")
        b = init.index("\n}\n", a) + 3
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            nr, run, sysm = t / "newroot", t / "run", t / "sys"
            for d in (nr / "usr/bin", run, sysm):
                d.mkdir(parents=True)
            for tool in ("depmod", "modprobe"):
                (nr / "usr/bin" / tool).write_text("#!/bin/sh\n")
                (nr / "usr/bin" / tool).chmod(0o755)
            mods = nr / "usr/lib/op13-live/modules"
            for part in ("system_dlkm", "vendor_dlkm"):
                (mods / part).mkdir(parents=True)
            (mods / "system_dlkm/modules.load").write_text("8021q.ko\n")
            (mods / "vendor_dlkm/modules.load").write_text("msm_drm.ko\nufs_extra.ko\n")
            for m in loaded:
                (sysm / m).mkdir()
            chain_cases = "".join(f'            {k}) printf "{v}" ;;\n' for k, v in chains.items())
            body = init[a:b].replace("/newroot", str(nr)).replace("/run/", f"{run}/")
            script = f"""
M={nr}/usr/lib/op13-live/modules
log() {{ echo "LOG: $*"; }}
load_list() {{ echo "LOAD_LIST $1"; }}
is_loaded() {{ [ -d "{sysm}/$(echo "$1" | tr - _)" ]; }}
is_blocked() {{ case "$1" in *ufs*|*mmc*) return 0;; esac; return 1; }}
uname() {{ echo 6.6.164-test; }}
chroot() {{
    shift
    case "$1" in
        */depmod) return 0 ;;
        */modprobe)
            case "$3" in
{chain_cases}            *) return 1 ;;
            esac ;;
        */insmod) n="${{2##*/}}"; n="${{n%.ko}}"; echo "INSMOD $n"; mkdir -p "{sysm}/$n" ;;
    esac
}}
{body}
load_dlkm
cat {run}/op13-dlkm.err 2>/dev/null
"""
            return subprocess.run(["sh", "-uc", script], capture_output=True, text=True, check=True).stdout

    def test_loads_each_chain_in_order_and_skips_blocked_chains(self):
        out = self.run_loader({
            "8021q": "insmod /x/8021q.ko \\n",
            "msm_drm": "insmod /x/synx.ko \\ninsmod /x/msm_drm.ko \\n",
            "ufs_extra": "insmod /x/ufs_core.ko \\ninsmod /x/ufs_extra.ko \\n",
        })
        lines = [l for l in out.splitlines() if l.startswith("INSMOD")]
        self.assertEqual(lines, ["INSMOD 8021q", "INSMOD synx", "INSMOD msm_drm"])
        self.assertIn("system_dlkm (kmod): 1 loaded, 0 failed, 0 blocked", out)
        self.assertIn("vendor_dlkm (kmod): 1 loaded, 0 failed, 1 blocked", out)
        self.assertIn("blocked: ufs_extra", out)

    def test_already_loaded_dependencies_are_not_inserted_again(self):
        out = self.run_loader({"8021q": "insmod /x/8021q.ko \\n",
                               "msm_drm": "insmod /x/synx.ko \\ninsmod /x/msm_drm.ko \\n"},
                              loaded=("synx",))
        self.assertNotIn("INSMOD synx", out)
        self.assertIn("INSMOD msm_drm", out)
        self.assertIn("no chain: ufs_extra", out)

    def test_used_after_the_root_and_logs_are_copied_for_ssh(self):
        init = INIT.read_text()
        self.assertNotIn('load_list "$M/system_dlkm"\n    load_list "$M/vendor_dlkm"\n    guard', init)
        self.assertLess(init.index("\n    load_dlkm\n"), init.index("cp /run/op13-*.log"))
        self.assertIn("/newroot/run/op13-live/", init)


class InternetShareTests(unittest.TestCase):
    def test_asked_first_and_put_back_on_exit(self):
        s = SCRIPT.read_text()
        share = s[s.index("share_internet() {"):s.index("cleanup() {")]
        self.assertIn("[y/N]", share)
        self.assertLess(share.index("read -r ans < /dev/tty"), share.index("ip_forward=1"))
        self.assertIn('ip saddr "$PHONE_NET" oifname "$up" masquerade', share)
        clean = s[s.index("cleanup() {"):s.index("trap cleanup EXIT")]
        self.assertIn("nft delete table ip op13live", clean)
        self.assertIn("iptables -t nat -D POSTROUTING", clean)
        self.assertIn('net.ipv4.ip_forward=$OLD_FWD', clean)
        self.assertIn("ufw delete $UFW_ROUTE", clean)
        self.assertLess(s.index("\nshare_internet\n"), s.rindex('ssh $SSH_OPTS "root@$PHONE_ADDR"'))
