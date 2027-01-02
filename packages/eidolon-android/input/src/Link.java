package org.eidolon.input;

import android.content.ClipData;
import android.content.ClipDescription;
import android.content.ClipboardManager;
import android.content.Context;
import android.net.LocalSocket;
import android.net.LocalSocketAddress;
import android.os.Handler;
import android.os.HandlerThread;
import android.os.Looper;
import android.os.PersistableBundle;
import android.os.Process;
import android.util.Log;

import java.io.DataInputStream;
import java.io.IOException;
import java.nio.ByteBuffer;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;

/** The socket to eidolon-android-window, and the clipboard, which all windows share: one for the
 * whole of Android. A message is a letter, the length of the rest (4 bytes, big endian), the rest.
 *
 * Nothing here looks at the clock: it is tried to connect when Android has something to tell, which
 * is the case with every window that opens. */
final class Link {
    private static final String TAG = "eidolon-input";
    private static final String PATH = "/mnt/eidolon/sock/input";
    private static final int MAX = 1 << 18; // the window has the same limit
    private static Link one;

    /** The one Android uses now; null while it has none. Main thread only, as all but the socket. */
    InputService service;

    private final Handler main = new Handler(Looper.getMainLooper());
    private final Handler out;
    private final ClipboardManager clipboard;
    private byte[] state = {0, 0, 0, 0, 0, 0};
    private String echo; // what was put there for Arch and need not go back
    private LocalSocket socket; // thread "out" only

    static Link get(Context c) {
        if (one == null) one = new Link(c.getApplicationContext());
        return one;
    }

    private Link(Context c) {
        HandlerThread t = new HandlerThread("out");
        t.start();
        out = new Handler(t.getLooper());
        clipboard = c.getSystemService(ClipboardManager.class);
        clipboard.addPrimaryClipChangedListener(this::copied);
    }

    /** Which window has the field and what it wants (the window's 'F'). */
    void tell(byte[] now, boolean again) {
        boolean news = again || !Arrays.equals(now, state);
        state = now;
        out.post(() -> {
            if (connect(now) || !news) return; // a new connection starts with this message
            write('F', now);
        });
    }

    private boolean connect(byte[] first) {
        if (socket != null) return false;
        LocalSocket s = new LocalSocket();
        try {
            s.connect(new LocalSocketAddress(PATH, LocalSocketAddress.Namespace.FILESYSTEM));
            // The folder is open to all: an app that listens there gets nothing typed or copied.
            if (s.getPeerCredentials().getUid() >= Process.FIRST_APPLICATION_UID) throw new IOException("an app listens there");
            DataInputStream in = new DataInputStream(s.getInputStream());
            socket = s;
            new Thread(() -> read(s, in), "in").start();
        } catch (IOException e) {
            close(s);
            return true; // no window, no one to tell
        }
        write('F', first);
        return true;
    }

    private void write(char what, byte[] body) {
        if (socket == null) return;
        try {
            socket.getOutputStream().write(ByteBuffer.allocate(5 + body.length).put((byte) what).putInt(body.length).put(body).array());
        } catch (IOException e) {
            close(socket);
            socket = null;
        }
    }

    private void read(LocalSocket s, DataInputStream in) {
        try {
            while (true) {
                char what = (char) in.readUnsignedByte();
                int n = in.readInt();
                if (n < 0 || n > MAX + 16) throw new IOException("a message of " + n + " bytes");
                byte[] body = new byte[n];
                in.readFully(body);
                main.post(() -> take(what, ByteBuffer.wrap(body)));
            }
        } catch (IOException e) {
            out.post(() -> {
                close(s);
                if (socket == s) socket = null;
            });
        }
    }

    private static void close(LocalSocket s) {
        try {
            s.close();
        } catch (IOException e) {
            Log.w(TAG, e);
        }
    }

    private void take(char what, ByteBuffer b) {
        try {
            if (what == 'C') paste(b.get() != 0, InputService.text(b));
            else if (service != null) service.take(what, b);
        } catch (RuntimeException e) { // one bad message, or an app that went away: the keyboard stays
            Log.w(TAG, "message " + what, e);
        }
    }

    /** Arch's clipboard to Android. */
    private void paste(boolean secret, String text) {
        ClipData clip = ClipData.newPlainText(null, text);
        if (secret) {
            PersistableBundle extras = new PersistableBundle();
            extras.putBoolean(ClipDescription.EXTRA_IS_SENSITIVE, true);
            clip.getDescription().setExtras(extras);
        }
        echo = text;
        clipboard.setPrimaryClip(clip);
    }

    /** Android's clipboard to Arch: text only. */
    private void copied() {
        ClipData clip = clipboard.getPrimaryClip();
        CharSequence s = clip == null || clip.getItemCount() == 0 ? null : clip.getItemAt(0).getText();
        if (s == null || s.length() == 0) return;
        String text = s.toString(), was = echo;
        echo = null;
        if (text.equals(was)) return;
        PersistableBundle extras = clip.getDescription().getExtras();
        boolean secret = extras != null && extras.getBoolean(ClipDescription.EXTRA_IS_SENSITIVE);
        byte[] raw = text.getBytes(StandardCharsets.UTF_8);
        if (raw.length > MAX) {
            Log.w(TAG, "too long for Arch's clipboard: " + raw.length + " bytes");
            return;
        }
        byte[] body = ByteBuffer.allocate(1 + raw.length).put((byte) (secret ? 1 : 0)).put(raw).array();
        out.post(() -> write('C', body));
    }
}
