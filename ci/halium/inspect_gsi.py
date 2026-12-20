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
- Binary interface (with --vendor-image/--odm-image): every library the
  vendor's and odm's programs and libraries need that they do not carry
  themselves (libc, liblog, libbinder_ndk, ...) must be in the system image
  or one of its APEXes, and must define every symbol and symbol version they
  use. A system older than the vendor can still pass this; it says the
  vendor's code can load against it, not that every HAL will behave.

Exit 0 when everything checked matches, 1 when something does not, 2 on a
usage error. The report goes to stdout and to --report.
"""

from __future__ import annotations

import argparse
import os
import struct
import subprocess
import sys
import re
import tempfile
import zipfile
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


def check(system_root: Path, vendor: dict[str, str], hidl: int = 0) -> tuple[list[str], bool]:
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
    for name in ("servicemanager", "hwservicemanager"):
        found = sorted(p.relative_to(system_root) for p in system_root.rglob(f"bin/{name}"))
        where = ", ".join(str(p) for p in found) or "absent"
        need = name == "servicemanager" or hidl
        if need:
            result(bool(found), f"{name}: {where}" + (f" (vendor declares {hidl} HIDL HALs)" if name == "hwservicemanager" else ""))
        else:
            lines.append(f"note {name}: {where}")
    lines.append("note vndservicemanager comes from the vendor partition, not the system")
    return lines, ok


# --- binary interface ---------------------------------------------------------

BINDS = {"LOCAL", "GLOBAL", "WEAK", "UNIQUE"}
NEEDED_RE = re.compile(r"\(NEEDED\)\s+Shared library: \[([^\]]+)\]")


def is_elf(path: Path) -> bool:
    if path.is_symlink() or not path.is_file():
        return False
    try:
        with path.open("rb") as f:
            return f.read(4) == b"\x7fELF"
    except OSError:
        return False


def elf_info(path: Path) -> tuple[list[str], set[str], set[str]]:
    """DT_NEEDED, undefined strong symbols, defined symbols.

    Defined symbols are recorded as name@version, and as name@* when the
    library has no symbol versions at all (the linker then binds any
    versioned reference to them)."""
    r = subprocess.run(["readelf", "-W", "-d", "--dyn-syms", str(path)], capture_output=True, text=True)
    needed = NEEDED_RE.findall(r.stdout)
    undef: set[str] = set()
    defs: list[str] = []
    for line in r.stdout.splitlines():
        tok = line.split()
        if len(tok) < 8 or not tok[0].endswith(":") or not tok[0][:-1].isdigit():
            continue
        if tok[-1].startswith("(") and tok[-1].endswith(")"):
            tok = tok[:-1]      # "(3)": version index after an undefined name
        bind = next((t for t in tok[3:] if t in BINDS), "")
        name, ndx = tok[-1], tok[-2]
        if not bind or bind == "LOCAL" or ndx == name:
            continue
        name = name.replace("@@", "@")
        if ndx == "UND":
            if bind != "WEAK":
                undef.add(name)
        elif ndx != "ABS" or "@" not in name:
            defs.append(name)
    versioned = any("@" in d for d in defs)
    defined: set[str] = set()
    for d in defs:
        base, _, ver = d.partition("@")
        defined.add(base)
        defined.add(f"{base}@{ver}" if ver else (base if versioned else f"{base}@*"))
    return needed, undef, defined


def satisfied(sym: str, defined: set[str]) -> bool:
    if sym in defined:
        return True
    base, _, ver = sym.partition("@")
    return bool(ver) and f"{base}@*" in defined


APEX_NOTES: list[str] = []


def apex_version(dest: Path) -> str:
    import json
    m = dest / "apex_manifest.json"
    if m.is_file():
        try:
            d = json.loads(m.read_text())
            return f"{d.get('name', '?')} version {d.get('version', '?')}"
        except ValueError:
            pass
    pb = dest / "apex_manifest.pb"
    if pb.is_file():
        # Field 1: name (string), field 2: version (varint).
        data, pos, name, version = pb.read_bytes(), 0, "?", "?"
        while pos < len(data):
            key = data[pos]; pos += 1
            field, wire = key >> 3, key & 7
            if wire == 0:
                val, shift = 0, 0
                while True:
                    b = data[pos]; pos += 1
                    val |= (b & 0x7F) << shift; shift += 7
                    if b < 0x80:
                        break
                if field == 2:
                    version = str(val)
            elif wire == 2:
                ln = data[pos]; pos += 1
                if field == 1:
                    name = data[pos:pos + ln].decode(errors="replace")
                pos += ln
            else:
                break
        return f"{name} version {version}"
    return "version unknown"


def unpack_apexes(sysdir: Path, scratch: Path, extra: tuple[Path, ...] = ()) -> list[Path]:
    """Unpack system/apex/*.apex and *.capex payloads, and any extra APEX files
    (to be added to the container); return their lib64 folders."""
    out: list[Path] = []
    APEX_NOTES.clear()
    for apex in sorted(list(sysdir.glob("apex/*.apex")) + list(sysdir.glob("apex/*.capex"))) + list(extra):
        dest = scratch / "apex" / apex.stem
        try:
            with zipfile.ZipFile(apex) as z:
                if "original_apex" in z.namelist():
                    inner = scratch / f"{apex.stem}.inner"
                    inner.write_bytes(z.read("original_apex"))
                    z = zipfile.ZipFile(inner)
                if "apex_payload.img" not in z.namelist():
                    APEX_NOTES.append(f"{apex.name}: no payload")
                    continue
                payload = scratch / f"{apex.stem}.payload"
                payload.write_bytes(z.read("apex_payload.img"))
        except zipfile.BadZipFile:
            APEX_NOTES.append(f"{apex.name}: not a zip")
            continue
        try:
            unpack(payload, dest, scratch)
        except (SystemExit, subprocess.CalledProcessError):
            APEX_NOTES.append(f"{apex.name}: payload not unpacked")
            continue
        finally:
            payload.unlink(missing_ok=True)
        APEX_NOTES.append(f"{apex.name}: unpacked{' (added)' if apex in extra else ''}, {apex_version(dest)}")
        for sub in ("lib64", "lib64/bionic"):
            if (dest / sub).is_dir():
                out.append(dest / sub)
    return out


def library_index(dirs: list[Path]) -> dict[str, Path]:
    index: dict[str, Path] = {}
    for d in dirs:
        for p in sorted(d.rglob("*.so")):
            if is_elf(p):
                index.setdefault(p.name, p)
    return index


def abi_check(sysdir: Path, vendor_trees: list[Path], scratch: Path,
              extra_apex: tuple[Path, ...] = ()) -> tuple[list[str], bool]:
    vendor_dirs = [t / "lib64" for t in vendor_trees if (t / "lib64").is_dir()]
    vendor_libs = library_index(vendor_dirs)
    system_dirs = [sysdir / "lib64"] + unpack_apexes(sysdir, scratch, extra_apex)
    system_libs = library_index([d for d in system_dirs if d.is_dir()])
    cache: dict[Path, tuple[list[str], set[str], set[str]]] = {}

    def info(p: Path):
        if p not in cache:
            cache[p] = elf_info(p)
        return cache[p]

    def find(name: str) -> tuple[Path | None, str]:
        if name in vendor_libs:
            return vendor_libs[name], "vendor"
        if name in system_libs:
            return system_libs[name], "system"
        return None, ""

    users = [p for t in vendor_trees for sub in ("bin", "lib64") if (t / sub).is_dir()
             for p in sorted((t / sub).rglob("*")) if is_elf(p) and elf_machine(p) == "AArch64"]
    missing_libs: dict[str, set[str]] = {}
    missing_syms: dict[str, set[str]] = {}
    used_system: set[str] = set()
    unbound: dict[str, set[str]] = {}
    for elf in users:
        needed, undef, _ = info(elf)
        # Breadth-first over the DT_NEEDED graph, as the Android linker searches it.
        defined: set[str] = set()
        seen: set[str] = set()
        # libc, libm and libdl are in the global group of every process.
        queue = list(needed) + [n for n in ("libc.so", "libm.so", "libdl.so") if n in system_libs]
        while queue:
            name = queue.pop(0)
            if name in seen:
                continue
            seen.add(name)
            path, where = find(name)
            if path is None:
                missing_libs.setdefault(name, set()).add(elf.name)
                continue
            if where == "system":
                used_system.add(name)
            n2, _, d2 = info(path)
            defined |= d2
            queue.extend(n2)
        if any(n in missing_libs for n in seen):
            continue
        for sym in undef:
            if satisfied(sym, defined):
                continue
            if "@" in sym:
                missing_syms.setdefault(sym, set()).add(elf.name)
            else:
                # Unversioned: may come from the program that loads it.
                unbound.setdefault(sym, set()).add(elf.name)
    lines = [f"abi: {len(users)} vendor/odm AArch64 programs and libraries, "
             f"{len(used_system)} system libraries used: {', '.join(sorted(used_system))}"]
    ok = not missing_libs and not missing_syms
    for name in sorted(missing_libs):
        who = sorted(missing_libs[name])
        lines.append(f"FAIL library {name} not found (needed by {len(who)}: {', '.join(who[:5])})")
    for sym in sorted(missing_syms):
        who = sorted(missing_syms[sym])
        lines.append(f"FAIL symbol {sym} undefined (used by {len(who)}: {', '.join(who[:5])})")
    lines.append(f"apex: {len(APEX_NOTES)} in system/apex: " + "; ".join(APEX_NOTES))
    if unbound:
        lines.append(f"note {len(unbound)} unversioned symbols not found in the libraries a file names "
                     f"(they may come from the program that loads it): {', '.join(sorted(unbound)[:10])}")
    lines.append("ok   every library and symbol the vendor needs is in the system" if ok
                 else f"abi: {len(missing_libs)} libraries and {len(missing_syms)} symbols missing")
    return lines, ok


CONTAINER_PATHS = ("init", "system", "system/apex", "vendor", "odm", "vendor_dlkm", "system_dlkm",
                   "data", "apex", "dev", "proc", "sys", "mnt", "linkerconfig", "system_ext", "product")


def root_layout(tree: Path) -> list[str]:
    """How the GSI's root looks to the Android container: what eidolon-android-mounts
    mounts on, and whether init.rc mounts binderfs itself."""
    out = []
    for rel in CONTAINER_PATHS:
        p = tree / rel
        if p.is_symlink():
            out.append(f"root: /{rel} -> {os.readlink(p)}")
        elif p.is_dir():
            out.append(f"root: /{rel}/")
        elif p.exists():
            out.append(f"root: /{rel} (file)")
        else:
            out.append(f"root: /{rel} missing")
    rc = tree / "system/etc/init/hw/init.rc"
    if not rc.is_file():
        rc = tree / "init.rc"
    if rc.is_file():
        text = rc.read_text(errors="replace")
        out.append(f"root: {rc.relative_to(tree)} mounts binderfs: {'yes' if 'binderfs' in text else 'no'}")
    halium = sorted(str(p.relative_to(tree)) for pat in ("system/etc/init/*halium*", "system/halium*", "halium*")
                    for p in tree.glob(pat))
    out.append(f"root: halium init files: {', '.join(halium) or 'none'}")
    # libhybris reaches the display through these (hwcomposer for the compositor).
    for lib in sorted(tree.glob("system/lib64/*compat_layer*.so")):
        data = lib.read_bytes()
        syms = sorted({m.decode() for m in re.findall(rb"hwc2_compat_[a-z0-9_]+", data)})
        out.append(f"root: {lib.name}: {len(syms)} hwc2_compat functions"
                   + (f" ({', '.join(x for x in syms if 'config' in x or 'vsync' in x or 'power' in x)})" if syms else ""))
        # Does the library export HWC2's C++ methods? A mode switch could then
        # reach the composer through them without a new compat call.
        _, _, defined = elf_info(lib)
        cxx = sorted(d for d in defined if "@" not in d and d.startswith("_ZN4HWC2"))
        active = [d for d in cxx if "ActiveConfig" in d or "getConfigs" in d]
        out.append(f"root: {lib.name}: {len(cxx)} exported HWC2 C++ symbols"
                   + (f" ({', '.join(active)})" if active else ", none for configs"))
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("system_img", type=Path)
    ap.add_argument("vendor_props", type=Path, help="vendor-props.txt from scripts/lineage/lineage_extract.py")
    ap.add_argument("--report", type=Path, required=True)
    ap.add_argument("--vendor-hals", type=Path, help="vendor-hals.txt from lineage_extract.py")
    ap.add_argument("--vendor-image", type=Path, help="LineageOS vendor.img, for the binary-interface check")
    ap.add_argument("--odm-image", type=Path, help="LineageOS odm.img, for the binary-interface check")
    ap.add_argument("--extra-apex", type=Path, action="append", default=[],
                    help="an APEX to add to the container (e.g. LineageOS's tethering APEX); checked with the rest")
    args = ap.parse_args()
    if not args.system_img.is_file() or not args.vendor_props.is_file():
        print("[!] both files must exist", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as temp:
        tree = Path(temp) / "system"
        kind = unpack(args.system_img, tree, Path(temp))
        hidl = 0
        if args.vendor_hals and args.vendor_hals.is_file():
            hidl = sum(1 for l in args.vendor_hals.read_text().splitlines() if l.startswith("hidl "))
        lines, ok = check(tree, props(args.vendor_props), hidl)
        lines += root_layout(tree)
        trees = []
        for label, img in (("vendor", args.vendor_image), ("odm", args.odm_image)):
            if img:
                unpack(img, Path(temp) / label, Path(temp))
                trees.append(Path(temp) / label)
        abi_ok = True
        if trees:
            sysdir = tree / "system" if (tree / "system/build.prop").is_file() else tree
            abi_lines, abi_ok = abi_check(sysdir, trees, Path(temp), tuple(args.extra_apex))
            lines += abi_lines
    lines.insert(0, f"image: {args.system_img.name} ({kind}, {args.system_img.stat().st_size} bytes)")
    lines.append("verdict: " + ("matches" if ok else "does not match"))
    if args.vendor_image or args.odm_image:
        lines.append("abi verdict: " + ("vendor code can load against this system" if abi_ok
                                        else "vendor code needs libraries or symbols this system lacks"))
    text = "\n".join(lines) + "\n"
    args.report.write_text(text)
    print(text)
    return 0 if ok and abi_ok else 1


if __name__ == "__main__":
    sys.exit(main())
