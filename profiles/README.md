# Profiles

Facts about one chip (`soc/`) or one phone (`device/`), kept as data, as
[`docs/UNIVERSAL_LAYER.md`](../docs/UNIVERSAL_LAYER.md) plans. The engine
(everything named `eidolon-*`) is the same for every phone.

**Not read by the scripts yet**, except `[fastboot]` of a device profile,
which the image check reads (`scripts/ci/image_check.py`, docs/IMAGE_CHECK.md),
and `[match]` and `[install]`, which `./install.sh` in the repository's root
reads: it finds the phone by its codename (or a name in `products`) and runs
the profile's `engine`, and `[power]` and `[power.cap]` (and `[wifi]
interface`), which `eidolon-power` reads on the phone from
`/usr/lib/eidolon/profile` (docs/POWER.md), and `[modem.data]`, which
`eidolon-rmnet` reads there (docs/MOBILE_DATA.md), and
`[bluetooth]`, which `eidolon-bt.py` reads there (docs/BLUETOOTH.md), and
`[sensors]`, which `eidolon-sensors` reads there (docs/SENSORS.md), and
`[calls]`, which `eidolon-call-audio.py` reads there (docs/CALLS.md), and
`[sound]`, which `eidolon-sound-rest.py` reads there (docs/SOUND.md). Today each fact still sits in the script
that uses it, at the top, under a `# profile:` comment; the files here copy
those values so a second phone can be described side by side. The next step
moves the scripts to read them. Until then, when a `# profile:` value
changes, change it here too.

| File | What it holds |
| --- | --- |
| `soc/sm8750.toml` | Snapdragon 8 Elite: remote processors, display card, connectors that are never a screen, GPU node, mobile data format, Bluetooth |
| `device/oneplus-dodge.toml` | OnePlus 13 (`dodge`): how `./install.sh` boots it, buttons, touch, panel, modem EFS partitions, kernel log noise |
