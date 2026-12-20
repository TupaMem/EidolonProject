#!/usr/bin/env python3
"""Rename the project's own names from op13 to eidolon, mechanically.

    python3 tools/eidolon-rename.py [--check] [--repo OWNER/NEW_NAME]

Run it from anywhere inside the repository. It rewrites every tracked text
file and renames every tracked path by the table below, with `git mv` so
history follows the files. It is idempotent: a second run changes nothing,
so it can be run again after other branches add new op13 names (rebase or
merge first, then run it, then commit).

--check     change nothing; list what would change and exit 1 if anything would.
--repo X    also replace the GitHub repository name (only after the repository
            itself has been renamed on GitHub; GitHub redirects the old URL).

The device keeps its own name: "OnePlus 13", "dodge", "oneplus", "oplus" and
"sm8750" are facts about the phone and are not touched.
"""
import argparse
import hashlib
import os
import re
import subprocess
import sys

OLD_REPO = "TupaMem/oneplus13-headless-linux-sm8750"

# Names that must stay as they are, with the reason.
KEEP = [
    "replaces=('op13-",   # PKGBUILD: the renamed package replaces the old one
    "conflicts=('op13-",
    "op13runner",   # the user on the PC that the self-hosted runner is registered as
    "op13-aosp",    # that runner's label (halium-gsi-build.yml runs-on)
    "OP13LIVE",     # 16-byte magics inside images (stage 1 payload slot); format, not a name
    "op13-unique",  # folders on the PC that already hold the phone's unique
    "op13-backup",  # partitions (EFS, backups): the docs must keep finding them
]

# Old -> new, applied in order to text and to path components.
TABLE = [
    ("OP13_", "EIDOLON_"),   # environment variables
    ("Op13", "Eidolon"),     # class names
    ("OP13", "EIDOLON"),     # remaining upper case
    ("op13", "eidolon"),     # commands, packages, units, paths, C/Python names
]

SELF = "tools/eidolon-rename.py"
# A file with this marker in its first lines keeps its name and text: the
# transition shims that map the old names to the new ones.
MARKER = b"eidolon-rename: keep"
SKIP_SUFFIX = (".zip", ".png", ".gif", ".img", ".gz", ".xz", ".bin")


def rename(s):
    held = {}
    for i, k in enumerate(KEEP):
        tok = "\0KEEP%d\0" % i
        held[tok] = k
        s = s.replace(k, tok)
    for old, new in TABLE:
        s = s.replace(old, new)
    for tok, k in held.items():
        s = s.replace(tok, k)
    return s


def git(*args, root):
    return subprocess.run(["git", "-C", root, *args], check=True,
                          capture_output=True, text=True).stdout


def fix_pkgbuild_sums(root, check):
    """Renaming changes local source files, so their sha256sums change too."""
    out = []
    for pk in sorted(os.listdir(os.path.join(root, "packages"))):
        pb = os.path.join(root, "packages", pk, "PKGBUILD")
        if not os.path.isfile(pb):
            continue
        r = subprocess.run(
            ["bash", "-c", 'source ./PKGBUILD >/dev/null 2>&1; '
             'for i in "${!source[@]}"; do printf "%s\\t%s\\n" "${source[$i]}" "${sha256sums[$i]:-}"; done'],
            cwd=os.path.dirname(pb), capture_output=True, text=True, check=True)
        text = new = open(pb, encoding="utf-8").read()
        for line in r.stdout.splitlines():
            src, _, old = line.partition("\t")
            name = src.split("::", 1)[0] if "::" in src else src
            if "://" in src or old in ("", "SKIP"):
                continue
            f = os.path.join(os.path.dirname(pb), name)
            if not os.path.isfile(f):
                continue
            h = hashlib.sha256(open(f, "rb").read()).hexdigest()
            if h != old:
                new = new.replace(old, h)
        if new != text:
            out.append("sums packages/%s/PKGBUILD" % pk)
            if not check:
                with open(pb, "w", encoding="utf-8", newline="") as fh:
                    fh.write(new)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--repo")
    a = ap.parse_args()
    root = git("rev-parse", "--show-toplevel", root=os.getcwd()).strip()
    files = [f for f in git("ls-files", "-z", root=root).split("\0") if f]
    changed = []
    kept = set()
    for f in files:
        p = os.path.join(root, f)
        if os.path.isfile(p) and not os.path.islink(p):
            with open(p, "rb") as fh:
                if MARKER in b"".join(fh.readlines()[:5]):
                    kept.add(f)

    for f in files:
        if f in kept:
            continue
        if f == SELF or f.endswith(SKIP_SUFFIX):
            continue
        p = os.path.join(root, f)
        if os.path.islink(p) or not os.path.isfile(p):
            continue
        with open(p, "rb") as fh:
            raw = fh.read()
        if b"\0" in raw:
            continue
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            continue
        new = rename(text)
        if a.repo:
            new = new.replace(OLD_REPO, a.repo)
        if new != text:
            changed.append("edit " + f)
            if not a.check:
                with open(p, "w", encoding="utf-8", newline="") as fh:
                    fh.write(new)

    # Paths: deepest first so a directory is moved after its files.
    for f in sorted(files, key=lambda x: -x.count("/")):
        if f == SELF or f in kept:
            continue
        nf = rename(f)
        if nf == f:
            continue
        changed.append("move %s -> %s" % (f, nf))
        if not a.check:
            os.makedirs(os.path.join(root, os.path.dirname(nf)), exist_ok=True)
            git("mv", "-k", f, nf, root=root)
    if not a.check:
        # Remove directories the moves left empty.
        for d, subs, fs in sorted(os.walk(root), key=lambda t: -t[0].count(os.sep)):
            if ".git" in d.split(os.sep):
                continue
            if d != root and not os.listdir(d):
                os.rmdir(d)

    changed += fix_pkgbuild_sums(root, a.check)
    for c in changed:
        print(c)
    if a.check:
        sys.exit(1 if changed else 0)
    print("%d changes" % len(changed), file=sys.stderr)


if __name__ == "__main__":
    main()
