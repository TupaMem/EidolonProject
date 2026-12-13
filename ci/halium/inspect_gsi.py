#!/usr/bin/env python3
"""Check a Halium GSI system image against the LineageOS vendor it will run on.

The Halium system image is not booted as Android here: it is mounted inside
an LXC container on Arch, next to LineageOS's vendor and odm. Most GSI install
problems on other phones (flashing to the system partition, Android's
first-stage init, fstab, AVB on system) therefore do not apply. What still
has to match, and what this checks from the files alone:

- CPU and binder: an arm64 image with 64-bit userspace (system/bin/init is
  AArch64, lib64 present, abilist starts with arm64-v8a).
- Android version: the system must not be older than the vendor. The vendor
  declares its level as ro.board.api_level / ro.vendor.api_level (YYYYMM from
  Android 15 on) or ro.vendor.build.version.sdk.
- VNDK: a vendor with ro.vndk.version needs that VNDK APEX in the system.

Exit 0 when everything checked matches, 1 when something does not, 2 on a
usage error. The report goes to stdout and to --report.
"""

from __future__ import annotations

import argparse
import struct
import subprocess
import sys
import tempfile
from pathlib import Path

SPARSE_MAGIC = 0xED26FF3A
# Vendor API levels (YYYYMM) and the SDK level of the same Android release.
VENDOR_API_TO_SDK = {202404: 35, 202504: 36, 202604: 37, 202704: 38}


def fs_kind(img: Path) -> str:
    with img.open("rb") as f:
        head = f.read(2048)
    if len(head) >= 4 and struct.unpack_from("<I", head, 0)[0] == SPARSE_MAGIC:
        return "sparse"
    if len(head) >= 1028 and struct.unpack_from("<I", head, 1024)[0] == 0xE0F5E1E2:
        return "erofs"
    if len(head) >= 1082 and struct.unpack_from("<H", head, 1080)[0] == 0xEF53:
        return "ext4"
    return "unknown"


def unpack(img: Path, dest: Path, scratch: Path) -> str:
    kind = fs_kind(img)
    if kind == "sparse":
        raw = scratch / "raw.img"
        subprocess.run(["simg2img", str(img), str(raw)], check=True)
        img, kind = raw, fs_kind(raw)
    dest.mkdir(parents=True, exist_ok=True)
    if kind == "erofs":
        cmd = ["fsck.erofs", f"--extract={dest}", "--no-preserve", str(img)]
    elif kind == "ext4":
        cmd = ["debugfs", "-R", f"rdump / {dest}", str(img)]
    else:
        raise SystemExit(f"[!] {img.name}: not erofs, ext4 or sparse")
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return kind


def props(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if path.is_file():
        for line in path.read_text(errors="replace").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.startswith("#"):
                out[key.strip()] = value.strip()
    return out


def elf_machine(path: Path) -> str:
    try:
        head = path.read_bytes()[:20]
    except OSError:
        return "missing"
    if head[:4] != b"\x7fELF":
        return "not ELF"
    machine = struct.unpack_from("<H", head, 18)[0]
    return {183: "AArch64", 40: "ARM", 62: "x86-64", 3: "x86"}.get(machine, f"machine {machine}")


def vendor_sdk(vendor: dict[str, str]) -> tuple[int | None, str]:
    for key in ("ro.vendor.api_level", "ro.board.api_level"):
        value = vendor.get(key, "")
        if value.isdigit():
            level = int(value)
            if level >= 202404:
                return VENDOR_API_TO_SDK.get(level), f"{key}={level}"
            return level, f"{key}={level}"
    value = vendor.get("ro.vendor.build.version.sdk", "")
    if value.isdigit():
        return int(value), f"ro.vendor.build.version.sdk={value}"
    return None, "no vendor level found"


def check(system_root: Path, vendor: dict[str, str]) -> tuple[list[str], bool]:
    sysdir = system_root / "system" if (system_root / "system/build.prop").is_file() else system_root
    sp = props(sysdir / "build.prop")
    lines, ok = [], True

    def result(good: bool, text: str) -> None:
        nonlocal ok
        ok = ok and good
        lines.append(("ok   " if good else "FAIL ") + text)

    lines.append(f"system: {sp.get('ro.system.build.fingerprint') or sp.get('ro.build.fingerprint', 'unknown')}")
    machine = elf_machine(sysdir / "bin/init")
    result(machine == "AArch64", f"system/bin/init is {machine}")
    result((sysdir / "lib64").is_dir(), "64-bit libraries (system/lib64)")
    abis = sp.get("ro.system.product.cpu.abilist") or sp.get("ro.product.cpu.abilist", "")
    result(abis.startswith("arm64-v8a"), f"abilist {abis or 'missing'}")
    sdk = sp.get("ro.build.version.sdk") or sp.get("ro.system.build.version.sdk", "")
    want, why = vendor_sdk(vendor)
    if sdk.isdigit() and want is not None:
        result(int(sdk) >= want, f"system SDK {sdk}, vendor needs at least {want} ({why})")
    else:
        result(False, f"cannot compare versions: system SDK {sdk or 'missing'}, vendor: {why}")
    vndk = vendor.get("ro.vndk.version", "")
    if vndk and vndk.isdigit():
        found = [p for p in sysdir.rglob(f"com.android.vndk.v{vndk}*")]
        result(bool(found), f"VNDK v{vndk} APEX for the vendor")
    else:
        lines.append("ok   vendor uses no VNDK (Android 15+ vendor API levels)")
    for name in ("servicemanager", "hwservicemanager", "vndservicemanager"):
        path = sysdir / "bin" / name
        lines.append(("ok   " if path.exists() else "note ") + f"system/bin/{name} {'present' if path.exists() else 'absent'}")
    return lines, ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("system_img", type=Path)
    ap.add_argument("vendor_props", type=Path, help="vendor-props.txt from scripts/lineage/lineage_extract.py")
    ap.add_argument("--report", type=Path, required=True)
    args = ap.parse_args()
    if not args.system_img.is_file() or not args.vendor_props.is_file():
        print("[!] both files must exist", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as temp:
        tree = Path(temp) / "system"
        kind = unpack(args.system_img, tree, Path(temp))
        lines, ok = check(tree, props(args.vendor_props))
    lines.insert(0, f"image: {args.system_img.name} ({kind}, {args.system_img.stat().st_size} bytes)")
    lines.append("verdict: " + ("matches" if ok else "does not match"))
    text = "\n".join(lines) + "\n"
    args.report.write_text(text)
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
