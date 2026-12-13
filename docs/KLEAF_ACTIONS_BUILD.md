# Pinned Kleaf build on GitHub Actions

The workflow `.github/workflows/kernel-build.yml` is a manual, host-only build
of the pinned common GKI base Image for the OnePlus 13 slot-B Linux port.
Start it from **GitHub → Actions → OnePlus 13 GKI base Image build → Run
workflow**. It is intentionally not triggered by pushes or pull requests: a
full Kleaf compile consumes hours and substantial runner disk space.

## What it does

1. Frees unused preinstalled SDK/tooling space on an ephemeral
   `ubuntu-24.04` GitHub-hosted runner, then checks that at least 30 GiB is
   available.
2. Initializes `repo` from the committed `ci/kleaf/manifest.xml` lockfile. The
   manifest pins all 37 source repositories to exact Git revisions; tool and
   OPlus helper revisions are recorded in `ci/kleaf/pins.env`.
3. Verifies the pinned source revisions, then applies the reviewed project
   overlay `0008-op13-gki-userns-config.patch` and
   `op13-userns.fragment`. The fragment sets `CONFIG_USER_NS=y` only for the
   ARM64 common GKI target; it does not alter KMI symbol lists or exports.
4. Runs `//common:kernel_aarch64_abi_diff` against the pinned common GKI STG
   baseline. The pinned Kleaf target enforces the diff exit code; any ABI/KMI
   difference stops the workflow before the Image build/package step.
5. Builds `//common:kernel_aarch64`. This is the Android common GKI base, not a
   `sun/perf`-configured Image. Its pinned make-goal list also requests
   `Image.lz4`, `Image.gz`, and common GKI `modules`; the raw `Image` is the only
   kernel image packaged. No OnePlus vendor-module or modules-install target is
   requested.
   The vendor modules are still required for a complete device port and have
   not been built/validated by this workflow.
6. Collects `kernel_aarch64_Module.symvers` and `vmlinux.symvers` alongside the
   raw `Image`. The collector refuses to package `Image` unless the common ABI
   gate, Image build, and both non-empty symvers outputs are present. The two
   symbol tables are KMI comparison inputs, not proof that OnePlus vendor KMI
   passed. A 14-day Actions artifact also contains build logs, checksums, source
   lockfile, overlay patch/fragment, relevant common build inputs, and
   provenance. This is not a GitHub Release.

The artifact is a **raw ARM64 common GKI base Image with a project
`CONFIG_USER_NS=y` overlay**, not a OnePlus `sun/perf`-configured Image,
`boot.img`, `vendor_boot.img`, or `init_boot.img`. It is marked `flashable=no`
and has not been boot-tested. Do not flash it directly. The workflow never
connects to a phone, reads device secrets, or performs device operations. The
ABI gate checks the modified common GKI against its pinned baseline; the
collected symvers files allow a separate offline CRC comparison against ROM
modules but do not themselves establish matching OnePlus vendor-module KMI.
FBE/KeyMint compatibility, recovery safety, graphics support, and OTA behavior
remain unvalidated.

## Pins and changes

- `manifest.xml` locks the common kernel, Kleaf/build dependencies, and the
  LineageOS 23.2 kernel/modules/device-tree revisions of the reference ROM.
  Only the common GKI target is built by this workflow.
- `pins.env` records the pinned repo client, upstream manifest provenance and
  OnePlus helper revision. The exact project overlay patch and USER_NS fragment
  are included in the artifact.
- The repo client launcher checksum and source commit are verified before
  initialization; `repo init` fetches that exact commit from the official
  Gerrit remote.
- `ci/kleaf/patches/` holds only the USER_NS overlay patch and its fragment.
  Kernel options for Arch userspace go into `op13-userns.fragment`, never into
  `gki_defconfig`. Changes to any pin, patch or fragment require review and a
  fresh successful Actions build with the ABI gate. The first run starts with an empty Bazel cache and may take
  several hours. GitHub-hosted runner limits or source-host throttling can stop
  it; in that case the artifact/log records the failure, and no local fallback
  build should be started automatically.

## Results

Run results, artifact checksums and the vendor-module KMI findings are recorded
only in [`../PROJECT_STATUS.md`](../PROJECT_STATUS.md).

## Local validation without compiling the kernel

```sh
bash -n ci/kleaf/*.sh
python3 -m unittest discover -s tests -v
python3 scripts/check_module_kmi.py --help
```

These checks parse scripts and validate metadata only. Running
`ci/kleaf/run_build.sh` performs the actual large build and is intended for the
Actions runner.

## Offline vendor-module KMI comparison

After extracting the exact ROM's `vendor_dlkm` and `system_dlkm` module trees,
run the CRC checker against both GKI symbol tables from the same Actions
artifact:

```sh
python3 scripts/check_module_kmi.py \
  --symvers /path/to/artifact/kmi/vmlinux.symvers \
  --symvers /path/to/artifact/kmi/kernel_aarch64_Module.symvers \
  --consumer-dir /path/to/modules/vendor_dlkm \
  --consumer-dir /path/to/modules/system_dlkm \
  --provider-dir /path/to/modules/vendor_dlkm \
  --provider-dir /path/to/modules/system_dlkm
```

The check compares every vendor module import CRC with either a GKI symvers
entry or the exact CRC exported by a peer module, and fails on malformed/missing
inputs, unresolved symbols, provider conflicts, or CRC mismatches. This verifies
module ABI metadata only; it is not a boot test and must use the same pinned
common GKI build whose `Image` is under consideration.
