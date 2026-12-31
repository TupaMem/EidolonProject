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

## How it fits together

```
apps -> PipeWire, sink "Phone" (module pipe-tunnel)
          |  FIFO /run/eidolon-sound/out: s16le, stereo, 48 kHz
eidolon-sound.service: eidolon-aaudio-sink inside Android
          |  AAudio
audioserver -> vendor audio HAL -> ADSP -> speakers, USB headphones
```

- **Start.** `eidolon-android-mini.service` starts at boot and brings
  `eidolon-sound.service` with it. If Android's init ends, both start again.
- **Silence.** PipeWire suspends the sink five seconds after the last sound, and
  three seconds later the player closes its stream: the DSP and the amplifiers
  rest, and `eidolon-power` may suspend the phone. The next sound opens it
  again; what comes meanwhile waits in the FIFO (1.4 s).
- **Two clocks.** PipeWire's timer fills the FIFO, the sound chip empties it. The
  player makes 10 ms blocks a frame longer or shorter to keep about 50 ms there.
- **Volume.** PipeWire's, in software. Android's own stays at 12 of 15
  (`eidolon-audio-volume`).
- **Headphones over Bluetooth** are a sink of BlueZ and do not come this way. They
  have the higher priority, so sound moves to them when they connect.
- **The phone's card in ALSA** is hidden from WirePlumber: opening its raw PCMs
  would get in the HAL's way. USB sound cards stay, so a USB DAC shows up twice,
  as itself and behind "Phone".

- **Phone calls** do not come this way either: the modem and the DSP have their own
  ([CALLS.md](CALLS.md)).
- **A wired headset** is plugged in for Linux, but nobody tells Android, whose framework
  would: its sound server stays on the speaker (from the sources, 2026-12-31).

## Microphone

The other way round: `eidolon-mic.service` runs `eidolon-aaudio-sink --record`,
which writes s16le mono 48 kHz into /run/eidolon-sound/in, PipeWire's source
"Phone mic". Android's microphone is open only while something reads the
source (`journalctl -t sh | grep microphone`).

## Install

Package `eidolon-android` 0.1-21 or newer with `android-tools` 8, Android's images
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

First look: `eidolon-doctor` (rows `android` and `sound`), then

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
| Crackling | the system is late: `HIGH` and `MIDDLE` in `eidolon-aaudio-sink.c`, then `node.latency = 2048/48000` in `eidolon-sound.pipewire.conf` |
| Picture and sound apart | the delay: less in `MIDDLE`, or `AAUDIO_PERFORMANCE_MODE_LOW_LATENCY` (a smaller buffer, more power) |
| The phone does not sleep after music | `cat /proc/asound/card*/pcm*p/sub*/status`: RUNNING without sound means the stream stayed open; `journalctl -u eidolon-sound` |
| The phone's card shows up in `wpctl status` as well | its name: `wpctl inspect ID`, `device.name`, into `eidolon-sound.wireplumber.conf` |
| Sound breaks off when Android's apps go | [ANDROID_APPS.md](ANDROID_APPS.md#two-levels) |

A change in `eidolon-aaudio-sink.c` needs a new `android-tools` (raise `VERSION` in
`android-tools.lock`). To hear it at once:
`bash scripts/host/eidolon-build-aaudio-sink.sh`, then restart `eidolon-android-mini`.
