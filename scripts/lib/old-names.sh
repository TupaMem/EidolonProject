# shellcheck shell=bash
# eidolon-rename: keep (tools/eidolon-rename.py leaves this file alone)
#
# Transition from the op13 names to eidolon (2026-12-20). Sourced by the PC
# scripts. Remove once nobody uses the old names.
#
# - OP13_* settings still work: each one sets the EIDOLON_* of the same name
#   unless that is set already.
# - The old work folder ./op13-live-work and cache ~/.cache/op13 are used
#   when the new ones do not exist yet (nothing is moved or copied).

for _old in $(compgen -v OP13_); do
    _new="EIDOLON_${_old#OP13_}"
    if [ -z "${!_new+x}" ]; then
        export "$_new=${!_old}"
    fi
done
unset _old _new

if [ -z "${EIDOLON_WORK:-}" ] && [ ! -e ./eidolon-live-work ] && [ -d ./op13-live-work ]; then
    export EIDOLON_WORK=./op13-live-work
fi
_cache="${XDG_CACHE_HOME:-$HOME/.cache}"
if [ ! -e "$_cache/eidolon" ] && [ -d "$_cache/op13" ]; then
    ln -s op13 "$_cache/eidolon" 2>/dev/null || true
fi
unset _cache

# old_name NAME: NAME as it was before the rename (eidolon -> op13), for
# telling an artifact of an older CI run apart from a missing one.
old_name() { printf '%s' "${1//eidolon/op13}"; }
