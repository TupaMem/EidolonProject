#!/usr/bin/env python3
"""Download an official LineageOS build for the OnePlus 13 (dodge) and check
its SHA-256 against the one LineageOS publishes.

    python3 scripts/lineage/fetch_lineage.py OUT_DIR [--file lineage-...-dodge-signed.zip]

Without --file it takes the newest build listed for dodge. It only downloads
from https://*.lineageos.org. Prints the path of the checked ZIP on the last
line. Nothing is sent to or read from a phone.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import sys
import urllib.parse
import urllib.request
from pathlib import Path

API = "https://download.lineageos.org/api/v2/devices/dodge/builds"
NAME_RE = re.compile(r"lineage-[0-9.]+-[0-9]{8}-[a-z]+-dodge-signed\.zip")


def _get(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "eidolon-build/1"})
    with urllib.request.urlopen(req, timeout=60) as r:
        return r.read()


def builds() -> list[dict]:
    data = json.loads(_get(API))
    if not isinstance(data, list):
        raise SystemExit(f"[!] unexpected answer from {API}: {type(data).__name__}")
    out = []
    for b in data:
        for f in b.get("files", []):
            name = f.get("filename", "")
            if NAME_RE.fullmatch(name):
                out.append({"filename": name, "url": f.get("url", ""), "sha256": f.get("sha256", ""),
                            "size": f.get("size"), "version": b.get("version"), "date": b.get("date")})
    if not out:
        keys = sorted(data[0].keys()) if data else []
        raise SystemExit(f"[!] no dodge builds found; first entry has keys {keys}")
    return sorted(out, key=lambda x: x["filename"].split("-")[2], reverse=True)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("out", type=Path)
    ap.add_argument("--file", help="exact build file name; newest when left out")
    args = ap.parse_args()
    if args.file and not NAME_RE.fullmatch(args.file):
        raise SystemExit("[!] --file must look like lineage-<ver>-<yyyymmdd>-nightly-dodge-signed.zip")
    found = builds()
    for b in found:
        print(f"    {b['filename']}  version={b['version']}")
    pick = next((b for b in found if b["filename"] == args.file), None) if args.file else found[0]
    if pick is None:
        raise SystemExit(f"[!] {args.file} is not in the current dodge build list")
    url = urllib.parse.urlsplit(pick["url"])
    if url.scheme != "https" or not (url.hostname or "").endswith(".lineageos.org"):
        raise SystemExit(f"[!] refusing download host {url.hostname!r}")
    if not re.fullmatch(r"[0-9a-f]{64}", pick["sha256"] or ""):
        raise SystemExit("[!] the build list gives no SHA-256 for this file")
    args.out.mkdir(parents=True, exist_ok=True)
    dest = args.out / pick["filename"]
    tmp = dest.with_suffix(".part")
    h = hashlib.sha256()
    req = urllib.request.Request(pick["url"], headers={"User-Agent": "eidolon-build/1"})
    with urllib.request.urlopen(req, timeout=120) as r, open(tmp, "wb") as f:
        for chunk in iter(lambda: r.read(1 << 20), b""):
            h.update(chunk)
            f.write(chunk)
    if h.hexdigest() != pick["sha256"]:
        tmp.unlink()
        raise SystemExit("[!] SHA-256 does not match the published one; deleted the download")
    tmp.rename(dest)
    (args.out / "lineage-build.env").write_text(
        f"LINEAGE_FILE={pick['filename']}\nLINEAGE_SHA256={pick['sha256']}\n"
        f"LINEAGE_VERSION={pick['version']}\nLINEAGE_URL={pick['url']}\n")
    print(f"[+] checked {dest.name} ({dest.stat().st_size} bytes)")
    print(dest)
    return 0


if __name__ == "__main__":
    sys.exit(main())
