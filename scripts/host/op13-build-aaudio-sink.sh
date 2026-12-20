#!/usr/bin/env bash
# eidolon-rename: keep (tools/eidolon-rename.py leaves this file alone)
# The old name of eidolon-build-aaudio-sink.sh, kept while the op13 -> eidolon rename settles.
echo "[*] op13-build-aaudio-sink.sh is now eidolon-build-aaudio-sink.sh" >&2
exec bash "$(dirname "${BASH_SOURCE[0]}")/eidolon-build-aaudio-sink.sh" "$@"
