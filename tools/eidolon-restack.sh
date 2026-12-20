#!/usr/bin/env bash
# eidolon-rename: keep (tools/eidolon-rename.py leaves this file alone)
#
# Move this branch onto a newer base and make the generated rename commit
# again, so names that other branches added since are renamed too:
#
#   git fetch origin installer-ui
#   bash tools/eidolon-restack.sh origin/installer-ui
#
# The commits before the generated one are picked onto BASE, the rename is
# run again and committed with the old message, the commits after it are
# picked on top, and the branch is moved there. On a conflict it stops like
# git cherry-pick does; the old branch stays reachable as ORIG_HEAD_EIDOLON.
set -Eeuo pipefail
die() { echo "[!] $*" >&2; exit 1; }
if [ -z "${EIDOLON_RESTACK_COPY:-}" ]; then
    copy="$(mktemp)"; cp -- "$0" "$copy"
    EIDOLON_RESTACK_COPY=1 exec bash "$copy" "$@"
fi
base="${1:?usage: eidolon-restack.sh BASE}"
cd "$(git rev-parse --show-toplevel)"
[ -z "$(git status --porcelain)" ] || die "commit or stash your changes first"
branch="$(git symbolic-ref --short HEAD)"
old_base="$(git merge-base HEAD "$base")"
gen="$(git log --format=%H --grep='^Rename op13 to eidolon (generated' "$old_base..HEAD")"
[ -n "$gen" ] && [ "$(printf '%s\n' "$gen" | wc -l)" -eq 1 ] || die "need exactly one generated rename commit after $old_base"
mapfile -t before < <(git rev-list --reverse "$old_base..$gen^")
mapfile -t after < <(git rev-list --reverse "$gen..HEAD")
git update-ref refs/heads/ORIG_HEAD_EIDOLON HEAD
git checkout -q --detach "$base"
[ "${#before[@]}" -eq 0 ] || git cherry-pick "${before[@]}"
find . -name __pycache__ -prune -exec rm -rf {} +
python3 -I tools/eidolon-rename.py
git add -A
git commit -q -C "$gen"
[ "${#after[@]}" -eq 0 ] || git cherry-pick "${after[@]}"
python3 -I tools/eidolon-rename.py --check || die "names left after the rename (listed above)"
git checkout -q -B "$branch"
echo "[+] $branch is now on $base; the old one is ORIG_HEAD_EIDOLON"
