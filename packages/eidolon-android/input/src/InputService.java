package org.eidolon.input;

import android.inputmethodservice.InputMethodService;
import android.os.SystemClock;
import android.text.InputType;
import android.view.Display;
import android.view.KeyCharacterMap;
import android.view.KeyEvent;
import android.view.InputDevice;
import android.view.View;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputConnection;

import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;

/** Android's keyboard, with no keys of its own: what is typed on the Arch side comes from
 * eidolon-android-window and goes into the text field, and the window hears when a field has the
 * focus and when an app wants the keyboard up or down, so that Arch's own keyboard comes and goes.
 *
 * To Android it is an ordinary keyboard one pixel high: the system only tells a keyboard that it is
 * wanted once it has a window. Android makes a new InputService when the focus moves to another
 * window (each is a display); what outlives it is in Link. */
public final class InputService extends InputMethodService {
    private Link link;
    private int slot;
    private int type;
    private boolean field, shown, discreet;
    private long downAt;

    @Override
    public void onCreate() {
        super.onCreate();
        link = Link.get(this);
        link.service = this;
    }

    @Override
    public void onDestroy() {
        field = shown = false;
        tell(false);
        if (link.service == this) link.service = null;
        super.onDestroy();
    }

    @Override
    public boolean onEvaluateInputViewShown() {
        super.onEvaluateInputViewShown();
        return true; // also with a hardware keyboard: whether keys are drawn is Arch's to say
    }

    @Override
    public boolean onEvaluateFullscreenMode() {
        return false;
    }

    @Override
    public View onCreateInputView() {
        return new View(this) {
            @Override
            protected void onMeasure(int width, int height) {
                setMeasuredDimension(MeasureSpec.getSize(width), 1);
            }
        };
    }

    /** It takes no room from the app and no touches: Hyprland makes room for Arch's keyboard. */
    @Override
    public void onComputeInsets(Insets out) {
        super.onComputeInsets(out);
        out.contentTopInsets = out.visibleTopInsets = getWindow().getWindow().getDecorView().getHeight();
        out.touchableInsets = Insets.TOUCHABLE_INSETS_REGION;
        out.touchableRegion.setEmpty();
    }

    @Override
    public void onStartInput(EditorInfo info, boolean restarting) {
        super.onStartInput(info, restarting);
        link.service = this;
        slot = slot();
        type = info == null ? InputType.TYPE_NULL : info.inputType;
        field = type != InputType.TYPE_NULL;
        discreet = info != null && (info.imeOptions & EditorInfo.IME_FLAG_NO_PERSONALIZED_LEARNING) != 0;
        tell(false);
    }

    @Override
    public void onFinishInput() {
        super.onFinishInput(); // what was being composed stays as it is
        field = false;
        tell(false);
    }

    @Override
    public void onWindowShown() {
        super.onWindowShown();
        shown = true;
        tell(true);
    }

    @Override
    public void onWindowHidden() {
        super.onWindowHidden();
        shown = false;
        tell(false);
    }

    /** A tap in the field that has the focus: to Android the keyboard is up, and it asks for nothing. */
    @Override
    public void onViewClicked(boolean focusChanged) {
        if (shown) tell(true);
    }

    private void tell(boolean again) {
        if (link.service != this) return;
        link.tell(ByteBuffer.allocate(6).put((byte) slot)
                .put((byte) ((field ? 1 : 0) | (shown ? 2 : 0) | (discreet ? 4 : 0))).putInt(type).array(), again);
    }

    /** The number of the window: eidolon-composer names its displays "eidolon N". 0: none of ours. */
    private int slot() {
        try {
            Display d = getDisplay();
            String name = d == null ? "" : d.getName();
            return name.startsWith("eidolon ") ? Integer.parseInt(name.substring(8).trim()) : 0;
        } catch (UnsupportedOperationException | NumberFormatException e) {
            return 0;
        }
    }

    /** One message of the window (android_input.h has them all). Those for a field start with the
     * number of the window they were typed in: they do not go into another that came to the front. */
    void take(char what, ByteBuffer b) {
        if (what == 'H') {
            requestHideSelf(0);
            return;
        }
        InputConnection ic = getCurrentInputConnection();
        if (ic == null || b.get() != slot) return;
        switch (what) {
            case 'T':
                ic.commitText(text(b), 1);
                break;
            case 'P':
                ic.setComposingText(text(b), 1);
                break;
            case 'E':
                ic.finishComposingText();
                break;
            case 'D':
                ic.beginBatchEdit();
                int before = b.getInt(), after = b.getInt();
                ic.deleteSurroundingText(chars(ic.getTextBeforeCursor(before, 0), before, true),
                        chars(ic.getTextAfterCursor(after, 0), after, false));
                ic.endBatchEdit();
                break;
            case 'K':
                key(ic, b.get(), b.getInt(), b.getInt(), b.getInt());
                break;
            default:
        }
    }

    static String text(ByteBuffer b) {
        return StandardCharsets.UTF_8.decode(b).toString();
    }

    /** How many chars next to the cursor make up this many bytes of UTF-8, whole characters only. */
    static int chars(CharSequence s, int bytes, boolean fromEnd) {
        int n = 0;
        while (s != null && n < s.length()) {
            int c = fromEnd ? Character.codePointBefore(s, s.length() - n) : Character.codePointAt(s, n);
            bytes -= c < 0x80 ? 1 : c < 0x800 ? 2 : c < 0x10000 ? 3 : 4;
            if (bytes < 0) break;
            n += Character.charCount(c);
        }
        return n;
    }

    private void key(InputConnection ic, int action, int code, int repeat, int meta) {
        if (code == KeyEvent.KEYCODE_ENTER && (meta & (KeyEvent.META_SHIFT_ON | KeyEvent.META_CTRL_ON | KeyEvent.META_ALT_ON)) == 0) {
            if (action == KeyEvent.ACTION_DOWN) enter(ic);
            return;
        }
        long now = SystemClock.uptimeMillis();
        if (action == KeyEvent.ACTION_DOWN && repeat == 0) downAt = now;
        ic.sendKeyEvent(new KeyEvent(downAt, now, action, code, repeat, meta, KeyCharacterMap.VIRTUAL_KEYBOARD, 0,
                KeyEvent.FLAG_SOFT_KEYBOARD | KeyEvent.FLAG_KEEP_TOUCH_MODE, InputDevice.SOURCE_KEYBOARD));
    }

    /** Enter does what the field has it for (search, send, next), as on any keyboard of Android. */
    private void enter(InputConnection ic) {
        EditorInfo info = getCurrentInputEditorInfo();
        int action = info == null ? 0 : info.imeOptions & EditorInfo.IME_MASK_ACTION;
        if (action == EditorInfo.IME_ACTION_UNSPECIFIED || action == EditorInfo.IME_ACTION_NONE
                || (info.imeOptions & EditorInfo.IME_FLAG_NO_ENTER_ACTION) != 0) {
            sendDownUpKeyEvents(KeyEvent.KEYCODE_ENTER);
        } else {
            ic.performEditorAction(action);
        }
    }
}
