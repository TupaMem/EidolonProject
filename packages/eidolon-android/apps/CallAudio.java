import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;

/** The sound of a phone call, for eidolon-call-audio.py on the Arch side (docs/CALLS.md).
 * The voice itself goes between the modem and the sound DSP. What starts and routes it are the
 * calls that Android's framework and radio service make to audioserver, and those are made here
 * (Sound). Run by app_process inside the small Android.
 *
 * "ready STEPS LEVEL" comes first: the volume's steps and Android's own first level. Then one line
 * in, one line out ("ok", "ok but: WHAT" or "error WHY"):
 *   start VSID ROUTE LEVEL   the voice of the modem's session VSID on ROUTE
 *   route ROUTE LEVEL        another one: earpiece, speaker, headset, headphones, usb:CARD
 *   volume LEVEL             1 to STEPS
 *   mute on|off              the microphone
 *   unplug                   the headset is out
 *   stop
 * End of input is a stop, so a call never leaves Android in a call. */
public final class CallAudio {
    // android.media.AudioSystem and system/audio.h: numbers that Android keeps, its HALs have them too.
    private static final int VOICE_CALL = 0;                  // the stream
    private static final int NORMAL = 0, IN_CALL = 2;         // the mode
    private static final int INACTIVE = 1, ACTIVE = 2;        // call_state of Qualcomm's HAL (Telephony.h)
    private static final int PREFERRED = 1;                   // a device's role for a strategy
    private static final int EARPIECE = 0x1, SPEAKER = 0x2, USB_HEADSET = 0x4000000, USB_HEADSET_MIC = 0x80000000 | 0x2000000;
    private static final int SYSTEM_UID = 1000;               // whose call it is: Android's own

    private static int steps, strategy = -1, device = EARPIECE;
    private static String vsid;                               // of the voice that is on
    private static final List<Object[]> plugged = new ArrayList<>();   // {type, address} that we connected
    private static final int[] JACK = {Sound.HEADSET, Sound.HEADPHONES};
    private static int[] media;                               // JACK's levels of the media volume before the call

    private static void must(String what, int status) throws Exception {
        if (status != 0) throw new Exception(what + " refused (" + status + ")");
    }

    /** The strategy that voice calls belong to. AudioService, whom AudioProductStrategy's own list asks, is not there. */
    private static int voiceStrategy() throws Exception {
        Class<?> type = Class.forName("android.media.audiopolicy.AudioProductStrategy");
        ArrayList<Object> all = new ArrayList<>();
        Method list = type.getDeclaredMethod("native_list_audio_product_strategies", ArrayList.class);
        list.setAccessible(true);
        list.invoke(null, all);
        for (Object s : all)
            if (type.getMethod("getAudioAttributesForLegacyStreamType", int.class).invoke(s, VOICE_CALL) != null)
                return (Integer) type.getMethod("getId").invoke(s);
        throw new Exception("no strategy for calls among " + all.size());
    }

    private static void plug(int type, String address) throws Exception {
        for (Object[] p : plugged) if (p[0].equals(type) && p[1].equals(address)) return;
        // Refused when it is there: what is in the jack is connected by Headset, call or not. In a
        // call this is only the faster of the two.
        if (Sound.connection(type, address, Sound.THERE) == 0) plugged.add(new Object[] {type, address});
    }

    /** At the end of a call only the USB headset goes, which is Linux's own outside of one. What is in
     * the jack stays for the music, until Headset takes it away. */
    private static void unplug(boolean jackToo) {
        for (int i = plugged.size() - 1; i >= 0; i--) {
            Object[] p = plugged.get(i);
            if (!jackToo && p[1].equals("")) continue;
            plugged.remove(i);
            try {
                Sound.connection((Integer) p[0], (String) p[1], Sound.GONE);
            } catch (Exception e) {
                System.err.println(Sound.reason(e));
            }
        }
    }

    /** No program on the Arch side pauses music for a call, and in the headset it would play over the voice. */
    private static void hushMedia() throws Exception {
        media = new int[JACK.length];
        for (int i = 0; i < JACK.length; i++) {
            int level = Sound.call("getStreamVolumeIndex", Sound.MUSIC, JACK[i]);
            // 0 is what a call that was killed has left.
            media[i] = level > 0 ? level : Sound.property("eidolon.headset_volume", 0);
            Sound.call("setStreamVolumeIndexAS", Sound.MUSIC, 0, false, JACK[i]);
        }
    }

    private static void unhushMedia() {
        for (int i = 0; media != null && i < JACK.length; i++)
            if (media[i] > 0) Sound.attempt("setStreamVolumeIndexAS", Sound.MUSIC, media[i], false, JACK[i]);
        media = null;
    }

    private static void volume(int level) throws Exception {
        if (level < 1 || level > steps) throw new Exception("the volume is 1 to " + steps);
        must("the volume", Sound.call("setStreamVolumeIndexAS", VOICE_CALL, level, false, device));
    }

    private static void route(String name, int level) throws Exception {
        String address = "";
        int to;
        if (name.equals("earpiece")) to = EARPIECE;
        else if (name.equals("speaker")) to = SPEAKER;
        else if (name.equals("headphones")) plug(to = Sound.HEADPHONES, address);
        else if (name.equals("headset")) {
            plug(to = Sound.HEADSET, address);
            plug(Sound.HEADSET_MIC, address);
        } else if (name.matches("usb:[0-9]{1,2}")) {
            address = "card=" + name.substring(4) + ";device=0";
            plug(to = USB_HEADSET, address);
            plug(USB_HEADSET_MIC, address);
        } else throw new Exception("no route " + name);
        int before = device;
        device = to;
        try {
            volume(level);   // first: the new device must not start at the level it had
            if (strategy < 0) strategy = voiceStrategy();
            // Not setForceUse: Android 16's engine no longer looks at it for calls (Engine.cpp, STRATEGY_PHONE).
            must("the route " + name, Sound.call("setDevicesRoleForStrategy", strategy, PREFERRED, Collections.singletonList(Sound.attributes(to, address))));
        } catch (Exception e) {
            device = before;
            throw e;
        }
    }

    /** What Android refuses here is said, and the rest is done all the same: a call with a wrong volume is
     * better than none. Only without the call mode there is nothing. */
    private static String start(String session, String route, int level) throws Exception {
        String complaint = "";
        if (vsid != null) stop();
        String id = Long.toString(Long.decode(session));
        try {
            hushMedia();
        } catch (Exception e) {
            System.err.println(Sound.reason(e));
        }
        try {
            must("the volume's range", Sound.call("initStreamVolume", VOICE_CALL, 1, steps));
            route(route, level);
        } catch (Exception e) {
            complaint = " but: " + Sound.reason(e);
        }
        Sound.call("muteMicrophone", false);
        vsid = id;
        // The mode makes AudioPolicy connect the call's two ends, the parameters start the voice.
        int status = Sound.call("setPhoneState", IN_CALL, SYSTEM_UID);
        if (status != 0) {
            stop();
            must("the call mode", status);
        }
        status = Sound.call("setParameters", "vsid=" + vsid + ";call_state=" + ACTIVE);
        return status == 0 ? complaint : complaint + " but: the voice refused (" + status + ")";
    }

    /** Every step, whatever became of the one before it. */
    private static void stop() {
        if (vsid != null) {
            Sound.attempt("setParameters", "vsid=" + vsid + ";call_state=" + INACTIVE);
            Sound.attempt("setPhoneState", NORMAL, SYSTEM_UID);
            if (strategy >= 0) Sound.attempt("clearDevicesRoleForStrategy", strategy, PREFERRED);
            Sound.attempt("muteMicrophone", false);
        }
        vsid = null;
        unhushMedia();
        unplug(false);
    }

    private static String run(String[] w) throws Exception {
        switch (w[0] + " " + (w.length - 1)) {
            case "start 3": return start(w[1], w[2], Integer.parseInt(w[3]));
            case "route 2": need(); route(w[1], Integer.parseInt(w[2])); return "";
            case "volume 1": need(); volume(Integer.parseInt(w[1])); return "";
            case "mute 1": need(); must("the microphone", Sound.call("muteMicrophone", w[1].equals("on"))); return "";
            case "unplug 0": unplug(true); return "";
            case "stop 0": stop(); return "";
            default: throw new Exception("what is " + String.join(" ", w));
        }
    }

    private static void need() throws Exception {
        if (vsid == null) throw new Exception("no call");
    }

    public static void main(String[] args) throws Exception {
        Sound.open();
        // As AudioService has it. The HAL's calibration has as many levels as the image says.
        steps = Sound.property("ro.config.vc_call_vol_steps", 5);
        Sound.serve("ready " + steps + " " + Sound.property("ro.config.vc_call_vol_default", steps * 3 / 4), CallAudio::run, "stop");
    }
}
