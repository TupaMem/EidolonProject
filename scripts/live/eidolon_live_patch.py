#!/usr/bin/env python3
"""Put a LineageOS kernel into the live boot template.

The template (ci/live/build_live_template.sh) is a boot.img whose kernel has a
built-in initramfs with an empty payload slot. This tool takes the kernel
Image from a boot.img (normally images/boot.img that
scripts/lineage/lineage_extract.py took from the official LineageOS build) and
writes it gzip-packed into that slot together with meta.env (the SHA-256 of
the live root image) and, with --first-stage-modules, the build's own
first-stage modules. Nothing is read from the phone; the output is only for
`fastboot boot`, never for `fastboot flash`.

Subcommands:
  check-template TEMPLATE
  extract-kernel STOCK_BOOT -o Image
  patch --template T --stock-boot B --root-sha256 HEX [--root-url URL] [--shell-only]
        [--first-stage-modules DIR] -o OUT
  direct --base eidolon-direct-base.cpio --stock-boot B [--kernel Image]
         --root-sha256 HEX | --shell-only [--first-stage-modules DIR] -o OUT

`direct` makes a header v3 boot.img with no stage 1: the LineageOS kernel
from B (byte for byte, or --kernel) and our ramdisk (the stage 2 init and
its tools, meta.env, and with --first-stage-modules the build's own
first-stage modules). With header v3 the bootloader loads the phone's
vendor_boot (device tree, command line, first-stage modules) and our ramdisk
after it, and leaves init_boot out; with header v4 it would take the
flashed init_boot's ramdisk instead of ours (Qualcomm ABL, BootLinux.c).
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
from pathlib import Path

BOOT_MAGIC = b"ANDROID!"
SLOT_MAGIC = b"OP13LIVE-SLOT-01"
PAYLOAD_MAGIC = b"OP13LIVEPAYLOAD1"
PAYLOAD_HEADER = 128
ARM64_MAGIC = b"ARM\x64"
ROOT_URL_RE = re.compile(r"http://172\.16\.42\.2:[0-9]+/[A-Za-z0-9:/._-]*")
DEFAULT_ROOT_URL = "http://172.16.42.2:8000/eidolon-live-root.erofs"


class PatchError(Exception):
    pass


def _align(n: int, a: int) -> int:
    return (n + a - 1) // a * a


def boot_kernel(data: bytes) -> bytes:
    """Return the kernel section of a header v3/v4 boot.img."""
    if data[:8] != BOOT_MAGIC:
        raise PatchError("not an Android boot image (no ANDROID! magic)")
    kernel_size, ramdisk_size, _os_version, header_size = struct.unpack_from("<4I", data, 8)
    header_version = struct.unpack_from("<I", data, 40)[0]
    if header_version not in (3, 4):
        raise PatchError(f"boot image header v{header_version}; only v3 and v4 are supported "
                         "(the OnePlus 13 ships v4)")
    page = 4096
    if header_size > page or kernel_size == 0:
        raise PatchError("boot image header is inconsistent")
    start = page
    end = start + kernel_size
    if end > len(data) or _align(end, page) + ramdisk_size > len(data):
        raise PatchError("boot image is shorter than its header says")
    return data[start:end]


def decompress_kernel(blob: bytes) -> bytes:
    if blob[:2] == b"\x1f\x8b":
        blob = gzip.decompress(blob)
    elif blob[:4] in (b"\x02\x21\x4c\x18", b"\x04\x22\x4d\x18"):
        lz4 = shutil.which("lz4")
        if not lz4:
            raise PatchError("stock kernel is lz4-compressed; install the lz4 tool")
        blob = subprocess.run([lz4, "-dc"], input=blob, stdout=subprocess.PIPE, check=True).stdout
    if len(blob) < 64 or blob[56:60] != ARM64_MAGIC:
        raise PatchError("stock kernel is not an arm64 Image")
    return blob


def kernel_release(image: bytes) -> str:
    m = re.search(rb"Linux version (\S+)", image)
    return m.group(1).decode("ascii", "replace") if m else "unknown"


def find_slot(img: bytes) -> tuple[int, int]:
    first = img.find(SLOT_MAGIC)
    if first < 0:
        raise PatchError("no empty payload slot: wrong file, or the template was already patched")
    if img.find(SLOT_MAGIC, first + 1) >= 0:
        raise PatchError("payload slot marker occurs more than once")
    size_field = img[first + 16:first + 36].decode("ascii", "replace").strip()
    if not size_field.isdigit():
        raise PatchError("payload slot has no size field")
    size = int(size_field)
    if size < PAYLOAD_HEADER or first + size > len(img):
        raise PatchError("payload slot runs past the end of the image")
    if any(img[first + 36:first + size]):
        raise PatchError("payload slot is not empty")
    return first, size


def newc(entries: list[tuple[str, int, bytes]]) -> bytes:
    """Minimal newc cpio writer: (name, mode, data); directories have data b''."""
    out = bytearray()
    ino = 1
    for name, mode, data in entries + [("TRAILER!!!", 0, b"")]:
        nb = name.encode() + b"\0"
        hdr = "070701" + "".join(f"{v:08X}" for v in (
            ino, mode, 0, 0, 2 if mode & 0o040000 else 1, 0, len(data), 0, 0, 0, 0, len(nb), 0))
        out += hdr.encode() + nb
        out += b"\0" * (_align(len(out), 4) - len(out))
        out += data
        out += b"\0" * (_align(len(out), 4) - len(out))
        ino += 1
    return bytes(out)


PROBES = ("stage1", "kexec", "modules")
# Probes of a direct image (there is no stage 1): init = stage 2 runs.
DIRECT_PROBES = ("init", "modules")
USB_FAIL = ("signal", "poweroff", "restart")


INITS = ("busybox", "systemd", "handover")
# early: stage 2 binds the apps SMMU before USB; hold: it stays unbound.
SMMUS = ("early", "hold")


def make_meta(root_sha256: str, root_url: str, release: str, shell_only: bool = False,
              probe: str | None = None, usb_fail: str = "signal", init: str = "busybox",
              smmu: str = "early", efs: bool = False) -> bytes:
    if not re.fullmatch(r"[0-9a-f]{64}", root_sha256):
        raise PatchError("--root-sha256 must be 64 lowercase hex digits")
    if not ROOT_URL_RE.fullmatch(root_url):
        raise PatchError("--root-url must be http://172.16.42.2:PORT/path (the PC end of the USB link)")
    if not re.fullmatch(r"[A-Za-z0-9._+-]+", release):
        release = "unknown"
    meta = f"ROOT_SHA256={root_sha256}\nROOT_URL={root_url}\nSTOCK_RELEASE={release}\n"
    if shell_only:
        meta += "SHELL_ONLY=1\n"
    if probe is not None:
        if probe not in PROBES + DIRECT_PROBES:
            raise PatchError(f"--probe must be one of {', '.join(PROBES)}")
        meta += f"PROBE={probe}\n"
    if usb_fail not in USB_FAIL:
        raise PatchError(f"--usb-fail must be one of {', '.join(USB_FAIL)}")
    meta += f"USB_FAIL={usb_fail}\n"
    if init not in INITS:
        raise PatchError(f"--init must be one of {', '.join(INITS)}")
    if init != "busybox":
        meta += f"INIT={init}\n"
    if smmu not in SMMUS:
        raise PatchError(f"--smmu must be one of {', '.join(SMMUS)}")
    if smmu != "early":
        meta += f"SMMU={smmu}\n"
    if efs:
        meta += "EFS=1\n"
    return meta.encode()


def modules_archive(folder: Path) -> bytes:
    """gzip'd newc cpio of a first-stage module folder, as lib/modules/<file>."""
    files = sorted(p for p in folder.iterdir() if p.is_file() and not p.name.startswith("."))
    if not any(p.name == "modules.load" for p in files):
        raise PatchError(f"{folder} has no modules.load")
    for p in files:
        if not re.fullmatch(r"[A-Za-z0-9._+-]+", p.name):
            raise PatchError(f"unexpected file name in {folder}: {p.name!r}")
    entries = [("lib", 0o040755, b""), ("lib/modules", 0o040755, b"")]
    entries += [(f"lib/modules/{p.name}", 0o100644, p.read_bytes()) for p in files]
    return gzip.compress(newc(entries), compresslevel=9, mtime=0)


def build_payload(image: bytes, meta: bytes, slot_size: int, modules: bytes | None = None) -> bytes:
    packed = gzip.compress(image, compresslevel=9, mtime=0)
    entries = [("stock", 0o040755, b""), ("stock/Image.gz", 0o100644, packed),
               ("stock/meta.env", 0o100644, meta)]
    if modules is not None:
        entries.append(("stock/modules.cpio.gz", 0o100644, modules))
    cpio = newc(entries)
    if PAYLOAD_HEADER + len(cpio) > slot_size:
        extra = f" + modules {len(modules)}" if modules is not None else ""
        raise PatchError(f"kernel ({len(packed)} bytes packed{extra}) does not fit the {slot_size}-byte slot; "
                         "build the template with a larger SLOT_MIB")
    head = PAYLOAD_MAGIC + str(len(cpio)).rjust(20).encode() + hashlib.sha256(cpio).hexdigest().encode()
    head += b"\0" * (PAYLOAD_HEADER - len(head))
    return head + cpio


def patch(template: bytes, stock_boot: bytes | None, root_sha256: str, root_url: str,
          shell_only: bool = False, modules: bytes | None = None,
          probe: str | None = None, usb_fail: str = "signal",
          kernel: bytes | None = None, init: str = "busybox",
          smmu: str = "early", efs: bool = False) -> tuple[bytes, str]:
    """stock_boot: a boot.img to take the kernel from; or kernel: an arm64
    Image (plain, gzip or lz4), such as the rebuilt one from linux-kernel-build."""
    boot_kernel(template)  # the template must itself be a sane boot.img
    if (stock_boot is None) == (kernel is None):
        raise PatchError("give exactly one of --stock-boot and --kernel")
    image = decompress_kernel(kernel if kernel is not None else boot_kernel(stock_boot))
    release = kernel_release(image)
    offset, size = find_slot(template)
    meta = make_meta(root_sha256, root_url, release, shell_only, probe, usb_fail, init, smmu, efs)
    payload = build_payload(image, meta, size, modules)
    out = bytearray(template)
    out[offset:offset + size] = payload + b"\0" * (size - len(payload))
    return bytes(out), release


# --- Direct boot (header v3, no stage 1) -------------------------------------
BOOT_V3_HEADER = 1580          # 8 + 4*4 + 4*4 + 4 + 1536
BOOT_V3_CMDLINE = 1536
DIRECT_PAGE = 4096
# rdinit=/init: ours, unpacked after the phone's vendor_boot ramdisk, so it
# replaces any /init there; busybox switch_root (systemd) needs it at /init,
# as in the tree stage 1 hands to kexec. fw_devlink and
# deferred_probe_timeout: what stage 1 sets for the kexec chain (see
# ci/live/stage1/init); the boot image's command line comes after
# vendor_boot's, so these win over the same keys there.
DIRECT_CMDLINE = ("eidolon.direct=1 rdinit=/init fw_devlink=permissive fw_devlink.strict=0 "
                  "deferred_probe_timeout=30")
CPIO_MAGIC = b"070701"


def boot_header_v34(data: bytes) -> dict:
    if data[:8] != BOOT_MAGIC:
        raise PatchError("not an Android boot image (no ANDROID! magic)")
    kernel_size, ramdisk_size, os_version, header_size = struct.unpack_from("<4I", data, 8)
    header_version = struct.unpack_from("<I", data, 40)[0]
    if header_version not in (3, 4):
        raise PatchError(f"boot image header v{header_version}; only v3 and v4 are supported")
    cmdline = data[44:44 + BOOT_V3_CMDLINE].split(b"\0", 1)[0]
    return {"kernel_size": kernel_size, "ramdisk_size": ramdisk_size, "os_version": os_version,
            "header_version": header_version, "cmdline": cmdline}


LZ4_LEGACY_MAGIC = b"\x02\x21\x4c\x18"
LZ4_LEGACY_CHUNK = 8 << 20     # the kernel decodes chunks of at most 8 MiB


def lz4_legacy(data: bytes) -> bytes:
    """lz4 legacy frame (lz4 -l), what Android's ramdisks use. With the lz4
    tool it is compressed; without it, each chunk is one literal-only lz4
    block (valid, not smaller)."""
    tool = shutil.which("lz4")
    if tool:
        return subprocess.run([tool, "-l", "-9", "-c"], input=data, stdout=subprocess.PIPE, check=True).stdout
    out = bytearray(LZ4_LEGACY_MAGIC)
    for i in range(0, len(data), LZ4_LEGACY_CHUNK):
        lit = data[i:i + LZ4_LEGACY_CHUNK]
        block = bytearray()
        n = len(lit)
        if n < 15:
            block.append(n << 4)
        else:
            block.append(0xF0)
            n -= 15
            while n >= 255:
                block.append(255)
                n -= 255
            block.append(n)
        block += lit
        out += struct.pack("<I", len(block)) + block
    return bytes(out)


def make_boot_v3(kernel: bytes, ramdisk: bytes, os_version: int, cmdline: bytes) -> bytes:
    if len(cmdline) >= BOOT_V3_CMDLINE:
        raise PatchError(f"command line is {len(cmdline)} bytes; header v3 holds {BOOT_V3_CMDLINE - 1}")
    hdr = BOOT_MAGIC + struct.pack("<4I", len(kernel), len(ramdisk), os_version, BOOT_V3_HEADER)
    hdr += b"\0" * 16 + struct.pack("<I", 3) + cmdline + b"\0" * (BOOT_V3_CMDLINE - len(cmdline))
    assert len(hdr) == BOOT_V3_HEADER
    out = bytearray(hdr)
    for part in (kernel, ramdisk):
        out += b"\0" * (_align(len(out), DIRECT_PAGE) - len(out))
        out += part
    out += b"\0" * (_align(len(out), DIRECT_PAGE) - len(out))
    return bytes(out)


def direct_image(base: bytes, stock_boot: bytes, root_sha256: str, root_url: str,
                 shell_only: bool = False, modules: bytes | None = None, probe: str | None = None,
                 usb_fail: str = "signal", kernel: bytes | None = None, init: str = "busybox",
                 smmu: str = "early", efs: bool = False, stage2: bytes | None = None,
                 root: bytes | None = None, commit: str | None = None,
                 coproc: bool = True) -> tuple[bytes, str]:
    """A header v3 boot.img: the kernel of stock_boot (unchanged) or `kernel`,
    and the ramdisk base + first-stage modules (optional) + meta.env.

    stage2: an init to use in place of the base's /init (the checkout's
    ci/live/stage2/init, so a change there needs no new CI build). root: the
    Arch root image itself, packed as /eidolon/root.erofs (no PC needed at
    boot; it must match root_sha256). commit: the checkout's commit, for
    /etc/eidolon-release. coproc=False: no eidolon-coproc at boot."""
    if base[:6] != CPIO_MAGIC or b"TRAILER!!!" not in base[-512:]:
        raise PatchError("the base is not an uncompressed newc cpio (eidolon-direct-base.cpio)")
    if not re.search(rb"070701[0-9A-Fa-f]{104}init\0", base):
        raise PatchError("the base has no /init")
    stock = boot_header_v34(stock_boot)
    if kernel is None:
        kernel = boot_kernel(stock_boot)
    image = decompress_kernel(kernel)
    release = kernel_release(image)
    if probe is not None and probe not in DIRECT_PROBES:
        raise PatchError(f"--probe for a direct image must be one of {', '.join(DIRECT_PROBES)}")
    meta = make_meta(root_sha256, root_url, release, shell_only, probe, usb_fail, init, smmu, efs)
    meta += b"BOOT=direct\n"
    if commit is not None:
        if not re.fullmatch(r"[0-9a-f]{7,40}(-dirty)?", commit):
            raise PatchError(f"--commit must be a git commit hash, not {commit!r}")
        meta += f"IMAGE_COMMIT={commit}\n".encode()
    if not coproc:
        meta += b"COPROC=0\n"
    if stage2 is not None and not stage2.startswith(b"#!/bin/busybox sh"):
        raise PatchError("--stage2 does not look like ci/live/stage2/init (#!/bin/busybox sh)")
    if root is not None:
        if shell_only:
            raise PatchError("--root makes no sense with --shell-only")
        if hashlib.sha256(root).hexdigest() != root_sha256:
            raise PatchError("--root does not match --root-sha256")
    # Later archives overwrite earlier files of the same name: the modules
    # replace any of the same name from the phone's vendor_boot. One lz4
    # legacy stream, as Android's own generic ramdisk: the phone's vendor
    # ramdisk is lz4 legacy, and the kernel's lz4 decoder reads whatever
    # follows it as one more chunk unless it starts with the lz4 legacy
    # magic. A gzip ramdisk there failed to unpack (build 40: the phone was
    # back in Android ~16 s after fastboot boot, before any /init ran).
    cpio = base
    if modules is not None:
        cpio += gzip.decompress(modules) if modules[:2] == b"\x1f\x8b" else modules
    extra = [("eidolon", 0o040755, b""), ("eidolon/meta.env", 0o100644, meta)]
    if stage2 is not None:
        extra.append(("init", 0o100755, stage2))
    if root is not None:
        extra.append(("eidolon/root.erofs", 0o100644, root))
    cpio += newc(extra)
    ramdisk = lz4_legacy(cpio)
    cmdline = (stock["cmdline"] + b" " + DIRECT_CMDLINE.encode()).strip()
    return make_boot_v3(kernel, ramdisk, stock["os_version"], cmdline), release


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("check-template")
    c.add_argument("template", type=Path)
    e = sub.add_parser("extract-kernel")
    e.add_argument("stock_boot", type=Path)
    e.add_argument("-o", "--output", type=Path, required=True)
    p = sub.add_parser("patch")
    p.add_argument("--template", type=Path, required=True)
    src = p.add_mutually_exclusive_group(required=True)
    src.add_argument("--stock-boot", type=Path, help="boot.img to take the kernel from")
    src.add_argument("--kernel", type=Path, help="an arm64 Image instead (plain, gzip or lz4)")
    p.add_argument("--init", choices=INITS, default="busybox",
                   help="what runs the Arch root: busybox (default) or systemd (needs a kernel "
                        "with FHANDLE and DEVTMPFS, such as the rebuilt one)")
    p.add_argument("--smmu", choices=SMMUS, default="early",
                   help="early (default): bind the apps SMMU before USB; hold: leave it unbound "
                        "(the order of build 30)")
    p.add_argument("--efs", action="store_true",
                   help="put the UFS driver into the Arch root for eidolon-modem-start, which reads the "
                        "modem EFS read-only by hand; nothing loads it at boot")
    p.add_argument("--root-sha256", help="SHA-256 of eidolon-live-root.erofs (not needed with --shell-only)")
    p.add_argument("--root-url", default=DEFAULT_ROOT_URL)
    p.add_argument("--shell-only", action="store_true",
                   help="stop after the USB link comes up: serial shell only, no Arch root")
    p.add_argument("--first-stage-modules", type=Path, metavar="DIR",
                   help="carry these first-stage modules (with modules.load) instead of the ones the "
                        "bootloader loads from the phone's own vendor_boot; use the folder "
                        "lineage_extract.py wrote as modules/vendor_boot")
    p.add_argument("--probe", choices=PROBES,
                   help="restart at one point to show the phone got there: stage1 (stage 1 runs, "
                        "restarts normally), kexec (the LineageOS kernel runs stage 2) or modules "
                        "(first-stage modules loaded); the last two restart into recovery")
    p.add_argument("--usb-fail", choices=USB_FAIL, default="signal",
                   help="what stage 2 does when no USB link comes up: signal (default; restart "
                        "after 7 s x (1 + a USB state code), read from the time Android comes "
                        "back), poweroff, or restart after 60 s")
    p.add_argument("-o", "--output", type=Path, required=True)
    d = sub.add_parser("direct", help="header v3 image with no stage 1 (see the top of this file)")
    d.add_argument("--base", type=Path, required=True, help="eidolon-direct-base.cpio from the live build")
    d.add_argument("--stock-boot", type=Path, required=True,
                   help="LineageOS boot.img: its kernel (unless --kernel), command line and os_version")
    d.add_argument("--kernel", type=Path, help="an arm64 Image instead of the boot.img's kernel")
    d.add_argument("--init", choices=INITS, default="busybox")
    d.add_argument("--smmu", choices=SMMUS, default="early")
    d.add_argument("--efs", action="store_true")
    d.add_argument("--root-sha256")
    d.add_argument("--root-url", default=DEFAULT_ROOT_URL)
    d.add_argument("--shell-only", action="store_true")
    d.add_argument("--first-stage-modules", type=Path, metavar="DIR",
                   help="carry these first-stage modules; without it the phone's own vendor_boot "
                        "modules are used, which fit only the LineageOS build the phone runs")
    d.add_argument("--probe", choices=DIRECT_PROBES,
                   help="init: restart once stage 2 runs; modules: once the first-stage modules are in")
    d.add_argument("--usb-fail", choices=USB_FAIL, default="signal")
    d.add_argument("--stage2", type=Path, help="this stage 2 init in place of the base's /init")
    d.add_argument("--root", type=Path, help="pack this root image into the boot image (no PC at boot)")
    d.add_argument("--commit", help="git commit of the checkout, for /etc/eidolon-release")
    d.add_argument("--no-coproc", action="store_true", help="do not start eidolon-coproc at boot")
    d.add_argument("-o", "--output", type=Path, required=True)
    args = ap.parse_args(argv)
    try:
        if args.cmd == "check-template":
            data = args.template.read_bytes()
            boot_kernel(data)
            offset, size = find_slot(data)
            print(f"[+] template ok: payload slot of {size} bytes at offset {offset}")
        elif args.cmd == "extract-kernel":
            image = decompress_kernel(boot_kernel(args.stock_boot.read_bytes()))
            args.output.write_bytes(image)
            print(f"[+] {args.output}: {len(image)} bytes, Linux {kernel_release(image)}")
        elif args.cmd == "direct":
            if not args.root_sha256:
                if not args.shell_only:
                    raise PatchError("--root-sha256 is required unless --shell-only is given")
                args.root_sha256 = "0" * 64
            if args.output.exists():
                raise PatchError(f"{args.output} exists; refusing to overwrite")
            modules = modules_archive(args.first_stage_modules) if args.first_stage_modules else None
            out, release = direct_image(args.base.read_bytes(), args.stock_boot.read_bytes(),
                                        args.root_sha256, args.root_url, args.shell_only, modules,
                                        args.probe, args.usb_fail,
                                        args.kernel.read_bytes() if args.kernel else None,
                                        args.init, args.smmu, args.efs,
                                        args.stage2.read_bytes() if args.stage2 else None,
                                        args.root.read_bytes() if args.root else None,
                                        args.commit, not args.no_coproc)
            tmp = args.output.with_name(args.output.name + ".tmp")
            tmp.write_bytes(out)
            os.replace(tmp, args.output)
            print(f"[+] {args.output}: header v3, kernel {release}, {len(out)} bytes; "
                  "for `fastboot boot` only, never flash it")
        else:
            if not args.root_sha256:
                if not args.shell_only:
                    raise PatchError("--root-sha256 is required unless --shell-only is given")
                args.root_sha256 = "0" * 64
            if args.output.exists():
                raise PatchError(f"{args.output} exists; refusing to overwrite")
            modules = modules_archive(args.first_stage_modules) if args.first_stage_modules else None
            out, release = patch(args.template.read_bytes(),
                                 args.stock_boot.read_bytes() if args.stock_boot else None,
                                 args.root_sha256, args.root_url, args.shell_only, modules, args.probe,
                                 args.usb_fail, args.kernel.read_bytes() if args.kernel else None,
                                 args.init, args.smmu, args.efs)
            tmp = args.output.with_name(args.output.name + ".tmp")
            tmp.write_bytes(out)
            os.replace(tmp, args.output)
            print(f"[+] {args.output}: kernel {release}; for `fastboot boot` only, never flash it")
    except (PatchError, OSError, subprocess.CalledProcessError) as exc:
        print(f"[!] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
