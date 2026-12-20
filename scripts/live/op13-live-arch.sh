#!/usr/bin/env bash
# eidolon-rename: keep (tools/eidolon-rename.py leaves this file alone)
# The old name of eidolon-live-arch.sh, kept while the op13 -> eidolon rename settles.
echo "[*] op13-live-arch.sh is now eidolon-live-arch.sh" >&2
exec bash "$(dirname "${BASH_SOURCE[0]}")/eidolon-live-arch.sh" "$@"
