#!/usr/bin/env python3
"""Write a repo local manifest that leaves projects out of a tree.

Reads the merged manifest (the output of `repo manifest`) and trim.txt, and
prints <remove-project> lines for every project whose path matches a prefix
in trim.txt and none in --keep. Projects the hybris-patches change are never
left out. Prints a summary to stderr."""
from __future__ import annotations

import argparse
import sys
import xml.etree.ElementTree as ET
from pathlib import Path
from xml.sax.saxutils import quoteattr


def prefixes(path: Path) -> list[str]:
    out = []
    for line in path.read_text().splitlines():
        line = line.split("#", 1)[0].strip().strip("/")
        if line:
            out.append(line)
    return out


def matches(path: str, prefs: list[str]) -> bool:
    return any(path == p or path.startswith(p + "/") for p in prefs)


def plan(manifest: str, trim: list[str], keep: list[str], patched: list[str]) -> tuple[list[str], list[str]]:
    """Return (names to remove, paths kept although trim.txt lists them)."""
    root = ET.fromstring(manifest)
    remove: dict[str, list[str]] = {}
    kept: list[str] = []
    paths_by_name: dict[str, list[str]] = {}
    for p in root.iter("project"):
        name = p.get("name", "")
        path = p.get("path") or name
        paths_by_name.setdefault(name, []).append(path)
    for name, paths in paths_by_name.items():
        # remove-project works by name, so every checkout of that name goes.
        if all(matches(x, trim) for x in paths):
            if any(matches(x, keep) or matches(x, patched) or any(q.startswith(x + "/") for q in patched)
                   for x in paths):
                kept.extend(paths)
            else:
                remove[name] = paths
    return sorted(remove), sorted(kept)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("manifest", type=Path, help="output of `repo manifest`")
    ap.add_argument("trim", type=Path)
    ap.add_argument("--keep", default="", help="space-separated path prefixes to keep")
    ap.add_argument("--patched", default="", help="space-separated project paths the hybris-patches change")
    args = ap.parse_args()
    names, kept = plan(args.manifest.read_text(), prefixes(args.trim), args.keep.split(), args.patched.split())
    print('<?xml version="1.0" encoding="UTF-8"?>')
    print("<manifest>")
    for n in names:
        print(f"  <remove-project name={quoteattr(n)} />")
    print("</manifest>")
    print(f"[*] trim: {len(names)} projects left out, {len(kept)} kept on request: {' '.join(kept)}",
          file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
