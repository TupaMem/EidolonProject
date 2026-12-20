#!/bin/bash
# Runs inside the Arch root (see build_packages.sh): build the project's
# packages in /var/tmp/eidolon-build/<name> in dependency order, installing each
# one before the next is built, then remove what was added only for building.
set -euo pipefail
B="${EIDOLON_BUILD_DIR:-/var/tmp/eidolon-build}"
names=("$@")
local_pkg() { local n; for n in "${names[@]}"; do [ "$n" = "$1" ] && return 0; done; return 1; }

useradd -M -d "$B" -s /usr/bin/nologin eidolonbuild
chown -R eidolonbuild: "$B"
# makepkg assumes base-devel (make, gcc, fakeroot, patch, ...) is present.
had_base_devel=0
pacman -Q base-devel >/dev/null 2>&1 && had_base_devel=1
pacman -S --noconfirm --needed --asdeps base-devel

declare -A DEPS MAKEDEPS
for n in "${names[@]}"; do
    info="$(cd "$B/$n" && runuser -u eidolonbuild -- makepkg --printsrcinfo)"
    # Strip version constraints (">=252") from dependency names.
    DEPS[$n]="$(sed -n 's/^[[:space:]]*depends = \([^<>=]*\).*/\1/p' <<<"$info" | tr '\n' ' ')"
    MAKEDEPS[$n]="$(sed -n 's/^[[:space:]]*makedepends = \([^<>=]*\).*/\1/p' <<<"$info" | tr '\n' ' ')"
done

# Dependency order among our own packages.
order=()
declare -A done_
while [ "${#order[@]}" -lt "${#names[@]}" ]; do
    progress=0
    for n in "${names[@]}"; do
        [ -z "${done_[$n]:-}" ] || continue
        ready=1
        for d in ${DEPS[$n]} ${MAKEDEPS[$n]}; do
            if local_pkg "$d" && [ -z "${done_[$d]:-}" ]; then ready=0; fi
        done
        if [ "$ready" = 1 ]; then order+=("$n"); done_[$n]=1; progress=1; fi
    done
    [ "$progress" = 1 ] || { echo "[!] dependency cycle among: ${names[*]}" >&2; exit 1; }
done

build_only=()
for n in "${order[@]}"; do
    echo "[*] package $n"
    repo=()
    for d in ${DEPS[$n]}; do local_pkg "$d" || repo+=("$d"); done
    [ "${#repo[@]}" = 0 ] || pacman -S --noconfirm --needed --asdeps "${repo[@]}"
    mk=()
    for d in ${MAKEDEPS[$n]}; do
        local_pkg "$d" && continue
        pacman -Q "$d" >/dev/null 2>&1 || build_only+=("$d")
        mk+=("$d")
    done
    [ "${#mk[@]}" = 0 ] || pacman -S --noconfirm --needed --asdeps "${mk[@]}"
    (cd "$B/$n" && runuser -u eidolonbuild -- env PKGDEST="$B/out" \
        makepkg --nodeps --noconfirm --cleanbuild --clean)
    pacman -U --noconfirm "$B"/out/"$n"-[0-9]*.pkg.tar.*
done
userdel eidolonbuild
[ "$had_base_devel" = 1 ] || build_only+=(base-devel)
mapfile -t build_only < <(printf '%s\n' "${build_only[@]}" | sed '/^$/d' | sort -u)
if [ "${#build_only[@]}" -gt 0 ]; then
    # --unneeded keeps anything that an installed package still needs.
    pacman -Rnsu --noconfirm "${build_only[@]}" || echo "[!] could not remove build-only packages: ${build_only[*]}" >&2
fi
