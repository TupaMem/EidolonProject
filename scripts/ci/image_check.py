#!/usr/bin/env python3
"""Static check of a direct boot image (header v3) and its Arch root.

Runs on the PC or in CI, never touches a phone. It reads the image the way
the bootloader and the kernel will, and stops at the first thing that
would make the boot fail before any log could reach anyone:

  header      ANDROID! magic, header v3, page 4096, sizes inside the file,
              total size against the device profile's download buffer
  kernel      an arm64 Image, byte for byte the kernel it was built from,
              its release, and its own config (IKCONFIG) against what
              stage 2 and the chosen init need
  cmdline     eidolon.direct=1 and rdinit=/init
  ramdisk     lz4 legacy (the kernel's decoder needs it after the vendor
              ramdisk), a newc cpio with /init (this checkout's stage 2 when
              given), a static aarch64 busybox, meta.env with the root's
              SHA-256 and the init, first-stage modules for this kernel
  root        fsck.erofs reads every file back; the files the boot uses are
              there; the dlkm module lists are complete and built for this
              kernel; shell scripts parse (bash -n / sh -n)

  image_check.py --image IMG [--root ROOT.erofs] [--stock-boot BOOT | --kernel IMAGE]
                 [--stage2 ci/live/stage2/init] [--init busybox|systemd|handover]
                 [--profile profiles/device/DEVICE.toml] [--report OUT.md]
                 [--extract-dir DIR]

Exit status 0: no failure (warnings allowed); 1: at least one failure.
"""
from __future__ import annotations

import argparse
import gzip
import hashlib
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

BOOT_MAGIC = b"ANDROID!"
LZ4_LEGACY = b"\x02\x21\x4c\x18"
ARM64_MAGIC = b"ARM\x64"
PAGE = 4096
V3_HEADER = 1580
V3_CMDLINE = 1536
EM_AARCH64 = 183


class Report:
    def __init__(self) -> None:
        self.rows: list[tuple[str, str, str]] = []

    def add(self, state: str, part: str, text: str) -> None:
        self.rows.append((state, part, text))
        mark = {"ok": "ok", "warn": "??", "fail": "!!"}[state]
        print(f"{mark} {part:8} {text}", flush=True)

    def ok(self, part: str, text: str) -> None:
        self.add("ok", part, text)

    def warn(self, part: str, text: str) -> None:
        self.add("warn", part, text)

    def fail(self, part: str, text: str) -> None:
        self.add("fail", part, text)

    def check(self, cond: bool, part: str, good: str, bad: str, warn_only: bool = False) -> bool:
        if cond:
            self.ok(part, good)
        elif warn_only:
            self.warn(part, bad)
        else:
            self.fail(part, bad)
        return cond

    @property
    def failed(self) -> bool:
        return any(s == "fail" for s, _, _ in self.rows)

    def markdown(self, title: str) -> str:
        icon = {"ok": "✅", "warn": "⚠️", "fail": "❌"}
        out = [f"### {title}", "", "| | Part | Result |", "| --- | --- | --- |"]
        for state, part, text in self.rows:
            out.append(f"| {icon[state]} | {part} | {text.replace('|', '/')} |")
        return "\n".join(out) + "\n"


# --- helpers ---------------------------------------------------------------------
def align(n: int, a: int = PAGE) -> int:
    return (n + a - 1) // a * a


def read_profile(path: Path | None) -> dict[str, str]:
    """The device facts this check needs, from a device profile
    (profiles/device/*.toml, docs/UNIVERSAL_LAYER.md): [fastboot]
    max_download_size. Read as data."""
    out: dict[str, str] = {}
    if path is None:
        return out
    import tomllib
    with open(path, "rb") as f:
        prof = tomllib.load(f)
    size = prof.get("fastboot", {}).get("max_download_size")
    if size is not None:
        out["MAX_DOWNLOAD_SIZE"] = str(int(size))
    return out


def lz4_decompress(blob: bytes) -> bytes:
    exe = shutil.which("lz4")
    if not exe:
        raise SystemExit("image_check: the lz4 tool is needed")
    return subprocess.run([exe, "-dc"], input=blob, stdout=subprocess.PIPE, check=True).stdout


def plain_kernel(blob: bytes) -> bytes:
    if blob[:2] == b"\x1f\x8b":
        return gzip.decompress(blob)
    if blob[:4] in (LZ4_LEGACY, b"\x04\x22\x4d\x18"):
        return lz4_decompress(blob)
    return blob


def boot_kernel(data: bytes) -> bytes:
    """The kernel section of a header v3/v4 boot.img (the stock one)."""
    ksize = struct.unpack_from("<I", data, 8)[0]
    return data[PAGE:PAGE + ksize]


def kernel_release(image: bytes) -> str:
    m = re.search(rb"Linux version (\S+)", image)
    return m.group(1).decode("ascii", "replace") if m else "unknown"


def ikconfig(image: bytes) -> dict[str, str] | None:
    start = image.find(b"IKCFG_ST")
    if start < 0:
        return None
    end = image.find(b"IKCFG_ED", start)
    try:
        text = gzip.decompress(image[start + 8:end if end > 0 else None]).decode("utf-8", "replace")
    except (OSError, EOFError):
        return None
    cfg: dict[str, str] = {}
    for line in text.splitlines():
        if line.startswith("CONFIG_") and "=" in line:
            k, v = line.split("=", 1)
            cfg[k[7:]] = v
    return cfg


def cpio_entries(data: bytes) -> dict[str, tuple[int, bytes]]:
    """name -> (mode, body) of a newc archive; a later entry wins, as in the kernel."""
    out: dict[str, tuple[int, bytes]] = {}
    pos = 0
    while pos + 110 <= len(data):
        if data[pos:pos + 6] not in (b"070701", b"070702"):
            # The kernel skips zero padding between concatenated archives.
            if data[pos:pos + 4] == b"\0\0\0\0":
                pos += 4
                continue
            raise ValueError(f"bad cpio header at offset {pos}")
        f = [int(data[pos + 6 + 8 * i:pos + 14 + 8 * i], 16) for i in range(13)]
        mode, size, namesize = f[1], f[6], f[11]
        name = data[pos + 110:pos + 110 + namesize - 1].decode("utf-8", "replace")
        pos = align(pos + 110 + namesize, 4)
        body = data[pos:pos + size]
        pos = align(pos + size, 4)
        if name == "TRAILER!!!":
            continue
        out[name.lstrip("./") or "."] = (mode, body)
    return out


def elf_info(blob: bytes) -> tuple[int, bool] | None:
    """(e_machine, static) of a 64-bit little-endian ELF, else None."""
    if blob[:4] != b"\x7fELF" or blob[4] != 2 or blob[5] != 1:
        return None
    machine = struct.unpack_from("<H", blob, 18)[0]
    phoff = struct.unpack_from("<Q", blob, 32)[0]
    phentsize, phnum = struct.unpack_from("<HH", blob, 54)
    interp = False
    for i in range(phnum):
        off = phoff + i * phentsize
        if off + 4 <= len(blob) and struct.unpack_from("<I", blob, off)[0] == 3:  # PT_INTERP
            interp = True
    return machine, not interp


def vermagic(ko: bytes) -> str | None:
    m = re.search(rb"vermagic=([^\0 ]+)", ko)
    return m.group(1).decode("ascii", "replace") if m else None


def force_rmtree(path: Path) -> None:
    """Remove an unpacked root (it has read-only folders)."""
    if path.exists():
        subprocess.run(["chmod", "-R", "u+rwX", str(path)], check=False)
        shutil.rmtree(path, ignore_errors=True)


def ko_name(n: str) -> str:
    """A modules.load entry as a file name (the lists may leave out .ko)."""
    return n if n.endswith(".ko") else n + ".ko"


def meta_env(body: bytes) -> dict[str, str]:
    out = {}
    for line in body.decode("utf-8", "replace").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k] = v
    return out


# --- the checks ------------------------------------------------------------------
def check_kernel(r: Report, kernel: bytes, args, init: str) -> tuple[str, dict[str, str] | None]:
    image = plain_kernel(kernel)
    if not r.check(len(image) > 64 and image[56:60] == ARM64_MAGIC, "kernel",
                   f"arm64 Image, {len(image) / 1048576:.1f} MiB unpacked",
                   "the kernel section is not an arm64 Image"):
        return "unknown", None
    release = kernel_release(image)
    r.ok("kernel", f"release {release}")
    src = None
    if args.stock_boot:
        src = boot_kernel(args.stock_boot.read_bytes())
        what = f"the kernel of {args.stock_boot.name}"
    elif args.kernel:
        src = args.kernel.read_bytes()
        what = args.kernel.name
    if src is not None:
        r.check(src == kernel or plain_kernel(src) == image, "kernel",
                f"identical to {what}", f"differs from {what}")
    cfg = ikconfig(image)
    if cfg is None:
        r.warn("kernel", "no IKCONFIG in the Image: options not checked")
        return release, None
    need = {
        "BLK_DEV_INITRD": "the ramdisk", "RD_LZ4": "the lz4 legacy ramdisk",
        "EROFS_FS": "the Arch root", "EROFS_FS_ZIP": "compressed erofs (lz4)",
        "OVERLAY_FS": "the RAM overlay", "BLK_DEV_LOOP": "mounting the root file",
        "TMPFS": "/ram", "PROC_FS": "/proc",
    }
    if init != "busybox":
        need.update({"DEVTMPFS": "systemd", "FHANDLE": "systemd", "CGROUPS": "systemd",
                     "TMPFS_XATTR": "systemd and the overlay", "AUTOFS_FS": "systemd automounts"})
    for opt, why in need.items():
        r.check(cfg.get(opt) in ("y",), "kernel", f"CONFIG_{opt}=y ({why})",
                f"CONFIG_{opt} is {cfg.get(opt, 'not set')}, needed for {why}")
    for opt, why in {"EXT4_FS": "ext2 upper layer with xattrs (else tmpfs upper)",
                     "SERIAL_AMBA_PL011_CONSOLE": "console in QEMU (emulator check only)",
                     "PCI_HOST_GENERIC": "QEMU virt (emulator check only)"}.items():
        r.check(cfg.get(opt) == "y", "kernel", f"CONFIG_{opt}=y ({why})",
                f"CONFIG_{opt} is {cfg.get(opt, 'not set')}: {why}", warn_only=True)
    return release, cfg


def check_ramdisk(r: Report, ramdisk: bytes, args, release: str, root_sha: str | None,
                  init: str) -> dict[str, tuple[int, bytes]] | None:
    if not r.check(ramdisk[:4] == LZ4_LEGACY, "ramdisk", "lz4 legacy (follows the vendor ramdisk)",
                   f"not lz4 legacy (starts {ramdisk[:4].hex()}): the kernel would not unpack it"):
        return None
    try:
        cpio = lz4_decompress(ramdisk)
        files = cpio_entries(cpio)
    except (subprocess.CalledProcessError, ValueError) as e:
        r.fail("ramdisk", f"does not unpack: {e}")
        return None
    r.ok("ramdisk", f"{len(files)} entries, {len(cpio) / 1048576:.1f} MiB unpacked")
    init_entry = files.get("init")
    if not r.check(init_entry is not None and init_entry[0] & 0o111 != 0, "ramdisk", "/init is executable",
                   "no executable /init"):
        return files
    if args.stage2:
        r.check(init_entry[1] == args.stage2.read_bytes(), "ramdisk", f"/init is {args.stage2}",
                f"/init is not {args.stage2}")
    bb = files.get("bin/busybox")
    info = elf_info(bb[1]) if bb else None
    r.check(info == (EM_AARCH64, True), "ramdisk", "bin/busybox: static aarch64 ELF",
            f"bin/busybox missing or not a static aarch64 ELF ({info})")
    meta = files.get("eidolon/meta.env")
    if r.check(meta is not None, "ramdisk", "eidolon/meta.env present", "no eidolon/meta.env"):
        env = meta_env(meta[1])
        got = env.get("INIT", "busybox")
        r.check(got == init, "ramdisk", f"meta.env INIT={got}", f"meta.env INIT={got}, expected {init}")
        r.check(env.get("BOOT") == "direct", "ramdisk", "meta.env BOOT=direct", "meta.env has no BOOT=direct")
        if root_sha:
            r.check(env.get("ROOT_SHA256") == root_sha, "ramdisk", "meta.env ROOT_SHA256 matches the root",
                    f"meta.env ROOT_SHA256 {env.get('ROOT_SHA256', 'missing')[:12]} is not the root's {root_sha[:12]}")
        if env.get("STOCK_RELEASE") not in (None, release):
            r.fail("ramdisk", f"meta.env STOCK_RELEASE {env.get('STOCK_RELEASE')} is not the kernel's {release}")
    packed = files.get("eidolon/root.erofs")
    if packed:
        sha = hashlib.sha256(packed[1]).hexdigest()
        r.check(root_sha is None or sha == root_sha, "ramdisk",
                f"root packed inside ({len(packed[1]) / 1048576:.0f} MiB), checksum matches",
                "the packed root does not match the root's checksum")
    else:
        r.ok("ramdisk", "no root inside (it comes over USB)")
    load = files.get("lib/modules/modules.load")
    if load is None:
        r.warn("ramdisk", "no lib/modules/modules.load: first-stage modules come from the phone's vendor_boot")
    else:
        names = [ko_name(n.rsplit("/", 1)[-1]) for n in load[1].decode().split() if n]
        missing = [n for n in names if f"lib/modules/{n}" not in files]
        r.check(not missing, "ramdisk", f"first-stage modules: {len(names)} listed, all present",
                f"{len(missing)} of {len(names)} listed modules missing, e.g. {', '.join(missing[:5])}")
        wrong = sorted({v for n in names if f"lib/modules/{n}" in files
                        for v in [vermagic(files[f'lib/modules/{n}'][1])] if v != release})
        r.check(not wrong, "ramdisk", f"first-stage modules built for {release}",
                f"first-stage modules built for {', '.join(str(w) for w in wrong[:3])}, kernel is {release}")
    return files


def check_root(r: Report, root: Path, release: str, init: str, extract_dir: Path | None) -> None:
    fsck = shutil.which("fsck.erofs")
    if not fsck:
        r.fail("root", "fsck.erofs (erofs-utils) is not installed")
        return
    tmp = None
    if extract_dir is None:
        tmp = tempfile.TemporaryDirectory(prefix="image-check-root-")
        extract_dir = Path(tmp.name)
    extract_dir.mkdir(parents=True, exist_ok=True)
    out = extract_dir / "root"
    force_rmtree(out)
    res = subprocess.run([fsck, f"--extract={out}", "--no-preserve", str(root)], capture_output=True, text=True)
    if not r.check(res.returncode == 0, "root", f"fsck.erofs read every file back ({root.stat().st_size / 1048576:.0f} MiB)",
                   f"fsck.erofs failed: {(res.stderr or res.stdout).strip()[-300:]}"):
        return
    try:
        need = ["etc/eidolon-live", "usr/lib/eidolon-live/sshd-run", "usr/bin/sshd",
                "root/.ssh/authorized_keys", "usr/local/bin/eidolon-setup", "usr/local/bin/eidolon-doctor",
                "usr/local/bin/eidolon-coproc", "usr/local/bin/eidolon-installer"]
        if init != "busybox":
            need.append("usr/lib/systemd/systemd")
        missing = [p for p in need if not (out / p).exists() and not (out / p).is_symlink()]
        r.check(not missing, "root", f"{len(need)} files the boot uses are there",
                f"missing in the root: {', '.join(missing)}")
        sshd = out / "usr/bin/sshd"
        if sshd.is_file():
            info = elf_info(sshd.read_bytes()[:4096])
            r.check(info is not None and info[0] == EM_AARCH64, "root", "usr/bin/sshd is aarch64",
                    "usr/bin/sshd is not an aarch64 ELF")
        for part in ("system_dlkm", "vendor_dlkm"):
            d = out / "usr/lib/eidolon-live/modules" / part
            lst = d / "modules.load"
            if not lst.is_file():
                r.warn("root", f"no {part} module list")
                continue
            names = [ko_name(n) for n in lst.read_text().split() if n]
            missing = [n for n in names if not (d / n).is_file()]
            r.check(not missing, "root", f"{part}: {len(names)} modules listed, all present",
                    f"{part}: {len(missing)} of {len(names)} listed modules missing, e.g. {', '.join(missing[:4])}",
                    warn_only=True)
            wrong = sorted({v for n in names if (d / n).is_file()
                            for v in [vermagic((d / n).read_bytes())] if v != release})
            r.check(not wrong, "root", f"{part}: built for {release}",
                    f"{part}: modules for {', '.join(str(w) for w in wrong[:2])}, kernel is {release}",
                    warn_only=True)
        fw = out / "usr/lib/firmware"
        n_fw = sum(1 for _ in fw.rglob("*") if _.is_file()) if fw.is_dir() else 0
        r.check(n_fw > 0, "root", f"firmware: {n_fw} files", "no firmware in usr/lib/firmware", warn_only=True)
        bad = []
        n_sh = 0
        for d in ("usr/local/bin", "usr/lib/eidolon-live", "usr/lib/eidolon"):
            for f in sorted((out / d).glob("*")) if (out / d).is_dir() else []:
                if not f.is_file() or f.is_symlink():
                    continue
                head = f.read_bytes()[:64]
                if not head.startswith(b"#!"):
                    continue
                first = head.split(b"\n", 1)[0]
                sh = "bash" if b"bash" in first else "sh" if b"sh" in first else None
                if sh is None:
                    continue
                n_sh += 1
                res = subprocess.run([sh, "-n", str(f)], capture_output=True, text=True)
                if res.returncode != 0:
                    bad.append(f"{d}/{f.name}: {res.stderr.strip()[:120]}")
        r.check(not bad, "root", f"{n_sh} shell scripts parse", "; ".join(bad[:4]) or "scripts do not parse")
    finally:
        force_rmtree(out)
        if tmp is not None:
            tmp.cleanup()


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--root", type=Path, help="the Arch root image (eidolon-live-root-*.erofs)")
    src = ap.add_mutually_exclusive_group()
    src.add_argument("--stock-boot", type=Path, help="the boot.img the kernel was taken from")
    src.add_argument("--kernel", type=Path, help="the Image the kernel was taken from")
    ap.add_argument("--stage2", type=Path, help="the stage 2 init expected as /init")
    ap.add_argument("--init", choices=("busybox", "systemd", "handover"), default="busybox")
    ap.add_argument("--profile", type=Path, help="device profile (profiles/device/*.toml): [fastboot] max_download_size")
    ap.add_argument("--size-warn", action="store_true",
                    help="over the download buffer is a warning (an image with a fallback)")
    ap.add_argument("--report", type=Path, help="append a Markdown table here")
    ap.add_argument("--title", default=None)
    ap.add_argument("--extract-dir", type=Path, help="where to unpack the root (default: a temporary folder)")
    args = ap.parse_args(argv)

    prof = read_profile(args.profile)
    r = Report()
    data = args.image.read_bytes()
    size = len(data)
    title = args.title or args.image.name
    print(f"== {title}", flush=True)
    if data[:8] != BOOT_MAGIC:
        r.fail("header", "no ANDROID! magic")
    else:
        ksize, rsize, _osv, hsize = struct.unpack_from("<4I", data, 8)
        version = struct.unpack_from("<I", data, 40)[0]
        r.check(version == 3, "header", "boot image header v3 (no init_boot: our ramdisk is used)",
                f"header v{version}: the bootloader would take the ramdisk from init_boot")
        r.check(hsize == V3_HEADER, "header", f"header size {hsize}", f"header size {hsize}, expected {V3_HEADER}")
        kstart, rstart = PAGE, PAGE + align(ksize)
        end = rstart + align(rsize)
        r.check(end <= size and ksize > 0 and rsize > 0, "header",
                f"kernel {ksize / 1048576:.1f} MiB + ramdisk {rsize / 1048576:.1f} MiB inside the file",
                f"sections run past the end of the file ({end} > {size})")
        maxdl = int(prof.get("MAX_DOWNLOAD_SIZE", "0") or 0)
        if maxdl:
            r.check(size <= maxdl, "header", f"{size / 1048576:.0f} MiB fits the bootloader buffer ({maxdl // 1048576} MiB)",
                    f"{size / 1048576:.0f} MiB is over the bootloader buffer ({maxdl // 1048576} MiB): fastboot boot would refuse it",
                    warn_only=args.size_warn)
        cmdline = data[44:44 + V3_CMDLINE].split(b"\0", 1)[0].decode("ascii", "replace")
        for need in ("eidolon.direct=1", "rdinit=/init"):
            r.check(need in cmdline.split(), "cmdline", f"has {need}", f"no {need} in: {cmdline}")
        root_sha = None
        if args.root:
            h = hashlib.sha256()
            with open(args.root, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 22), b""):
                    h.update(chunk)
            root_sha = h.hexdigest()
        release, _cfg = check_kernel(r, data[kstart:kstart + ksize], args, args.init)
        files = check_ramdisk(r, data[rstart:rstart + rsize], args, release, root_sha, args.init)
        del data, files
        if args.root:
            check_root(r, args.root, release, args.init, args.extract_dir)
    if args.report:
        with open(args.report, "a", encoding="utf-8") as f:
            f.write(r.markdown(title) + "\n")
    n_fail = sum(1 for s, _, _ in r.rows if s == "fail")
    n_warn = sum(1 for s, _, _ in r.rows if s == "warn")
    print(f"== {title}: {n_fail} failed, {n_warn} warnings, {len(r.rows) - n_fail - n_warn} ok", flush=True)
    return 1 if r.failed else 0


if __name__ == "__main__":
    sys.exit(main())
