import android.os.IBinder;

import java.io.BufferedReader;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;

/** The sound of a phone call, for eidolon-call-audio.py on the Arch side (docs/CALLS.md).
 * The voice itself goes between the modem and the sound DSP. What starts and routes it are the
 * calls that Android's framework and radio service make to audioserver, and those are made here:
 * by name, so an Android that has changed one says so. Run by app_process inside the small Android.
 *
 * "ready STEPS LEVEL" comes first: the volume's steps and Android's own first level. Then one line
 * in, one line out ("ok", "ok but: WHAT" or "error WHY"):
 *   start VSID ROUTE LEVEL   the voice of the modem's session VSID on ROUTE
 *   route ROUTE LEVEL        another one: earpiece, speaker, headset, headphones, usb:CARD
 *   volume LEVEL             1 to STEPS
 *   mute on|off              the microphone
 *   unplug                   the headsets of this call are out
 *   stop
 * End of input is a stop, so a call never leaves Android in a call. */
public final class CallAudio {
    // android.media.AudioSystem and system/audio.h: numbers that Android keeps, its HALs have them too.
    private static final int VOICE_CALL = 0;                  // the stream
    private static final int NORMAL = 0, IN_CALL = 2;         // the mode
    private static final int INACTIVE = 1, ACTIVE = 2;        // call_state of Qualcomm's HAL (Telephony.h)
    private static final int PREFERRED = 1;                   // a device's role for a strategy
    private static final int GONE = 0, THERE = 1;             // a device's state
    private static final int EARPIECE = 0x1, SPEAKER = 0x2, HEADSET = 0x4, HEADPHONES = 0x8, USB_HEADSET = 0x4000000;
    private static final int IN = 0x80000000, HEADSET_MIC = IN | 0x10, USB_HEADSET_MIC = IN | 0x2000000;
    private static final int SYSTEM_UID = 1000;               // whose call it is: Android's own

    private static Class<?> audio;
    private static int steps, strategy = -1, device = EARPIECE;
    private static String vsid;                               // of the voice that is on
    private static final List<Object[]> plugged = new ArrayList<>();   // {type, address} that we connected

    /** A static call of AudioSystem by its name and the number of its arguments. */
    private static int call(String name, Object... args) throws Exception {
        for (Method m : audio.getDeclaredMethods()) {
            if (!m.getName().equals(name) || m.getParameterCount() != args.length || !fits(m, args)) continue;
            m.setAccessible(true);
            try {
                Object r = m.invoke(null, args);
                int status = r instanceof Integer ? (Integer) r : 0;
                System.err.println(name + Arrays.toString(args) + ": " + status);
                return status;
            } catch (InvocationTargetException e) {
                throw new Exception(name + ": " + e.getCause());
            }
        }
        throw new NoSuchMethodException("this Android has no AudioSystem." + name + " of this kind");
    }

    private static boolean fits(Method m, Object[] args) {
        Class<?>[] types = m.getParameterTypes();
        for (int i = 0; i < types.length; i++) {
            Class<?> t = types[i] == int.class ? Integer.class : types[i] == boolean.class ? Boolean.class : types[i];
            if (!t.isInstance(args[i])) return false;
        }
        return true;
    }

    private static void must(String what, int status) throws Exception {
        if (status != 0) throw new Exception(what + " refused (" + status + ")");
    }

    private static Object attributes(int type, String address) throws Exception {
        return Class.forName("android.media.AudioDeviceAttributes").getConstructor(int.class, String.class).newInstance(type, address);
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

    private static int property(String name, int otherwise) throws Exception {
        return (Integer) Class.forName("android.os.SystemProperties").getMethod("getInt", String.class, int.class).invoke(null, name, otherwise);
    }

    private static void plug(int type, String address) throws Exception {
        for (Object[] p : plugged) if (p[0].equals(type) && p[1].equals(address)) return;
        // Refused when Android's framework runs and has seen the headset itself: then it stays as it is.
        if (call("setDeviceConnectionState", attributes(type, address), THERE, 0) == 0) plugged.add(new Object[] {type, address});
    }

    private static void unplug() {
        while (!plugged.isEmpty()) {
            Object[] p = plugged.remove(plugged.size() - 1);
            try {
                call("setDeviceConnectionState", attributes((Integer) p[0], (String) p[1]), GONE, 0);
            } catch (Exception e) {
                System.err.println(reason(e));
            }
        }
    }

    private static void volume(int level) throws Exception {
        if (level < 1 || level > steps) throw new Exception("the volume is 1 to " + steps);
        must("the volume", call("setStreamVolumeIndexAS", VOICE_CALL, level, false, device));
    }

    private static void route(String name, int level) throws Exception {
        String address = "";
        int to;
        if (name.equals("earpiece")) to = EARPIECE;
        else if (name.equals("speaker")) to = SPEAKER;
        else if (name.equals("headphones")) plug(to = HEADPHONES, address);
        else if (name.equals("headset")) {
            plug(to = HEADSET, address);
            plug(HEADSET_MIC, address);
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
            must("the route " + name, call("setDevicesRoleForStrategy", strategy, PREFERRED, Collections.singletonList(attributes(to, address))));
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
            must("the volume's range", call("initStreamVolume", VOICE_CALL, 1, steps));
            route(route, level);
        } catch (Exception e) {
            complaint = " but: " + reason(e);
        }
        call("muteMicrophone", false);
        vsid = id;
        // The mode makes AudioPolicy connect the call's two ends, the parameters start the voice.
        int status = call("setPhoneState", IN_CALL, SYSTEM_UID);
        if (status != 0) {
            stop();
            must("the call mode", status);
        }
        status = call("setParameters", "vsid=" + vsid + ";call_state=" + ACTIVE);
        return status == 0 ? complaint : complaint + " but: the voice refused (" + status + ")";
    }

    /** Every step, whatever became of the one before it. */
    private static void stop() {
        if (vsid != null) {
            attempt("setParameters", "vsid=" + vsid + ";call_state=" + INACTIVE);
            attempt("setPhoneState", NORMAL, SYSTEM_UID);
            if (strategy >= 0) attempt("clearDevicesRoleForStrategy", strategy, PREFERRED);
            attempt("muteMicrophone", false);
        }
        vsid = null;
        unplug();
    }

    private static void attempt(String name, Object... args) {
        try {
            call(name, args);
        } catch (Exception e) {
            System.err.println(reason(e));
        }
    }

    private static String reason(Exception e) {
        Throwable why = e instanceof InvocationTargetException ? e.getCause() : e;
        return String.valueOf(why.getMessage() == null ? why : why.getMessage()).replace('\n', ' ');
    }

    private static String run(String[] w) throws Exception {
        switch (w[0] + " " + (w.length - 1)) {
            case "start 3": return start(w[1], w[2], Integer.parseInt(w[3]));
            case "route 2": need(); route(w[1], Integer.parseInt(w[2])); return "";
            case "volume 1": need(); volume(Integer.parseInt(w[1])); return "";
            case "mute 1": need(); must("the microphone", call("muteMicrophone", w[1].equals("on"))); return "";
            case "unplug 0": unplug(); return "";
            case "stop 0": stop(); return "";
            default: throw new Exception("what is " + String.join(" ", w));
        }
    }

    private static void need() throws Exception {
        if (vsid == null) throw new Exception("no call");
    }

    public static void main(String[] args) throws Exception {
        audio = Class.forName("android.media.AudioSystem");
        IBinder server = (IBinder) Class.forName("android.os.ServiceManager")
            .getMethod("waitForService", String.class).invoke(null, "media.audio_policy");
        if (server == null) throw new Exception("no sound server");
        // A new sound server knows nothing of the call: end, and the Arch side starts over.
        server.linkToDeath(() -> {
            System.err.println("the sound server ended");
            Runtime.getRuntime().halt(1);
        }, 0);
        // As AudioService has it. The HAL's calibration has as many levels as the image says.
        steps = property("ro.config.vc_call_vol_steps", 5);
        PrintStream out = new PrintStream(new FileOutputStream(FileDescriptor.out), true);
        out.println("ready " + steps + " " + property("ro.config.vc_call_vol_default", steps * 3 / 4));
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in));
        for (String line; (line = in.readLine()) != null;) {
            String answer;
            try {
                answer = "ok" + run(line.trim().split(" +"));
            } catch (Exception e) {
                answer = "error " + reason(e);
            }
            out.println(answer);
        }
        stop();
        Runtime.getRuntime().halt(0);   // binder's threads would keep it
    }
}
