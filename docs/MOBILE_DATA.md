# Mobile data through ModemManager

ModemManager and NetworkManager on LineageOS's stock kernel, with one small
program of ours for what Android's `netmgrd` does and a small patch to
ModemManager. No kernel rebuild, nothing written to the phone's partitions.

**Not run on a phone yet.** The table says what was checked and how; "source"
means read in the code of LineageOS's kernel modules
(`android_kernel_oneplus_sm8750-modules` 9546408), ModemManager 1.24.2, libqmi
and NetworkManager, and not seen working.

| Part | Checked |
| --- | --- |
| Structures and numbers of the driver's calls | compared with the kernel's own `msm_rmnet.h` |
| `eidolon-rmnet`: opens once, refuses a second open, restarted modem, plain format, no modem, no profile | tests, with a stand-in for the driver (`tests/test_mobile_data.py`) |
| Patched ModemManager builds, its own 31 tests pass | run on a PC and on arm64 in Arch Linux ARM (CI), which made both packages |
| Patched ModemManager takes `rmnet_ipa0` and `qmapmux0.0` for ports of the modem, the unpatched way filters both | the real daemon on a PC with two virtual interfaces |
| It asks the modem only for the format the pipes have | its function called for each format on a PC |
| The driver opens its pipes with these values, the modem answers, packets flow | source |

## How it fits together

```
NetworkManager  profile eidolon-mobile (APN from the operator's code), address, route
      |  D-Bus
ModemManager    patched daemon /usr/lib/eidolon/ModemManager
      |  QMI over QRTR: format, data ports, bearer      |  netlink: link qmapmux0.0
    modem  <==== IPA pipes ====>  rmnet_ipa0  <----  qmapmux0.0 (IP packets)
                                      ^
                 eidolon-rmnet opens the pipes, once per boot
```

1. The IPA driver makes `rmnet_ipa0`. The udev rule `78-eidolon-rmnet.rules`
   asks `eidolon-rmnet udev` what it is and starts `eidolon-rmnet.service`.
2. `eidolon-rmnet setup` brings it up and opens one pipe each way
   (`eidolon-rmnet-ipa`), then describes them in `/run/eidolon/rmnet` with the file
   names that the upstream IPA driver has in sysfs.
3. ModemManager finds the modem on QRTR and `rmnet_ipa0` through the udev
   properties. To connect, it tells the modem the format and the pipe numbers
   from that folder and makes the link `qmapmux0.0`.
4. NetworkManager connects `eidolon-mobile` by itself once the modem has
   registered. Its route metric is 700 and Wi-Fi's 600, so Wi-Fi is used
   whenever it is up, and mobile data the moment it is not.

Without a modem or its driver, `eidolon-rmnet` does nothing. Without a SIM the
modem has the state "failed" in ModemManager and NetworkManager does not try.

| Piece | Where |
| --- | --- |
| Facts about the chip | `[modem.data]` in `profiles/soc/sm8750.toml`; a phone's own profile wins |
| Opening the pipes, udev, clean-up | `packages/eidolon-rmnet` |
| ModemManager patch and its unit's drop-in | `packages/eidolon-modemmanager` |
| busybox init (stock kernel, no systemd) | `eidolon-netd mm`; `eidolon-modem-start` calls the setup too |
| Health check | `eidolon-doctor`, rows `mobile` and `mobile-data` |

Mobile data is on once both packages are installed in a root built from this
branch or later: an older one has no `[modem.data]` in
`/usr/lib/eidolon/profile/soc.toml`, and then nothing starts. A phone on the stock
kernel cannot package them itself (no fakeroot), so they come from CI:

- **Now:** the artifact of an `eidolon-packages` run by hand on this branch with
  `packages` = `eidolon-rmnet eidolon-modemmanager`; on the phone `pacman -U` of
  both files, then a reboot or `systemctl daemon-reload` and
  `systemctl restart ModemManager`. Files in the folder `EIDOLON_LOCAL_PKGS` of the
  root build go into the image, and the installer's base set uses them.
- **After a run on main:** the base set downloads them from the
  `eidolon-packages` release.

## What not to touch

**`rmnet_ipa0` may be brought up only once in a boot.** The driver enables NAPI
at every open and never disables it at close, and enabling it twice is a
`BUG_ON`: the kernel crashes. Hence:

- NetworkManager has `rmnet*` as unmanaged (`make_live_rootfs.sh`). That does not
  stop mobile data, which runs over `qmapmux*`.
- The patched ModemManager leaves the interface up; the original takes it down
  before it sets up data. Do not run Arch's `/usr/bin/ModemManager` with the udev
  properties of this package.
- `eidolon-rmnet setup` refuses when the interface was open and is now down. Only
  a reboot (or a restart of the modem, which makes a new interface) helps.

Never run `ip link set rmnet_ipa0 down`.

## If it behaves differently on the phone

First look, in this order:

```
eidolon-rmnet status
dmesg | grep -iE 'ipa|rmnet'
mmcli -m any
mmcli -G DEBUG; journalctl -u ModemManager -f
nmcli connection up eidolon-mobile
```

| What you see | What to turn |
| --- | --- |
| `the pipes of rmnet_ipa0 did not open` | `dmesg` names the step. Buffer sizes are `rx_buffer` and `rx_aggregate`; all else is in `open_pipes()` of `eidolon-rmnet-ipa.c` |
| `IPA data pipes are not open` from ModemManager | `eidolon-rmnet setup` has not run or failed: `systemctl status eidolon-rmnet` |
| ModemManager fails to open the DPM port | `dpm = "off"`: the modem then keeps the pipes it knows from its own start |
| Connected with an address, but nothing comes in or `rx_errors` grow on `qmapmux0.0` | `format = "qmap"`: no checksum headers, the plainest path. Most likely the first thing to try |
| Packets go out (`tx_bytes`) and nothing answers | the uplink: `aggr_en` in `eidolon-rmnet-ipa.c`, and see below |
| "APN not found" from NetworkManager | the operator is not in `mobile-broadband-provider-info`: `nmcli connection modify eidolon-mobile gsm.auto-config no gsm.apn NAME` |
| No connection, and the modem says it is roaming | data while roaming is off on purpose: `nmcli connection modify eidolon-mobile gsm.home-only no` |
| Traffic stalls or is slow | the modules `rmnet_shs`, `rmnet_perf`, `rmnet_offload`, `rmnet_aps` hook into the same path and expect Android's daemons. Try a boot without them |

A changed profile takes effect after a reboot, since the pipes cannot be closed.

**Uplink checksums.** Packets go to the modem with a plain 4-byte QMAP header
and checksums made by the CPU. The driver can do them in hardware, but its rmnet
has the flags for MAPv5 one bit higher than upstream (bit 4 is coalescing, 5
downlink, 6 uplink), so libqmi cannot ask for it: its "uplink" lands on the
downlink bit. That is also why `feature/tx_offload` says `MAPv5`; both words
are needed for the downlink. To have it, libqmi would need that bit and
`open_pipes()` `cs_offload_en` in the uplink part.

## When the modem or ModemManager fails

On 2026-12-31 ModemManager ended with SEGV after a call and did not find the modem again, also after a
restart ([POWER.md](POWER.md), `csvoice`). No trace was kept. **What crashed there is not known.**
Our package was run on a PC under AddressSanitizer against a modem made of a script, with GLib 2.90.3 and
libqmi 1.38.0 as on the phone, through calls, calls with mobile data and a fall to 2G, a modem
that goes in the middle of a call, and 17,000 random messages. That SEGV did not come. These did:

| Found | Seen on the PC | Now |
| --- | --- | --- |
| A call in a state that ModemManager 1.24.2 does not know, such as the pre-alerting of an incoming IMS call | ends (ABRT) | the call keeps the state it had |
| The modem restarts and is back within about 2 s | ends (ABRT): it makes the modem twice | made once |
| Every data link going up calls a function out of freed memory | AddressSanitizer stops it; glibc usually leaves that memory as it was | fixed (upstream 9317cbc4) |
| Stopped with mobile data connected | ends (ABRT) | fixed (upstream 0edcb916) |
| The modem's services appear more than 4 s after its first one | the modem is not found, not even by a ModemManager started in that time | found when they are there |
| 10 requests in a row without an answer, or none while ModemManager starts | the modem is dropped, or stays "failed", for good | tried again after 2 s, then ever later, up to every 4 min |

**A guess, no more:** the modem itself restarted. It would explain why the modem was not found, and on the PC such a
restart did end ModemManager, though with ABRT and not SEGV. A call ended the test, and its clean-up set the
voice domain back within seconds, probably with the call still on. The test and `eidolon-power` no longer change it
under a call; the domain itself stays "CS only", as it is by default.

What brings the connection back:

- `modem-returns.patch`: the table's last two rows. Nothing polls; a node on QRTR that is no modem costs nothing.
- The unit restarts ModemManager after any failure, at once and then ever later, up to every minute, and
  systemd does not give up after five. NetworkManager then connects by itself.
- `rmnet_ipa0` is not touched by any of it: a modem that restarted brings a new one, and `eidolon-rmnet` opens it.

If it crashes again, `/var/lib/eidolon/modem-crash/` (only root, the last five) has what explains it: where it was,
with the names of the functions (the package is not stripped), its last lines, what the kernel said
about the modem, and whether that was running. A modem that stays down after a crash of
its own is the kernel's to restart: `recovery` in that file has to be `enabled` (`eidolon-coproc`).

## Where this differs from the plan

The plan's scheme (open the pipes ourselves, patch ModemManager for the rest)
held. The sources changed five details:

1. The pipes need the V2 calls (`RMNET_IOCTL_EXTENDED_V2`). With the older ones
   the driver gets a receive buffer of 0 bytes on this chip
   (`qcom,wan-use-skb-page`, `ipa3_set_aggr_limit`).
2. `rmnet*` stays unmanaged in NetworkManager, for the crash above.
3. ModemManager must be held to the format of the pipes. It would try MAPv5
   first whatever they are.
4. The kernel does not link `qmapmux*` to `rmnet_ipa0` in sysfs, so udev tells
   ModemManager, and old links are deleted by `eidolon-rmnet clean`.
5. There is no setting for the number of links: ModemManager makes one for each
   connection.

## The patches

`crash-fixes.patch` and `modem-returns.patch` are described
[above](#when-the-modem-or-modemmanager-fails), `signal-quiet.patch` in [POWER.md](POWER.md).
`packages/eidolon-modemmanager/downstream-ipa.patch` reads three udev properties
and changes nothing without them, so any other modem works as before. The
package has only the daemon, with its plugins inside, and leaves Arch's
`modemmanager` as it is (mmcli, unit, D-Bus and udev files). For a new
ModemManager version: change `pkgver`, the checksum, and look whether the patch
still applies. To go back to Arch's daemon, remove `eidolon-modemmanager`.
