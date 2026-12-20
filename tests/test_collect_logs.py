"""scripts/host/collect_logs.sh against fake ssh, scp and adb (no phone)."""
from __future__ import annotations

import os
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/host/collect_logs.sh"


class CollectLogsTests(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp())
        self.out = self.t / "out"

    def fake(self, name, body):
        p = self.t / name
        p.write_text("#!/bin/sh\n" + body + "\n")
        p.chmod(0o755)
        return str(p)

    def run_it(self, **tools):
        env = dict(os.environ, EIDOLON_SSH=tools.get("ssh", self.fake("nossh", "exit 255")),
                   EIDOLON_SCP=tools.get("scp", self.fake("noscp", "exit 1")),
                   EIDOLON_ADB=tools.get("adb", self.fake("noadb", 'echo "List of devices attached"')))
        return subprocess.run(["bash", str(SCRIPT), str(self.out)], env=env, capture_output=True,
                              text=True, stdin=subprocess.DEVNULL, timeout=60)

    def test_full_os_over_ssh_copies_the_archive(self):
        ssh = self.fake("ssh", 'for a; do last="$a"; done\n'
                        'case "$last" in true) exit 0 ;; "command -v eidolon-collect-logs") echo /usr/bin/eidolon-collect-logs ;;'
                        ' "eidolon-collect-logs /tmp") echo /tmp/eidolon-logs-X.tar.gz ;; *) exit 1 ;; esac')
        scp = self.fake("scp", 'for a; do last="$a"; done\ntouch "$last/eidolon-logs-X.tar.gz"')
        r = self.run_it(ssh=ssh, scp=scp)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), f"{self.out}/eidolon-logs-X.tar.gz")
        self.assertTrue((self.out / "eidolon-logs-X.tar.gz").exists())

    def test_recovery_reads_pstore(self):
        adb = self.fake("adb", 'case "$1" in devices) printf "List of devices attached\\nABC\\trecovery\\n" ;;'
                        ' shell) echo "shell: $2" ;; *) exit 1 ;; esac')
        r = self.run_it(adb=adb)
        self.assertEqual(r.returncode, 0, r.stderr)
        path = r.stdout.strip().splitlines()[-1]
        with tarfile.open(path) as tf:
            names = {Path(n).name for n in tf.getnames()}
        self.assertTrue({"pstore.txt", "phone.txt", "userdata.txt", "recovery.log"} <= names, names)

    def test_recovery_keeps_going_when_phone_commands_fail(self):
        # The recovery's shell returns non-zero (empty pstore, no getprop): still one archive.
        adb = self.fake("adb", 'case "$1" in devices) printf "List of devices attached\\nABC\\trecovery\\n" ;;'
                        ' shell) echo "sh: x: not found"; exit 1 ;; *) exit 1 ;; esac')
        r = self.run_it(adb=adb)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stdout.strip().endswith(".tar.gz"))

    def test_android_without_adb_root_reads_pstore_through_su(self):
        log = self.t / "adb.log"
        adb = self.fake("adb", f'echo "$*" >> {log}\n'
                        'case "$1" in devices) printf "List of devices attached\\nABC\\tdevice\\n" ;;'
                        ' root|wait-for-device) exit 0 ;;'
                        ' shell) case "$2" in "id -u") echo 2000 ;; "su -c \'id -u\'") echo 0 ;;'
                        ' *) echo "out: $2" ;; esac ;; *) exit 1 ;; esac')
        r = self.run_it(adb=adb)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("root through su", r.stderr + r.stdout)
        calls = log.read_text()
        self.assertIn("shell su -c 'ls -l /sys/fs/pstore/;", calls)

    def test_nothing_answers(self):
        r = self.run_it()
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("no phone answers", r.stderr)


if __name__ == "__main__":
    unittest.main()
