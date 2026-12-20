#!/usr/bin/env bash
# eidolon-rename: keep (tools/eidolon-rename.py leaves this file alone)
# The old name of eidolon-phone-makepkg.sh, kept while the op13 -> eidolon rename settles.
echo "[*] op13-phone-makepkg.sh is now eidolon-phone-makepkg.sh" >&2
exec bash "$(dirname "${BASH_SOURCE[0]}")/eidolon-phone-makepkg.sh" "$@"
