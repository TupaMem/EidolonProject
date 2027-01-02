# Android apps in windows

How the small Android next to Arch is built and started, and what is still
missing before an app opens. Everything is in `packages/eidolon-android`
(the container), `packages/eidolon-android-window` (the Wayland side) and
`ci/android` (the binaries made with Google's NDK).

## State (2026-12-23)

| Part | State |
| --- | --- |
| Sound through Android's audio HAL | works on the phone |
| Android's framework, an app in a Hyprland window | works on the phone |
| `install`, `open`, menu entries, resize with the window, a window for each app | works on the phone |
| Automatic sleep | off: a long sleep kills `system_server` ([POWER.md](POWER.md)) |
| Touch and left click in the window | scrcpy-server takes events on the phone; not yet tried with a finger |
| Typing, keys, scrolling, the clipboard | written and tried on a PC with a stand-in for Android (2027-01-02); not yet run on the phone |

A window is an Android display: `eidolon-composer` plugs one for every app
opened (7 at most) and unplugs it when the window is closed, which ends the
app. The first display has no window. For this the profile does without
`ro.config.low_ram` (with it Android has no second display, at some cost in
memory) and the container gets the feature
`activities_on_secondary_displays`.

Touch, scrolling and the keys outside of text fields go through [scrcpy](https://github.com/Genymobile/scrcpy)'s server,
control only: `eidolon-android-fetch` downloads the release pinned in
`android-tools.lock`, and `eidolon-android-mini open` starts it. Its socket is
an abstract one, so the first local process to connect to it, not only the
window, can send touches to Android and ask it for its clipboard. Since 2027-01-02 the window
connects as it gets the focus, not with the first touch, which leaves others less time, and the
server no longer sends every copied text to whoever is connected. Android's own apps cannot reach
that socket: they are in a network of their own.

## Typing, scrolling, the clipboard

Two ways lead into Android, because one cannot do it all:

| What | Way | Why |
| --- | --- | --- |
| touch, left click, scrolling, keys outside of a text field, Back (Escape) | scrcpy-server, one for each window | these belong to a display, whatever is on it |
| text, keys in a text field, the clipboard | `eidolon-input.apk`, an app that is Android's keyboard | scrcpy types by pressing keys, and no key of Android's virtual keyboard gives a Russian letter; its other way, through the clipboard, would overwrite what the user has copied. And only a keyboard is told by Android when a text field wants one |

`eidolon-input.apk` (`packages/eidolon-android/input`, two Java files, built by
`ci/android/build_input.sh` into the android-tools release) draws nothing: to Android it is a
keyboard one pixel high. It connects to the socket `input` in `/run/eidolon-android-sock`, where
`eidolon-android-window` listens; `android_input.h` has the messages.

- **Arch's keyboard comes and goes with Android's.** When an app asks for the keyboard, its window
  becomes a text field for the compositor (`text-input-v3`), as any GTK or Qt window with the cursor
  in a field, so every keyboard for Wayland works: Stevia, hyprphone-kbd, squeekboard. The kind
  of field goes along (password, number, address), and Stevia's words are composed in the field. A
  field that only has the focus brings no keyboard, as on any Android; keys typed on a hardware
  keyboard go into it all the same.
- **Put away by hand.** Wayland does not tell a program that the user has hidden the keyboard.
  Android would think that it is still there, and the next tap in Chrome would not bring it. hyprphone
  writes `$XDG_RUNTIME_DIR/hyprphone-kbd.visible` for its own use; the window watches that
  file (inotify, no polling) and passes it on. Without the file, tap another field first.
- **Keys** are told by their symbols, never by their numbers: on-screen keyboards bring keymaps
  with numbers of their own. Ctrl+C works with the Russian layout on. Enter does what the field has it for
  (search, send), Shift+Enter is a new line. Outside of a field keys go down and up as they are,
  for games. Escape stays Back; `XF86Back` is not understood.
- **Android's focus follows Arch's.** Android has one keyboard, for the window that it has in front,
  and changes that only for a touch or a key. So a window that gets the focus sends a key without a
  meaning, and text carries the number of the window it was typed in: the keyboard drops what was
  meant for another.
- **Scrolling** is smooth with a touchpad; a wheel moves as far as Android's own step (64 dp).
- **The clipboard**, text up to 256 KiB. What is copied in an app is in Arch's clipboard at once; what is
  copied in Arch goes to Android when one of its windows has the focus, and not before, once
  for each text. So nothing goes in circles, and an app that copies in the background does not reach
  Arch. What a password manager marks as secret stays marked, both ways. After the last Android
  window has closed `wl-copy` (wl-clipboard) keeps the text. Pictures and files are not passed on.
- **Who may listen.** The socket's folder is open to every process, Android's apps too. The window takes only
  the user that Android gave to `eidolon-input.apk` (`eidolon-android-mini` writes it to the file `ime`,
  which has to be root's), and the keyboard never talks to a socket that an app holds.

It costs nothing while nobody types: both ends wait on the socket. The app comes into the container as part of
the image (`/oem/app`), so nothing is installed and nothing is kept after the container.

| What you see | What to look at |
| --- | --- |
| no keyboard, no text in fields, touch works | `/tmp/eidolon-android-window.log`: "Android's keyboard connected"? Then `eidolon-android-mini exec /system/bin/cmd input_method list -s` has to name `org.eidolon.input/.InputService` |
| "refused" in that log | `cat /run/eidolon-android-sock/ime` against `eidolon-android-mini exec /system/bin/cmd package list packages -U org.eidolon.input` |
| text in the first window only | `ImeHere` failed: "no typing in the text fields of window N" from `eidolon-android-mini open` |
| the app jumps or closes its field when the keyboard comes | the window gets smaller, and the app starts its screen anew for the new size: which app, and `logcat` around it |

Off: `LINUX_KEYBOARD=0` in `/etc/eidolon/android.conf` and `systemctl restart eidolon-android-mini`.
Android then has its own keyboard on a display that no window shows, as before.

`tests/test_android_typing.py` plays Android's side in a headless sway, with wtype, wl-clipboard and an
input method as Arch's side. Not proven without the phone: that Android 17 takes the keyboard from
`/oem`, shows it on each window's display and tells it about every field, and how Hyprland
and Stevia go with it.

## Two levels

| Level | What runs | Unit |
| --- | --- | --- |
| HAL | Android's init, service managers, the audio HAL and sound server, the HALs in the profile's `HALS` (thermal, Bluetooth) | `eidolon-android-mini`, at boot |
| apps | SurfaceFlinger, KeyMint and keystore, zygote, `system_server`, apps | `eidolon-android-apps`, with the first app |

It is one container: the audio HAL and the Bluetooth chip each take one client,
so apps and Arch have to share them. Arch's sound and Bluetooth
([SOUND.md](SOUND.md), [BLUETOOTH.md](BLUETOOTH.md)) need only the HAL level.
Opening an app starts the apps level (about a minute, about 1 GB of RAM), and
`eidolon-power` stops it when no window has been open for `android_unload`
seconds. That ends zygote and all its children, SurfaceFlinger and the keys;
the drivers, the sound server and what Arch plays go on. `/data` and the
APEXes stay, so installed apps survive and the next start is no first boot.
`systemctl enable eidolon-android-apps` has the apps there from boot.

The menu has the image's own apps before the apps level has ever run: the package
ships their entries and the HAL level copies them. Android writes its own list over
them each time it starts.

To install an app open its `.apk` file (or `eidolon-android-app FILE.apk`): Android
starts if it is not up, installs it and adds it to the menu. It is in RAM, gone with a
reboot. Split packages (`.apks`, `.xapk`) are not handled.

If Android's init ends, systemd starts the container again (three times in 15
minutes), and with it sound and Bluetooth. **The second start of the apps level
in one container has not run on a phone yet** (2026-12-25). If it does not come up:

| What you see | What to turn |
| --- | --- |
| the phone crashes while it boots, since the HAL level starts with it | `systemctl mask eidolon-android-mini` over SSH in the first seconds, or `systemd.mask=eidolon-android-mini.service` on the kernel's command line |
| the first start works, the one after an unload does not | `systemctl restart eidolon-android-mini`, then open the app: a new container. `android_unload = 0` in the profile keeps the apps level for good |
| `these apps did not end in 10 s` | a process stuck in the kernel: `ps -o pid,stat,wchan,args -p PID` |
| sound stops when the apps go | `eidolon-android-mini exec /system/bin/logcat -d -b all` around that time: does `audioserver` end? Then add `ctl.restart audioserver` after the stand-ins in `apps_stop` |
| one HAL ends again and again | take it out: `HALS="thermal"` in `/etc/eidolon/android.conf` |
| Android starts before the sound card | `WAIT_FILES` in the profile, up to a minute (`EIDOLON_ANDROID_TIMEOUT`) |

One command puts a branch on the phone, starts all of it, shows the boot
animation in a window and brings one log file back:

```sh
bash scripts/host/eidolon-android-try.sh
```

## Only app windows

Nothing of Android's own interface is needed, so `packages/eidolon-android/trim.list`
takes out the system bar, the launcher, the setup wizard, telephony, NFC, the
camera and their hardware features, and the profile sets `ro.config.low_ram`.
The container does not see these files, and the images script leaves them out
of the images too (but not out of `vendor`), which saves their RAM: 1.9 GB of
images became 1.5 GB (Google's services add 0.2 GB again). Settings stays: it is the home Android falls back to.

## Our own Android

The container does not use what the phone has installed. Its `system`,
`system_ext`, `product`, `vendor` and `odm` come from the official LineageOS
build for dodge, built on the PC by `scripts/host/eidolon-android-images.sh`
and put into `/var/lib/eidolon/android/images`, where `eidolon-android-mounts`
takes them instead of `super`. The check script does both. On the phone on
2026-12-22 every step passed this way. Not done yet: the installer putting
these images on the phone.

### Google's services

LineageOS comes without them. The images script adds Play services and the Play
Store from a pinned MindTheGapps release, and nothing else of it: no Google app, no
assistant, no speech (`scripts/host/gapps.list` says what is kept). This is the default of
`./install.sh` since 2027-01-02. Not run on the phone this way yet.

| | |
| --- | --- |
| Without them | `./install.sh --no-gapps`, each time, or `export EIDOLON_GAPPS=0` in the shell's profile for good |
| Where they come from | GitHub to your PC, once (0.5 GB, `~/.cache/eidolon/gapps`), checked against the sum in `gapps.list`; `EIDOLON_GAPPS=FILE` takes the zip from a file. They are Google's: never in this repository, a CI run, a cache of it or a release |
| Which images | the file `GAPPS` beside them says what they were made with |

**Images that exist already** are taken as they are when that file fits what is asked for.
Others (from before, without Google's services, with another release or choice of files, or
with them after `--no-gapps`) are made anew from the LineageOS zip, a few minutes, and the old
ones go only when the new ones are there. Not touched: a folder named with
`EIDOLON_ANDROID_IMAGES_DIR` that has no such file. The phone gets images only from the PC at
a start, so neither `eidolon-update` nor `pacman` takes Google's services away.

**When they cannot be had**, Android still comes, since Arch's sound and Bluetooth run in it.
Each run says why there are none:

| Cause | What happens |
| --- | --- |
| no network, GitHub is down, the sum is wrong, no `unzip` | the images of before, or new ones without them; the next run tries again |
| the release is for another Android version or processor (`sdk` and `abi` in `gapps.list` against the image's own `build.prop`) | images without them; tried again when `gapps.list` changes |
| no LineageOS zip any more | the images of before |

Another phone with the same Android on arm64 takes the same list; for another Android version
the release, its sum, `sdk` and the paths in `gapps.list` change together.

**The device is not certified.** Google does not know this Android. The Play Store says so and
may refuse to sign in until the ID is registered, by you, signed in to your own Google
account, at <https://www.google.com/android/uncertified/>. Google allows this for owners
of custom ROMs; there is no limit on the number of IDs any more
([LineageOS](https://lineageos.org/Google-Play-Certification)). To read the ID, as root, with an
Android app open for a few minutes and the network up:

```sh
sqlite3 /proc/$(pgrep -o system_server)/root/data/data/com.google.android.gsf/databases/gservices.db \
    "select value from main where name = 'android_id'"
```

It can take a while until Google's services notice the registration. Three limits:

- **It lasts until the container starts anew.** `/data` is in RAM: after a restart of the phone or of
  `eidolon-android-mini` Google gives a new ID, and the account and the apps from the Store are
  gone as well. Unloading the apps level keeps them. Keeping the ID would mean keeping the folders
  of Google's two packages, with the device's secret token in them, somewhere that outlives
  the restart; nothing does that, and nothing is written to the phone's storage for it.
- **Registering is not certification.** Apps that ask Play Integrity (banks, payments, some games and
  films) see an unlocked phone with software keys and may refuse to work. Nothing here
  pretends to be another device, and nothing should.
- What they cost in memory and sleep is in [POWER.md](POWER.md#googles-services).

## The same result every time

**Building.** `android-tools.lock` pins the NDK, the SDK's aidl, the AOSP tag
and its commits, and names the SHA-256 of every binary that comes out.
`ci/android/build_tools.sh` builds twice in two folders and stops when the
two differ or are not what the lock file names. Before, CI took the newest
of everything at the time of the run, and two builds of the same sources
with the same tools still differed (runs 50588443128 and 50740899687),
because the order of the generated files followed the file system. The
phone (`eidolon-android-fetch`) checks against the lock file that came with
the package, from a release that is never replaced. The PKGBUILDs carry
checksums (`tools/pkg-sums.py`).

Not pinned: `eidolon-android-window` and `eidolon-lp` are compiled with the
Arch Linux ARM toolchain of the day, which has no archive to pin to.

**Starting.** Android's init runs `rc/eidolon-steps.rc`, which
`eidolon-android-mini` writes from the profile. Every step (`eidolon-wait`)
holds init until the services it names have registered with binder, so the
order is the same each time and nothing waits a fixed time and hopes. A step
that gets no answer names itself and the missing service:

```
eidolon-android-mini: not ready: step services: no media.audio_policy in 60s
```

`eidolon-android-mini start`, `graphics` and `keys` return when the steps are done, so
they can be used one after another in a script. The composer keeps the last
frame and hands it to a window that opens later; the window shows a frame
that came before the compositor had placed it. Both used to be lost until
Android drew again.

**On the stock kernel.** Android's common kernels are built without PID
namespaces, and so is LineageOS's own (`# CONFIG_PID_NS is not set`; found on
2026-12-22, when the container that had run on the rebuilt kernel ended at once
on the stock one). There Android's init runs without one: its processes are
among Arch's, and `stop` ends every process whose root folder is the
container's. With or without the namespace init has no `CAP_SYS_BOOT` and its
`/proc/sysrq-trigger` is `/dev/null`, so a "reboot" inside Android ends the
container and nothing else.

That kernel has no xattrs on tmpfs either (`CONFIG_TMPFS_XATTR`). init puts an
SELinux label on every property file and ends with "Failed to initialize
property area" when it cannot, so `/dev/__properties__` is an ext4 image in RAM
(`props.img`, 1.4 MiB used of 128) on both kernels. Waydroid's images do not
show the failure: their libc ignores it.

## What `stop` leaves behind

No loop device and no RAM: every loop device is made by `eidolon-android-mini` itself and listed,
or goes with its mount, and Android's nodes under `/dev/block` are on a tmpfs of
the container's own. Until 2026-12-23 the FRP stand-in of `framework` was a loop
over a file of the container's `/data`; it stayed after `stop`, and with it all
of `/data` in RAM until the next restart.

## When the phone goes down

- **A DSP crash was a kernel panic.** Qualcomm's remoteproc driver starts with
  recovery off, and then any crash of the ADSP (sound) ends in
  `panic("Panicking, remoteproc ... crashed")`. Android's boot turns recovery on
  (`ssr_setup`); here `eidolon-coproc` and `eidolon-android-mini start` do, so the
  DSP restarts alone. Found on 2026-12-22 by reading the driver, while looking
  for why the phone went down in a check; that it was the cause is not proven.
- **Nothing in the phone outlives such a restart** (`/sys/fs/pstore` stays
  empty). `scripts/host/eidolon-android-try.sh` brings the kernel's and Android's
  logs to the PC line by line, names each step in the kernel log 2 s before it
  (`EIDOLON_ANDROID_PAUSE=2`), leaves sound for last (`EIDOLON_ANDROID_HOLD=1`,
  then `eidolon-android-mini services`) and has a kernel oops end the process
  that hit it, not the phone, while it runs.

## Keys

Android's framework does not start without keystore2, and keystore2 needs a
KeyMint. The phone's own keeps its keys in the TEE and the RPMB, which the
container must not write to. `eidolon-android-mini keys` starts AOSP's
software one instead (`eidolon-keymint`) and keystore2 on it.

- It is AOSP's reference service (`hardware/interfaces/security/keymint/aidl/
  default`, the "nonsecure" one), built with cargo and the NDK by
  `ci/android/build_keymint.sh`; the manifests in
  `packages/eidolon-android/keymint` replace AOSP's build files. Two parts that
  AOSP builds over BoringSSL only are ours: AES-CMAC (over OpenSSL) and ML-DSA
  (refused); X25519 key agreement is refused too.
- It is the only KeyMint in view. At start the vendor's HAL manifests are
  copied without everything that keeps keys in the TEE (`TEE_HALS` in
  `eidolon-android-mini`), and the copy is bound over the vendor's own inside
  the container.
- It protects nothing against someone who has the phone: keys are derived
  from constants that are in AOSP's source, and attestations are signed with
  AOSP's public test key, so apps that check attestation see that. Keys go
  with `/data`, which is in RAM.

## Profiles

What an image's vendor side needs is data, one file per kind of image, in
`/usr/lib/eidolon/android/profiles` (sources: `profile-NAME.conf`), as
[`UNIVERSAL_LAYER.md`](UNIVERSAL_LAYER.md) asks. The scripts hold no vendor
names. `eidolon-android-mini` takes the profile whose `MATCH` file is in the
mounted root; `/etc/eidolon/android.conf` can name another (`PROFILE=qcom`)
and overrides single values.

| Key | What it is |
| --- | --- |
| `MATCH` | a file only this kind of image has |
| `NODES` | device nodes the HALs open as Android users; opened while the container runs, put back after |
| `RC` | the vendor's init files to import |
| `STUBS` | framework services to stand in for while no framework runs, `NAME=INTERFACE` |
| `KEEP_HALS` | the only vendor HALs left in the manifests (a regular expression); nothing starts the others |
| `FRAMEWORK_VENDOR_RC`, `FRAMEWORK_START` | vendor services for `eidolon-android-mini framework` |
| `HALS` | HALs that Arch uses too: for each a function `hal_NAME` in the profile adds to the lists here |
| `RC_BOOT` | lines of Android's init language that run before the HALs start |
| `WAIT_FILES` | files to wait for before the container starts |
| `START_INIT`, `START_BOOT` | services to start, before and after `/data` is ready |
| `WAIT_BOOT` | binder services that have to be there before the start counts as done |
| `AUDIO_VOLUME` | 1: give the media stream its range and volume |
| `HEADSET_VOLUME` | that volume in a wired headset, of 15; 0: leave it silent ([SOUND.md](SOUND.md#headsets)) |
| `PROPS`, `GRAPHICS_PROPS` | properties set at early init, and before the graphics start |
| `SCREEN` | the Android display, `WIDTHxHEIGHT@DPI` |
| `LINUX_KEYBOARD` | 0: Android's own keyboard, and no clipboard between Android and Arch (1 without it) |

`profile-waydroid-x86_64.conf` is a test bench: Waydroid's published images in
a virtual machine, to check the start without the phone
(`EIDOLON_ANDROID_IMAGES=DIR` for `eidolon-android-mounts`).

## Settings

What the desktop user may change, from hyprphone's Settings > Android apps or by
`eidolon-android set KEY VALUE` (`default` takes it back). It is about taste, not
about the phone: what the phone needs stays in the profile and `android.conf`.

| Key | Values | Counts from |
| --- | --- | --- |
| `dpi` | 120 to 640 | at once, open windows too. Kept with the screen's width it was chosen for, so more pixels do not make things smaller |
| `font` | 70 to 200, percent | at once |
| `theme` | `light`, `dark` (the image's own) | at once |
| `locale` | `ru-RU`, `en-US`, ... | the next start of the apps level (zygote reads it) |
| `screen` | `WIDTHxHEIGHT`, the most pixels a window gets | a new container: sound and Bluetooth stop for that time, apps installed from an `.apk` are gone |
| `keep` | 10 to 1440 minutes, `always` | the next time the last window closes. Longer than `android_unload` in the profile only; `eidolon-power` still does the unloading |

They are lines of `/etc/eidolon/android-settings`. The values come from the desktop, so
the file is never sourced: every value is checked each time it is read, and one that
does not fit counts as not set. `eidolon-android` asks root over `/run/eidolon-android-ctl.sock`:
`settings` (the values, the defaults, what Android is doing, what needs a restart),
`set KEY VALUE`, `restart apps` and `restart container`. Not yet run on the phone.

## Network

Android has a network of its own with a cable to Arch: `netd` makes it, zygote and the
apps join it, `eidolon-android-mini net` puts `eth0` in it (10.86.0.0/24, DHCP from the
image's dnsmasq, DNS 1.1.1.1 and 8.8.8.8, NAT by iptables-legacy). Apps reach the
internet and the LAN, not the phone's own services. `libeidolon-netd.so` answers two of
netd's start-up checks that the phone's kernel refuses.

## Notifications

`eidolon-android-notify.service` runs with the apps level and shows Android's
notifications on the desktop (`notify-send`); a tap opens the app. It reads
`notification_enqueue` from the event log, so it costs nothing while there are
none. Left out: Android's own, running tasks and their progress, group headers.
They arrive only while the apps level runs and is not frozen (screen off).
An installed APK gets the notification permission without asking.
