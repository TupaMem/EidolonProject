import android.os.IBinder;

/** ImeHere DISPLAY_ID...: text fields of these displays have their keyboard on the same display.
 * Android's default for a second display is a keyboard on the first one, which here has no window
 * and nobody to draw it. Android keeps this for a display that is plugged again. Run by app_process
 * inside the small Android (eidolon-android-mini open). */
public final class ImeHere {
    private static final int LOCAL = 0; // WindowManager.DISPLAY_IME_POLICY_LOCAL

    public static void main(String[] args) throws Exception {
        IBinder b = (IBinder) Class.forName("android.os.ServiceManager").getMethod("getService", String.class).invoke(null, "window");
        Object wm = Class.forName("android.view.IWindowManager$Stub").getMethod("asInterface", IBinder.class).invoke(null, b);
        for (String id : args)
            wm.getClass().getMethod("setDisplayImePolicy", int.class, int.class).invoke(wm, Integer.parseInt(id), LOCAL);
        System.exit(0);
    }
}
