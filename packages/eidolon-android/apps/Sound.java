import android.os.IBinder;

import java.io.BufferedReader;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.lang.reflect.InvocationTargetException;
import java.lang.reflect.Method;
import java.util.Arrays;

/** Android's sound server for CallAudio and Headset: the calls that Android's framework makes to it,
 * by name, so an Android that has changed one says so. */
final class Sound {
    // android.media.AudioSystem and system/audio.h: numbers that Android keeps, its HALs have them too.
    static final int MUSIC = 3;                               // the stream that Arch's sound is
    static final int GONE = 0, THERE = 1;                     // a device's state
    static final int HEADSET = 0x4, HEADPHONES = 0x8, HEADSET_MIC = 0x80000000 | 0x10;

    /** What a line of input asks for: the rest of the "ok" that answers it. */
    interface Words {
        String run(String[] words) throws Exception;
    }

    private static Class<?> audio;

    /** A static call of AudioSystem by its name and the number of its arguments. */
    static int call(String name, Object... args) throws Exception {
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

    /** For what has to be tried and changes nothing when it fails. */
    static void attempt(String name, Object... args) {
        try {
            call(name, args);
        } catch (Exception e) {
            System.err.println(reason(e));
        }
    }

    static Object attributes(int type, String address) throws Exception {
        return Class.forName("android.media.AudioDeviceAttributes").getConstructor(int.class, String.class).newInstance(type, address);
    }

    /** Refused when the device is in that state already. */
    static int connection(int type, String address, int state) throws Exception {
        return call("setDeviceConnectionState", attributes(type, address), state, 0);
    }

    static int property(String name, int otherwise) throws Exception {
        return (Integer) Class.forName("android.os.SystemProperties").getMethod("getInt", String.class, int.class).invoke(null, name, otherwise);
    }

    static String reason(Exception e) {
        Throwable why = e instanceof InvocationTargetException ? e.getCause() : e;
        return String.valueOf(why.getMessage() == null ? why : why.getMessage()).replace('\n', ' ');
    }

    static void open() throws Exception {
        audio = Class.forName("android.media.AudioSystem");
        IBinder server = (IBinder) Class.forName("android.os.ServiceManager")
            .getMethod("waitForService", String.class).invoke(null, "media.audio_policy");
        if (server == null) throw new Exception("no sound server");
        // A new sound server knows nothing of what was asked: end, and the Arch side starts over.
        server.linkToDeath(() -> {
            System.err.println("the sound server ended");
            Runtime.getRuntime().halt(1);
        }, 0);
    }

    /** One line in, one line out: "ok", "ok WHAT" or "error WHY". The end of input is LAST. */
    static void serve(String ready, Words words, String last) throws Exception {
        PrintStream out = new PrintStream(new FileOutputStream(FileDescriptor.out), true);
        out.println(ready);
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in));
        for (String line; (line = in.readLine()) != null;) {
            String answer;
            try {
                answer = "ok" + words.run(line.trim().split(" +"));
            } catch (Exception e) {
                answer = "error " + reason(e);
            }
            out.println(answer);
        }
        words.run(new String[] {last});
        Runtime.getRuntime().halt(0);   // binder's threads would keep it
    }
}
