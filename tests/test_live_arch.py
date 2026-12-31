"""scripts/live/eidolon-live-arch.sh and the camera-block hold in stage 2 (no phone)."""
from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/live/eidolon-live-arch.sh"
INIT = ROOT / "ci/live/stage2/init"


class LiveArchScriptTests(unittest.TestCase):
    def run_it(self, *args, path=None):
        env = dict(os.environ, EIDOLON_WORK=tempfile.mkdtemp())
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
        self.assertIn('EIDOLON_PULLED=1 exec bash "$0" "$@"', s)
        self.assertIn("mkfs.erofs:erofs-utils:erofs-utils", s)
        self.assertIn('sudo pacman -S --needed $arch_pkgs', s)


class CameraHoldTests(unittest.TestCase):
    def test_held_from_the_start_and_bound_once_usb_is_up(self):
        init = INIT.read_text()
        self.assertIn('HOLD_DEVICES="adcb000.crm adc8000.rsc"', init)
        hold = init.index("echo eidolon-hold > \"$f\"")
        self.assertLess(hold, init.index("load_list /lib/modules\n"))
        # Build 29 bound them once USB was up and the phone reset (the apps
        # SMMU followed them): now only before USB, in smmu_first.
        self.assertEqual(init.count("\n    release_held\n"), 1)
        self.assertLess(init.index("\n    release_held\n"), init.index('echo "$UDC" > "$G/UDC"'))
        self.assertLess(init.index('log "USB gadget on $UDC'),
                        init.index("write_camera_on /bin/eidolon-camera-on"))
        self.assertIn("write_camera_on /newroot/usr/local/bin/eidolon-camera-on", init)
        # The power manager before the RSC that uses it.
        self.assertLess(init.index("adcb000.crm"), init.index("adc8000.rsc"))

    def test_camera_on_script_is_valid_shell(self):
        init = INIT.read_text()
        a = init.index("write_camera_on() {")
        b = init.index("\n}\n", init.index('chmod 0755 "$1"', a)) + 3
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "bin/eidolon-camera-on"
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
                (dev / d / "driver_override").write_text("eidolon-hold\n")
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

class SecondWindowTests(unittest.TestCase):
    def test_eidolon_ssh(self) -> None:
        t = (ROOT / "scripts/live/eidolon-ssh.sh").read_text()
        self.assertIn("-o UserKnownHostsFile=/dev/null", t)
        self.assertIn('"root@${EIDOLON_PHONE_ADDR:-172.16.42.1}" "$@"', t)
        self.assertIn("scripts/live/eidolon-ssh.sh", SCRIPT.read_text())

class DmesgFilterTests(unittest.TestCase):
    def test_eidolon_dmesg_drops_the_repeating_lines(self) -> None:
        init = INIT.read_text()
        a = init.index("    printf '%s\\n' '#!/bin/sh' \\\n        '[ \"${1:-}\" = -a ]")
        b = init.index("chmod 0755 /newroot/usr/local/bin/eidolon-dmesg", a)
        block = init[a:b].replace("/newroot/usr/local/bin/eidolon-dmesg", "$OUT").rstrip(" &\n")
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            (d / "dmesg").write_text("#!/bin/sh\nprintf 'OPLUS_CHG x\\nipa_fws.mdt failed\\nkeep me\\n"
                                     "wcd_usbss_is_in_reset_state\\n'\n")
            (d / "dmesg").chmod(0o755)
            env = {**os.environ, "PATH": f"{d}:{os.environ['PATH']}", "OUT": str(d / "f")}
            subprocess.run(["sh", "-c", block], check=True, env=env)
            out = subprocess.run(["sh", str(d / "f")], env=env, capture_output=True, text=True).stdout
            self.assertEqual(out, "keep me\n")
            out = subprocess.run(["sh", str(d / "f"), "-a"], env=env, capture_output=True, text=True).stdout
            self.assertEqual(out.count("\n"), 4)

class DisplayHoldTests(unittest.TestCase):
    """Build 32: sde-cesta probed before the interconnects stays bound but empty."""

    def test_held_before_the_modules_and_bound_by_hand(self) -> None:
        init = INIT.read_text()
        self.assertIn('CESTA_GLOB="*.qcom,sde_cesta"', init)
        hold = init.index('for d in /sys/bus/platform/devices/$CESTA_GLOB; do')
        self.assertLess(hold, init.index("load_list /lib/modules\n"))
        self.assertIn("write_display_on /newroot/usr/local/bin/eidolon-display-on", init)

    def test_display_comes_on_once_ssh_is_up(self) -> None:
        init = INIT.read_text()
        self.assertIn("ExecStart=/usr/local/bin/eidolon-display-on", init)
        self.assertIn("multi-user.target.wants/eidolon-display.service", init)
        self.assertIn("/usr/local/bin/eidolon-display-on; exec /usr/local/bin/eidolon-drm-test hold", init)
        self.assertLess(init.index("write_display_on /newroot/usr/local/bin/eidolon-display-on"),
                        init.index("# --- Hand over to systemd"))

    def test_panel_stays_on_for_touch(self) -> None:
        init = INIT.read_text()
        self.assertIn("screen=/usr/local/bin/eidolon-drm-test\\ hold; screen_restart=on-failure", init)
        self.assertIn("ExecStart=$screen", init)
        self.assertIn("screen=/usr/lib/eidolon-live/screen-run; screen_restart=always", init)
        self.assertIn("After=eidolon-display.service", init)
        self.assertIn("multi-user.target.wants/eidolon-screen.service", init)
        src = (ROOT / "ci/live/tools/eidolon-drm-test.c").read_text()
        self.assertIn('strcmp(argv[1], "hold") == 0', src)

    def test_display_on_script_is_valid_shell(self) -> None:
        init = INIT.read_text()
        a = init.index('CESTA_GLOB="')
        b = init.index("# eidolon-camera-on: what release_held does")
        with tempfile.TemporaryDirectory() as t:
            out = Path(t) / "eidolon-display-on"
            script = init[a:b].replace("for d in /sys/bus", "for d in /nonexistent") + f"write_display_on {out}\n"
            subprocess.run(["sh", "-c", script], check=True)
            text = out.read_text()
            subprocess.run(["sh", "-n", str(out)], check=True)
            self.assertIn("for p in /sys/bus/platform/devices/*.qcom,sde_cesta; do", text)
            self.assertIn('echo "$d" > /sys/bus/platform/drivers_probe', text)
            self.assertIn("device_component/*mdss_mdp*", text)

class GovernorTests(unittest.TestCase):
    """Build 34 kept every core at its top clock; build 35 hung switching before USB."""

    def test_script_switches_after_a_delay_by_a_fake_sysfs(self) -> None:
        init = INIT.read_text()
        a = init.index("write_governor() {")
        b = init.index("\n}\n", a) + 3
        with tempfile.TemporaryDirectory() as t:
            for n, govs in (("policy0", "performance schedutil"), ("policy6", "performance")):
                d = Path(t) / n
                d.mkdir()
                (d / "scaling_governor").write_text("performance\n")
                (d / "scaling_available_governors").write_text(govs + "\n")
            out = Path(t) / "lib/governor"
            subprocess.run(["sh", "-c", init[a:b] + f"write_governor {out}\n"], check=True)
            text = out.read_text()
            self.assertIn("sleep 20", text)
            self.assertIn("timeout 10", text)
            text = text.replace("sleep 20", ":").replace("/sys/devices/system/cpu/cpufreq", t)
            text = text.replace("/dev/kmsg", "/dev/null")
            subprocess.run(["sh", "-c", text], check=True)
            self.assertEqual((Path(t) / "policy0/scaling_governor").read_text().strip(), "schedutil")
            self.assertEqual((Path(t) / "policy6/scaling_governor").read_text().strip(), "performance")

    def test_runs_only_once_ssh_is_up(self) -> None:
        init = INIT.read_text()
        self.assertNotIn("\nset_governor\n", init)
        self.assertIn("write_governor /newroot/usr/lib/eidolon-live/governor", init)
        self.assertIn("After=eidolon-live-sshd.service", init)
        self.assertIn("multi-user.target.wants/eidolon-governor.service", init)
        self.assertIn('echo "::once:/bin/busybox chroot /newroot /usr/lib/eidolon-live/governor"', init)


class SmmuOrderTests(unittest.TestCase):
    """Build 30: binding apps-smmu after USB had started reset the phone."""

    def test_stage1_waits_longer_for_suppliers(self) -> None:
        s1 = (ROOT / "ci/live/stage1/init").read_text()
        self.assertIn("fw_devlink=permissive deferred_probe_timeout=30", s1)
        self.assertIn("|deferred_probe_timeout=*) ;;", s1)  # the bootloader's is dropped

    def test_smmu_before_usb(self) -> None:
        init = INIT.read_text()
        call = init.index("\n    smmu_first\n")
        self.assertLess(init.index("\nis_bound() {"), call)
        self.assertLess(init.index('probe_restart "first-stage modules loaded"'), call)
        self.assertLess(call, init.index("\nreprobe_usb_chain\n"))
        self.assertLess(call, init.index('echo "$UDC" > "$G/UDC"'))
        body = init[init.index("smmu_first() {"):call]
        self.assertIn("release_held", body)
        self.assertIn('echo eidolon-hold > "$f"', body)  # held if it never binds

    def test_hold_mode(self) -> None:
        init = INIT.read_text()
        self.assertIn('SMMU) case "$v" in hold) SMMU=hold ;; esac ;;', init)
        hold = init.index('if [ "$SMMU" = hold ]; then')
        self.assertLess(hold, init.index("load_list /lib/modules\n"))  # before arm_smmu loads
        # eidolon-camera-on must not release the SMMU in hold mode
        self.assertEqual(init.count('HOLD_DEVICES="'), 1)
        self.assertIn('LIVE_TAG="$LIVE_TAG-hold"', init)
        s = SCRIPT.read_text()
        self.assertIn('--smmu "$SMMU_MODE"', s)
        self.assertIn('WANT_TAG="$WANT_TAG-hold"', s)
        self.assertLess(s.index('SMMU_MODE="${EIDOLON_SMMU:-early}"'), s.index('WANT_TAG="$WANT_TAG-hold"'))


class RootfsQuotingTests(unittest.TestCase):
    """make_live_rootfs.sh runs its root setup inside fakeroot bash -c '...'."""

    def test_no_single_quote_inside_the_fakeroot_block(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        start = "fakeroot -- bash -Eeuo pipefail -c '"
        a = s.index(start) + len(start)
        b = s.index("\n'", a)
        self.assertNotIn("'", s[a:b])
        self.assertIn("DisableSandbox", s[a:b])
        self.assertIn('sed -i "/^XferCommand/d"', s[a:b])
        self.assertIn("ParallelDownloads = 5", s[a:b])
        self.assertIn('s/^DownloadUser/#&/', s[a:b])


class OnDeviceSetupTests(unittest.TestCase):
    """eidolon-setup runs on the phone: keyring, cage + foot, the screen session."""

    def test_setup_script(self) -> None:
        path = ROOT / "scripts/arch/eidolon-setup.sh"
        subprocess.run(["bash", "-n", str(path)], check=True)
        s = path.read_text()
        order = ["pacman-key --init", "pacman-key --populate archlinuxarm",
                 'pacman -Syy "${sandbox[@]}" --noconfirm',
                 'pacman -S "${sandbox[@]}" --needed --noconfirm archlinuxarm-keyring',
                 'pacman -Syu "${sandbox[@]}" --needed']
        self.assertEqual(sorted(order, key=s.index), order)
        for want in ("LIBSEAT_BACKEND=noop", "WLR_RENDERER=pixman", "exec cage -- foot",
                     "Conflicts=eidolon-screen.service", "HandlePowerKey=ignore", "pixelsize="):
            self.assertIn(want, s)

    def test_live_root_carries_it(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        self.assertIn('install -D -m 0755 "$EIDOLON_SETUP" "$root/usr/local/bin/eidolon-setup"', s)
        self.assertIn("HandlePowerKey=ignore", s)
        arch = (ROOT / "scripts/live/eidolon-live-arch.sh").read_text()
        self.assertIn("make_live_rootfs.sh scripts/arch -type f", arch[arch.index("RS_SHA="):])


class FirmwareSourceTests(unittest.TestCase):
    """Remote-processor firmware: LineageOS's modem first, an official OTA optional."""

    def test_lineage_modem_files_and_ota(self) -> None:
        arch = (ROOT / "scripts/live/eidolon-live-arch.sh").read_text()
        self.assertIn('lineage_extract.py" --modem-files "$WORK/lineage-zip/$LINEAGE_FILE"', arch)
        self.assertIn('lineage_extract.py" --modem-files "$EIDOLON_FIRMWARE_ZIP"', arch)
        self.assertIn('FIRMWARE_DIR="$FW"', arch)
        self.assertIn("$KTAG$FWTAG$QTAG$UTAG$PTAG.erofs", arch)
        ext = (ROOT / "scripts/lineage/lineage_extract.py").read_text()
        self.assertIn('firmware/vendor_bt_firmware', ext)

    def test_vendor_firmware_comes_first(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        order = ['"$STOCK_DIR/firmware/vendor_firmware"', '"$o/vendor_firmware"',
                 '"$o/vendor_firmware_mnt_image"', '"$STOCK_DIR/firmware/vendor_firmware_mnt_image"',
                 '"$o/vendor_bt_firmware"']
        self.assertEqual(sorted(order, key=s.index), order)
        self.assertIn('done < "$STOCK_DIR/firmware/search-order.txt"', s)
        arch = (ROOT / "scripts/live/eidolon-live-arch.sh").read_text()
        self.assertIn('STOCK="$WORK/lineage-${LINEAGE_FILE%.zip}-mo"', arch)



class MicroSystemTests(unittest.TestCase):
    """First setup, logs, the health check and the trimmed root, both inits."""

    def test_scripts_parse(self) -> None:
        for n in ("eidolon-firstboot", "eidolon-logs", "eidolon-klog", "eidolon-doctor", "eidolon-pacman-init",
                  "eidolon-coproc", "eidolon-modem-start", "eidolon-modem-auto", "eidolon-netd", "eidolon-wifi",
                  "eidolon-diag", "eidolon-app", "eidolon-power"):
            subprocess.run(["bash", "-n", str(ROOT / f"scripts/arch/{n}.sh")], check=True)

    def test_wifi_password_is_never_in_the_image(self) -> None:
        rootfs = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        self.assertIn('rm -rf "$root/etc/NetworkManager/system-connections"', rootfs)
        self.assertNotIn("psk=", rootfs)

    def test_wifi_powersave_is_off_for_downloads(self) -> None:
        # 2026-12-19: powersave held TCP cwnd near 10 over the ~160 ms mirror
        # path (~0.4 MB/s); off gives 3-5 MB/s.
        s = (ROOT / "scripts/arch/eidolon-pacman-init.sh").read_text()
        self.assertIn('iw dev "$WIFI_IF" set power_save off', s)
        self.assertLess(s.index("set power_save off"), s.index("# 2. Mirrors."))
        # And eidolon-power leaves it off meanwhile: it looks for the PID of a live process there.
        self.assertIn('echo "$$" > "$POWER_RUN/wifi-full"', s[:s.index("# 2. Mirrors.")])
        rootfs = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        self.assertIn("wifi.powersave = 2", rootfs)

    def test_pacman_init_offline_part_first(self) -> None:
        s = (ROOT / "scripts/arch/eidolon-pacman-init.sh").read_text()
        self.assertLess(s.index("# 3. Keyring."), s.index("# 1. DNS."))
        self.assertLess(s.index('[ "$OFFLINE" = 0 ] ||'), s.index("# 1. DNS."))
        self.assertIn("exec flock -w 900 /run/lock/eidolon-pacman-init", s)
        fb = (ROOT / "scripts/arch/eidolon-firstboot.sh").read_text()
        self.assertIn("eidolon-pacman-init --offline", fb)
        self.assertIn('DONE="$STATE/firstboot.done"', fb)

    def test_keyring_survives_the_phone_clock(self) -> None:
        # 2026-12-18: the phone booted with its clock in 1970 and no /dev/fd,
        # pacman-key failed half way and the keyring was never made again.
        s = (ROOT / "scripts/arch/eidolon-pacman-init.sh").read_text()
        self.assertLess(s.index("clock_floor\n"), s.index("# 3. Keyring."))
        self.assertIn('if [ ! -e "$KR/.eidolon-populated" ]; then', s)
        self.assertLess(s.index("net_time\n"), s.index("pacman -Syy --noconfirm"))
        init = (ROOT / "ci/live/stage2/init").read_text()
        self.assertIn("ln -s /proc/self/fd /dev/fd", init)
        self.assertIn("    write_release /newroot/etc/eidolon-release\n    clock_floor\n    guard_block_devices", init)

    def test_standard_dev_nodes_are_world_writable(self) -> None:
        # mdev sets /dev/null and friends 0660 on every scan, mdev -d's too, so the
        # rule must be in mdev.conf before the first scan (2026-12-20: makepkg as a
        # non-root user got "/dev/null: Permission denied" after a chmod that mdev undid).
        init = (ROOT / "ci/live/stage2/init").read_text()
        want = r"printf '%s\n' '^(null|zero|full|random|urandom|tty|ptmx|kgsl-3d0|dma_heap/.*)$ 0:0 666' '^(card[0-9]+|renderD[0-9]+)$ 0:983 660' '^input/event[0-9]+$ 0:992 660' > /etc/mdev.conf"
        self.assertIn(want, init)
        self.assertLess(init.index(want), init.index("mdev -s"))
        self.assertLess(init.index("mdev -s"), init.index("mdev -d"))

    def test_mirror_pick_ranks_and_refreshes_the_list(self) -> None:
        # 2026-12-18: via a VPN the geo mirror led to va.us and pacman -Syu
        # stopped on "Operation too slow"; 2026-12-19: de4 won the old
        # status-line probe, then held one package at 12 KB/s after 110 MB.
        # Mirrors are ranked by a 128 KiB probe, then 4 MiB, fastest first.
        s = (ROOT / "scripts/arch/eidolon-pacman-init.sh").read_text()
        probe = s[s.index("probe_mirror() {"):s.index("\n}\n", s.index("probe_mirror() {")) + 3]
        self.assertIn('range="${2:-0-131071}"', probe)
        self.assertIn('-r "$range"', probe)
        self.assertIn("-fsSL", probe)
        self.assertIn("%{speed_download}", probe)
        self.assertIn("extra/extra.db", probe)
        self.assertIn("0-4194303", s)
        self.assertNotIn("/dev/tcp", probe)
        block = s[s.index("# 2. Mirrors."):s.index("# 0, online:")]
        with tempfile.TemporaryDirectory() as t:
            ml = Path(t) / "mirrorlist"
            ml.write_text("# old\n"
                          "# eidolon-pacman-init: mirror.archlinuxarm.org did not resolve here\n"
                          "Server = http://va.us.mirror.archlinuxarm.org/$arch/$repo\n"
                          "Server = http://mirror.archlinuxarm.org/$arch/$repo\n")
            block = block.replace("ML=/etc/pacman.d/mirrorlist", f"ML={ml}")
            script = (
                "set -Eeuo pipefail\n"
                "say() { echo \"[*] $*\"; }\n"
                "die() { echo \"[!] $*\" >&2; exit 1; }\n"
                "resolves() { [ \"$1\" = mirror.archlinuxarm.org ]; }\n"
                "probe_mirror() { case \"$1\" in "
                "tw.*) echo 10000 ;; de3.*) echo 90000 ;; de.*) echo 30000 ;; sg.*) echo 60000 ;; "
                "*) return 1 ;; esac; }\n"
                + block
            )
            r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
            self.assertIn("mirror: de3.mirror.archlinuxarm.org sg.mirror.archlinuxarm.org "
                          "de.mirror.archlinuxarm.org", r.stdout)
            # Speeds and time of the pick are in the log too.
            self.assertIn("mirror 128 KiB probe (KiB/s): de3.mirror.archlinuxarm.org=88", r.stdout)
            self.assertIn("mirror 4 MiB probe (KiB/s): de3.mirror.archlinuxarm.org=88", r.stdout)
            self.assertIn("mirror selection:", r.stdout)
            text = ml.read_text()
            servers = [l for l in text.splitlines() if l.startswith("Server = ")]
            self.assertEqual(servers, [
                "Server = http://de3.mirror.archlinuxarm.org/$arch/$repo",
                "Server = http://sg.mirror.archlinuxarm.org/$arch/$repo",
                "Server = http://de.mirror.archlinuxarm.org/$arch/$repo",
                "Server = http://de4.mirror.archlinuxarm.org/$arch/$repo",
                "Server = http://dk.mirror.archlinuxarm.org/$arch/$repo",
                "Server = http://fr.mirror.archlinuxarm.org/$arch/$repo",
                "Server = http://mirror.archlinuxarm.org/$arch/$repo",
            ])
            subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
            self.assertEqual(ml.read_text(), text)

    def test_pacman_retry_tries_again_after_a_stall(self) -> None:
        s = (ROOT / "scripts/arch/eidolon-pacman-init.sh").read_text()
        fn = s[s.index("pacman_retry() {"):s.index("\n}\n", s.index("pacman_retry() {")) + 3]
        with tempfile.TemporaryDirectory() as t:
            counter = Path(t) / "n"
            fake = Path(t) / "pacman"
            fake.write_text("#!/bin/sh\n"
                            f"echo x >> {counter}\n"
                            f"[ \"$(wc -l < {counter})\" -ge 3 ]\n")
            fake.chmod(0o755)
            script = ("set -Eeuo pipefail\nsay() { echo \"[*] $*\"; }\nsleep() { :; }\n" + fn +
                      f"\nPATH={t}:$PATH\npacman_retry pacman try\n")
            r = subprocess.run(["bash", "-c", script], capture_output=True, text=True, check=True)
            self.assertEqual(r.stdout.count("trying again"), 2)
        fb = (ROOT / "scripts/arch/eidolon-firstboot.sh").read_text()
        self.assertIn('PACMAN_TRIES="${EIDOLON_PACMAN_TRIES:-4}"', fb)
        self.assertIn('if pacman -Syu --needed --noconfirm $pkgs 2>&1 | tee -a "$LOG"; then', fb)
        self.assertIn('say "pacman -Syu failed (try $attempt of $PACMAN_TRIES); trying again"', fb)
        self.assertIn("pacman_retry pacman -Syy --noconfirm", s)
        self.assertIn("pacman_retry pacman -S --needed --noconfirm archlinuxarm-keyring", s)

    def test_pacman_native_parallel_downloads(self) -> None:
        # 2026-12-20: a custom XferCommand makes pacman download sequentially
        # (~0.9 MB/s); use pacman's native parallel downloads instead.
        s = (ROOT / "scripts/arch/eidolon-pacman-init.sh").read_text()
        self.assertIn("XferCommand removed", s)
        self.assertIn("ParallelDownloads = 5", s)
        self.assertLess(s.index("XferCommand"), s.index("# 2. Mirrors."))
        sec = s[s.index("# 4. Pacman settings."):s.index('[ "$OFFLINE" = 0 ]')]
        with tempfile.TemporaryDirectory() as t:
            conf = Path(t) / "pacman.conf"
            conf.write_text("[options]\nDownloadUser = alpm\n"
                            "XferCommand = /usr/bin/curl --speed-limit 51200 --speed-time 15 -o %o %u\n")
            sec = sec.replace("/etc/pacman.conf", str(conf))
            script = ("set -Eeuo pipefail\n"
                      "say() { echo \"[*] $*\"; }\n"
                      "pacman() { echo --disable-sandbox; }\n" + sec)
            for _ in range(2):
                subprocess.run(["bash", "-c", script], capture_output=True,
                               text=True, check=True)
            lines = conf.read_text().splitlines()
            self.assertFalse(any(l.startswith("XferCommand") for l in lines))
            self.assertIn("ParallelDownloads = 5", lines)
            # 2026-12-19: downloads ran as alpm via DownloadUser and could not
            # write /var/lib/pacman/sync or the cache; every sync failed.
            self.assertFalse(any(l.startswith("DownloadUser") for l in lines))
            self.assertIn("#DownloadUser = alpm", lines)

    def test_touch_spi_driver_waits_for_gpi_dma(self) -> None:
        # 2026-12-18: touch probed on spi0 before GPI DMA bound and failed
        # for good ("Failed to get tx DMA ch 0"); rebinding the controller
        # by hand reset the phone. The SPI driver now loads after GPI DMA.
        init = (ROOT / "ci/live/stage2/init").read_text()
        self.assertNotIn("/unbind", init[init.index("late_modules() {"):init.index("late_modules() {") + 1500])
        self.assertIn('LATE_MODULES="spi-msm-geni"', init)
        self.assertIn('[ "$LATE_HELD" = 1 ] && for b in $LATE_MODULES', init)
        self.assertLess(init.index("\nLATE_HELD=1\n"), init.index("\nload_list /lib/modules\n"))
        self.assertLess(init.index("\n    smmu_first\n"), init.index("\nlate_modules\n"))
        self.assertLess(init.index("\nlate_modules\n"), init.index("reprobe_usb_chain\nsleep 2"))
        w = init[init.index("late_modules() {"):]
        self.assertLess(w.index("gpi_bound"), w.index("LATE_HELD=0"))

    def test_systemd_takes_over_after_the_install(self) -> None:
        # 2026-12-19, Isaac: install arch-systemd from the micro system and
        # hand the host over to it (in RAM for now).
        init = INIT.read_text()
        self.assertIn('INIT) case "$v" in systemd|handover) INIT="$v" ;; esac ;;', init)
        self.assertIn('[ "$HANDOVER_OK" = 1 ] && echo "::restart:/bin/eidolon-handover"', init)
        self.assertLess(init.index("write_handover /bin/eidolon-handover"), init.index("exec /bin/busybox init\n"))
        h = init[init.index("write_handover() {"):init.index("\nHANDOVER\n")]
        self.assertIn('[ "$$" = 1 ]', h)
        self.assertLess(h.index("handover.keep"), h.index("exec /bin/busybox switch_root"))
        self.assertIn("exec /bin/busybox switch_root /newroot /usr/lib/systemd/systemd", h)
        self.assertIn('back "switch_root failed"', h)  # busybox init again, never a halt
        inst = (ROOT / "scripts/arch/eidolon-installer.sh").read_text()
        self.assertIn('KEEP_DAEMONS="${EIDOLON_KEEP_DAEMONS:-rmtfs tqftpserv pd-mapper qrtr-ns}"', inst)
        # The kernel's PD mapper is loaded by eidolon-coproc itself (no list has it).
        cp = (ROOT / "scripts/arch/eidolon-coproc.sh").read_text()
        self.assertIn('[ "$pdm" = kernel ] && [ ! -d /sys/module/qcom_pd_mapper ]', cp)
        self.assertIn("pd-mapper instead", cp)
        f = inst[inst.index("handover() {"):]
        self.assertLess(f.index('cp "/proc/$p/cmdline"'), f.index("kill -QUIT 1"))
        self.assertIn("    handover) handover ;;", inst)
        arch = (ROOT / "scripts/live/eidolon-live-arch.sh").read_text()
        self.assertIn('INIT="${EIDOLON_INIT:-handover}"', arch)

    def test_handover_script_is_valid_shell(self) -> None:
        init = INIT.read_text()
        h = init[init.index("<<'HANDOVER'\n") + len("<<'HANDOVER'\n"):init.index("\nHANDOVER\n")]
        r = subprocess.run(["sh", "-n"], input=h, text=True, capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_doctor_runs_on_this_machine(self) -> None:
        r = subprocess.run(["bash", str(ROOT / "scripts/arch/eidolon-doctor.sh"), "--env"],
                           capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        keys = [line.split("=")[0] for line in r.stdout.splitlines()]
        for k in ("release", "init", "usb", "net", "adsp", "battery", "display", "pressure", "oomd",
                  "firstboot"):
            self.assertIn(k, keys)

    def test_network_stack_is_the_standard_one(self) -> None:
        fb = (ROOT / "scripts/arch/eidolon-firstboot.sh").read_text()
        self.assertIn('pacman -Syu --needed --noconfirm $pkgs', fb)
        self.assertIn("systemctl enable --now NetworkManager.service", fb)
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        for want in ('"respawn /usr/local/bin/eidolon-netd udev"', '"respawn /usr/local/bin/eidolon-netd nm"', '"respawn /usr/local/bin/eidolon-netd mm"', '"respawn /usr/local/bin/eidolon-netd wpa"',
                     "networkmanager wpa_supplicant iw", "unmanaged-devices=interface-name:usb*",
                     "80-drivers.rules", "99-default.link", "dns=none"):
            self.assertIn(want, s)
        s2 = (ROOT / "ci/live/stage2/init").read_text()
        # systemd boot orders the net udev trigger before NetworkManager but
        # never starts NetworkManager itself.
        self.assertIn("Before=NetworkManager.service", s2)
        self.assertNotIn("systemctl enable", s2)
        self.assertNotIn("systemctl start", s2)
        self.assertIn("mount --bind /ram/pacman /newroot/var/lib/pacman", s2)
        wifi = (ROOT / "scripts/arch/eidolon-wifi.sh").read_text()
        self.assertIn('nmcli --ask device wifi connect "$1"', wifi)

    def test_root_carries_them(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        for want in ('"respawn /usr/local/bin/eidolon-klog"', '"once /usr/local/bin/eidolon-firstboot"',
                     "eidolon-firstboot.service", "eidolon-klog.service", "Storage=volatile", "ReadKMsg=no",
                     "usr/lib/eidolon/release.build", "IgnorePkg = linux-aarch64 linux-firmware",
                     "-zlz4hc,12 -C65536 -Eztailpacking",
                     "s/^#*PasswordAuthentication .*/PasswordAuthentication yes/"):
            self.assertIn(want, s)
        arch = (ROOT / "scripts/live/eidolon-live-arch.sh").read_text()
        rs = arch[arch.index("RS_SHA="):arch.index("QCOM_TOOLS=")]
        # The root's name changes with anything in scripts/arch.
        self.assertIn("make_live_rootfs.sh scripts/arch -type f", rs)
        for n in ("eidolon-firstboot", "eidolon-logs", "eidolon-klog", "eidolon-doctor", "eidolon-netd", "eidolon-wifi",
                  "eidolon-diag", "eidolon-app", "eidolon-build", "eidolon-android-fetch"):
            self.assertTrue((ROOT / f"scripts/arch/{n}.sh").is_file(), n)
        self.assertIn("eidolon-installer eidolon-modem-auto eidolon-desktop eidolon-diag eidolon-app", s)
        for want in ('--stage2 "$REPO/ci/live/stage2/init"', "eidolon-firstboot --now", "eidolon-logs -",
                     "max-download-size", "--no-coproc", '--root "$ROOT"'):
            self.assertIn(want, arch)

    def test_profile_sets_the_wifi_drivers_file(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        read = next(l for l in s.splitlines() if l.startswith("WIFI_INI="))
        block = s[s.index('    if [ -n "$WIFI_INI" ]; then'):s.index('    if [ -n "$TURNIP_ZIP" ]; then')]
        self.assertNotIn("'", block)   # it runs inside bash -c '...'
        with tempfile.TemporaryDirectory() as tmp:
            ini = Path(tmp) / "wlan/peach/WCNSS_qcom_cfg.ini"
            ini.parent.mkdir(parents=True)
            ini.write_text("# gEnablefwlog=1 is the default\ngEnablefwlog=1\ngEnablefwlogX=1\n gEnablefwlog = 2\nEND\n")
            subprocess.run(["bash", "-euc", f"{read}\nfw={tmp}\n{block}"], check=True, capture_output=True, env={
                **os.environ, "DEVICE_PROFILE": str(ROOT / "profiles/device/oneplus-dodge.toml"),
                "SOC_PROFILE": str(ROOT / "profiles/soc/sm8750.toml")})
            self.assertEqual(ini.read_text(), "gEnablefwlog=0\n# gEnablefwlog=1 is the default\ngEnablefwlogX=1\nEND\n")

    def test_monolithic_image_is_the_default(self) -> None:
        arch = (ROOT / "scripts/live/eidolon-live-arch.sh").read_text()
        for want in ('BOOT_MODE="${EIDOLON_BOOT:-direct}"', 'ROOT_IN_IMAGE="${EIDOLON_ROOT_IN_IMAGE:-0}"',
                     'build_image "$IMG" 0', 'build_image "$IMG_MONO" 1',
                     'IMG="$IMG_MONO"; MONO=1', "the root goes over USB as before"):
            self.assertIn(want, arch)
        # The fit check comes before fastboot boot, and kexec never embeds.
        self.assertLess(arch.index('build_image "$IMG_MONO" 1'), arch.index('fastboot boot "$IMG"'))
        # A phone still in fastboot after the boot: the root goes over USB, or the run stops.
        boot = arch[arch.index('fastboot boot "$IMG"'):]
        self.assertIn("if still_in_fastboot; then", boot)
        self.assertIn('IMG="$IMG_USB"', boot)
        self.assertIn('IMG_USB="$IMG"; IMG="$IMG_MONO"; MONO=1', arch)
        self.assertIn("fastboot devices 2>/dev/null | grep -q .", arch)
        kx = arch[arch.index('if [ "$BOOT_MODE" = kexec ]; then'):arch.index("MONO=0")]
        self.assertIn("ROOT_IN_IMAGE=0", kx)

    def test_download_size_parsing(self) -> None:
        # The same three lines as the script: decimal (this phone) and hex.
        arch = (ROOT / "scripts/live/eidolon-live-arch.sh").read_text()
        i = arch.index('case "$max" in 0x')
        body = "\n".join(arch[i:].splitlines()[:2])
        for raw, want in (("805306368", "805306368"), ("0x30000000", "805306368"), ("junk", "")):
            out = subprocess.run(["bash", "-c", f'max="{raw}"\n{body}\nprintf %s "$max"'],
                                 capture_output=True, text=True, check=True).stdout
            self.assertEqual(out, want)


class ResourceControlTests(unittest.TestCase):
    """Android-like limits: oomd/slices in the root, eidolon-diag and eidolon-app."""

    def fake_bin(self, d: Path) -> Path:
        b = d / "bin"
        b.mkdir()
        logger = '#!/bin/sh\nprintf "%s %s\\n" "${0##*/}" "$*" >> "$LOG"\n'
        for name in ("timeout", "systemd-run"):
            (b / name).write_text(logger)
            (b / name).chmod(0o755)
        # systemctl --user is-active: report inactive so eidolon-app keeps the first name.
        (b / "systemctl").write_text("#!/bin/sh\nexit 1\n")
        (b / "systemctl").chmod(0o755)
        return b

    def test_diag_limits_as_root_and_non_root(self) -> None:
        script = ROOT / "scripts/arch/eidolon-diag.sh"
        self.assertTrue(os.access(script, os.X_OK))
        for uid, clamp in (("0", "uclampset -M 200"), ("1000", "")):
            with tempfile.TemporaryDirectory() as t:
                d = Path(t)
                b = self.fake_bin(d)
                (b / "id").write_text(f"#!/bin/sh\necho {uid}\n")
                (b / "id").chmod(0o755)
                log = d / "log"
                env = dict(os.environ, PATH=f"{b}:{os.environ['PATH']}", LOG=str(log))
                r = subprocess.run(["bash", str(script), "--", "sh", "-c", "echo hi"],
                                   env=env, capture_output=True, text=True)
                self.assertEqual(r.returncode, 0, r.stderr)
                want = "timeout --kill-after=5 120 prlimit --cpu=60:65"
                if clamp:
                    want += " " + clamp
                want += " nice -n 10 sh -c echo hi"
                self.assertEqual(log.read_text().strip(), want)
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            b = self.fake_bin(d)
            (b / "id").write_text("#!/bin/sh\necho 0\n")
            (b / "id").chmod(0o755)
            log = d / "log"
            env = dict(os.environ, PATH=f"{b}:{os.environ['PATH']}", LOG=str(log))
            r = subprocess.run(["bash", str(script), "-w", "3", "-c", "2", "-m", "100", "-n", "5",
                                "--", "cat"], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(log.read_text().strip(),
                             "timeout --kill-after=5 3 prlimit --cpu=2:7 uclampset -M 100 nice -n 5 cat")
        # A real timeout stops a hung diagnostic (124 = timeout).
        r = subprocess.run(["bash", str(script), "-w", "1", "-c", "5", "--", "sleep", "10"],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 124)
        r = subprocess.run(["bash", str(script)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)

    def test_app_runs_in_its_own_scope(self) -> None:
        script = ROOT / "scripts/arch/eidolon-app.sh"
        self.assertTrue(os.access(script, os.X_OK))
        with tempfile.TemporaryDirectory() as t:
            d = Path(t)
            b = self.fake_bin(d)
            log = d / "log"
            env = dict(os.environ, PATH=f"{b}:{os.environ['PATH']}", LOG=str(log))
            r = subprocess.run(["bash", str(script), "--", "sleep", "5"], env=env,
                               capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(log.read_text().strip(),
                             "systemd-run --user --scope --quiet --collect --slice=app.slice "
                             "--description=eidolon-app: sleep --unit=eidolon-sleep.scope -- sleep 5")
            log.unlink()
            r = subprocess.run(["bash", str(script), "--background", "-n", "my app", "--", "sleep", "5"],
                               env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertEqual(log.read_text().strip(),
                             "systemd-run --user --scope --quiet --collect --slice=background.slice "
                             "--description=eidolon-app: sleep --unit=eidolon-my-app.scope -- nice -n 10 sleep 5")
            r = subprocess.run(["bash", str(script)], env=env, capture_output=True, text=True)
            self.assertEqual(r.returncode, 2)

    def test_root_configures_oomd_slices_and_helpers(self) -> None:
        s = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        self.assertIn("ManagedOOMMemoryPressure=kill", s)
        self.assertIn("ManagedOOMMemoryPressureLimit=40%%", s)
        self.assertIn("ManagedOOMMemoryPressureDurationSec=10s", s)
        self.assertIn("MemoryHigh=75%%", s)
        self.assertIn("MemoryMax=90%%", s)
        self.assertIn("/etc/systemd/system/user@.service.d/50-eidolon-resources.conf", s)
        self.assertIn("/etc/systemd/user/app.slice.d/50-eidolon.conf", s)
        self.assertIn("/etc/systemd/user/app-graphical.slice.d/50-eidolon.conf", s)
        self.assertIn("CPUWeight=200", s)
        self.assertIn("multi-user.target.wants/systemd-oomd.service", s)
        self.assertIn("sockets.target.wants/systemd-oomd.socket", s)
        self.assertIn("dbus-org.freedesktop.oom1.service", s)
        logs = (ROOT / "scripts/arch/eidolon-logs.sh").read_text()
        self.assertIn("snap pressure.txt", logs)
        self.assertIn("/sys/fs/cgroup/memory.pressure", logs)
        self.assertIn("snap oomctl.txt oomctl", logs)
        self.assertIn("snap cgtop.txt", logs)
        doctor = (ROOT / "scripts/arch/eidolon-doctor.sh").read_text()
        self.assertIn("/sys/fs/cgroup/memory.pressure", doctor)
        self.assertIn("cgroup_disable=pressure", doctor)
        docs = (ROOT / "docs/DIRECT_BOOT.md").read_text()
        self.assertIn("cgroup_disable=pressure", docs)
        self.assertIn("CONFIG_CFS_BANDWIDTH=y", docs)


class AndroidImagesTests(unittest.TestCase):
    def test_the_images_go_only_when_the_phone_has_others(self):
        with tempfile.TemporaryDirectory() as t:
            Path(t, "SHA256SUMS").write_text("abc  ./system.img\n")
            # A stand-in for ssh: "cat FILE" shows $HAS, the copy drains stdin and says so.
            code = (f'source "{ROOT}/scripts/lib/android-images.sh"\n'
                    'phone() { if [ "$1" = cat ]; then echo "$HAS"; else cat >/dev/null; echo copied; fi; }\n'
                    f'put_android_images "{t}" phone\n')
            for has, out in (("abc  ./system.img", ""), ("old", "copied\n")):
                r = subprocess.run(["bash", "-c", code], env=dict(os.environ, HAS=has), capture_output=True, text=True)
                self.assertEqual((r.returncode, r.stdout), (0, out), r.stderr)

if __name__ == "__main__":
    unittest.main()


LOADER = ROOT / "ci/live/stage2/eidolon-load-dlkm"


class DlkmLoaderTests(unittest.TestCase):
    """eidolon-load-dlkm with depmod, modprobe, insmod and uname stubbed out."""

    def run_loader(self, chains, loaded=(), parts=()):
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            bin_, mods, sysm = t / "bin", t / "mods", t / "sys"
            for d in (bin_, sysm, mods / "system_dlkm", mods / "vendor_dlkm"):
                d.mkdir(parents=True)
            (mods / "system_dlkm/modules.load").write_text("8021q.ko\n")
            (mods / "vendor_dlkm/modules.load").write_text("msm_drm.ko\nufs_extra.ko\nwlan.ko\n")
            (t / "block").write_text("wlan_dep\n")
            for m in loaded:
                (sysm / m).mkdir()
            cases = "".join(f'    {k}) printf "{v}" ;;\n' for k, v in chains.items())
            stubs = {
                "uname": "echo 6.6.164-test",
                "depmod": "exit 0",
                "modprobe": f'case "$2" in\n{cases}    *) exit 1 ;;\nesac',
                "insmod": f'n="${{1##*/}}"; n="${{n%.ko}}"; echo "INSMOD $n"; shift; '
                          f'[ $# -gt 0 ] && echo "OPTS $n $*"; mkdir -p "{sysm}/$n"',
            }
            for k, v in stubs.items():
                (bin_ / k).write_text("#!/bin/sh\n" + v + "\n")
                (bin_ / k).chmod(0o755)
            (t / "cmdline").write_text("console=ttyMSM0 msm_drm.dsi_display0=qcom,panel_A:PanelID-0x1: "
                                       "androidboot.mode=normal synx.x=1\n")
            env = dict(os.environ, PATH=f"{bin_}:/usr/bin:/bin", EIDOLON_DLKM=str(mods),
                       EIDOLON_CMDLINE=str(t / "cmdline"),
                       EIDOLON_BLOCK=str(t / "block"), EIDOLON_RUN=str(t / "run"),
                       EIDOLON_SYSMOD=str(sysm), EIDOLON_KMOD=str(t / "kmod"))
            r = subprocess.run(["sh", str(LOADER), *parts], env=env, capture_output=True,
                               text=True, check=True)
            self.assertTrue((t / "kmod/6.6.164-test/eidolon").is_symlink())
            err = t / "run/dlkm.err"
            return r.stdout + (err.read_text() if err.exists() else "")

    CHAINS = {
        "8021q": "insmod /x/8021q.ko \\n",
        "msm_drm": "insmod /x/synx.ko \\ninsmod /x/msm_drm.ko \\n",
        "ufs_extra": "insmod /x/ufs_core.ko \\ninsmod /x/ufs_extra.ko \\n",
        "wlan": "insmod /x/wlan_dep.ko \\ninsmod /x/wlan.ko \\n",
    }

    def test_each_chain_in_order_and_blocked_chains_skipped(self):
        out = self.run_loader(self.CHAINS)
        lines = [l for l in out.splitlines() if l.startswith("INSMOD")]
        self.assertEqual(lines, ["INSMOD 8021q", "INSMOD synx", "INSMOD msm_drm"])
        self.assertIn("eidolon-load-dlkm: + synx", out)
        self.assertIn("system_dlkm: 1 loaded, 0 failed, 0 blocked", out)
        self.assertIn("vendor_dlkm: 1 loaded, 0 failed, 2 blocked", out)
        self.assertIn("blocked: ufs_extra (needs ufs_", out)
        self.assertIn("blocked: wlan (needs wlan_dep)", out)

    def test_command_line_options_reach_insmod(self):
        out = self.run_loader(self.CHAINS)
        self.assertIn("OPTS msm_drm dsi_display0=qcom,panel_A:PanelID-0x1:", out)
        self.assertNotIn("OPTS synx", out)
        self.assertNotIn("OPTS 8021q", out)

    def test_stage2_passes_command_line_options(self):
        init = INIT.read_text()
        for line in init.splitlines():
            if line.strip().startswith(("insmod ", "if insmod ")):
                self.assertIn("$(mod_opts ", line)
        a = init.index("MOD_OPTS_ONLY=")
        b = init.index("\n}\n", a) + 3
        with tempfile.TemporaryDirectory() as t:
            cl = Path(t) / "cmdline"
            cl.write_text("msm_drm.dsi_display0=qcom,p:ID: oplus_bsp_tp_custom.x=2 pci-msm-drv.pcie_sm_regs=0x1 androidboot.a=b\n")
            r = subprocess.run(["sh", "-c", init[a:b] + "mod_opts msm_drm.ko; mod_opts oplus_bsp_tp_custom; mod_opts pci-msm-drv; mod_opts none"],
                               env=dict(os.environ, EIDOLON_CMDLINE=str(cl)), capture_output=True, text=True, check=True)
            self.assertEqual(r.stdout.split(), ["dsi_display0=qcom,p:ID:", "x=2"])

    def test_loaded_ones_are_left_and_one_part_can_be_named(self):
        out = self.run_loader(self.CHAINS, loaded=("synx",), parts=("vendor_dlkm",))
        self.assertNotIn("INSMOD synx", out)
        self.assertNotIn("INSMOD 8021q", out)
        self.assertIn("INSMOD msm_drm", out)

    def test_stage2_loads_only_system_dlkm_and_copies_logs(self):
        init = INIT.read_text()
        self.assertIn("chroot /newroot /usr/local/bin/eidolon-load-dlkm system_dlkm", init)
        self.assertNotIn('load_list "$M/vendor_dlkm"', init)
        self.assertLess(init.index("\n    load_dlkm\n"), init.index("cp /run/eidolon-*.log"))
        tmpl = (ROOT / "ci/live/build_live_template.sh").read_text()
        self.assertIn("file /eidolon/stage2/bin/eidolon-load-dlkm $HERE/stage2/eidolon-load-dlkm 0755", tmpl)
        subprocess.run(["sh", "-n", str(LOADER)], check=True)


class FirewallTests(unittest.TestCase):
    def test_ufw_is_asked_once_and_the_rule_stays(self):
        s = SCRIPT.read_text()
        body = s[s.index("open_firewall() {"):s.index("# This PC's internet for the phone")]
        self.assertIn("read -r ans < /dev/tty", body)
        with tempfile.TemporaryDirectory() as t:
            run = ("set -Eeuo pipefail\nsay() { echo \"$*\"; }; systemctl() { :; }; ufw() { :; }\n"
                   f"sudo() {{ echo \"SUDO $*\" >&3; }}\nexec 3>>{t}/log\n"
                   "PHONE_NET=172.16.42.0/24 PC_ADDR=172.16.42.2 PORT=8000 UFW_MARK=" + t + "/c/ufw-8000\n"
                   + body.replace("/dev/tty", t + "/tty") + "\nopen_firewall\n")
            for answer, calls in (("n", 0), ("", 1), ("", 1)):
                Path(t, "tty").write_text(answer + "\n")
                subprocess.run(["bash", "-c", run], check=True, capture_output=True)
                log = Path(t, "log").read_text().splitlines()
                self.assertEqual(log, ["SUDO ufw allow from 172.16.42.0/24 to 172.16.42.2 port 8000 proto tcp"] * calls)
        self.assertNotIn("ufw delete $UFW_RULE", s)


class InternetShareTests(unittest.TestCase):
    def test_asked_first_and_put_back_on_exit(self):
        s = SCRIPT.read_text()
        share = s[s.index("share_internet() {"):s.index("cleanup() {")]
        self.assertIn("[y/N]", share)
        self.assertLess(share.index("read -r ans < /dev/tty"), share.index("ip_forward=1"))
        self.assertIn('ip saddr "$PHONE_NET" oifname "$up" masquerade', share)
        # A VPN with policy routing: the rules name the way out the phone's packets take.
        route = share.index('ip -4 route get 1.1.1.1 from "$PHONE_ADDR" iif "$iface"')
        self.assertLess(share.index("ip_forward=1"), route)
        self.assertLess(route, share.index("nft add table"))
        clean = s[s.index("cleanup() {"):s.index("trap cleanup EXIT")]
        self.assertIn("nft delete table ip eidolonlive", clean)
        self.assertIn("iptables -t nat -D POSTROUTING", clean)
        self.assertIn('net.ipv4.ip_forward=$OLD_FWD', clean)
        self.assertIn("ufw delete $UFW_ROUTE", clean)
        self.assertLess(s.index("\nshare_internet\n"), s.rindex('ssh $SSH_OPTS "root@$PHONE_ADDR"'))


class LiveIdentityTests(unittest.TestCase):
    def test_power_tools_call_the_kernel_directly(self):
        init = INIT.read_text()
        a = init.index("write_power_tools() {")
        b = init.index("\n}\n", a) + 3
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            (t / "eidolon-reboot").write_text("#!/bin/sh\necho \"REBOOT $*\"\n")
            body = init[a:b].replace("cp /bin/eidolon-reboot", f"cp {t / 'eidolon-reboot'}")
            out = t / "bin"
            subprocess.run(["sh", "-c", body + f"write_power_tools {out}\n"], check=True)
            for tool in ("reboot", "poweroff", "halt"):
                text = (out / tool).read_text()
                subprocess.run(["sh", "-n", str(out / tool)], check=True)
                self.assertIn("/usr/local/bin/eidolon-reboot", text)
            self.assertIn('"$a"', (out / "reboot").read_text())
            self.assertIn("eidolon-reboot poweroff", (out / "poweroff").read_text())
        self.assertIn("write_power_tools /newroot/usr/local/bin", init)

    def test_serial_number_names_build_and_root(self):
        init = INIT.read_text()
        self.assertIn('echo "$LIVE_TAG" > "$G/strings/0x409/serialnumber"', init)
        self.assertLess(init.index("LIVE_TAG="), init.index('echo "$LIVE_TAG" > "$G'))
        tmpl = (ROOT / "ci/live/build_live_template.sh").read_text()
        self.assertIn("file /eidolon/stage2/eidolon/build.id $STAGE1/build.id", tmpl)
        s = SCRIPT.read_text()
        self.assertIn('WANT_TAG="eidolon-live-$RUN_ID-${ROOT_SHA:0:12}"', s)


class SystemdHandOverTests(unittest.TestCase):
    def test_prepare_systemd_writes_units_masks_and_storage_block(self):
        init = INIT.read_text()
        a = init.index("prepare_systemd() {")
        b = init.index("\n}\n", a) + 3
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            nr, lib = t / "newroot", t / "lib"
            mods = nr / "usr/lib/eidolon-live/modules/vendor_dlkm"
            mods.mkdir(parents=True); lib.mkdir()
            for n in ("ufs_qcom.ko", "msm_drm.ko", "sdhci-msm.ko"):
                (mods / n).write_bytes(b"")
            body = init[a:b].replace("/newroot", str(nr)).replace("find /lib/modules", f"find {lib}")
            script = 'is_blocked() { case "$1" in *ufs*|*rpmb*|*sdhci*|*mmc*) return 0;; esac; return 1; }\nEFS=1\nCOPROC=1\n'
            (nr / "usr/local/bin").mkdir(parents=True)
            coproc = nr / "usr/local/bin/eidolon-coproc"
            coproc.write_text("#!/bin/sh\n"); coproc.chmod(0o755)
            subprocess.run(["sh", "-uc", script + body + "prepare_systemd\n"], check=True)
            u = nr / "etc/systemd/system"
            self.assertIn("ExecStart=/usr/local/bin/eidolon-coproc", (u / "eidolon-coproc.service").read_text())
            self.assertTrue((u / "multi-user.target.wants/eidolon-coproc.service").is_symlink())
            self.assertIn("blockdev --setro", (nr / "etc/udev/rules.d/00-eidolon-efs-readonly.rules").read_text())
            self.assertIn("ExecStart=/usr/lib/eidolon-live/sshd-run", (u / "eidolon-live-sshd.service").read_text())
            self.assertTrue((u / "multi-user.target.wants/eidolon-live-sshd.service").is_symlink())
            self.assertTrue((u / "multi-user.target.wants/eidolon-udev-trigger.service").is_symlink())
            trigger = (u / "eidolon-udev-trigger.service").read_text()
            self.assertIn("udevadm trigger --subsystem-match=net", trigger)
            self.assertIn("udevadm trigger --subsystem-match=tty", trigger)
            self.assertIn("--sysname-match=kgsl-3d0 --sysname-match=uinput", trigger)
            self.assertTrue((u / "multi-user.target.wants/eidolon-spr.service").is_symlink())
            self.assertIn("Before=systemd-user-sessions.service", (u / "eidolon-spr.service").read_text())
            self.assertIn("--autologin root", (u / "serial-getty@ttyGS0.service.d/eidolon-live.conf").read_text())
            self.assertEqual(os.readlink(u / "systemd-udev-trigger.service"), "/dev/null")
            self.assertEqual(os.readlink(u / "systemd-firstboot.service"), "/dev/null")
            self.assertEqual(os.readlink(u / "sshd.service"), "/dev/null")
            self.assertEqual(os.readlink(u / "getty@tty1.service"), "/dev/null")
            self.assertEqual(os.readlink(u / "serial-getty@hvc0.service"), "/dev/null")
            block = (nr / "etc/modprobe.d/eidolon-live-storage.conf").read_text()
            self.assertIn("install ufs_qcom /bin/false", block)
            self.assertIn("blacklist sdhci_msm", block)
            self.assertNotIn("msm_drm", block)

    def test_switch_root_only_for_systemd_and_after_the_guard(self):
        init = INIT.read_text()
        sw = init.index("exec /bin/busybox switch_root /newroot /usr/lib/systemd/systemd")
        self.assertLess(init.index("guard_block_devices || stop_here"), sw)
        self.assertLess(init.index('[ "$INIT" = systemd ]; then\n    if [ -x /newroot/usr/lib/systemd/systemd'), sw)
        self.assertLess(sw, init.index("exec /bin/busybox init"))
        self.assertIn("INIT) case \"$v\" in systemd|handover) INIT=\"$v\" ;; esac ;;", init)

    def test_host_script_rebuilt_kernel_mode(self):
        s = SCRIPT.read_text()
        self.assertIn('INIT="${EIDOLON_INIT:-handover}"', s)
        self.assertIn('KERNEL_ARGS=(--kernel "$KDIR/Image"); KTAG="-k$KRUN"', s)
        self.assertIn('"${KERNEL_ARGS[@]}" --first-stage-modules "$MODS/vendor_boot" --init "$INIT"', s)
        self.assertIn('(cd "$KDIR" && sha256sum --quiet -c SHA256SUMS)', s)
        self.assertIn("eidolon-reboot bootloader", s)
        self.assertNotIn("fastboot flash", s)


class CoprocTests(unittest.TestCase):
    def test_coproc_never_starts_the_modem(self):
        s = (ROOT / "scripts/arch/eidolon-coproc.sh").read_text()
        self.assertIn("*mss*|*modem*|*mpss*", s)
        self.assertNotIn("rmtfs", s)

    def test_firmware_requests_fail_fast_before_modules_load(self):
        # 2026-12-19: qcom_q6v5_pas auto_boot ran at 4.7 s, fell back to sysfs
        # (no helper in live mode) and held ADSP until the 60 s timeout.
        s = INIT.read_text()
        write = s.index("echo 0 > /proc/sys/kernel/firmware_config/force_sysfs_fallback")
        self.assertLess(write, s.index("load_list /lib/modules\n"))
        self.assertIn("/sys/class/firmware/timeout", s[:s.index("load_list /lib/modules\n")])

    def test_coproc_marks_dsps_done_before_gpu_and_battery_wait(self):
        s = (ROOT / "scripts/arch/eidolon-coproc.sh").read_text()
        self.assertEqual(s.count('touch "$RUN/coproc.done"'), 1)
        marker = s.index('touch "$RUN/coproc.done"')
        self.assertLess(marker, s.index("# 4. GPU."))
        self.assertLess(marker, s.index("\nsleep 15\n"))

    def test_modem_start_has_no_fixed_sleeps_before_dms_and_wlan(self):
        s = (ROOT / "scripts/arch/eidolon-modem-start.sh").read_text()
        code = "\n".join(l for l in s.splitlines() if not l.lstrip().startswith("#"))
        self.assertNotRegex(code, r"\bsleep (10|15)\b")
        self.assertIn("dms_up()", code)
        self.assertIn("wlan_up()", code)
        self.assertLess(code.index("echo start > \"$mss/state\""), code.index("dms_up"))

    def test_modem_start_reads_partitions_read_only_and_asks(self):
        s = (ROOT / "scripts/arch/eidolon-modem-start.sh").read_text()
        self.assertIn("blockdev --setro", s)
        self.assertIn("Type yes", s)
        run = [l for l in s.splitlines() if "rmtfs\" -r" in l and not l.lstrip().startswith("#")]
        self.assertEqual(len(run), 1)
        self.assertNotIn(" -P", run[0])
        self.assertNotIn(" -s", run[0])
        self.assertNotRegex(s, r"\bof=/dev/")


    def test_wifi_stays_off_without_the_apps_smmu(self):
        s = (ROOT / "scripts/arch/eidolon-modem-start.sh").read_text()
        a = s.index("15000000.apps-smmu")
        b = s.index("echo 1 > /sys/kernel/cnss/fs_ready")
        self.assertLess(a, b)
        self.assertIn('[ ! -e "$SMMU_DEV/driver" ]', s)
        self.assertIn("EIDOLON_WIFI_NO_SMMU", s)

    def test_stage2_probes_the_smmu_again_and_logs_why(self):
        init = INIT.read_text()
        a = init.index("smmu_first() {")
        body = init[a:init.index("\n}\n", a)]
        self.assertIn("smmu_why", body)
        self.assertIn("smmu_kick", body)
        self.assertIn("waiting_for_supplier", init)
        kick = init[init.index("smmu_kick() {"):a]
        self.assertIn("/sys/bus/platform/drivers_probe", kick)
        # 2026-12-19: the TBU children stayed unbound after their deferred
        # probe timer expired, so the SMMU's every retry said "TBU failed probe".
        qtb = kick.index('for d in "$p"/*qtb; do')
        self.assertLess(kick.index('echo "$APPS_SMMU" > /sys/bus/platform/drivers_probe'), qtb)
        self.assertLess(qtb, kick.rindex('echo "$APPS_SMMU" > /sys/bus/platform/drivers_probe'))


class GpuSmmuReprobeTests(unittest.TestCase):
    def test_unbound_gpu_smmu_is_probed_before_the_gpu_modules(self):
        init = INIT.read_text()
        body = init[init.index("load_dlkm() {"):]
        body = body[:body.index("\n}\n")]
        self.assertLess(body.index("*.kgsl-smmu"), body.index("eidolon-load-dlkm system_dlkm"))
        self.assertIn("> /sys/bus/platform/drivers_probe", body)


class GdscReprobeTests(unittest.TestCase):
    def test_unbound_gdsc_is_probed_again_after_the_rails(self):
        init = INIT.read_text()
        self.assertLess(init.index("reprobe_gdsc() {"),
                        init.index("\nreprobe_gdsc\n"))
        self.assertLess(init.index('[ -n "$DEBUG_LATE_RAIL" ]'),
                        init.index("\nreprobe_gdsc\n"))
        self.assertLess(init.index("\nreprobe_gdsc\n"),
                        init.index("\nreprobe_usb_chain\nsleep 2"))
        a = init.index("reprobe_gdsc() {")
        b = init.index("\n}\n", a) + 3
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            dev = t / "devices"
            for n in ("177004.qcom,gdsc", "139004.qcom,gdsc"):
                (dev / n).mkdir(parents=True)
            (dev / "139004.qcom,gdsc/driver").mkdir()
            probe = t / "drivers_probe"
            body = init[a:b].replace("/sys/bus/platform/devices", str(dev)).replace(
                "/sys/bus/platform/drivers_probe", str(probe))
            out = subprocess.run(["sh", "-c", 'log() { echo "$*"; }\n' + body + "reprobe_gdsc\n"],
                                 check=True, capture_output=True, text=True).stdout
            self.assertEqual(probe.read_text(), "177004.qcom,gdsc\n")
            self.assertIn("still unbound: 177004.qcom,gdsc", out)
            self.assertNotIn("139004.qcom,gdsc", out)


class EfsModulesTests(unittest.TestCase):
    def test_copy_efs_modules_takes_ufs_and_its_dependencies_only(self):
        init = INIT.read_text()
        a = init.index("copy_efs_modules() {")
        b = init.index("\n}\n", a) + 3
        with tempfile.TemporaryDirectory() as t:
            t = Path(t)
            lib, nr = t / "lib", t / "newroot"
            lib.mkdir(); nr.mkdir()
            names = ["ufs_qcom", "ufs-oplus-dbg", "phy-qcom-ufs", "rpmb_ufs", "sdhci-msm", "msm_drm", "oplus_storage"]
            for n in names:
                (lib / f"{n}.ko").write_bytes(b"")
            (lib / "modules.load").write_text("".join(f"{n}.ko\n" for n in names))
            (lib / "modules.dep").write_text(
                "kernel/ufs_qcom.ko: kernel/ufs-oplus-dbg.ko kernel/phy-qcom-ufs.ko\nkernel/ufs-oplus-dbg.ko:\n")
            body = init[a:b].replace("/newroot", str(nr)).replace("/lib/modules", str(lib))
            subprocess.run(["sh", "-uc", 'log() { :; }\n' + body + "copy_efs_modules\n"], check=True)
            got = (nr / "usr/lib/eidolon-live/efs/modules.load").read_text().split()
            self.assertEqual(set(got), {"ufs_qcom", "ufs-oplus-dbg", "phy-qcom-ufs"})
