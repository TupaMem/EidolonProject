#!/usr/bin/env python3
"""Check the rebuilt modules against the ones in the official LineageOS build.

For each module set LineageOS ships (vendor_boot first stage, vendor_dlkm,
system_dlkm, as scripts/lineage/lineage_extract.py lays them out), every
module named in it must have a rebuilt counterpart with the same file name,
and every rebuilt module must carry the rebuilt kernel's vermagic. Writes a
report and exits 1 when anything is missing or built for another kernel.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

SETS = ("vendor_boot", "vendor_dlkm", "system_dlkm")


def vermagic(ko: Path) -> str | None:
    data = ko.read_bytes()
    start = data.find(b"vermagic=")
    if start < 0:
        return None
    end = data.find(b"\0", start)
    return data[start + 9:end].decode("utf-8", "replace")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--lineage", type=Path, required=True, help="lineage_extract.py output folder")
    parser.add_argument("--modules", type=Path, required=True, help="rebuilt lib/modules/<release> folder")
    parser.add_argument("--release", required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()

    rebuilt: dict[str, Path] = {}
    duplicates: list[str] = []
    for ko in sorted(args.modules.rglob("*.ko")):
        if ko.name in rebuilt:
            duplicates.append(ko.name)
        rebuilt[ko.name] = ko
    wrong = []
    for name, ko in sorted(rebuilt.items()):
        magic = vermagic(ko)
        if magic is None or magic.split(" ", 1)[0] != args.release:
            wrong.append(f"{name}: {magic}")

    lines = [f"# Rebuilt kernel {args.release}: {len(rebuilt)} modules", ""]
    missing_total = 0
    wanted_all: set[str] = set()
    for name in SETS:
        folder = args.lineage / "modules" / name
        wanted = sorted(p.name for p in folder.glob("*.ko"))
        wanted_all.update(wanted)
        missing = [m for m in wanted if m not in rebuilt]
        missing_total += len(missing)
        lines.append(f"{name}: LineageOS ships {len(wanted)}, rebuilt {len(wanted) - len(missing)}, missing {len(missing)}")
        lines += [f"  missing {m}" for m in missing]
    extra = sorted(set(rebuilt) - wanted_all)
    lines.append(f"built but not shipped by LineageOS: {len(extra)}")
    lines += [f"  extra {m}" for m in extra]
    lines.append(f"wrong or missing vermagic: {len(wrong)}")
    lines += [f"  vermagic {w}" for w in wrong]
    lines.append(f"duplicate file names: {len(duplicates)}")
    lines += [f"  duplicate {d}" for d in duplicates]
    report = "\n".join(lines) + "\n"
    args.report.write_text(report, encoding="utf-8")
    print(report)
    return 1 if missing_total or wrong or duplicates else 0


if __name__ == "__main__":
    sys.exit(main())
