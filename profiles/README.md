# Profiles

Facts about one chip (`soc/`) or one phone (`device/`), kept as data, as
[`docs/UNIVERSAL_LAYER.md`](../docs/UNIVERSAL_LAYER.md) plans. The engine
(everything named `eidolon-*`) is the same for every phone.

**Not read by the scripts yet**, except `[fastboot]` of a device profile,
which the image check reads (`scripts/ci/image_check.py`, docs/IMAGE_CHECK.md). Today each fact still sits in the script
that uses it, at the top, under a `# profile:` comment; the files here copy
those values so a second phone can be described side by side. The next step
moves the scripts to read them. Until then, when a `# profile:` value
changes, change it here too.

| File | What it holds |
| --- | --- |
| `soc/sm8750.toml` | Snapdragon 8 Elite: remote processors, display card, connectors that are never a screen, GPU node |
| `device/oneplus-dodge.toml` | OnePlus 13 (`dodge`): buttons, touch, panel, modem EFS partitions, kernel log noise |
