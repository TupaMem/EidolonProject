#!/usr/bin/env python3
"""Check a rebuilt libhwc2_compat_layer.so against the GSI it will replace
its library in.

The new library must load in the GSI's system: every library it names is in
the system (or an APEX in it), and every symbol it imports is defined by
those libraries, versioned or not. It must still export everything the GSI's
own copy exports (libhybris on the Linux side calls those), plus the two new
calls. Differences from the GSI's copy are listed."""
from __future__ import annotations

import argparse
import importlib.util
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
_spec = importlib.util.spec_from_file_location("inspect_gsi", HERE.parent / "inspect_gsi.py")
gsi = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(gsi)

NEW_CALLS = ("hwc2_compat_display_get_configs", "hwc2_compat_display_set_active_config")
LIB = "libhwc2_compat_layer.so"


def closure(needed: list[str], index: dict[str, Path], info) -> tuple[set[str], list[str]]:
    """Symbols defined along the DT_NEEDED graph (breadth-first, plus libc/libm/libdl), missing libraries."""
    defined: set[str] = set()
    missing: list[str] = []
    seen: set[str] = set()
    queue = list(needed) + [n for n in ("libc.so", "libm.so", "libdl.so") if n in index]
    while queue:
        name = queue.pop(0)
        if name in seen:
            continue
        seen.add(name)
        path = index.get(name)
        if path is None:
            missing.append(name)
            continue
        n2, _, d2 = info(path)
        defined |= d2
        queue.extend(n2)
    return defined, missing


def exports(defined: set[str]) -> set[str]:
    return {d for d in defined if "@" not in d}


def compare(new: Path, sysdir: Path, apex_dirs: list[Path]) -> tuple[list[str], bool]:
    dirs = [sysdir / "lib64"] + apex_dirs
    index = gsi.library_index([d for d in dirs if d.is_dir()])
    cache: dict[Path, tuple] = {}

    def info(p: Path):
        if p not in cache:
            cache[p] = gsi.elf_info(p)
        return cache[p]

    lines: list[str] = []
    ok = True
    n_needed, n_undef, n_def = info(new)
    defined, missing = closure(n_needed, index, info)
    for name in missing:
        ok = False
        lines.append(f"FAIL library {name} is not in the GSI")
    unresolved = sorted(s for s in n_undef if not gsi.satisfied(s, defined))
    if missing:
        lines.append("note symbol check skipped for what the missing libraries would define")
    for s in unresolved[:60]:
        lines.append(f"FAIL symbol {s} is not defined by the libraries it names")
    if unresolved:
        ok = False
        lines.append(f"abi: {len(unresolved)} imported symbols unresolved"
                     + (" (first 60 listed)" if len(unresolved) > 60 else ""))
    else:
        lines.append(f"ok   all {len(n_undef)} imported symbols resolve in: {', '.join(n_needed)}")

    for call in NEW_CALLS:
        if call in exports(n_def):
            lines.append(f"ok   exports {call}")
        else:
            ok = False
            lines.append(f"FAIL does not export {call}")

    old = sysdir / "lib64" / LIB
    if old.is_file():
        o_needed, o_undef, o_def = info(old)
        gone = sorted(exports(o_def) - exports(n_def))
        for s in gone:
            lines.append(f"FAIL the GSI's copy exports {s}, the new one does not")
        ok = ok and not gone
        added = sorted(exports(n_def) - exports(o_def))
        lines.append(f"diff exports: {len(added)} added ({', '.join(added[:10])}), {len(gone)} removed")
        lines.append(f"diff needed: added {sorted(set(n_needed) - set(o_needed))}, "
                     f"removed {sorted(set(o_needed) - set(n_needed))}")
        lines.append(f"diff imports: {len(n_undef - o_undef)} new, {len(o_undef - n_undef)} no longer used")
        for s in sorted(n_undef - o_undef)[:30]:
            lines.append(f"     new import {s}")
    else:
        lines.append(f"note the GSI has no system/lib64/{LIB} to compare with")
    lines.append("verdict: " + ("the new library loads in this GSI" if ok
                                else "the new library does not fit this GSI"))
    return lines, ok


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("library", type=Path, help=f"the rebuilt {LIB}")
    ap.add_argument("system_img", type=Path, help="the GSI system image")
    ap.add_argument("--report", type=Path, required=True)
    args = ap.parse_args()
    if not args.library.is_file() or not args.system_img.is_file():
        print("[!] both files must exist", file=sys.stderr)
        return 2
    with tempfile.TemporaryDirectory() as temp:
        tree = Path(temp) / "system"
        gsi.unpack(args.system_img, tree, Path(temp))
        sysdir = tree / "system" if (tree / "system/build.prop").is_file() else tree
        apex_dirs = gsi.unpack_apexes(sysdir, Path(temp))
        lines, ok = compare(args.library, sysdir, apex_dirs)
    text = "\n".join([f"library: {args.library.name} ({args.library.stat().st_size} bytes)",
                      f"image: {args.system_img.name}"] + lines) + "\n"
    args.report.write_text(text)
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
