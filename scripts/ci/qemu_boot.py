#!/usr/bin/env python3
"""Boot a direct boot image (header v3) in QEMU (aarch64 virt), no phone.

QEMU plays the bootloader the way docs/DIRECT_BOOT.md describes it for a
header v3 image: the kernel from the image, unchanged; the vendor ramdisk
(from the build's vendor_boot.img, when given) followed by the image's own
lz4 ramdisk; the vendor command line followed by the image's. Then it adds
only what the emulator needs: a console on the PL011 serial port and
eidolon.qemu, the flag stage 2 already knows (it skips the phone's SMMU, USB
and rescue-key steps there and nothing else).

The log is followed line by line and the boot is cut into stages, so a
failure says how far it got:

  kernel   the kernel ran its first userspace program (/init)
  stage2   our stage 2 init runs (eidolon-live: stage 2 on ...)
  root     the Arch root is mounted on the RAM overlay
  busybox / handover images: busybox init started the root's sshd
           (sshd -e prints "Server listening" on the console)
  systemd images: systemd took PID 1 and reached multi-user.target; then a
           debug shell on the serial port (systemd.debug_shell) is asked for
           the failed units, the system state, sshd's state and eidolon-doctor

What QEMU cannot show: the phone's bootloader, its vendor_boot as flashed,
the device tree, every Qualcomm driver probe (clocks, interconnects, SMMU,
remoteprocs, panel, touch, modem, USB gadget). Those still need the phone.

  qemu_boot.py --image IMG --init busybox|systemd|handover --log LOG
               [--vendor-boot vendor_boot.img] [--summary OUT.md] [--title T]
               [--timeout SECONDS] [--memory MIB] [--smp N]

Exit status 0: the last stage was reached; 1: it was not (or the kernel
panicked, or stage 2 stopped); 2: bad input.
"""
from __future__ import annotations

import argparse
import gzip
import os
import platform
import queue
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

PAGE = 4096
LZ4_LEGACY = b"\x02\x21\x4c\x18"

# Fatal lines: the boot cannot go on.
FATAL = [
    (re.compile(r"Kernel panic - not syncing"), "kernel panic"),
    (re.compile(r"eidolon-live: STOP: (.*)"), "stage 2 stopped"),
    (re.compile(r"Internal error: Oops"), "kernel oops"),
    (re.compile(r"Freezing execution\."), "systemd froze"),
]
# Lines worth counting in the summary but not fatal.
NOTES = [
    (re.compile(r"WARNING: CPU: \d+ PID: \d+"), "kernel warnings"),
    (re.compile(r"\[FAILED\] Failed to start (.*)"), "systemd units failed"),
    (re.compile(r"eidolon-live: (?:could not|no |still unbound|failed)"), "stage 2 notes"),
]


def stages_for(init: str) -> list[tuple[str, re.Pattern, str]]:
    common = [
        ("kernel", re.compile(r"Run /init as init process"), "the kernel started /init"),
        ("stage2", re.compile(r"eidolon-live: stage 2 on (\S+)"), "stage 2 runs"),
        ("root", re.compile(r"eidolon-live: Arch root mounted on a RAM overlay"), "Arch root mounted on the RAM overlay"),
    ]
    if init == "systemd":
        return common + [
            ("handover", re.compile(r"eidolon-live: handing over to systemd"), "stage 2 hands PID 1 to systemd"),
            ("systemd", re.compile(r"systemd\[1\]: systemd \d+|Welcome to .*Arch"), "systemd runs as PID 1"),
            ("multi-user", re.compile(r"Reached target .*Multi-User System"), "multi-user.target reached"),
        ]
    return common + [
        ("ready", re.compile(r"eidolon-live: ready: ssh"), "busybox init takes over"),
        ("sshd", re.compile(r"Server listening on \S+ port 22"), "Arch's sshd listens"),
    ]


PROBE_CMDS = (
    "echo; echo ==PROBE-BEGIN==; "
    "systemctl is-system-running; "
    "systemctl --no-pager --no-legend --failed; "
    "echo ==sshd: $(systemctl is-active eidolon-live-sshd.service); "
    "ss -ltn 2>/dev/null | grep -E ':22\\b' || echo 'no listener on port 22'; "
    "cat /etc/eidolon-release 2>/dev/null; "
    "EIDOLON_DOCTOR_WIFI=none eidolon-doctor 2>&1 | head -n 40; "
    "echo ==PROBE-END==\n"
)


# --- the image ---------------------------------------------------------------------
def split_image(data: bytes) -> tuple[bytes, bytes, str]:
    if data[:8] != b"ANDROID!":
        raise SystemExit("qemu_boot: not an Android boot image")
    ksize, rsize = struct.unpack_from("<2I", data, 8)
    version = struct.unpack_from("<I", data, 40)[0]
    if version != 3:
        raise SystemExit(f"qemu_boot: header v{version}; this emulates the header v3 (direct) path only")
    kernel = data[PAGE:PAGE + ksize]
    rstart = PAGE + (ksize + PAGE - 1) // PAGE * PAGE
    ramdisk = data[rstart:rstart + rsize]
    cmdline = data[44:44 + 1536].split(b"\0", 1)[0].decode("ascii", "replace")
    return kernel, ramdisk, cmdline


def plain_kernel(blob: bytes) -> bytes:
    if blob[:2] == b"\x1f\x8b":
        return gzip.decompress(blob)
    if blob[:4] in (LZ4_LEGACY, b"\x04\x22\x4d\x18"):
        return subprocess.run(["lz4", "-dc"], input=blob, stdout=subprocess.PIPE, check=True).stdout
    return blob


def vendor_parts(img: bytes) -> tuple[bytes, str]:
    """The vendor ramdisk as the bootloader loads it (each fragment as stored,
    lz4 legacy re-packed if it was not) and the vendor command line, without
    the phone's console and earlycon (there is no Qualcomm UART in QEMU)."""
    if img[:8] != b"VNDRBOOT":
        raise SystemExit("qemu_boot: --vendor-boot is not a vendor_boot image")
    version, page = struct.unpack_from("<II", img, 8)
    rsize = struct.unpack_from("<I", img, 24)[0]
    cmdline = img[28:28 + 2048].split(b"\0", 1)[0].decode("ascii", "replace")
    hsize, dtb_size = struct.unpack_from("<II", img, 2096)
    start = (hsize + page - 1) // page * page
    section = img[start:start + rsize]
    pieces = [section]
    if version == 4:
        _tsize, entries, esize = struct.unpack_from("<III", img, 2112)
        toff = start + (rsize + page - 1) // page * page + (dtb_size + page - 1) // page * page
        if entries:
            pieces = []
            for i in range(entries):
                size, off = struct.unpack_from("<II", img, toff + i * esize)
                pieces.append(section[off:off + size])
    out = bytearray()
    for p in pieces:
        if not p:
            continue
        if p[:4] != LZ4_LEGACY:
            if p[:2] == b"\x1f\x8b":
                p = gzip.decompress(p)
            p = subprocess.run(["lz4", "-l", "-9", "-c"], input=p, stdout=subprocess.PIPE, check=True).stdout
        out += p
    keep = [t for t in cmdline.split() if not t.startswith(("console=", "earlycon"))]
    return bytes(out), " ".join(keep)


# --- the run -----------------------------------------------------------------------
class Console:
    """QEMU on a pipe: every output line goes to the log and to a queue."""

    def __init__(self, cmd: list[str], log: Path) -> None:
        self.log = open(log, "w", encoding="utf-8", errors="replace")
        self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, bufsize=0)
        self.lines: "queue.Queue[str | None]" = queue.Queue()
        self.partial = ""
        self.t = threading.Thread(target=self._read, daemon=True)
        self.t.start()

    def _read(self) -> None:
        buf = b""
        assert self.proc.stdout
        while True:
            chunk = self.proc.stdout.read1(65536) if hasattr(self.proc.stdout, "read1") else self.proc.stdout.read(4096)
            if not chunk:
                break
            buf += chunk
            *done, buf = buf.split(b"\n")
            for raw in done:
                line = raw.decode("utf-8", "replace").replace("\r", "")
                self.log.write(line + "\n")
                self.lines.put(line)
            self.log.flush()
            # A prompt has no newline: hand it on too.
            self.partial = buf.decode("utf-8", "replace")
        if buf:
            line = buf.decode("utf-8", "replace").replace("\r", "")
            self.log.write(line + "\n")
            self.lines.put(line)
        self.log.flush()
        self.lines.put(None)

    def send(self, text: str) -> None:
        try:
            assert self.proc.stdin
            self.proc.stdin.write(text.encode())
            self.proc.stdin.flush()
        except (BrokenPipeError, OSError):
            pass

    def stop(self) -> None:
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()
        self.t.join(5)
        self.log.close()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--init", choices=("busybox", "systemd", "handover"), required=True)
    ap.add_argument("--vendor-boot", type=Path, help="the build's vendor_boot.img (its ramdisk and command line)")
    ap.add_argument("--log", type=Path, required=True, help="the whole serial console")
    ap.add_argument("--summary", type=Path, help="append a Markdown summary here")
    ap.add_argument("--title", default=None)
    ap.add_argument("--timeout", type=int, default=int(os.environ.get("QEMU_TIMEOUT", "2400")))
    ap.add_argument("--memory", type=int, default=0,
                    help="MiB (the root is unpacked into RAM); default: 6144, or less on a small host")
    ap.add_argument("--smp", type=int, default=4)
    ap.add_argument("--extra-append", default="", help="more kernel arguments (tests only)")
    args = ap.parse_args(argv)
    if not shutil.which("qemu-system-aarch64"):
        print("qemu_boot: qemu-system-aarch64 is not installed", file=sys.stderr)
        return 2
    title = args.title or args.image.name

    kernel, ramdisk, cmdline = split_image(args.image.read_bytes())
    tmp = tempfile.TemporaryDirectory(prefix="qemu-boot-")
    t = Path(tmp.name)
    (t / "Image").write_bytes(plain_kernel(kernel))
    del kernel
    vendor_cmdline = ""
    with open(t / "initrd", "wb") as f:
        if args.vendor_boot:
            vr, vendor_cmdline = vendor_parts(args.vendor_boot.read_bytes())
            f.write(vr)
            print(f"[*] vendor ramdisk {len(vr) / 1048576:.1f} MiB, vendor command line {len(vendor_cmdline)} chars", flush=True)
        f.write(ramdisk)
    del ramdisk
    append = " ".join(x for x in (vendor_cmdline, cmdline, "console=ttyAMA0 loglevel=7 eidolon.qemu") if x)
    if args.init == "systemd":
        # The status lines on the console, and a root shell on the serial
        # port to ask systemd how the boot went (the image's own getty for
        # that port is kept off it).
        append += (" systemd.show_status=1 systemd.debug_shell=ttyAMA0"
                   " systemd.mask=serial-getty@ttyAMA0.service")
    if args.extra_append:
        append += " " + args.extra_append

    if not args.memory:
        avail = 0
        try:
            for l in open("/proc/meminfo"):
                if l.startswith("MemAvailable:"):
                    avail = int(l.split()[1]) // 1024
        except OSError:
            pass
        args.memory = min(6144, int(avail * 0.7)) if avail else 6144
    kvm = os.access("/dev/kvm", os.R_OK | os.W_OK) and platform.machine() in ("aarch64", "arm64")
    accel = ["-accel", "kvm", "-cpu", "host"] if kvm else \
        ["-accel", "tcg,thread=multi", "-cpu", "max,pauth-impdef=on"]
    cmd = ["qemu-system-aarch64", "-M", "virt,gic-version=3", *accel, "-smp", str(args.smp),
           "-m", str(args.memory), "-nic", "none", "-display", "none", "-monitor", "none", "-serial", "stdio",
           "-no-reboot", "-kernel", str(t / "Image"), "-initrd", str(t / "initrd"), "-append", append]
    print(f"[*] {'KVM' if kvm else 'TCG (no KVM: slow)'}, {args.memory} MiB, {args.smp} CPUs; command line: {append}", flush=True)

    stages = stages_for(args.init)
    reached: dict[str, float] = {}
    fatal: list[str] = []
    notes: dict[str, list[str]] = {}
    probe: list[str] = []
    in_probe = False
    probe_sent = 0.0
    resent = 0
    goal = stages[-1][0]
    start = time.monotonic()
    con = Console(cmd, args.log)
    end_reason = "timeout"
    linger_until = None
    try:
        while True:
            now = time.monotonic()
            if now - start > args.timeout:
                break
            if linger_until is not None and now > linger_until:
                end_reason = "done"
                break
            try:
                line = con.lines.get(timeout=1)
            except queue.Empty:
                # A prompt has no newline: look at the unfinished line.
                line = con.partial if (args.init == "systemd" and goal in reached and not probe_sent) else ""
            if line is None:
                end_reason = "qemu exited"
                break
            for name, rx, _what in stages:
                if line and name not in reached and rx.search(line):
                    reached[name] = time.monotonic() - start
                    print(f"[+] {reached[name]:7.1f} s  {name}: {line.strip()[:160]}", flush=True)
            for rx, what in FATAL:
                m = rx.search(line)
                if m:
                    fatal.append(f"{what}: {line.strip()[:200]}")
                    print(f"[!] {what}: {line.strip()[:200]}", flush=True)
            for rx, what in NOTES:
                if rx.search(line):
                    notes.setdefault(what, []).append(line.strip()[:200])
            if "==PROBE-BEGIN==" in line and "echo" not in line:
                in_probe = True
                continue
            if "==PROBE-END==" in line and "echo" not in line:
                in_probe = False
                linger_until = time.monotonic() + 2
                continue
            if in_probe:
                probe.append(line)
            if fatal and linger_until is None:
                linger_until = time.monotonic() + 15  # the lines after it explain it
            if goal in reached and linger_until is None:
                if args.init == "systemd":
                    # Up to 3 minutes for the debug shell to answer.
                    if not probe_sent and ("sh-" in line or line.rstrip().endswith("#")):
                        con.send(PROBE_CMDS)
                        probe_sent = time.monotonic()
                    if probe_sent and not probe and not in_probe and resent < 2 \
                            and time.monotonic() - probe_sent > 60:
                        con.send("\n" + PROBE_CMDS)  # the first went to a shell not yet there
                        probe_sent = time.monotonic()
                        resent += 1
                    if probe_sent and time.monotonic() - probe_sent > 180:
                        linger_until = time.monotonic()
                    elif not probe_sent and time.monotonic() - reached[goal] > 90:
                        con.send("\n" + PROBE_CMDS)
                        probe_sent = time.monotonic()
                else:
                    linger_until = time.monotonic() + 20
    finally:
        con.stop()
        tmp.cleanup()

    elapsed = time.monotonic() - start
    ok = goal in reached and not fatal
    if not ok:
        rc = con.proc.returncode
        print(f"---- QEMU {'exit status ' + str(rc) if rc is not None else 'stopped'}; last lines of {args.log} ----",
              flush=True)
        try:
            print("\n".join(args.log.read_text(errors="replace").splitlines()[-60:]), flush=True)
        except OSError:
            pass
    last = None
    for name, _rx, _what in stages:
        if name in reached:
            last = name
    print(f"== {title}: {'PASS' if ok else 'FAIL'}; last stage {last or 'none'}; {elapsed:.0f} s; end: {end_reason}", flush=True)
    if probe:
        print("---- probe ----\n" + "\n".join(probe), flush=True)
    if args.summary:
        out = [f"### {title}", "",
               f"**{'Reached' if ok else 'Did not reach'} {goal}** in {elapsed:.0f} s "
               f"({'KVM' if kvm else 'TCG'}, end: {end_reason}).", "",
               "| | Stage | At |", "| --- | --- | --- |"]
        for name, _rx, what in stages:
            at = f"{reached[name]:.0f} s" if name in reached else "—"
            out.append(f"| {'✅' if name in reached else '❌'} | {what} | {at} |")
        out.append("")
        for f in fatal:
            out.append(f"- ❌ {f}")
        for what, lines in notes.items():
            out.append(f"- ⚠️ {what}: {len(lines)}" + (f" (first: `{lines[0][:120]}`)" if lines else ""))
        if probe:
            out += ["", "<details><summary>systemd and eidolon-doctor in QEMU</summary>", "", "```",
                    *[p[:200] for p in probe[:80]], "```", "</details>"]
        with open(args.summary, "a", encoding="utf-8") as f:
            f.write("\n".join(out) + "\n\n")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
