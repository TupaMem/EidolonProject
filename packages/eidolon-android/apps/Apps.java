import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.content.pm.ResolveInfo;
import android.graphics.Bitmap;
import android.graphics.Canvas;
import android.graphics.drawable.Drawable;
import android.os.Looper;

import java.io.File;
import java.io.FileOutputStream;
import java.io.OutputStream;
import java.util.HashSet;

/** Apps DIR: for every app with a launcher icon, "PACKAGE\tNAME" on stdout and DIR/PACKAGE.png.
 * Run by app_process inside the small Android (eidolon-android-mini desktop). */
public final class Apps {
    private static final int SIZE = 192;

    public static void main(String[] args) throws Exception {
        Looper.prepareMainLooper();
        Class<?> thread = Class.forName("android.app.ActivityThread");
        Object main = thread.getMethod("systemMain").invoke(null);
        Context context = (Context) thread.getMethod("getSystemContext").invoke(main);
        PackageManager pm = context.getPackageManager();
        new File(args[0]).mkdirs();
        Intent launcher = new Intent(Intent.ACTION_MAIN).addCategory(Intent.CATEGORY_LAUNCHER);
        HashSet<String> seen = new HashSet<>();
        for (ResolveInfo app : pm.queryIntentActivities(launcher, 0)) {
            String pkg = app.activityInfo.packageName;
            if (!seen.add(pkg)) continue;
            Drawable icon = app.loadIcon(pm);
            Bitmap bitmap = Bitmap.createBitmap(SIZE, SIZE, Bitmap.Config.ARGB_8888);
            icon.setBounds(0, 0, SIZE, SIZE);
            icon.draw(new Canvas(bitmap));
            try (OutputStream out = new FileOutputStream(args[0] + "/" + pkg + ".png")) {
                bitmap.compress(Bitmap.CompressFormat.PNG, 100, out);
            }
            System.out.println(pkg + "\t" + app.loadLabel(pm).toString().replace('\t', ' ').replace('\n', ' '));
        }
        System.exit(0); // the system context leaves threads behind
    }
}
