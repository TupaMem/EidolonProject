# Arch's sound through Android

PipeWire's sink "Phone" plays through Android's sound server, which drives the
vendor's audio HAL: speakers, amplifier protection, what is plugged in. The
sound server runs on the HAL level of the small Android
([ANDROID_APPS.md](ANDROID_APPS.md#two-levels)), so apps are not needed for it.

**The service has not run on a phone yet** (2026-12-25). Playing through the
sound server has, by hand.

| Part | Checked |
| --- | --- |
| The player: 500 ppm between the two clocks, silence, a sound server that restarts or is not there yet | tests, with a stand-in for AAudio (`tests/test_android_services.py`) |
| PipeWire makes the sink "Phone" from this configuration and a tone comes out of the FIFO whole | real PipeWire 1.0.5 and WirePlumber 0.4 on a PC; Arch has newer ones |
| WirePlumber leaves the phone's own card alone | its documentation; the card's name is a guess |
| Units, start at boot, delay | read, not run |
| Big blocks [in the dark](#in-the-dark) | the service with real PipeWire 1.6.12 on a PC, the player with a stand-in for AAudio (`tests/test_sound_rest.py`, `tests/test_android_services.py`). Not run on a phone |
| A wired headset ([below](#headsets)) | service, Java and the call service with stand-ins for the jack and for Android's sound server (`tests/test_headset.py`). Not run on a phone |

## How it fits together

```
apps -> PipeWire, sink "Phone" (module pipe-tunnel)
          |  FIFO /run/eidolon-sound/out: s16le, stereo, 48 kHz
eidolon-sound.service: eidolon-aaudio-sink inside Android
          |  AAudio
audioserver -> vendor audio HAL -> ADSP -> speakers, wired headset
          ^
eidolon-headset.service: what is in the jack
```

- **Start.** `eidolon-android-mini.service` starts at boot and brings
  `eidolon-sound.service` with it. If Android's init ends, both start again.
- **Silence.** PipeWire suspends the sink five seconds after the last sound, and
  three seconds later the player closes its stream: the DSP and the amplifiers
  rest, and `eidolon-power` may suspend the phone. The next sound opens it
  again; what comes meanwhile waits in the FIFO (1.4 s).
- **Two clocks.** PipeWire's timer fills the FIFO, the sound chip empties it. The
  player makes 10 ms blocks a frame longer or shorter to keep about 50 ms there.
- **Volume.** PipeWire's, in software. Android's own stays at 12 of 15, in a wired
  headset at 9 (`eidolon-audio-volume`).
- **Headphones over Bluetooth** are a sink of BlueZ and do not come this way. They
  have the higher priority, so sound moves to them when they connect.
- **The phone's card in ALSA** is hidden from WirePlumber: opening its raw PCMs
  would get in the HAL's way. USB sound cards stay
  ([below](#headsets)).

- **With the screen dark** the sound comes in bigger blocks ([below](#in-the-dark)).
- **Phone calls** do not come this way either: the modem and the DSP have their own
  ([CALLS.md](CALLS.md)).

## In the dark

Every block of music wakes PipeWire, the program that plays and our player. With the screen on a
block is what the program asks for: 1024 or 2048 frames mostly, so 47 or 23 times a second. While the
screen is dark it is 4096, 12 times a second. Since 2027-01-02, never run on a phone.

- **Who does it:** `eidolon-sound-rest.service` of the desktop's user. Five seconds after the
  backlight went to 0 it watches PipeWire, and while "Phone" plays it raises PipeWire's smallest block
  (`clock.min-quantum` of the metadata "settings") in steps of 256 frames, in about 5 s. With
  the screen on it is asleep and watches nothing.
- **Why in steps:** a program keeps a little more than one block ready and learns of a bigger one
  only when it comes. In one jump from 2048 to 4096 a program with 100 ms of reserve, as Firefox
  asks for, left a gap of 85 ms; in steps there was none. For the steps
  PipeWire may no longer round a block to a power of two (`clock.power-of-two-quantum = false`), so
  with the screen on a block is now exactly what a program asks for, 1200 in place of 1024 for example.
- **Light, or anything that minds a delay, ends it with the next block:** something records (a call
  over the internet, a memo), another output is in use as well (Bluetooth, USB), a program asks for less
  than 11 ms, or an ALSA program has a buffer that cannot hold the block.
- **The player** sees the big blocks come, makes its stream in Android bigger and writes each one
  whole, so it wakes once for each. The delay of the clocks is then read from the stream, not from the FIFO.
- **Delay.** A louder or a paused song is heard at the next block: by the sizes in the code
  60 to 145 ms after the change, plus what Android's own mixer holds. With the screen on it is 130 to
  150 ms, as before, because there FIFO and stream are both kept filled.
- **Not for it:** phone calls (not in PipeWire), and headphones over Bluetooth.

**What stays:** Android's mixer wakes 25 times a second while anything plays, in the open source of
Qualcomm's HAL for this chip (`DeepBufferPlayback`, 40 ms). Going around it would mean sending the
music to the sound DSP compressed (the HAL takes FLAC). Not written.

**See it**, with music on:

```sh
cat /run/user/*/eidolon-sound-rest     # what it does now, and why
journalctl --user -u eidolon-sound-rest
journalctl -b -u eidolon-sound | grep blocks
```

and in numbers with `eidolon-power measure` ([POWER.md](POWER.md#music-in-the-dark)).

**Off:** `systemctl --user mask --now eidolon-sound-rest`, or `dark_block = 0` in `[sound]` of
`/usr/lib/eidolon/profile/soc.toml` and `systemctl --user restart eidolon-sound-rest`. Up to 8192 is
possible there: 6 blocks a second, 85 ms more delay at most.

## Microphone

The other way round: `eidolon-mic.service` runs `eidolon-aaudio-sink --record`,
which writes s16le mono 48 kHz into /run/eidolon-sound/in, PipeWire's source
"Phone mic". Android's microphone is open only while something reads the
source (`journalctl -t sh | grep microphone`).

## Headsets

| | Outside of a call | In a call ([CALLS.md](CALLS.md)) |
| --- | --- | --- |
| Wired, analog: USB-C to 3.5 mm without a chip, or USB-C earphones of that kind | through "Phone", since 2026-12-31 | yes |
| USB with a sound chip | a sink of its own in PipeWire | off by default |
| Bluetooth | a sink of BlueZ | not yet |

**Wired.** The kernel's switches say what is plugged in, and on a phone Android's framework
passes it on to the sound server. That framework does not run here, so sound and microphone
stayed with the phone. The device alone is not enough either: the sound server has a media
volume for each output, and one that nobody set is 0. So:

- `eidolon-headset.service` waits at the sound card's input device "Headset Jack" and says
  in `/run/eidolon-headset/jack` what is in it: `headset`, `headphones` or nothing.
- While something is, `Headset` of `eidolon-apps.jar` runs in the small Android and has it
  connected in the sound server (`AudioSystem.setDeviceConnectionState`, as Android's framework
  does). Its end disconnects it, so a service that stops or crashes leaves the sound on the speaker.
- The sound server moves music and microphone by itself. For a stream that plays, AAudio reports
  "disconnected"; the player opens it anew, and what comes meanwhile waits in the FIFO. That is a
  short gap, and the last moment that the old stream still held is lost. The microphone is opened
  anew in the same way.
- Out of the jack, sound goes on **from the speaker**. Android's players would pause; ours do not know.

**How loud.** PipeWire has one volume for "Phone", whatever is plugged in. Under it Android's own is
9 of 15 for a headset, the level up to which LineageOS counts it as safe on this chip's OnePlus
phones (`config_safe_media_volume_index`, 18 of 30). At PipeWire's 100 % that is all there is; for
more, `HEADSET_VOLUME=` up to 15 in `/etc/eidolon/android.conf`, then restart `eidolon-android-mini`.

**Sleep.** Nothing here wakes the phone. The service has no timer, and in the kernel's sources the
buttons of a headset are another input device ("Button Jack", `wcd-mbhc-v2.c`), which it does not
open. Android's Java takes memory only while something is in the jack.

**USB with a chip.** These are Linux's own: WirePlumber makes a sink and a source of them and ranks
them above "Phone" and Bluetooth (from the source of its `alsa.lua`), so sound moves there when
they are plugged in, unless another output was chosen by hand. Android is not told, or two would open one
card. Not tried on the phone; it needs the port in host mode and the kernel's `snd-usb-audio`.

### Try it

```sh
systemctl status eidolon-headset      # and with something plugged in:
cat /run/eidolon-headset/jack
journalctl -b -u eidolon-headset      # "Android: ok"
```

| What you see | What to turn |
| --- | --- |
| "no headset jack" in the journal | no input device with the switch 2 (`SW_HEADPHONE_INSERT`): `grep -B9 SW= /proc/bus/input/devices` |
| The jack stays empty | the adapter has a chip of its own (`cat /proc/asound/cards` has a new card: see USB above), or the kernel did not take it: `dmesg \| grep -i mbhc`. Headphones of high impedance count as "lineout" there, and OnePlus's kernel does not report those |
| `Android: error refused` | the HAL does not take the device: `eidolon-android-mini exec /system/bin/logcat -d -s APM_AudioPolicyManager AHAL_Module_QTI DeviceHalAidl` |
| `Android: ok`, and silence | `eidolon.warning` in `eidolon-android-mini status`; `eidolon-android-mini exec /system/bin/dumpsys media.audio_policy`, the volume of `AUDIO_STREAM_MUSIC` for `AUDIO_DEVICE_OUT_WIRED_HEADSET` |
| `Android: ok`, and still the speaker | the same `dumpsys`: "Available output devices" |
| Sound and headset are gone after a crash of Android's sound server | its volumes went with it, the speaker's too: `systemctl restart eidolon-android-mini` |

**Off:** `sudo systemctl mask --now eidolon-headset`, back with `unmask` and `start`. Then all sound
stays with the phone, and a call does not know the headset either.

## Install

Package `eidolon-android` 0.1-21 or newer with `android-tools` 8 (0.1-38 with 13 for a wired headset, 0.1-40 with 15 for big blocks in the dark), Android's images
in `/var/lib/eidolon/android/images`, and the user in the group `audio`
(`eidolon-desktop` does that). Then a reboot, or:

```
systemctl daemon-reload
eidolon-android-fetch
systemctl restart eidolon-android-mini
systemctl --user restart pipewire wireplumber
wpctl status
```

## If it behaves differently on the phone

First look: `eidolon-doctor` (rows `android` and `sound`, which names what is in the headset jack), then

```
systemctl status eidolon-android-mini eidolon-sound
journalctl -b -u eidolon-sound
eidolon-android-mini exec /data/local/tmp/eidolon-aaudio-sink --sine 3
eidolon-android-mini exec /system/bin/logcat -d -s AAudio AudioFlinger APM_AudioPolicyManager
```

The tone goes past PipeWire: if you hear it, the fault is on Arch's side.

| What you see | What to turn |
| --- | --- |
| No tone, no error | `AUDIO_VOLUME` in the profile, `eidolon-audio-volume` |
| `open: ...` in the journal, again and again silent | the sound server has not started: `eidolon-android-mini status`. The sound card came too late? `WAIT_FILES` |
| No sink "Phone" in `wpctl status` | `ls -l /run/eidolon-sound/out` (group `audio`) and `journalctl --user -u pipewire`. The module gives up when it cannot open the FIFO; start PipeWire again |
| The sink is there and silent | `eidolon-sound` runs? Is another sink the default (`wpctl set-default`)? |
| Crackling or gaps, only with the screen dark | `systemctl --user stop eidolon-sound-rest`: gone? Then a smaller `dark_block`, 3072, or none |
| Crackling | the system is late: `HIGH` and `MIDDLE` in `eidolon-aaudio-sink.c`, then `node.latency = 2048/48000` in `eidolon-sound.pipewire.conf` |
| Picture and sound apart | the delay: less in `MIDDLE`, or `AAUDIO_PERFORMANCE_MODE_LOW_LATENCY` (a smaller buffer, more power) |
| The phone does not sleep after music | `cat /proc/asound/card*/pcm*p/sub*/status`: RUNNING without sound means the stream stayed open; `journalctl -u eidolon-sound` |
| The phone's card shows up in `wpctl status` as well | its name: `wpctl inspect ID`, `device.name`, into `eidolon-sound.wireplumber.conf` |
| Sound breaks off when Android's apps go | [ANDROID_APPS.md](ANDROID_APPS.md#two-levels) |

A change in `eidolon-aaudio-sink.c` needs a new `android-tools` (raise `VERSION` in
`android-tools.lock`). To hear it at once:
`bash scripts/host/eidolon-build-aaudio-sink.sh`, then restart `eidolon-android-mini`.
