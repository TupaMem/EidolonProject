#!/usr/bin/env python3
"""Fail if any assignment in a Kconfig fragment is missing from a final .config.

Kconfig silently drops options whose dependencies are not met, so a fragment
being merged says nothing about the resulting kernel. This compares the two.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

SET_RE = re.compile(r"^(CONFIG_[A-Za-z0-9_]+)=(.*)$")
UNSET_RE = re.compile(r"^# (CONFIG_[A-Za-z0-9_]+) is not set$")


def parse(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        match = SET_RE.match(line)
        if match:
            values[match.group(1)] = match.group(2)
            continue
        match = UNSET_RE.match(line)
        if match:
            values[match.group(1)] = "n"
    return values


def missing(fragment: dict[str, str], final: dict[str, str]) -> list[str]:
    problems = []
    for name, wanted in sorted(fragment.items()):
        actual = final.get(name, "n")
        if actual != wanted:
            problems.append(f"{name}: wanted {wanted}, final .config has {actual}")
    return problems


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--fragment", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path, help="final .config")
    args = parser.parse_args(argv)

    fragment = parse(args.fragment.read_text(encoding="utf-8"))
    if not fragment:
        print(f"[!] No assignments found in {args.fragment}", file=sys.stderr)
        return 2
    problems = missing(fragment, parse(args.config.read_text(encoding="utf-8")))
    for problem in problems:
        print(f"[!] {problem}", file=sys.stderr)
    if problems:
        return 1
    print(f"[+] All {len(fragment)} fragment options are present in {args.config}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
