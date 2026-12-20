#!/usr/bin/env python3
"""Take the parts this project needs from an official LineageOS build for the
OnePlus 13 (dodge), on the PC or in CI. Nothing is read from or written to a
phone.

    python3 scripts/lineage/lineage_extract.py lineage-<ver>-<date>-nightly-dodge-signed.zip OUT

From the build's payload.bin it writes OUT in the layout the live mode uses:

    images/      boot, init_boot, vendor_boot, dtbo (and vendor_dlkm,
                 system_dlkm, vendor while extracting; removed after)
    modules/     vendor_boot (first-stage, from the vendor ramdisk),
                 vendor_dlkm, system_dlkm, each with modules.load
    firmware/    vendor_firmware (the vendor partition's /firmware)
    kernel-release, MANIFEST.txt, SHA256SUMS
    firmware-reference.txt
                 name, size and SHA-256 of every low-level firmware partition
                 the build carries (modem, DSP, bootloader, ...). They are
                 never extracted for flashing: this project does not write
                 firmware partitions. The list is for a read-only comparison
                 with what the phone has.

--modem-files also unpacks the modem partition's files (GPU zap shader, DSP
images) into firmware/vendor_firmware_mnt_image and the bluetooth
partition's into firmware/vendor_bt_firmware, for the live system in RAM
only. Needs mtools. It works the same on an official OxygenOS or ColorOS
full OTA for the OnePlus 13 (eidolon-live-arch.sh: EIDOLON_FIRMWARE_ZIP).

The LineageOS ZIP is the user's download; its parts are not redistributed by
this repository.
"""
from __future__ import annotations

import argparse
import bz2
import hashlib
import lzma
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "live"))
import eidolon_live_patch as livepatch  # noqa: E402

# Partitions that belong to the OS image. Everything else in the payload is
# low-level firmware and is only listed, never extracted for writing.
OS_PARTITIONS = {
    "boot", "init_boot", "vendor_boot", "vendor_kernel_boot", "dtbo", "recovery",
    "vbmeta", "vbmeta_system", "vbmeta_vendor",
    "system", "system_ext", "product", "vendor", "odm", "vendor_dlkm", "system_dlkm", "odm_dlkm",
    "my_bigball", "my_carrier", "my_company", "my_engineering", "my_heytap", "my_manifest",
    "my_preload", "my_product", "my_region", "my_stock",
}
# Firmware partitions whose version string is worth recording for the
# installer's read-only check. They are unpacked to a temporary file only to
# read that string, then deleted.
VERSION_PARTITIONS = ("modem", "abl", "xbl", "xbl_config", "tz", "aop", "hyp", "dsp", "bluetooth", "devcfg")
# Only Qualcomm's string: OEM_IMAGE_VERSION_STRING holds the build host's name.
VERSION_RE = re.compile(rb"QC_IMAGE_VERSION_STRING=([\x21-\x7e]{3,96})")
WANTED = ("boot", "init_boot", "vendor_boot", "dtbo", "vendor_dlkm", "system_dlkm", "vendor", "odm")
KEEP_IMAGES = ("boot", "init_boot", "vendor_boot", "dtbo")
# --os-images: also what the full-OS installer writes from LineageOS, kept as
# images (vendor, odm, vendor_dlkm and system_dlkm are kept too).
INSTALLER_EXTRA = ("odm", "vbmeta")

# Device names an OTA for the OnePlus 13 may carry in pre-device.
DODGE_NAMES = {"dodge", "OP5D0DL1", "OP5D55L1"}

# update_engine InstallOperation types usable in a full payload.
OP_REPLACE, OP_REPLACE_BZ, OP_ZERO, OP_DISCARD, OP_REPLACE_XZ, OP_ZSTD = 0, 1, 6, 7, 8, 14
FULL_OPS = {OP_REPLACE, OP_REPLACE_BZ, OP_ZERO, OP_DISCARD, OP_REPLACE_XZ, OP_ZSTD}


class ExtractError(Exception):
    pass


# --- minimal protobuf reader ------------------------------------------------
def _varint(buf: bytes, pos: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        if pos >= len(buf):
            raise ExtractError("truncated protobuf varint")
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not b & 0x80:
            return result, pos
        shift += 7
        if shift > 70:
            raise ExtractError("bad protobuf varint")


def pb_fields(buf: bytes) -> list[tuple[int, int, object]]:
    """(field number, wire type, value): int for varint/fixed, bytes for length-delimited."""
    out = []
    pos = 0
    while pos < len(buf):
        key, pos = _varint(buf, pos)
        num, wire = key >> 3, key & 7
        if wire == 0:
            val, pos = _varint(buf, pos)
        elif wire == 1:
            val = struct.unpack_from("<Q", buf, pos)[0]
            pos += 8
        elif wire == 2:
            n, pos = _varint(buf, pos)
            if pos + n > len(buf):
                raise ExtractError("truncated protobuf field")
            val = buf[pos:pos + n]
            pos += n
        elif wire == 5:
            val = struct.unpack_from("<I", buf, pos)[0]
            pos += 4
        else:
            raise ExtractError(f"unsupported protobuf wire type {wire}")
        out.append((num, wire, val))
    return out


def _first(fields, num, default=None):
    for n, _w, v in fields:
        if n == num:
            return v
    return default


def _all(fields, num):
    return [v for n, _w, v in fields if n == num]


# --- payload.bin -------------------------------------------------------------
class Payload:
    def __init__(self, fh):
        self.fh = fh
        head = fh.read(24)
        if head[:4] != b"CrAU":
            raise ExtractError("not an update_engine payload (no CrAU magic)")
        version, manifest_size = struct.unpack(">QQ", head[4:20])
        if version != 2:
            raise ExtractError(f"payload format version {version}; only version 2 is supported")
        sig_size = struct.unpack(">I", head[20:24])[0]
        manifest = fh.read(manifest_size)
        if len(manifest) != manifest_size:
            raise ExtractError("payload manifest is truncated")
        self.data_offset = 24 + manifest_size + sig_size
        fields = pb_fields(manifest)
        self.block_size = _first(fields, 3, 4096)
        # dynamic_partition_metadata (field 15): groups in super with their
        # size limit and member partitions.
        self.groups = []
        dpm = _first(fields, 15)
        if dpm:
            for raw in _all(pb_fields(dpm), 1):
                g = pb_fields(raw)
                self.groups.append({"name": _first(g, 1, b"").decode(), "size": _first(g, 2, 0),
                                    "partitions": [n.decode() for n in _all(g, 3)]})
        self.partitions = {}
        for raw in _all(fields, 13):
            p = pb_fields(raw)
            name = _first(p, 1, b"").decode()
            info = pb_fields(_first(p, 7, b""))
            ops = []
            for raw_op in _all(p, 8):
                o = pb_fields(raw_op)
                ops.append({
                    "type": _first(o, 1, 0),
                    "offset": _first(o, 2, 0),
                    "length": _first(o, 3, 0),
                    "dst": [(_first(e, 1, 0), _first(e, 2, 0)) for e in map(pb_fields, _all(o, 6))],
                    "sha256": _first(o, 8),
                })
            self.partitions[name] = {"size": _first(info, 1, 0), "sha256": _first(info, 2), "ops": ops}

    def extract(self, name: str, out_path: Path) -> None:
        part = self.partitions[name]
        bs = self.block_size
        with open(out_path, "wb") as out:
            out.truncate(part["size"])
            for op in part["ops"]:
                if op["type"] not in FULL_OPS:
                    raise ExtractError(f"{name}: operation type {op['type']} needs the old image; "
                                       "use a full build, not an incremental update")
                total = sum(n for _s, n in op["dst"]) * bs
                if op["type"] in (OP_ZERO, OP_DISCARD):
                    data = b"\0" * total
                else:
                    self.fh.seek(self.data_offset + op["offset"])
                    blob = self.fh.read(op["length"])
                    if len(blob) != op["length"]:
                        raise ExtractError(f"{name}: payload data is truncated")
                    if op["sha256"] and hashlib.sha256(blob).digest() != op["sha256"]:
                        raise ExtractError(f"{name}: operation data fails its SHA-256")
                    if op["type"] == OP_REPLACE:
                        data = blob
                    elif op["type"] == OP_REPLACE_BZ:
                        data = bz2.decompress(blob)
                    elif op["type"] == OP_REPLACE_XZ:
                        data = lzma.decompress(blob)
                    else:
                        data = _zstd(blob)
                    if len(data) < total:
                        data += b"\0" * (total - len(data))
                pos = 0
                for start, num in op["dst"]:
                    out.seek(start * bs)
                    out.write(data[pos:pos + num * bs])
                    pos += num * bs
        if part["sha256"]:
            h = hashlib.sha256()
            with open(out_path, "rb") as f:
                for chunk in iter(lambda: f.read(1 << 20), b""):
                    h.update(chunk)
            if h.digest() != part["sha256"]:
                out_path.unlink()
                raise ExtractError(f"{name}: extracted image fails the payload's SHA-256")


def _zstd(blob: bytes) -> bytes:
    exe = shutil.which("zstd")
    if not exe:
        raise ExtractError("the payload uses zstd; install the zstd tool")
    return subprocess.run([exe, "-dc"], input=blob, stdout=subprocess.PIPE, check=True).stdout


# --- vendor_boot -------------------------------------------------------------
def _align(n: int, a: int) -> int:
    return (n + a - 1) // a * a


def vendor_ramdisks(img: bytes) -> list[bytes]:
    """Decompressed vendor ramdisk fragments of a vendor_boot v3/v4 image."""
    if img[:8] != b"VNDRBOOT":
        raise ExtractError("not a vendor_boot image")
    version, page = struct.unpack_from("<II", img, 8)
    if version not in (3, 4):
        raise ExtractError(f"vendor_boot header v{version} is not supported")
    ramdisk_size = struct.unpack_from("<I", img, 24)[0]
    header_size, dtb_size = struct.unpack_from("<II", img, 2096)
    start = _align(header_size, page)
    section = img[start:start + ramdisk_size]
    pieces = [section]
    if version == 4:
        table_size, entries, entry_size = struct.unpack_from("<III", img, 2112)
        table_off = start + _align(ramdisk_size, page) + _align(dtb_size, page)
        if entries:
            pieces = []
            for i in range(entries):
                size, off = struct.unpack_from("<II", img, table_off + i * entry_size)
                pieces.append(section[off:off + size])
    return [_decompress(p) for p in pieces if p]


def _decompress(blob: bytes) -> bytes:
    if blob[:2] == b"\x1f\x8b":
        import gzip
        return gzip.decompress(blob)
    if blob[:4] in (b"\x02\x21\x4c\x18", b"\x04\x22\x4d\x18"):
        exe = shutil.which("lz4")
        if not exe:
            raise ExtractError("the vendor ramdisk is lz4-compressed; install the lz4 tool")
        return subprocess.run([exe, "-dc"], input=blob, stdout=subprocess.PIPE, check=True).stdout
    if blob[:6] == b"070701":
        return blob
    raise ExtractError("unknown vendor ramdisk compression")


def cpio_files(data: bytes) -> dict[str, bytes]:
    """Regular files of a newc cpio archive."""
    files = {}
    pos = 0
    while pos + 110 <= len(data):
        if data[pos:pos + 6] not in (b"070701", b"070702"):
            break
        f = [int(data[pos + 6 + 8 * i:pos + 14 + 8 * i], 16) for i in range(13)]
        mode, size, namesize = f[1], f[6], f[11]
        name = data[pos + 110:pos + 110 + namesize - 1].decode("utf-8", "replace")
        pos = _align(pos + 110 + namesize, 4)
        body = data[pos:pos + size]
        pos = _align(pos + size, 4)
        if name == "TRAILER!!!":
            break
        if mode & 0o170000 == 0o100000:
            files[name.lstrip("./")] = body
    return files


def first_stage_modules(vendor_boot: bytes, out: Path) -> int:
    out.mkdir(parents=True, exist_ok=True)
    n = 0
    for cpio in vendor_ramdisks(vendor_boot):
        for name, body in cpio_files(cpio).items():
            if not name.startswith("lib/modules/"):
                continue
            base = name.rsplit("/", 1)[-1]
            if "/" in name[len("lib/modules/"):] or not base or base.startswith("."):
                continue
            (out / base).write_bytes(body)
            n += base.endswith(".ko")
    if not (out / "modules.load").exists():
        raise ExtractError("vendor_boot has no lib/modules/modules.load")
    return n


# --- partition images --------------------------------------------------------
def fs_kind(img: Path) -> str:
    with open(img, "rb") as f:
        f.seek(1024)
        sb = f.read(64)
    if struct.unpack_from("<I", sb, 0)[0] == 0xE0F5E1E2:
        return "erofs"
    if struct.unpack_from("<H", sb, 56)[0] == 0xEF53:
        return "ext4"
    return "unknown"


def unpack_fs(img: Path, dest: Path) -> None:
    dest.mkdir(parents=True, exist_ok=True)
    kind = fs_kind(img)
    if kind == "erofs":
        cmd = ["fsck.erofs", f"--extract={dest}", "--no-preserve", str(img)]
    elif kind == "ext4":
        cmd = ["debugfs", "-R", f"rdump / {dest}", str(img)]
    else:
        raise ExtractError(f"{img.name}: neither erofs nor ext4")
    if not shutil.which(cmd[0]):
        raise ExtractError(f"{img.name} is {kind}; install {'erofs-utils' if kind == 'erofs' else 'e2fsprogs'}")
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


VENDOR_PROP_KEYS = (
    "ro.board.api_level", "ro.board.first_api_level", "ro.vendor.api_level",
    "ro.vendor.build.version.sdk", "ro.vendor.build.version.release",
    "ro.vendor.build.fingerprint", "ro.vndk.version", "ro.product.vendor.device",
    "ro.vendor.build.security_patch",
)


def read_props(path: Path, keys: tuple[str, ...]) -> list[str]:
    found = {}
    if path.is_file():
        for line in path.read_text(errors="replace").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() in keys:
                found[key.strip()] = value.strip()
    return [f"{k}={found[k]}" for k in keys if k in found]


def vintf_hals(tree: Path) -> list[str]:
    """HALs a vendor tree declares in its VINTF manifests: "format name version instance"."""
    import xml.etree.ElementTree as ET
    hals: set[str] = set()
    folder = tree / "etc/vintf"
    files = sorted(folder.glob("manifest*.xml")) + sorted((folder / "manifest").glob("*.xml"))
    for xml in files:
        try:
            root = ET.parse(xml).getroot()
        except ET.ParseError:
            continue
        for hal in root.iter("hal"):
            fmt = hal.get("format", "hidl")
            name = (hal.findtext("name") or "").strip()
            versions = [v.text.strip() for v in hal.findall("version") if v.text] or ["-"]
            for fq in hal.findall("fqname"):
                if fq.text:
                    hals.add(f"{fmt} {name} {fq.text.strip()}")
            for iface in hal.findall("interface"):
                iname = (iface.findtext("name") or "").strip()
                for inst in iface.findall("instance"):
                    for v in versions:
                        hals.add(f"{fmt} {name} {v} {iname}/{(inst.text or '').strip()}")
            if not hal.findall("fqname") and not hal.findall("interface"):
                for v in versions:
                    hals.add(f"{fmt} {name} {v}")
    return sorted(hals)


def copy_modules(tree: Path, dest: Path) -> int:
    loads = sorted(tree.rglob("modules.load"))
    if not loads:
        return 0
    src = loads[0].parent
    dest.mkdir(parents=True, exist_ok=True)
    n = 0
    for ko in src.rglob("*.ko"):
        shutil.copy2(ko, dest / ko.name)
        n += 1
    lines = [l.rsplit("/", 1)[-1] for l in loads[0].read_text().splitlines() if l.strip()]
    (dest / "modules.load").write_text("\n".join(lines) + "\n")
    for extra in ("modules.blocklist", "modules.options"):
        if (src / extra).exists():
            shutil.copy2(src / extra, dest / extra)
    return n


# Where Android's ueventd looks for firmware: its own default list
# (system/core/rootdir/ueventd.rc), then what the build's vendor and odm
# ueventd.rc add, in that order. The first copy of a name wins.
ANDROID_FW_DIRS = ("/etc/firmware/", "/odm/firmware/", "/vendor/firmware/", "/firmware/image/")
# Folders this tool already fills under firmware/ for two of them.
FW_KEPT = {"/vendor/firmware": "vendor_firmware", "/vendor/firmware_mnt/image": "vendor_firmware_mnt_image"}
FW_NAME = re.compile(r"[A-Za-z0-9._-]+")


def ueventd_fw_dirs(trees: dict[str, Path]) -> list[str]:
    """Firmware folders in the order ueventd searches them on this build."""
    dirs = list(ANDROID_FW_DIRS)
    for part in ("vendor", "odm"):
        rc = trees[part] / "etc/ueventd.rc" if part in trees else None
        if rc is None or not rc.is_file():
            continue
        for line in rc.read_text(errors="replace").splitlines():
            words = line.split()
            if words[:1] == ["firmware_directories"]:
                dirs += words[1:]
    seen: list[str] = []
    for d in dirs:
        d = "/" + d.strip("/")
        if d not in seen:
            seen.append(d)
    return seen


def tree_path(trees: dict[str, Path], target: str) -> Path | None:
    """/odm/x/y -> the odm tree's x/y; None outside the unpacked partitions."""
    parts = [p for p in target.split("/") if p]
    if not parts or parts[0] not in trees or ".." in parts:
        return None
    return trees[parts[0]].joinpath(*parts[1:])


def resolve_links(root: Path, trees: dict[str, Path]) -> int:
    """Replace links that point into an unpacked partition (Android points
    /vendor/firmware/wlan/WCNSS_qcom_cfg.ini at /odm/vendor/etc/wifi/...) or
    to a file under root by a copy of that file. Others are left as they are."""
    n = 0
    for link in sorted(p for p in root.rglob("*") if p.is_symlink()):
        target = os.readlink(link)
        if target.startswith("/"):
            src = tree_path(trees, target)
        else:
            src = Path(os.path.normpath(link.parent / target))
            if not src.is_relative_to(root):
                src = None
        if src is None or src.is_symlink() or not src.is_file():
            continue
        link.unlink()
        shutil.copy2(src, link)
        n += 1
    return n


def take_fw_dirs(trees: dict[str, Path], fw: Path) -> list[str]:
    """Copy the firmware folders that live in the unpacked partitions to
    fw/<name> and write fw/search-order.txt with every folder in search order."""
    fw.mkdir(parents=True, exist_ok=True)
    order = []
    for d in ueventd_fw_dirs(trees):
        if d in FW_KEPT:
            order.append(FW_KEPT[d])
            continue
        src = tree_path(trees, d)
        name = d.strip("/").replace("/", "_")
        if src is None or not src.is_dir() or not FW_NAME.fullmatch(name) or name in FW_KEPT.values():
            continue
        shutil.copytree(src, fw / name, symlinks=True)
        resolve_links(fw / name, trees)
        order.append(name)
    (fw / "search-order.txt").write_text("\n".join(order) + "\n")
    return order


def ikconfig(image: bytes) -> str | None:
    """The kernel's own .config, when it was built with CONFIG_IKCONFIG."""
    import gzip
    start = image.find(b"IKCFG_ST")
    if start < 0:
        return None
    end = image.find(b"IKCFG_ED", start)
    blob = image[start + 8:end if end > 0 else None]
    try:
        return gzip.decompress(blob).decode("utf-8", "replace")
    except (OSError, EOFError):
        return None


def version_string(path: Path) -> str:
    """First QC_IMAGE_VERSION_STRING in a firmware image, or '-'."""
    tail = b""
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            m = VERSION_RE.search(tail + chunk)
            if m:
                return m.group(1).decode("ascii")
            tail = chunk[-160:]
    return "-"


def ota_metadata(zf: zipfile.ZipFile, zip_name: str) -> dict[str, str]:
    try:
        meta = zf.read("META-INF/com/android/metadata").decode()
    except KeyError:
        raise ExtractError("no META-INF/com/android/metadata; not an OTA package")
    kv = dict(l.split("=", 1) for l in meta.splitlines() if "=" in l)
    if kv.get("pre-build"):
        raise ExtractError("this is an incremental update; use the full LineageOS build")
    # LineageOS keeps OnePlus's own fingerprint in post-build and OnePlus's
    # own device names in pre-device (OP5D0DL1,OP5D55L1 for dodge in
    # lineage-24.0-20261208), so the device is checked against those.
    devices = set(kv.get("pre-device", "").split(","))
    if not kv.get("pre-device") and "-dodge-" in zip_name:
        devices = {"dodge"}  # metadata without pre-device: go by the official file name
    if not devices & DODGE_NAMES:
        raise ExtractError(f"build is for {kv.get('pre-device') or 'an unknown device'}, not the OnePlus 13 (dodge)")
    return kv


def run(zip_path: Path, out: Path, modem_files: bool, os_images: bool = False,
        system_apex: tuple[str, ...] = ()) -> None:
    if out.exists() and any(out.iterdir()):
        raise ExtractError(f"{out} is not empty; pick a new folder")
    out.mkdir(parents=True, exist_ok=True)
    images = out / "images"
    images.mkdir()
    with zipfile.ZipFile(zip_path) as zf:
        meta = ota_metadata(zf, zip_path.name)
        fingerprint = meta.get("post-build", "unknown")
        ota_type = meta.get("ota-type", "unknown")
        info = zf.getinfo("payload.bin")
        if info.compress_type != zipfile.ZIP_STORED:
            raise ExtractError("payload.bin is compressed inside the ZIP; not an OTA package")
        with zf.open(info) as fh:
            payload = Payload(fh)
            missing = [p for p in ("boot", "vendor_boot") if p not in payload.partitions]
            if missing:
                raise ExtractError(f"payload has no {', '.join(missing)}")
            with open(out / "firmware-reference.txt", "w") as ref:
                ref.write(f"# Low-level firmware in {zip_path.name}.\n")
                ref.write(f"# post-build {fingerprint}\n")
                ref.write("# Listed for a read-only comparison; this project never writes these partitions.\n")
                ref.write("# name size sha256 version\n")
                for name in sorted(payload.partitions):
                    if name in OS_PARTITIONS:
                        continue
                    p = payload.partitions[name]
                    version = "-"
                    if name in VERSION_PARTITIONS:
                        with tempfile.TemporaryDirectory(dir=out) as vtmp:
                            payload.extract(name, Path(vtmp) / "fw.img")
                            version = version_string(Path(vtmp) / "fw.img")
                    ref.write(f"{name} {p['size']} {(p['sha256'] or b'').hex() or '-'} {version}\n")
            with open(out / "super-layout.txt", "w") as lay:
                lay.write("# Groups in super: name, size limit, bytes used by this build, partitions\n")
                for g in payload.groups:
                    used = sum(payload.partitions.get(n, {}).get("size", 0) for n in g["partitions"])
                    lay.write(f"{g['name']} {g['size']} {used} {','.join(g['partitions'])}\n")
                    print(f"[+] super group {g['name']}: limit {g['size']}, used {used} "
                          f"({', '.join(g['partitions'])})")
            wanted = [p for p in WANTED if p in payload.partitions]
            if os_images:
                wanted += [p for p in INSTALLER_EXTRA if p in payload.partitions and p not in wanted]
            if modem_files:
                wanted += [p for p in ("modem", "bluetooth") if p in payload.partitions]
            for name in wanted:
                payload.extract(name, images / f"{name}.img")
                print(f"[+] {name}: {payload.partitions[name]['size']} bytes")
            if system_apex and "system" in payload.partitions:
                dest = out / "system-apex"
                dest.mkdir(parents=True, exist_ok=True)
                with tempfile.TemporaryDirectory(dir=out) as stmp:
                    payload.extract("system", Path(stmp) / "system.img")
                    unpack_fs(Path(stmp) / "system.img", Path(stmp) / "tree")
                    (Path(stmp) / "system.img").unlink()
                    tree = Path(stmp) / "tree"
                    apexdir = tree / "system/apex" if (tree / "system/apex").is_dir() else tree / "apex"
                    names = sorted(p.name for p in apexdir.iterdir()) if apexdir.is_dir() else []
                    (out / "system-apex-list.txt").write_text("\n".join(names) + "\n")
                    for want in system_apex:
                        hits = [p for p in apexdir.glob(f"{want}*") if p.suffix in (".apex", ".capex")] if names else []
                        if not hits:
                            raise ExtractError(f"no {want} APEX in the system image")
                        for h in hits:
                            shutil.copy2(h, dest / h.name)
                            print(f"[+] system APEX {h.name}: {h.stat().st_size} bytes")

    image = livepatch.decompress_kernel(livepatch.boot_kernel((images / "boot.img").read_bytes()))
    release = livepatch.kernel_release(image)
    (out / "kernel-release").write_text(release + "\n")
    config = ikconfig(image)
    if config:
        (out / "kernel.config").write_text(config)
        print("[+] kernel.config (from the kernel's built-in config)")

    n = first_stage_modules((images / "vendor_boot.img").read_bytes(), out / "modules/vendor_boot")
    print(f"[+] vendor_boot first-stage modules: {n}")
    with tempfile.TemporaryDirectory(dir=out) as tmp:
        for part in ("vendor_dlkm", "system_dlkm"):
            if (images / f"{part}.img").exists():
                unpack_fs(images / f"{part}.img", Path(tmp) / part)
                print(f"[+] {part} modules: {copy_modules(Path(tmp) / part, out / 'modules' / part)}")
        if (images / "vendor.img").exists():
            unpack_fs(images / "vendor.img", Path(tmp) / "vendor")
            props = read_props(Path(tmp) / "vendor/build.prop", VENDOR_PROP_KEYS)
            (out / "vendor-props.txt").write_text("\n".join(props) + "\n")
            hals = vintf_hals(Path(tmp) / "vendor")
            (out / "vendor-hals.txt").write_text("\n".join(hals) + "\n")
            print(f"[+] vendor props: {', '.join(props) or 'none found'}")
            print(f"[+] vendor VINTF HALs: {len(hals)}")
        trees = {"vendor": Path(tmp) / "vendor"} if (Path(tmp) / "vendor").is_dir() else {}
        if (images / "odm.img").exists():
            unpack_fs(images / "odm.img", Path(tmp) / "odm")
            trees["odm"] = Path(tmp) / "odm"
        if "vendor" in trees and (trees["vendor"] / "firmware").is_dir():
            shutil.copytree(trees["vendor"] / "firmware", out / "firmware/vendor_firmware", symlinks=True)
            n = resolve_links(out / "firmware/vendor_firmware", trees)
            print(f"[+] vendor /firmware copied ({n} links into vendor or odm taken as files)")
        if trees:
            order = take_fw_dirs(trees, out / "firmware")
            print(f"[+] firmware search order (ueventd): {' '.join(order)}")
        if modem_files and (images / "modem.img").exists():
            if not shutil.which("mcopy"):
                raise ExtractError("--modem-files needs mtools (mcopy)")
            dest = out / "firmware/vendor_firmware_mnt_image"
            dest.mkdir(parents=True)
            subprocess.run(["mcopy", "-s", "-n", "-i", str(images / "modem.img"), "::/image/", str(dest)],
                           check=True)
            print("[+] modem partition files copied (for the live system in RAM only)")
        if modem_files and (images / "bluetooth.img").exists():
            dest = out / "firmware/vendor_bt_firmware"
            dest.mkdir(parents=True)
            subprocess.run(["mcopy", "-s", "-n", "-i", str(images / "bluetooth.img"), "::/image/", str(dest)],
                           check=True)
            print("[+] bluetooth partition files copied (for the live system in RAM only)")
    for name in ("vendor_dlkm", "system_dlkm", "vendor", "odm", "modem", "bluetooth"):
        if os_images and name not in ("modem", "bluetooth"):
            continue
        (images / f"{name}.img").unlink(missing_ok=True)

    (out / "MANIFEST.txt").write_text(
        f"source=lineageos\nzip={zip_path.name}\ndevice={meta.get('pre-device', '')}\n"
        f"build={fingerprint}\nota_type={ota_type}\n"
        f"kernel_release={release}\n")
    sums = []
    for p in sorted(out.rglob("*")):
        if p.is_file() and not p.is_symlink() and p.name != "SHA256SUMS":
            sums.append(f"{hashlib.sha256(p.read_bytes()).hexdigest()}  {p.relative_to(out)}")
    (out / "SHA256SUMS").write_text("\n".join(sums) + "\n")
    print(f"[+] {out}: {zip_path.name}, kernel {release}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("zip", type=Path, help="official LineageOS build for dodge (full ZIP)")
    ap.add_argument("out", type=Path)
    ap.add_argument("--os-images", action="store_true",
                    help="also keep odm, vbmeta, vendor, vendor_dlkm and system_dlkm as images (installer package, GSI check)")
    ap.add_argument("--system-apex", action="append", default=[], metavar="NAME",
                    help="copy this APEX (e.g. com.android.tethering) from the system image to OUT/system-apex")
    ap.add_argument("--modem-files", action="store_true",
                    help="also unpack the modem partition's files for the live system (RAM only)")
    args = ap.parse_args(argv)
    try:
        run(args.zip, args.out, args.modem_files, args.os_images, tuple(args.system_apex))
    except (ExtractError, livepatch.PatchError, OSError, KeyError, subprocess.CalledProcessError) as exc:
        print(f"[!] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
