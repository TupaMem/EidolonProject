import java.util.ArrayList;
import java.util.List;

/** Tells Android's sound server what is in the headset jack, as Android's framework would, for
 * eidolon-headset.py on the Arch side (docs/SOUND.md). Run by app_process inside the small Android,
 * and only while something is plugged in.
 *
 * "ready" comes first, then one line in, one line out ("ok" or "error WHY"):
 *   headset | headphones | none
 * End of input is "none". */
public final class Headset {
    private static final List<Integer> there = new ArrayList<>();

    private static String set(int... wanted) throws Exception {
        List<Integer> old = new ArrayList<>(there);
        there.clear();
        String wrong = "";
        // First what came, then what went: the other way the sound would pass over the loudspeaker.
        for (int type : wanted) {
            there.add(type);
            // Refused when a phone call has connected it already (CallAudio), or Android's framework.
            if (!old.remove((Integer) type) && Sound.connection(type, "", Sound.THERE) != 0
                    && Sound.call("getDeviceConnectionState", type, "") != Sound.THERE)
                wrong += " " + Integer.toHexString(type);
        }
        for (int type : old) Sound.connection(type, "", Sound.GONE);
        if (!wrong.isEmpty()) throw new Exception("refused:" + wrong);
        return "";
    }

    private static String run(String[] w) throws Exception {
        switch (String.join(" ", w)) {
            case "headset": return set(Sound.HEADSET, Sound.HEADSET_MIC);
            case "headphones": return set(Sound.HEADPHONES);
            case "none": return set();
            default: throw new Exception("what is " + String.join(" ", w));
        }
    }

    public static void main(String[] args) throws Exception {
        Sound.open();
        Sound.serve("ready", Headset::run, "none");
    }
}
