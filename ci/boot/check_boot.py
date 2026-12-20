#!/usr/bin/env python3
"""Check the boot images that build_boot.sh wrote, from the files alone.

- boot.img carries exactly the rebuilt kernel Image.
- vendor_boot.img: every first-stage module LineageOS ships is there, each
  with the rebuilt kernel's vermagic, and every other ramdisk file is the
  same as in LineageOS's vendor_boot.
- init_boot.img: our init, busybox, eidolon-lp, eidolon-restore.sh and the seed
  checksum are in its ramdisk.
Exit 0 when all hold, 1 otherwise.
"""

from __future__ import annotations

import argparse
import hashlib
import struct
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "scripts/lineage"))
sys.path.insert(0, str(ROOT / "scripts/live"))
sys.path.insert(0, str(ROOT / "ci/boot"))
import lineage_extract as lx  # noqa: E402
import eidolon_live_patch as livepatch  # noqa: E402
import ramdisk  # noqa: E402


def boot_ramdisk(data: bytes) -> bytes:
    kernel_size, ramdisk_size = struct.unpack_from("<II", data, 8)
    start = 4096 + lx._align(kernel_size, 4096)
    return lx._decompress(data[start:start + ramdisk_size])


def vendor_files(img: bytes) -> dict[str, bytes]:
    files: dict[str, bytes] = {}
    for piece in lx.vendor_ramdisks(img):
        files.update(lx.cpio_files(piece))
    return files


def vermagic(ko: bytes) -> str:
    i = ko.find(b"vermagic=")
    if i < 0:
        return ""
    return ko[i + 9:ko.index(b"\0", i)].decode(errors="replace")


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path)
    ap.add_argument("--mkbootimg", type=Path, help="unused; kept for the build script's call")
    ap.add_argument("--release", required=True)
    ap.add_argument("--image", type=Path, required=True)
    ap.add_argument("--lineage-vendor-boot", type=Path, required=True)
    ap.add_argument("--seed-sha256", type=Path, required=True)
    args = ap.parse_args()
    ok = True

    def result(good: bool, text: str) -> None:
        nonlocal ok
        ok = ok and good
        print(("ok   " if good else "FAIL ") + text)

    kernel = livepatch.boot_kernel((args.out / "boot.img").read_bytes())
    result(hashlib.sha256(kernel).digest() == hashlib.sha256(args.image.read_bytes()).digest(),
           "boot.img carries the rebuilt Image")

    old = vendor_files(args.lineage_vendor_boot.read_bytes())
    new = vendor_files((args.out / "vendor_boot.img").read_bytes())
    old_ko = {n for n in old if n.startswith("lib/modules/") and n.endswith(".ko")}
    new_ko = {n for n in new if n.startswith("lib/modules/") and n.endswith(".ko")}
    result(old_ko == new_ko, f"vendor_boot modules: LineageOS {len(old_ko)}, rebuilt {len(new_ko)}")
    wrong = sorted(n for n in new_ko if not vermagic(new[n]).startswith(args.release + " "))
    result(not wrong, f"vermagic {args.release} on every module" + (f" (not on {', '.join(wrong[:5])})" if wrong else ""))
    changed = sorted(n for n in old if n not in old_ko and old[n] != new.get(n))
    result(not changed, "other vendor_boot ramdisk files unchanged" + (f" ({', '.join(changed[:5])})" if changed else ""))

    files = {e["name"]: e for e in ramdisk.read(boot_ramdisk((args.out / "init_boot.img").read_bytes()))}
    for name in ("init", "bin/busybox", "bin/eidolon-lp", "eidolon/eidolon-restore.sh"):
        e = files.get(name)
        result(bool(e) and e["mode"] & 0o111 != 0, f"init_boot has {name}")
    seed = files.get("eidolon/seed.sha256")
    result(bool(seed) and seed["data"] == args.seed_sha256.read_bytes(), "init_boot has the seed checksum")
    print("verdict: " + ("ok" if ok else "FAILED"))
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
