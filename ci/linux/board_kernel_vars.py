#!/usr/bin/env python3
"""Read the kernel build settings from LineageOS's dodge BoardConfig files.

Prints one value per line for the variable asked for, the way LineageOS's
make files see it after BoardConfigCommon.mk and the device BoardConfig.mk:
TARGET_KERNEL_CONFIG, TARGET_KERNEL_EXT_MODULES or
TARGET_KERNEL_ADDITIONAL_FLAGS. Only plain `:=`, `=` and `+=` assignments
are understood; a value with `$(` in it is refused so nothing is guessed.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

ASSIGN_RE = re.compile(r"^([A-Z0-9_]+)\s*(:=|\+=|\?=|=)\s*(.*)$")
WANTED = ("TARGET_KERNEL_CONFIG", "TARGET_KERNEL_EXT_MODULES", "TARGET_KERNEL_ADDITIONAL_FLAGS")


def logical_lines(text: str) -> list[str]:
    lines: list[str] = []
    current = ""
    for raw in text.splitlines():
        line = raw.split("#", 1)[0].rstrip() if not raw.lstrip().startswith("#") else ""
        if line.endswith("\\"):
            current += line[:-1] + " "
            continue
        current += line
        if current.strip():
            lines.append(current.strip())
        current = ""
    if current.strip():
        lines.append(current.strip())
    return lines


def read_vars(files: list[Path]) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for path in files:
        for line in logical_lines(path.read_text(encoding="utf-8")):
            match = ASSIGN_RE.match(line)
            if not match or match.group(1) not in WANTED:
                continue
            name, op, value = match.groups()
            if "$(" in value:
                raise SystemExit(f"[!] {path.name}: {name} uses a make expression; update board_kernel_vars.py")
            words = value.split()
            if op == "+=":
                values.setdefault(name, []).extend(words)
            elif op == "?=":
                values.setdefault(name, words)
            else:
                values[name] = words
    return values


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("variable", choices=WANTED)
    parser.add_argument("boardconfig", nargs="+", type=Path, help="BoardConfigCommon.mk, then the device BoardConfig.mk")
    args = parser.parse_args()
    words = read_vars(args.boardconfig).get(args.variable, [])
    if not words:
        print(f"[!] {args.variable} is empty in the given files", file=sys.stderr)
        return 1
    print("\n".join(words))
    return 0


if __name__ == "__main__":
    sys.exit(main())
