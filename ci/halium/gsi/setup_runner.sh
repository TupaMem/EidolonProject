#!/usr/bin/env bash
# Prepare a Linux PC to build the GSI as a self-hosted GitHub Actions runner
# for this repository (workflow halium-gsi-build.yml). Run it yourself, as
# root (sudo), on Ubuntu 22.04/24.04 or Debian 12, x86_64. It:
#   1. checks the machine against what the build needs (and stops if short),
#   2. installs the Android build dependencies from the distribution,
#   3. creates an unprivileged user "op13runner" whose home holds the runner
#      and the Android tree (TREE_PARENT, default /srv/eidolon),
# and prints the steps to register the runner (they need a one-time token
# from the repository's settings page, so this script cannot do them).
#
#   TREE_PARENT=/mnt/big/eidolon sudo -E ./setup_runner.sh
set -euo pipefail
TREE_PARENT="${TREE_PARENT:-/srv/eidolon}"
die() { echo "[!] $*" >&2; exit 1; }

[ "$(id -u)" = 0 ] || die "run with sudo"
[ "$(uname -m)" = x86_64 ] || die "Android builds need an x86_64 PC"
. /etc/os-release
case "$ID-$VERSION_ID" in
    ubuntu-22.04|ubuntu-24.04|debian-12|debian-13) ;;
    *) echo "[?] $PRETTY_NAME is untested; Ubuntu 22.04/24.04 or Debian 12 are known to work" ;;
esac

mkdir -p "$TREE_PARENT"
cores=$(nproc)
mem_gib=$(( $(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1024 / 1024 ))
swap_gib=$(( $(awk '/SwapTotal/ {print $2}' /proc/meminfo) / 1024 / 1024 ))
free_gib=$(( $(df -Pk "$TREE_PARENT" | awk 'NR==2 {print $4}') / 1024 / 1024 ))
echo "[*] $cores cores, $mem_gib GiB RAM, $swap_gib GiB swap, $free_gib GiB free in $TREE_PARENT"
short=0
[ "$cores" -ge 4 ] || { echo "[!] at least 4 cores (8 or more recommended)"; short=1; }
[ $((mem_gib + swap_gib)) -ge 48 ] || { echo "[!] RAM + swap below 48 GiB: add swap (32 GiB RAM + 16 GiB swap is the floor)"; short=1; }
[ "$mem_gib" -ge 16 ] || { echo "[!] at least 16 GiB RAM (32 GiB or more recommended)"; short=1; }
[ "$free_gib" -ge 350 ] || { echo "[!] at least 350 GiB free in $TREE_PARENT (an SSD; 400 GiB recommended)"; short=1; }
[ "$short" = 0 ] || die "this machine is short of the minimum above"

apt-get update
apt-get install -y --no-install-recommends \
    git git-lfs gnupg flex bison build-essential zip unzip curl zlib1g-dev \
    libc6-dev-i386 x11proto-core-dev libx11-dev lib32z1-dev libgl1-mesa-dev \
    libxml2-utils xsltproc fontconfig python3 python-is-python3 rsync bc lz4 zstd \
    e2fsprogs android-sdk-libsparse-utils file ca-certificates repo

id op13runner >/dev/null 2>&1 || useradd -m -d "$TREE_PARENT/home" -s /bin/bash op13runner
install -d -o op13runner -g op13runner "$TREE_PARENT/aosp" "$TREE_PARENT/gsi" "$TREE_PARENT/home/actions-runner"
cat > "$TREE_PARENT/home/actions-runner/.env" <<ENV
EIDOLON_AOSP_TREE=$TREE_PARENT/aosp
EIDOLON_GSI_OUT=$TREE_PARENT/gsi
ENV
chown op13runner: "$TREE_PARENT/home/actions-runner/.env"

cat <<MSG

[+] Prepared. To register the runner (as op13runner, not root):
  1. On GitHub: the repository > Settings > Actions > Runners > New self-hosted
     runner > Linux x64. Keep that page open: it shows the download and the token.
  2. sudo -iu op13runner; cd ~/actions-runner
     Run the page's "Download" commands here (keep the .env file in place).
  3. ./config.sh --url <the page's URL> --token <the page's token> \\
         --labels op13-aosp --name op13-aosp --unattended
  4. Back as root: cd $TREE_PARENT/home/actions-runner && ./svc.sh install op13runner && ./svc.sh start
  5. The repository is public, so also set Settings > Actions > General >
     "Require approval for all outside collaborators": a fork's pull request
     must never run on this PC. halium-gsi-build.yml itself only runs when
     started by hand.
The tree goes to $TREE_PARENT/aosp, finished GSIs to $TREE_PARENT/gsi.
MSG
