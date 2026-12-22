# Display: sub-pixel rendering (SPR) and the green screen

Status on 2026-12-21: **fixed in eidolon-ui** (commit 70cd176), checked on the
OnePlus 13 (panel `AA569 P 3 A0019 dsc cmd`, stock LineageOS kernel
`6.6.164`). Desktops get the same setting from `eidolon-desktop spr`, not yet
checked on the phone (see "Desktops" below).

## What it looked like

The installer started with its normal orange theme. After the first time the
screen went off and on (power key, or the UI's own idle blank), every colour
moved towards green and stayed so until a reboot: orange became light green,
the dark brown background became dark green. Restarting `eidolon-ui` did not
help; only a reboot gave orange back, until the next screen off.

## Why

The panel is a PenTile OLED that runs **"SPR in AP" mode**: its on-command in
the panel's device tree switches the panel's own sub-pixel rendering off and
expects the phone's display controller to do it:

```
39 00 00 40 00 00 04 FF 5A A5 14
15 00 00 40 00 00 02 82 01      // SPR IN AP MODE
```

(`dsi-panel-AA569-P-3-A0019-dsc-cmd.dtsi`, with `qcom,spr-pack-type =
"pentile"`.) The display controller (SDE/DPU) has an SPR block in each DSPP
that packs RGB pixels into the panel's sub-pixel layout.

1. **Boot:** the bootloader programs the SPR block for its splash screen. The
   kernel takes the display over with `cont_splash`, so the block keeps the
   bootloader's values and the first frames are right.
2. **First screen off:** the display controller loses power (MDSS power
   collapse). Its registers, the SPR block included, come back empty.
3. **Screen on:** the kernel re-applies only the colour features that user
   space has set through CRTC properties (`sde_cp_crtc_suspend` marks them
   dirty; they are written again on the next commit). On Android the display
   HAL sets `SDE_SPR_INIT_CFG_V2`. We set nothing, so the block stays off, the
   panel gets plain RGB where it expects its own layout, and the colours shift.

How it was found (2026-12-21): the DRM state (`/sys/kernel/debug/dri/0/state`),
the `oplus_display` sysfs values and the backlight were the same before and
after the screen off; panel gamma compensation and SEED/SPR/dither modes of
the panel driver changed nothing. A register dump of the SPR blocks showed the
difference directly:

| DSPP0 SPR register | orange (after boot) | green (after screen off) |
|---|---|---|
| `0x6a404` config | `00281127` | `00000000` |
| `0x6a424..0x6a430` (cfg17) | `5e 0 3c2 0` | `0 0 0 0` |
| `0x6a434..0x6a450` (cfg16) | `01000080 ... 005600f1` | `0 ...` |

DSPP1 (`0x6b400`) showed the same.

## The fix

`eidolon-ui` sets the CRTC property `SDE_SPR_INIT_CFG_V<n>` once, right after
its first mode set (`spr_apply()` in `ci/live/tools/eidolon-ui/eidolon-ui.c`).
The value is a property blob with `struct drm_msm_spr_init_cfg` (304 bytes on
arm64, from the msm display driver's `include/uapi/display/drm/msm_drm_pp.h`;
the kernel refuses any other size). The kernel keeps the blob in the CRTC's
state and writes the block again after every power collapse, so one call is
enough per boot.

The values are the bootloader's, read back from the registers and turned into
the driver's fields (`reg_dmav1_setup_spr_init_common` and
`reg_dmav1_setup_spr_init_kickoff` in `sde_hw_reg_dma_v1_color_proc.c`):

| field | value | register |
|---|---|---|
| `cfg0`, `cfg1`, `cfg2` | 1, 1, 1 | config bits 0, 1, 2 |
| `cfg5`, `cfg6` | 8, 2 | config bits 16–19, 20–22 |
| `cfg7` | 2 | config bits 4–5 |
| `cfg11` | 1, 0, 1, 0 | config bits 8–14 |
| `cfg16[16]` | `80 100 80 0 56 f1 a4 15 34 cc cc 34 15 a4 f1 56` | `+0x34..+0x50` |
| `cfg17[24]` | `30 2 0 ... 2 30 0 ...` (index 0, 1, 12, 13) | `+0x24..+0x30` |
| the rest | 0 | |

They are also in `profiles/device/oneplus-dodge.toml` under `[panel.spr]`.
`eidolon-ui` logs `SPR set on CRTC N` in `/var/log/eidolon/ui.log`;
`EIDOLON_UI_SPR=0` in `/etc/eidolon/ui.env` skips it (to see the bug again).

## Checking it on a phone

The SPR block can be read through the display driver's debugfs. The driver
only gives out ranges that fit inside one registered block, so read it in
pieces:

```
spr() { D=/sys/kernel/debug/dri/0/debug; o=/root/spr-$1.txt; : > $o
  for b in 6a400 6b400 6a600 6b600; do for c in 200 150 100; do
    echo "$b $c" > $D/sde_off 2>/dev/null && { cat $D/sde_reg >> $o; break; }
  done; done; wc -l $o; }
spr 1          # then turn the screen off and on
spr 2; diff /root/spr-1.txt /root/spr-2.txt
```

With the fix, `0x6a404` keeps `00281127` after the screen off. Without it, it
reads `00000000`. Block offsets come from the SoC device tree
(`sun-sde-common.dtsi`: DSPP at `0x55000`/`0x57000`, `qcom,sde-dspp-spr-off`
`0x15400`/`0x14400`).

## Another phone or panel

- The panel needs this only if its on-command switches SPR to the AP side and
  the SoC's DSPP has an SPR block. Without the property on the CRTC,
  `spr_apply()` does nothing.
- The values are panel-specific. Read them on that phone right after boot,
  before the first screen off (the dump above), and decode them with the two
  driver functions named in "The fix".
- If a panel needs more fields (`cfg3`, `cfg4`, `cfg18_en`: registers
  `+0x60`, `+0x70`, `+0xa0`, `+0x7c`), dump those offsets too.

## Desktops

The installer's setting does not reach a desktop. When the last program with
`card0` open closes it, the display driver clears every colour property
(`msm_lastclose` → `sde_kms_lastclose` → `sde_cp_crtc_clear`, read in the
LineageOS 23.2 source on 2026-12-22), and on an autostarted desktop
`eidolon-ui` never runs at all. Only the DRM master can set the property.

So `eidolon-desktop spr` runs beside the desktop as root (started by
`eidolon-desktop session` under busybox init, by `eidolon-spr.service` under
systemd). It is `eidolon-ui --spr`: it waits for a compositor that shows a
picture on the panel, borrows that compositor's own `card0` with
`pidfd_getfd`, sets the property once with the same values as above, and does
it again for the next compositor. Its log lines start with `eidolon-spr:` in
`/var/log/eidolon/desktop.log` or `journalctl -u eidolon-spr`.

Checked on 2026-12-22 against a stand-in for the display driver only. **Not
yet checked on the phone.** To check: turn the screen off and on in Hyprland;
orange must stay orange, and the dump above must keep `00281127`.

Desktops turn the screen off with backlight 0 (hyprphone's
`hyprphone-screen`), as `eidolon-ui` does, never with DPMS: after DPMS off the
panel did not answer again and the phone reset (2026-12-18).
