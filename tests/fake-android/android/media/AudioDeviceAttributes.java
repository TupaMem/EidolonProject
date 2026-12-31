package android.media;
public class AudioDeviceAttributes {
    private final String text;
    public AudioDeviceAttributes(int nativeType, String address) { text = Integer.toHexString(nativeType) + "@" + address; }
    public String toString() { return text; }
}
