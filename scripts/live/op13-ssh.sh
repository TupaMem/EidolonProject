#!/usr/bin/env bash
# eidolon-rename: keep (tools/eidolon-rename.py leaves this file alone)
# The old name of eidolon-ssh.sh, kept while the op13 -> eidolon rename settles.
echo "[*] op13-ssh.sh is now eidolon-ssh.sh" >&2
exec bash "$(dirname "${BASH_SOURCE[0]}")/eidolon-ssh.sh" "$@"
