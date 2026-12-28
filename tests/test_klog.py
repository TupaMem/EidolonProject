"""eidolon-klog: the kernel's records, taken in batches, as dmesg would print them."""
import os
import shutil
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "scripts/arch/eidolon-klog.sh"
# The phone's awk (gawk) takes a pipe as it comes; mawk, Ubuntu's, only when told to.
AWK = "mawk -W interactive" if "mawk" in os.path.realpath(shutil.which("awk") or "") else "awk"


class KlogTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.t = Path(self.tmp.name)
        os.mkfifo(self.t / "kmsg")
        self.kmsg = os.open(self.t / "kmsg", os.O_RDWR)
        self.seq = 0

    def tearDown(self) -> None:
        os.close(self.kmsg)
        self.tmp.cleanup()

    def line(self, text: str, us: int = 1234567, seq: int = -1) -> None:
        self.seq = seq if seq >= 0 else self.seq + 1
        os.write(self.kmsg, f"6,{self.seq},{us},-;{text}\n".encode())

    def start(self, **env: str) -> subprocess.Popen:
        d = subprocess.Popen(["bash", str(SCRIPT)], stderr=subprocess.PIPE, text=True, start_new_session=True,
                                env={**os.environ, "EIDOLON_KLOG_DIR": str(self.t / "log"),
                                     "EIDOLON_KLOG_SRC": str(self.t / "kmsg"), "EIDOLON_KLOG_EVERY": "1", "EIDOLON_KLOG_AWK": AWK, **env})
        self.addCleanup(self.kill, d)
        return d

    @staticmethod
    def kill(d: subprocess.Popen) -> None:
        try:
            os.killpg(d.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        d.wait()
        d.stderr.close()

    def log(self, name: str = "kernel.log") -> list:
        f = self.t / "log" / name
        return f.read_text().splitlines() if f.exists() else []

    def until(self, what) -> None:
        for _ in range(100):
            if what():
                return
            time.sleep(0.05)
        self.fail(self.log())

    def stop(self, d: subprocess.Popen) -> None:
        os.killpg(d.pid, signal.SIGTERM)   # as systemd does: every process of the unit
        _, err = d.communicate(timeout=10)
        self.assertEqual(err, "")

    def test_lines_look_like_dmesgs_and_the_noise_is_left_out(self) -> None:
        self.line("first", 5)
        d = self.start()
        self.until(self.log)
        self.line("OPLUS_CHG retry")
        self.line(r"a\x09tab, a back\x5cslash\x0aand two lines", 98765432)
        os.write(self.kmsg, b" SUBSYSTEM=usb\n DEVICE=+usb:1\n")
        self.until(lambda: len(self.log()) >= 3)
        self.stop(d)
        self.assertEqual(self.log(), ["[    0.000005] first", "[   98.765432] a\ttab, a back\\slash", "[   98.765432] and two lines"])

    def test_a_batch_at_a_time_and_the_last_one_at_the_stop(self) -> None:
        self.line("first")
        d = self.start(EIDOLON_KLOG_EVERY="30")
        self.until(self.log)
        for i in range(200):
            self.line(f"line {i}")
        time.sleep(0.5)
        self.assertEqual(len(self.log()), 1, "it did not wait")
        t = time.monotonic()
        self.stop(d)
        self.assertLess(time.monotonic() - t, 5)
        self.assertEqual(len(self.log()), 201)

    def test_a_gap_is_named_and_the_file_rotates(self) -> None:
        d = self.start(EIDOLON_KLOG_MAX="100")
        self.line("x" * 80, seq=10)
        self.line("y" * 80, seq=15)
        self.until(lambda: self.log("kernel.log.1"))
        self.line("z")
        self.until(self.log)
        self.stop(d)
        self.assertEqual(self.log("kernel.log.1")[1], "[    1.234567] eidolon-klog: 4 lines lost")
        self.assertEqual(self.log(), ["[    1.234567] z"])


if __name__ == "__main__":
    unittest.main()
