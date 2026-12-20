#!/usr/bin/env bash
# eidolon-rename: keep (tools/eidolon-rename.py leaves this file alone)
# The old name of eidolon-test.sh, kept while the op13 -> eidolon rename settles.
echo "[*] op13-test.sh is now eidolon-test.sh" >&2
exec bash "$(dirname "${BASH_SOURCE[0]}")/eidolon-test.sh" "$@"
