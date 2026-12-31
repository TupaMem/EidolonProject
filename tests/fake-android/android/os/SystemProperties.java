package android.os;
public class SystemProperties {
    public static int getInt(String key, int otherwise) { return key.equals("ro.config.vc_call_vol_steps") ? 9 : otherwise; }
}
