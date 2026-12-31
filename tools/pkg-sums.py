#!/usr/bin/env python3
"""Checksums of the local sources in our PKGBUILDs, so that a package is built from the files it names.

    python3 tools/pkg-sums.py            write them (a downloaded source keeps the checksum it has)
    python3 tools/pkg-sums.py --check    say which are out of date, and fail if any is
"""
import hashlib
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAMES = ("eidolon-android", "eidolon-android-window", "eidolon-bluetooth", "eidolon-calls", "eidolon-lp", "eidolon-mobile-config-firefox", "eidolon-modemmanager", "eidolon-rmnet", "eidolon-sensors", "eidolon-update")


def want(pkg: Path) -> str:
    text = pkg.read_text()
    files = re.search(r"^source=\((.*?)\)", text, re.M | re.S).group(1).split()
    old = re.search(r"^sha256sums=\((.*?)\)", text, re.M | re.S).group(1).replace("'", "").split()
    sums = [old[i] if "://" in f else hashlib.sha256((pkg.parent / f).read_bytes()).hexdigest()
            for i, f in enumerate(files)]
    new = "sha256sums=(" + "\n            ".join(f"'{s}'" for s in sums) + ")"
    return re.sub(r"^sha256sums=\(.*?\)", new, text, count=1, flags=re.M | re.S)


def main() -> int:
    stale = 0
    for name in NAMES:
        pkg = ROOT / "packages" / name / "PKGBUILD"
        new = want(pkg)
        if new == pkg.read_text():
            continue
        if "--check" in sys.argv[1:]:
            print(f"packages/{name}/PKGBUILD: checksums out of date (python3 tools/pkg-sums.py)", file=sys.stderr)
            stale = 1
        else:
            pkg.write_text(new)
            print(f"packages/{name}/PKGBUILD")
    return stale


if __name__ == "__main__":
    sys.exit(main())
