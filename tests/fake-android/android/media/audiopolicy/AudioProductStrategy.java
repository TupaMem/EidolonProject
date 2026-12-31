package android.media.audiopolicy;
import android.media.AudioAttributes;
import java.util.ArrayList;
public class AudioProductStrategy {
    private final int id;
    private AudioProductStrategy(int id) { this.id = id; }
    public static int native_list_audio_product_strategies(ArrayList<AudioProductStrategy> all) {
        for (int id : new int[] {13, 14, 15}) all.add(new AudioProductStrategy(id));
        return 0;
    }
    public int getId() { return id; }
    public AudioAttributes getAudioAttributesForLegacyStreamType(int stream) { return id == 14 && stream == 0 ? new AudioAttributes() : null; }
}
