"""Mobile data (docs/MOBILE_DATA.md): eidolon-rmnet, its helper for the IPA driver, and the ModemManager patch.

No phone and no modem: the helper runs against a stand-in for the driver's
ioctls that answers as rmnet_ipa.c of the phone's kernel does, the script
against a made-up /sys.
"""
import configparser
import os
import re
import shutil
import subprocess
import tempfile
import tomllib
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "packages/eidolon-rmnet"
MM = ROOT / "packages/eidolon-modemmanager"
SCRIPT = PKG / "eidolon-rmnet.sh"
CC = shutil.which("cc") or shutil.which("gcc")

# The driver, as far as the helper can see it. Its state is a folder: flags (as
# in sysfs), pipe.tx and pipe.rx once open, restarting while the modem does.
KERNEL = r"""
#define _GNU_SOURCE
#include <errno.h>
#include <fcntl.h>
#include <net/if.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>
#include "msm_rmnet.h"

static char path[512];
static const char *at(const char *name) { snprintf(path, sizeof(path), "%s/%s", getenv("FAKE"), name); return path; }
static int have(const char *name) { return access(at(name), F_OK) == 0; }
static void line(const char *name, const char *text)
{
    FILE *f = fopen(at(name), strcmp(name, "flags") ? "a" : "w");
    fprintf(f, "%s\n", text);
    fclose(f);
}
static unsigned flags(void)
{
    unsigned v = 0;
    FILE *f = fopen(at("flags"), "r");
    if (f) { if (fscanf(f, "%x", &v) != 1) v = 0; fclose(f); }
    return v;
}
static int err(int e) { errno = e; return -1; }

static int v2(struct ifreq *ifr)
{
    struct rmnet_ioctl_extended_s_v2 *ext = (void *)ifr->ifr_data;
    char log[200];
    if (ext->extended_v2_ioctl_type == RMNET_IOCTL_SET_EGRESS_DATA_FORMAT_V2) {
        struct egress_format_v2 *f = (void *)(uintptr_t)ext->ioctl_ptr;
        struct rmnet_egress_param *p = (void *)(uintptr_t)f->egress_param_ptr;
        if (ext->ioctl_data_size != sizeof(*f) || f->egress_param_size != sizeof(*p) || f->number_of_eps != 1)
            return err(EFAULT);
        snprintf(log, sizeof(log), "egress type=%u csum=%u aggr=%u ulso=%u", p->egress_ep_type, p->cs_offload_en, p->aggr_en, p->ulso_en);
        line("log", log);
        p->pipe_setup_status = IPA_PIPE_SETUP_FAILURE;
        if (have("pipe.tx")) { p->pipe_setup_status = IPA_PIPE_SETUP_EXISTS; return 0; }
        if (have("restarting")) return 0;
        line("pipe.tx", "");
        p->pipe_setup_status = IPA_PIPE_SETUP_SUCCESS;
        return 0;
    }
    if (ext->extended_v2_ioctl_type == RMNET_IOCTL_SET_INGRESS_DATA_FORMAT_V2) {
        struct ingress_format_v2 *f = (void *)(uintptr_t)ext->ioctl_ptr;
        struct rmnet_ingress_param *p = (void *)(uintptr_t)f->ingress_param_ptr;
        if (ext->ioctl_data_size != sizeof(*f) || f->ingress_param_size != sizeof(*p) || f->number_of_eps != 1)
            return err(EFAULT);
        snprintf(log, sizeof(log), "ingress type=%u csum=%u buffer=%u aggregate=%u time=%u packets=%u",
                 p->ingress_ep_type, p->cs_offload_en, p->buff_size, p->agg_byte_limit, p->agg_time_limit, p->agg_pkt_limit);
        line("log", log);
        p->pipe_setup_status = IPA_PIPE_SETUP_FAILURE;
        /* The answer goes back first, then the route tables fail. */
        if (have("pipe.rx")) { p->pipe_setup_status = IPA_PIPE_SETUP_EXISTS; return err(EPERM); }
        if (have("restarting")) return 0;
        if (have("broken")) return err(EFAULT);
        line("pipe.rx", "");
        p->pipe_setup_status = IPA_PIPE_SETUP_SUCCESS;
        return 0;
    }
    return err(EINVAL);
}

int ioctl(int fd, unsigned long request, ...)
{
    va_list ap;
    struct ifreq *ifr;
    (void)fd;
    va_start(ap, request);
    ifr = va_arg(ap, struct ifreq *);
    va_end(ap);
    if (strcmp(ifr->ifr_name, "rmnet_ipa0"))
        return err(ENODEV);
    switch (request) {
    case SIOCGIFFLAGS:
        ifr->ifr_flags = flags();
        return 0;
    case SIOCSIFFLAGS:
        if ((ifr->ifr_flags & IFF_UP) && !(flags() & IFF_UP)) {
            if (have("napi")) { fputs("kernel BUG in napi_enable\n", stderr); _exit(99); }
            line("napi", "");
            line("log", "up");
        }
        line("flags", (ifr->ifr_flags & IFF_UP) ? "0x1" : "0x0");
        return 0;
    case RMNET_IOCTL_EXTENDED: {
        struct rmnet_ioctl_extended_s *ext = (void *)ifr->ifr_data;
        if (ext->extended_ioctl != RMNET_IOCTL_GET_EP_PAIR)
            return err(EINVAL);
        ext->u.ipa_ep_pair.consumer_pipe_num = 2;
        ext->u.ipa_ep_pair.producer_pipe_num = 24;
        return 0;
    }
    case RMNET_IOCTL_EXTENDED_V2:
        return v2(ifr);
    }
    return err(EINVAL);
}
"""


def profile(**changes) -> str:
    values = {"backend": '"modemmanager"', "device": '"rmnet_ipa0"', "format": '"qmapv5"', "dpm": '"on"',
              "rx_buffer": "32768", "rx_aggregate": "16384", **changes}
    return "[wifi]\ndevice = \"no\"\n\n[modem.data]  # x\n" + "".join(f"{k} = {v}  # y\n" for k, v in values.items())


class Phone:
    """A made-up phone: /sys/class/net, a profile, and the program that talks to the driver."""

    def __init__(self, t: Path, toml: str | None = None) -> None:
        self.t = t
        self.net = t / "sys/class/net"
        self.net.mkdir(parents=True)
        self.run_dir = t / "run"
        (t / "bin").mkdir()
        self.profile(toml if toml is not None else profile())
        self.env = {**os.environ, "EIDOLON_RMNET_SYS": str(t / "sys"), "EIDOLON_RMNET_RUN": str(self.run_dir),
                    "EIDOLON_RMNET_PROFILE": str(t / "profile"), "EIDOLON_RMNET_IPA": str(t / "bin/ipa"),
                    "EIDOLON_RMNET_TRIES": "2", "CALLS": str(t / "calls"), "FAKE_NET": str(self.net)}
        self.tool("ipa", """
            echo "ipa $*" >> "$CALLS"
            case "$1" in
                open) echo 0x1 > "$FAKE_NET/rmnet_ipa0/flags"
                      n="$(cat "$CALLS.fail" 2>/dev/null || echo 0)"
                      if [ "$n" -gt 0 ]; then echo $((n - 1)) > "$CALLS.fail"; echo no pipe >&2; exit "$(cat "$CALLS.rc")"; fi ;;
                endpoints) echo tx_endpoint_id=2; echo rx_endpoint_id=24 ;;
            esac""")

    def tool(self, name: str, body: str) -> Path:
        p = self.t / "bin" / name
        p.write_text("#!/bin/sh\n" + body + "\n")
        p.chmod(0o755)
        return p

    def profile(self, toml: str, name: str = "soc") -> None:
        (self.t / "profile").mkdir(exist_ok=True)
        (self.t / f"profile/{name}.toml").write_text(toml)

    def device(self, name: str, index: int, iflink: int | None = None, flags: str = "0x0") -> Path:
        d = self.net / name
        (d / "statistics").mkdir(parents=True, exist_ok=True)
        for f, v in (("ifindex", index), ("iflink", iflink or index), ("flags", flags),
                     ("statistics/rx_bytes", 100), ("statistics/tx_bytes", 20)):
            (d / f).write_text(f"{v}\n")
        return d

    def __call__(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", str(SCRIPT), *args], env=self.env, capture_output=True, text=True, timeout=60)

    def calls(self) -> list[str]:
        f = self.t / "calls"
        return f.read_text().splitlines() if f.exists() else []

    def state(self) -> dict[str, str]:
        return {str(f.relative_to(self.run_dir)): f.read_text().strip()
                for f in self.run_dir.rglob("*") if f.is_file() and f.name != "lock"}


class Temp(unittest.TestCase):
    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.t = Path(d.name)


class SetupTests(Temp):
    OPEN = {"ifindex": "7", "modem/tx_endpoint_id": "2", "modem/rx_endpoint_id": "24",
            "feature/tx_offload": "MAPv5", "feature/rx_offload": "MAPv5"}

    def test_opens_once_and_describes_the_pipes_as_upstream_does(self) -> None:
        phone = Phone(self.t)
        phone.device("rmnet_ipa0", 7)
        r = phone("setup")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(phone.calls(), ["ipa open rmnet_ipa0 1 32768 16384", "ipa endpoints rmnet_ipa0"])
        self.assertEqual(phone.state(), self.OPEN)
        self.assertEqual(phone("setup").returncode, 0)
        self.assertEqual(len(phone.calls()), 2, "a second setup talks to the driver again")

    def test_never_opens_an_interface_that_was_taken_down(self) -> None:
        phone = Phone(self.t)
        d = phone.device("rmnet_ipa0", 7)
        phone("setup")
        (d / "flags").write_text("0x0\n")
        r = phone("setup")
        self.assertEqual(r.returncode, 1)
        self.assertIn("reboot", r.stderr)
        self.assertEqual(len(phone.calls()), 2)

    def test_the_guard_holds_after_a_failed_setup_too(self) -> None:
        phone = Phone(self.t)
        d = phone.device("rmnet_ipa0", 7)
        (self.t / "calls.fail").write_text("1")
        (self.t / "calls.rc").write_text("1")
        r = phone("setup")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no pipe", r.stderr)
        self.assertEqual(phone.state(), {"ifindex": "7"})
        # Up still: the pipes can be tried again. Down: not any more.
        self.assertEqual(phone("setup").returncode, 0)
        self.assertEqual(phone.state(), self.OPEN)
        shutil.rmtree(phone.run_dir / "feature")
        (d / "flags").write_text("0x0\n")
        self.assertEqual(phone("setup").returncode, 1)

    def test_a_restarted_modem_is_a_new_interface(self) -> None:
        phone = Phone(self.t)
        phone.device("rmnet_ipa0", 7)
        phone("setup")
        phone.device("rmnet_ipa0", 12)
        (self.t / "calls.fail").write_text("2")  # still restarting twice
        (self.t / "calls.rc").write_text("3")
        r = phone("setup")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(phone.state(), {**self.OPEN, "ifindex": "12"})
        self.assertEqual(sum("open" in c for c in phone.calls()), 4)

    def test_the_plain_format_without_the_port_mapper(self) -> None:
        phone = Phone(self.t, profile(format='"qmap"', dpm='"off"', rx_buffer="16384", rx_aggregate="8192"))
        phone.device("rmnet_ipa0", 7)
        self.assertEqual(phone("setup").returncode, 0)
        self.assertEqual(phone.calls(), ["ipa open rmnet_ipa0 0 16384 8192"])
        self.assertEqual(phone.state(), {"ifindex": "7", "feature/tx_offload": "none", "feature/rx_offload": "none"})

    def test_nothing_happens_without_a_modem_or_a_profile(self) -> None:
        phone = Phone(self.t)
        self.assertEqual(phone("setup").returncode, 0)   # no interface
        phone.device("rmnet_ipa0", 7)
        for toml in ("", profile(backend='"off"')):
            phone.profile(toml)
            self.assertEqual(phone("setup").returncode, 0, toml)
            self.assertEqual(phone("clean").returncode, 0, toml)
            self.assertEqual(phone("udev", "rmnet_ipa0").stdout, "", toml)
        self.assertEqual(phone.calls(), [])
        self.assertFalse(phone.run_dir.exists())

    def test_a_bad_profile_is_refused_before_the_driver_is_asked(self) -> None:
        phone = Phone(self.t)
        phone.device("rmnet_ipa0", 7)
        for bad in ({"format": '"qmapv9"'}, {"dpm": '"maybe"'}, {"device": '""'}):
            phone.profile(profile(**bad))
            self.assertEqual(phone("setup").returncode, 1, bad)
        self.assertEqual(phone.calls(), [])

    def test_the_phones_own_profile_wins(self) -> None:
        phone = Phone(self.t)
        phone.profile('[modem.data]\nformat = "qmap"\n', "device")
        phone.device("rmnet_ipa0", 7)
        phone("setup")
        self.assertEqual(phone.calls()[0], "ipa open rmnet_ipa0 0 32768 16384")


class LinkTests(Temp):
    def phone(self) -> Phone:
        phone = Phone(self.t)
        phone.device("rmnet_ipa0", 7)
        phone.device("qmapmux0.0", 9, iflink=7)
        phone.device("qmapmux1.0", 10, iflink=3)  # another modem's
        phone.device("wlan0", 3)
        return phone

    def test_udev_ties_the_interfaces_to_the_modem(self) -> None:
        phone = self.phone()
        self.assertEqual(phone("udev", "rmnet_ipa0").stdout.splitlines(),
                         ["ID_MM_QCOM_SOC=1", "ID_MM_PHYSDEV_UID=qcom-soc", "ID_MM_NET_DRIVER=ipa",
                          f"ID_MM_IPA_DIR={phone.run_dir}", "EIDOLON_RMNET=1"])
        self.assertEqual(phone("udev", "qmapmux0.0").stdout.splitlines(),
                         ["ID_MM_QCOM_SOC=1", "ID_MM_NET_LOWER_DEVICE=rmnet_ipa0"])
        for other in ("qmapmux1.0", "wlan0", "rmnet_data0"):
            r = phone("udev", other)
            self.assertEqual((r.returncode, r.stdout), (0, ""), other)

    def test_clean_deletes_only_links_of_this_modem(self) -> None:
        phone = self.phone()
        # The script sets PATH itself, so name the stand-in in a copy of it.
        ip = phone.tool("ip", 'echo "ip $*" >> "$CALLS"')
        text = SCRIPT.read_text().replace("        ip link", f"        {ip} link")
        copy = self.t / "script.sh"
        copy.write_text(text)
        r = subprocess.run(["bash", str(copy), "clean"], env=phone.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(phone.calls(), ["ip link delete qmapmux0.0"])

    def test_status(self) -> None:
        phone = self.phone()
        self.assertEqual(phone("status").returncode, 1)
        phone("setup")
        r = phone("status")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("open, downlink checksums: MAPv5", r.stdout)
        self.assertIn("qmapmux0.0, 100 bytes in, 20 out", r.stdout)
        self.assertNotIn("qmapmux1.0", r.stdout)

    def test_usage(self) -> None:
        r = Phone(self.t)("nonsense")
        self.assertEqual(r.returncode, 2)
        self.assertIn("eidolon-rmnet setup", r.stderr)


@unittest.skipUnless(CC, "needs a C compiler")
class DriverTests(unittest.TestCase):
    """The helper itself, against the stand-in for the driver."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.dir = tempfile.TemporaryDirectory()
        t = Path(cls.dir.name)
        cls.helper, cls.kernel = t / "helper", t / "kernel.so"
        (t / "kernel.c").write_text(KERNEL)
        flags = ["-Wall", "-Wextra", "-Werror", "-I", str(PKG)]
        subprocess.run([CC, *flags, "-o", str(cls.helper), str(PKG / "eidolon-rmnet-ipa.c")], check=True)
        subprocess.run([CC, *flags, "-shared", "-fPIC", "-o", str(cls.kernel), str(t / "kernel.c")], check=True)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.dir.cleanup()

    def setUp(self) -> None:
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.t = Path(d.name)

    def ipa(self, *args: str, fake: Path | None = None) -> subprocess.CompletedProcess:
        env = {**os.environ, "LD_PRELOAD": str(self.kernel), "FAKE": str(fake or self.t)}
        return subprocess.run([str(self.helper), *args], env=env, capture_output=True, text=True, timeout=20)

    def log(self) -> list[str]:
        return (self.t / "log").read_text().splitlines() if (self.t / "log").exists() else []

    def test_up_then_uplink_then_downlink(self) -> None:
        r = self.ipa("open", "rmnet_ipa0", "1", "32768", "16384")
        self.assertEqual((r.returncode, r.stdout), (0, "tx=opened\nrx=opened\n"), r.stderr)
        self.assertEqual(self.log(), ["up", "egress type=0 csum=0 aggr=1 ulso=0",
                                      "ingress type=1 csum=1 buffer=32768 aggregate=16384 time=500 packets=0"])

    def test_again_is_harmless(self) -> None:
        self.ipa("open", "rmnet_ipa0", "1", "32768", "16384")
        r = self.ipa("open", "rmnet_ipa0", "1", "32768", "16384")
        self.assertEqual((r.returncode, r.stdout), (0, "tx=exists\nrx=exists\n"), r.stderr)
        self.assertEqual(self.log().count("up"), 1)

    def test_a_silent_failure_is_seen(self) -> None:
        (self.t / "restarting").touch()   # the driver returns 0 and opens nothing
        self.assertEqual(self.ipa("open", "rmnet_ipa0", "1", "32768", "16384").returncode, 3)
        (self.t / "restarting").unlink()
        self.assertEqual(self.ipa("open", "rmnet_ipa0", "1", "32768", "16384").returncode, 0)
        self.assertEqual(self.log().count("up"), 1)

    def test_an_error_is_an_error(self) -> None:
        (self.t / "broken").touch()
        r = self.ipa("open", "rmnet_ipa0", "1", "32768", "16384")
        self.assertEqual(r.returncode, 1)
        self.assertIn("rx pipe", r.stderr)
        self.assertEqual(self.ipa("open", "rmnet_ipa1", "1", "32768", "16384").returncode, 1)

    def test_endpoints(self) -> None:
        self.assertEqual(self.ipa("endpoints", "rmnet_ipa0").stdout, "tx_endpoint_id=2\nrx_endpoint_id=24\n")

    def test_arguments(self) -> None:
        for bad in ((), ("open", "rmnet_ipa0"), ("open", "rmnet_ipa0", "2", "32768", "16384"),
                    ("open", "rmnet_ipa0", "1", "30000", "16384"), ("open", "rmnet_ipa0", "1", "65536", "16384"),
                    ("open", "rmnet_ipa0", "1", "32768", "32768"), ("open", "rmnet_ipa0", "1", "32768", "0"),
                    ("open", "rmnet_ipa0", "1", "-1", "16384"), ("open", "x" * 16, "1", "32768", "16384"),
                    ("endpoints", "")):
            self.assertEqual(self.ipa(*bad).returncode, 2, bad)
        self.assertEqual(self.log(), [])

    def test_the_script_and_the_helper_with_the_repositorys_profile(self) -> None:
        (self.t / "phone").mkdir()
        phone = Phone(self.t / "phone", (ROOT / "profiles/soc/sm8750.toml").read_text())
        d = phone.device("rmnet_ipa0", 7)
        phone.tool("ipa", f'LD_PRELOAD="{self.kernel}" FAKE="{d}" exec "{self.helper}" "$@"')
        r = phone("setup")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(phone.state(), SetupTests.OPEN)
        self.assertEqual((d / "flags").read_text(), "0x1\n")


class PackageTests(unittest.TestCase):
    def ini(self, path: Path) -> configparser.ConfigParser:
        c = configparser.ConfigParser(strict=False, interpolation=None, delimiters=("=",))
        c.optionxform = str
        c.read_string(path.read_text())
        return c

    def test_profile_values(self) -> None:
        d = tomllib.loads((ROOT / "profiles/soc/sm8750.toml").read_text())["modem"]["data"]
        self.assertEqual(set(d), {"backend", "device", "format", "dpm", "rx_buffer", "rx_aggregate"})
        self.assertLessEqual(d["rx_aggregate"] + 2048, d["rx_buffer"])
        self.assertEqual(set(re.findall(r'\$\(prof (\w+) ', SCRIPT.read_text())), set(d))

    def test_the_patch_reads_what_the_script_says(self) -> None:
        patch, script = (MM / "downstream-ipa.patch").read_text(), SCRIPT.read_text()
        added = "".join(line for line in patch.splitlines(True) if line.startswith("+"))
        for name in ("ID_MM_NET_DRIVER", "ID_MM_NET_LOWER_DEVICE", "ID_MM_IPA_DIR"):
            self.assertIn(f'"{name}"', added)
            self.assertIn(f"{name}=", script)

    def test_the_pipes_open_before_modemmanager(self) -> None:
        d = self.ini(MM / "10-eidolon.conf")
        self.assertEqual((d["Unit"]["Wants"], d["Unit"]["After"]), ("eidolon-rmnet.service",) * 2)
        self.assertEqual(d["Service"]["ExecStart"], "/usr/lib/eidolon/ModemManager")
        self.assertIn("ExecStart=\nExecStart=/", (MM / "10-eidolon.conf").read_text())
        s = self.ini(PKG / "eidolon-rmnet.service")["Service"]
        self.assertEqual((s["Type"], s["ExecStart"]), ("oneshot", "/usr/bin/eidolon-rmnet setup"))
        # udev starts it again for a restarted modem, so it must go inactive.
        self.assertNotIn("RemainAfterExit", s)
        netd = (ROOT / "scripts/arch/eidolon-netd.sh").read_text()
        mm = netd[netd.index("    mm)\n"):netd.index("    *) echo")]
        self.assertLess(mm.index("eidolon-rmnet setup"), mm.index("exec /usr/lib/eidolon/ModemManager"))

    def test_modemmanager_comes_back_after_a_crash_and_says_why(self) -> None:
        d = self.ini(MM / "10-eidolon.conf")
        self.assertEqual(d["Unit"]["StartLimitIntervalSec"], "0")   # systemd would give up after five
        self.assertEqual((d["Service"]["Restart"], d["Service"]["StandardError"]), ("on-failure", "journal"))
        self.assertEqual(d["Service"]["ExecStopPost"], "-+/usr/lib/eidolon/modem-crash")
        pkgbuild = (MM / "PKGBUILD").read_text()
        self.assertIn('install -Dm755 modem-crash.sh "$pkgdir/usr/lib/eidolon/modem-crash"', pkgbuild)
        self.assertRegex(pkgbuild, r"(?m)^options=\(.*!strip")
        # Every patch in the folder is a source and is applied; none of them may touch the data interface.
        for p in sorted(MM.glob("*.patch")):
            self.assertIn(p.name, re.search(r"(?ms)^source=\((.*?)\)", pkgbuild).group(1))
            self.assertIn(p.stem, re.search(r"for p in (.*); do", pkgbuild).group(1).split())
        for name in ("crash-fixes", "modem-returns"):
            added = [x for x in (MM / f"{name}.patch").read_text().splitlines() if x.startswith("+")]
            self.assertFalse([x for x in added if "link_setup" in x or "net_ipa_dir" in x])

    def test_networkmanager_keeps_off_the_drivers_interface(self) -> None:
        text = (ROOT / "scripts/live/make_live_rootfs.sh").read_text()
        conf = re.search(r"unmanaged-devices=([^\\]*)", text).group(1).split(";")
        self.assertIn("interface-name:rmnet*", conf)
        self.assertFalse([c for c in conf if "qmapmux" in c], "NetworkManager must be able to use the data link")

    def test_networkmanager_profile(self) -> None:
        c = self.ini(PKG / "eidolon-mobile.nmconnection")
        self.assertEqual(c["connection"]["type"], "gsm")
        self.assertEqual(c["gsm"]["auto-config"], "true")
        self.assertEqual(c["gsm"]["home-only"], "true")
        for ip in ("ipv4", "ipv6"):  # Wi-Fi wins by NetworkManager's own metrics
            self.assertNotIn("route-metric", c[ip])
        self.assertIn("install -Dm600 eidolon-mobile.nmconnection", (PKG / "PKGBUILD").read_text())

    def test_the_installer_offers_both_packages(self) -> None:
        sets = [line.split("\t") for line in (ROOT / "scripts/arch/install.profiles").read_text().splitlines()
                if line.startswith("base\t")]
        self.assertLessEqual({"eidolon-rmnet", "eidolon-modemmanager", "chatty", "gnome-calls", "eidolon-bluetooth"}, set(sets[0][3].split()))

    def test_ci_builds_them(self) -> None:
        w = (ROOT / ".github/workflows/eidolon-packages.yml").read_text()
        for n in ("eidolon-rmnet", "eidolon-modemmanager"):
            self.assertIn(f"packages/{n}/**", w)
            self.assertRegex(w, rf"ONLY:-.*\b{n}\b")

    @unittest.skipUnless(shutil.which("udevadm"), "needs udevadm")
    def test_udev_rule(self) -> None:
        r = subprocess.run(["udevadm", "verify", str(PKG / "78-eidolon-rmnet.rules")], capture_output=True, text=True)
        if "Unknown command" in r.stderr or "Unknown verb" in r.stderr:
            self.skipTest("this udevadm cannot verify rules")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


class CrashNoteTests(Temp):
    def run_it(self, *args: str, **env: str) -> subprocess.CompletedProcess:
        t, b = self.t, self.t / "bin"
        b.mkdir(exist_ok=True)
        (b / "systemd-run").write_text(f'#!/bin/sh\nwhile [ "${{1#-}}" != "$1" ]; do [ "$1" != -p ] || shift; shift; done\nexec "$@"\n')
        (b / "journalctl").write_text("#!/bin/sh\necho 'ModemManager[7]: <msg> [modem0/call0] call state changed'\n")
        (b / "coredumpctl").write_text(f"""#!/bin/sh
n=$(cat "{t}/n" 2>/dev/null || echo 0); echo $((n + 1)) > "{t}/n"; [ "$n" -ge 1 ] || exit 1
echo 'Stack trace of thread 7:'; echo '#0 mm_iface_modem_voice_report_all_calls (ModemManager + 0x1)'
""")
        for f in b.iterdir():
            f.chmod(0o755)
        (t / "rproc/remoteproc2").mkdir(parents=True, exist_ok=True)
        for k, v in {"name": "4080000.remoteproc-mss", "state": "crashed", "recovery": "enabled"}.items():
            (t / "rproc/remoteproc2" / k).write_text(v + "\n")
        (t / "kernel.log").write_text("[1.0] remoteproc remoteproc2: crash detected in 4080000.remoteproc-mss\n[2.0] usb: nothing\n")
        return subprocess.run(["bash", str(MM / "modem-crash.sh"), *args], capture_output=True, text=True, timeout=30, env={
            **os.environ, "PATH": f"{b}:{os.environ['PATH']}", "EIDOLON_MODEM_CRASH_DIR": str(t / "notes"),
            "EIDOLON_MODEM_CRASH_KLOG": str(t / "kernel.log"), "EIDOLON_MODEM_CRASH_RPROC": str(t / "rproc"), **env})

    def test_a_crash_is_written_down_and_an_ordinary_end_is_not(self) -> None:
        r = self.run_it(SERVICE_RESULT="success", EXIT_CODE="exited", EXIT_STATUS="0")
        self.assertEqual((r.returncode, (self.t / "notes").exists()), (0, False), r.stderr)
        r = self.run_it(SERVICE_RESULT="core-dump", EXIT_CODE="dumped", EXIT_STATUS="SEGV")
        self.assertEqual(r.returncode, 0, r.stderr)
        note, = (self.t / "notes").iterdir()
        text = note.read_text()
        for x in ("core-dump, dumped SEGV", "4080000.remoteproc-mss: crashed, recovery enabled", "crash detected in",
                  "call state changed", "#0 mm_iface_modem_voice_report_all_calls"):
            self.assertIn(x, text)
        self.assertNotIn("usb: nothing", text)
        self.assertEqual(note.stat().st_mode & 0o777, 0o600)

    def test_only_the_last_five_are_kept(self) -> None:
        for i in range(7):
            self.run_it("write", "signal", "killed", "ABRT", str(1800000000 + 60 * i))
            for n, f in enumerate(sorted((self.t / "notes").iterdir())):
                os.utime(f, (n, n))
        names = sorted(f.name for f in (self.t / "notes").iterdir())
        self.assertEqual(len(names), 5)
        self.assertIn(subprocess.run(["date", "-d", "@1800000360", "+%Y%m%d-%H%M%S.txt"], capture_output=True, text=True).stdout.strip(), names)


class DoctorTests(Temp):
    def test_the_modems_row_and_no_personal_number(self) -> None:
        b = self.t / "bin"
        b.mkdir()
        (b / "mmcli").write_text("""#!/bin/sh
cat <<X
modem.3gpp.imei                          : 350000000000000
modem.generic.own-numbers.value[1]       : +70000000000
modem.generic.state                      : connected
modem.generic.access-technologies.length : 1
modem.generic.access-technologies.value[1] : lte
modem.generic.signal-quality.value       : 61
modem.3gpp.operator-name                 : Test Net
X
""")
        (b / "eidolon-rmnet").write_text("#!/bin/sh\necho 'data link     qmapmux0.0, 1 bytes in, 2 out'\n")
        for f in b.iterdir():
            f.chmod(0o755)
        r = subprocess.run(["bash", str(ROOT / "scripts/arch/eidolon-doctor.sh")], capture_output=True, text=True,
                           timeout=60, env={**os.environ, "PATH": f"{b}:{os.environ['PATH']}"})
        self.assertIn("ok mobile     connected: Test Net, lte, signal 61%", r.stdout)
        self.assertIn("ok mobile-data data link qmapmux0.0, 1 bytes in, 2 out", r.stdout)
        self.assertNotIn("350000000000000", r.stdout)
        self.assertNotIn("+7000", r.stdout)


if __name__ == "__main__":
    unittest.main()
