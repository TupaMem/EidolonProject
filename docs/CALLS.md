# The sound of phone calls (2026-12-31)

Written and tested without the phone. **Not run on it yet.** Calls themselves (dialling,
ringing, hanging up) are ModemManager's and GNOME Calls'; this is what makes both sides heard.

```
 the other side -- network -- modem <==== voice ====> sound DSP -- earpiece, speaker, headset, microphones
                                |                        ^
                          ModemManager                   | starts and routes it
                                |                   vendor audio HAL
                 calls, D-Bus   v                        ^
   GNOME Calls --------> eidolon-call-audio              | AudioSystem: mode, parameters, route, volume
        speaker, mute       (user service)          audioserver
                                |                        ^
                                +-- socket --> CallAudio, in the small Android
```

The voice never comes to Linux: no PipeWire, no FIFO, no delay of ours. The modem and the DSP
have a way of their own, and Android only says when it starts, where it goes and how loud it
is. So this needs no kernel change and nothing of the phone's closed radio services: only the
HAL level of the small Android, which runs from boot for Arch's sound anyway.

## What is asked of Android

Exactly what LineageOS's framework and radio service ask of the same sound server
(`packages/eidolon-android/apps/CallAudio.java`, through `android.media.AudioSystem` by name):

1. `initStreamVolume`, `setStreamVolumeIndexAS`: the call's volume, in the image's own steps.
2. `setDevicesRoleForStrategy`: the route. What is in the jack is connected by `eidolon-headset`, in a
   call or not ([SOUND.md](SOUND.md#headsets)); this service looks at its `/run/eidolon-headset/jack`.
3. `setPhoneState(IN_CALL)`: AudioPolicy connects the call's two ends in the HAL.
4. `setParameters("vsid=...;call_state=2")`: the HAL starts the voice of that modem session.

At the end `call_state=1`, the normal mode, and all of it back. The end of the connection does the
same, so a crash of anything on the Arch side does not leave Android in a call. If the sound
server ends during a call, the service starts the sound again.

| What it rests on | Known from |
| --- | --- |
| `vsid` and `call_state` start the voice, once the mode is IN_CALL and the route is there | source of Qualcomm's HAL for this chip, `Telephony.cpp` (`LineageOS/android_hardware_qcom_audio-ar`, `lineage-24.0-caf-sm8750`). The phone's image has OPlus's own build of that library, which is closed |
| The loudspeaker needs a device role. `setForceUse`, the old way, no longer counts for calls | `Engine.cpp` of audiopolicy, LineageOS 23.2 and 24.0 |
| Root may make these calls without Android's framework | `NativePermissionController.cpp`; the media volume is set the same way and works on the phone |
| The names and arguments of the calls | `AudioSystem.java` of LineageOS 23.2 and 24.0. Another version that changes one is named in the log |
| The earpiece, both telephony ports and 9 steps of volume | `audio_module_config_primary.xml` and `odm.prop` of LineageOS's device trees for the phone |
| The switches of an analog headset | the same trees: `config_useDevInputEventForAudioJack`, `qcom,msm-mbhc-usbc-audio-supported` |

**Not known until a call is made on the phone:** that the closed HAL takes the call like its
source does, that this modem's voice is session `0x11C05000`, and how loud it is.

## LTE, 2G and 3G

The network and the modem choose the way of a call, and the DSP gets it on the same session:
the HAL has one for each SIM and none of its own for LTE. So the sound is the same work on
every network. Whether there *is* a call is not:

- **Calls over LTE (VoLTE)** need IMS. Android runs `imsdaemon`, `ims-dataservice-daemon` and a radio
  service for it; here nobody does, and the modem answers questions about IMS with `InvalidOperation`
  ([POWER.md](POWER.md)). Take it that there is no VoLTE here.
- **Then the modem goes to 2G or 3G for the call** and back to LTE after it (CS fallback). That needs an
  operator that still has them; mobile data stops for that time on 2G.
- `eidolon-power modem-trial 10 csvoice` asks the modem for just that, calls over 2G and 3G only.

If a call does not come about at all, `mmcli -m any --voice-list-calls` and
`journalctl -u ModemManager` say why, and nothing on this page helps.

## Use

GNOME Calls' buttons for the loudspeaker and the microphone work as they are: the service
is on the bus what `callaudiod` was (`org.mobian_project.CallAudio`). callaudiod itself looks for a sound
card with a voice profile, and its authors have given it up. A call starts at the ear, or
in the headset that is plugged in; plugging one in during the call moves it there.

```sh
eidolon-call                       # what the call is on, how loud, what went wrong
eidolon-call speaker on            # or off
eidolon-call mic off               # or on
eidolon-call volume up             # down, or a number
eidolon-call try speaker           # call mode for 5 s without a call: does Android take it?
eidolon-call log                   # every request to Android and its answer (0 is good)
```

The volume is kept for the ear, the loudspeaker and headsets each. For shells: the same values are in
`$XDG_RUNTIME_DIR/eidolon-call.json` while a call has the sound; hyprphone's volume keys and its dark
screen at the ear use it.

| Headset | |
| --- | --- |
| Wired, analog (USB-C to 3.5 mm without a chip, or USB-C earphones of that kind) | on |
| USB with a sound chip | off: `usb_headset = "on"` in the profile. The DSP would drive it itself; when that fails, the call is silent |
| Bluetooth | not yet. The call stays on the phone. BlueZ has the headset, while the DSP has the voice, and the two have no way to each other so far |

Other sound during a call (a notification) plays where the call is, and on the earpiece and in a
headset it is muted: no program here pauses music for a call, and it would be loud at the ear. After the
call it is as loud in the headset as before.

## On the phone

It is in the base set of new images. A phone that is already installed gets
`eidolon-android` 0.1-38 with `android-tools` 13 (`eidolon-android-fetch`) and `eidolon-calls`, then a restart.

1. `eidolon-doctor`, rows `android` and `calls`.
2. `eidolon-call try`, then `eidolon-call try speaker`: both lines end in `ok`. `eidolon-call log` has the answers.
3. A call to a number that talks (the operator's), then one with a person, for the microphone.

| What you see | What to turn |
| --- | --- |
| `try` says `no answer`, or the log `the small Android ... not running` | `systemctl status eidolon-android-mini eidolon-call-audio.socket` |
| `AudioSystem.NAME of this kind` in the log | this Android has another call for it: compare `CallAudio.java` with its `AudioSystem.java` |
| All `ok`, the call is up, and silence both ways | the other session: `vsid = 0x11DC5000` in `[calls]` of `/usr/lib/eidolon/profile/soc.toml`, then `systemctl --user restart eidolon-call-audio` |
| Still silence | `eidolon-android-mini exec /system/bin/logcat -d` during the call: `AHAL_Telephony_QTI` (`start call`, `pal stream open failed`), `PAL`, `APM_AudioPolicyManager` (`updateCallRouting`) |
| Heard at the ear only, whatever the button says | `setDevicesRoleForStrategy` in the log: its answer and the strategy's number |
| The other side hears nothing | `eidolon-call mic on`; then `muteMicrophone` in the log |
| `no headset now`, with one plugged in | `systemctl status eidolon-headset`, `cat /run/eidolon-headset/jack` ([SOUND.md](SOUND.md#try-it)) |
| The first second is missing | Android's Java starts with the ringing or the dialling; `ready` in the log says when it was there |
| Sound of apps stays at the ear after a call | `eidolon-call try` ends the call mode; else `systemctl restart eidolon-android-mini` |
| Calls' buttons do nothing | `busctl --user status org.mobian_project.CallAudio`: is it `python3` or `callaudiod`? |

**Off:** `systemctl --user mask --now eidolon-call-audio`, back with `unmask` and `start`. **Gone:**
`sudo pacman -R eidolon-calls`. Calls work as before then, without sound. Nothing is written to the
phone's partitions, and a restart puts all of Android's sound back.

## Profile

`[calls]` in `profiles/soc/*.toml` (the chip) or `profiles/device/*.toml` (the phone, which wins):

| Key | |
| --- | --- |
| `vsid` | the modem's voice session at the DSP |
| `usb_headset` | `on` or `off` |

A phone whose HAL wants other parameters than Qualcomm's needs its own in `start()` of `CallAudio.java`;
the mode, the route and the volume are Android's and the same everywhere.

## Left

- Bluetooth headsets: the HAL has ports for them (`bt_sco`), but expects Android's own Bluetooth to
  hold the link. The other way is the call's sound through PipeWire (`telephony_rx`, `in_call_music`).
- The processor stays awake during a call; Android lets it sleep.
