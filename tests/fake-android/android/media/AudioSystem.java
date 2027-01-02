package android.media;
import java.util.List;
/** Android's sound server for tests/test_calls.py: says on stderr what it was asked ("audio: ..."). REFUSE names
 * a call that fails. The names and arguments are those of LineageOS 23.2 and 24.0, private ones too. */
public class AudioSystem {
    private static int said(String name, Object... args) {
        StringBuilder s = new StringBuilder("audio: " + name);
        for (Object a : args) s.append(' ').append(a);
        System.err.println(s);
        return name.equals(System.getenv("REFUSE")) ? -38 : 0;
    }
    /** MEDIA: the level that the media stream has on every device. */
    public static int getStreamVolumeIndex(int stream, int device) { return Integer.parseInt(System.getenv().getOrDefault("MEDIA", "9")); }
    /** CONNECTED: devices that somebody else has connected. */
    public static int getDeviceConnectionState(int device, String address) {
        return System.getenv().getOrDefault("CONNECTED", "").matches("(.* )?" + Integer.toHexString(device) + "( .*)?") ? 1 : 0;
    }
    public static int setPhoneState(int state) { throw new IllegalStateException("not this one"); }
    public static int setPhoneState(int state, int uid) { return said("setPhoneState", state, uid); }
    public static int setParameters(String pairs) { return said("setParameters", pairs); }
    public static int muteMicrophone(boolean on) { return said("muteMicrophone", on); }
    public static int initStreamVolume(int stream, int min, int max) { return said("initStreamVolume", stream, min, max); }
    public static int setStreamVolumeIndexAS(int stream, int index, boolean muted, int device) {
        return said("setStreamVolumeIndex", stream, index, muted, Integer.toHexString(device));
    }
    public static int setDevicesRoleForStrategy(int strategy, int role, List<AudioDeviceAttributes> devices) {
        return said("setDevicesRole", strategy, role, devices);
    }
    private static int setDevicesRoleForStrategy(int strategy, int role, int[] types, String[] addresses) { throw new IllegalStateException(); }
    public static int clearDevicesRoleForStrategy(int strategy, int role) { return said("clearDevicesRole", strategy, role); }
    public static int setDeviceConnectionState(AudioDeviceAttributes device, int state, int codec) {
        return said("setDeviceConnectionState", device, state, codec);
    }
}
