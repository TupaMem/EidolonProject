#!/usr/bin/env python3
"""Name the left-out projects a failed build asked for.

Reads a build log, the merged manifest and the trim manifest (remove-project
lines). Every error line is searched for file paths; a path inside the
checkout path of a left-out project names that project. Prints the project
names, one per line (nothing when the failure is something else)."""
from __future__ import annotations

import argparse
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

PATH_RE = re.compile(r"[A-Za-z0-9_.+-]+(?:/[A-Za-z0-9_.+@-]+)+")
ERROR_HINTS = ("error", "does not exist", "no such file", "failed to open", "not found")


def removed_paths(merged: str, trim: str) -> dict[str, str]:
    """Checkout path -> project name, for the projects the trim manifest removes."""
    names = {e.get("name") for e in ET.fromstring(trim).iter("remove-project")}
    out: dict[str, str] = {}
    for p in ET.fromstring(merged).iter("project"):
        if p.get("name") in names:
            out[p.get("path") or p.get("name")] = p.get("name")
    return out


def asked_for(log: str, removed: dict[str, str], top: str = "") -> list[str]:
    found: list[str] = []
    for line in log.splitlines():
        low = line.lower()
        if not any(h in low for h in ERROR_HINTS):
            continue
        if top:
            line = line.replace(top.rstrip("/") + "/", "")
        for tok in PATH_RE.findall(line):
            tok = tok.lstrip("./")
            for path, name in removed.items():
                if (tok == path or tok.startswith(path + "/")) and name not in found:
                    found.append(name)
    return found


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("log", type=Path)
    ap.add_argument("merged", type=Path)
    ap.add_argument("trim", type=Path)
    ap.add_argument("--top", default="", help="the tree's absolute path, stripped from log paths")
    args = ap.parse_args()
    removed = removed_paths(args.merged.read_text(), args.trim.read_text())
    for name in asked_for(args.log.read_text(errors="replace"), removed, args.top):
        print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
