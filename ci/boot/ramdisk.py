#!/usr/bin/env python3
"""newc cpio helpers for the full-OS boot images.

  ramdisk.py swap-modules IN OUT MODULES_DIR
      Copy the cpio archive IN (uncompressed) to OUT, replacing every
      lib/modules/*.ko with the rebuilt module of the same file name found
      under MODULES_DIR. Every other entry (modules.load, modules.dep,
      first_stage_ramdisk/, ...) is kept byte for byte with its mode.
      Fails if a module in IN has no rebuilt counterpart.

  ramdisk.py has-modules IN
      Exit 0 if IN holds lib/modules/*.ko, 1 if not.

  ramdisk.py pack OUT SPEC
      Write a new archive from SPEC lines "dir PATH MODE",
      "file PATH SOURCE MODE" or "link PATH TARGET". Owners are root.
"""

from __future__ import annotations

import sys
from pathlib import Path


def _align(n: int, a: int = 4) -> int:
    return (n + a - 1) // a * a


def read(data: bytes) -> list[dict]:
    entries = []
    pos = 0
    while True:
        if data[pos:pos + 6] not in (b"070701", b"070702"):
            raise ValueError(f"not a newc cpio archive at offset {pos}")
        f = [int(data[pos + 6 + 8 * i:pos + 14 + 8 * i], 16) for i in range(13)]
        namesize, size = f[11], f[6]
        name = data[pos + 110:pos + 110 + namesize - 1].decode()
        pos = _align(pos + 110 + namesize)
        body = data[pos:pos + size]
        pos = _align(pos + size)
        if name == "TRAILER!!!":
            return entries
        entries.append({"name": name, "mode": f[1], "uid": f[2], "gid": f[3], "mtime": f[5],
                        "devmajor": f[7], "devminor": f[8], "rdevmajor": f[9], "rdevminor": f[10],
                        "data": body})


def write(entries: list[dict]) -> bytes:
    out = bytearray()
    for ino, e in enumerate(entries + [{"name": "TRAILER!!!", "mode": 0, "data": b""}], start=1):
        nb = e["name"].encode() + b"\0"
        mode = e["mode"]
        fields = (ino, mode, e.get("uid", 0), e.get("gid", 0), 2 if mode & 0o170000 == 0o040000 else 1,
                  e.get("mtime", 0), len(e["data"]), e.get("devmajor", 0), e.get("devminor", 0),
                  e.get("rdevmajor", 0), e.get("rdevminor", 0), len(nb), 0)
        out += ("070701" + "".join(f"{v:08X}" for v in fields)).encode() + nb
        out += b"\0" * (_align(len(out)) - len(out))
        out += e["data"]
        out += b"\0" * (_align(len(out)) - len(out))
    return bytes(out)


def is_module(e: dict) -> bool:
    name = e["name"].lstrip("./")
    return name.startswith("lib/modules/") and name.endswith(".ko") and e["mode"] & 0o170000 == 0o100000


def swap_modules(src: Path, dst: Path, modules_dir: Path) -> int:
    rebuilt: dict[str, Path] = {}
    for p in modules_dir.rglob("*.ko"):
        if p.name in rebuilt:
            raise ValueError(f"{p.name} is built twice under {modules_dir}")
        rebuilt[p.name] = p
    entries = read(src.read_bytes())
    swapped, missing = 0, []
    for e in entries:
        name = e["name"].lstrip("./")
        if is_module(e):
            new = rebuilt.get(Path(name).name)
            if new is None:
                missing.append(Path(name).name)
                continue
            e["data"] = new.read_bytes()
            swapped += 1
    if missing:
        raise ValueError(f"{len(missing)} modules have no rebuilt version: {', '.join(sorted(missing)[:10])}")
    dst.write_bytes(write(entries))
    return swapped


def pack(dst: Path, spec: Path) -> int:
    entries = []
    for line in spec.read_text().splitlines():
        parts = line.split()
        if not parts or parts[0].startswith("#"):
            continue
        kind, path = parts[0], parts[1].lstrip("/")
        if kind == "dir" and len(parts) == 3:
            entries.append({"name": path, "mode": 0o040000 | int(parts[2], 8), "data": b""})
        elif kind == "file" and len(parts) == 4:
            entries.append({"name": path, "mode": 0o100000 | int(parts[3], 8), "data": Path(parts[2]).read_bytes()})
        elif kind == "link" and len(parts) == 3:
            entries.append({"name": path, "mode": 0o120777, "data": parts[2].encode()})
        else:
            raise ValueError(f"bad spec line: {line}")
    dst.write_bytes(write(entries))
    return len(entries)


def main(argv: list[str]) -> int:
    try:
        if len(argv) == 4 and argv[0] == "swap-modules":
            n = swap_modules(Path(argv[1]), Path(argv[2]), Path(argv[3]))
            print(f"[+] {n} modules replaced")
        elif len(argv) == 2 and argv[0] == "has-modules":
            try:
                entries = read(Path(argv[1]).read_bytes())
            except ValueError:
                return 1    # not a cpio archive, so no modules to swap
            return 0 if any(is_module(e) for e in entries) else 1
        elif len(argv) == 3 and argv[0] == "pack":
            print(f"[+] {pack(Path(argv[1]), Path(argv[2]))} entries")
        else:
            print(__doc__, file=sys.stderr)
            return 2
    except (ValueError, OSError) as exc:
        print(f"[!] {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
