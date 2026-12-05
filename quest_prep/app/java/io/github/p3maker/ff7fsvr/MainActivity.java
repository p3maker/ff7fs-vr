package io.github.p3maker.ff7fsvr;

import android.app.Activity;
import android.content.Intent;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.provider.Settings;
import android.util.Log;
import android.view.View;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/**
 * Phase-4 probe (SPEC-VR proof 4): checks, on the headset, the platform pieces the prep app needs:
 * storage access, writing the game's OBB folder, apksig signing and a PackageInstaller session.
 * The full build flow replaces this screen in proof 5.
 */
public final class MainActivity extends Activity {
    static final String TAG = "FF7FS_PREP";
    static final File FF7FS_DIR = new File(Environment.getExternalStorageDirectory(), "FF7FS");
    static final File TEST_DIR = new File(FF7FS_DIR, "test");

    private final ExecutorService worker = Executors.newSingleThreadExecutor();
    private final Handler ui = new Handler(Looper.getMainLooper());
    private TextView logView;
    private ScrollView scroll;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        int pad = (int) (16 * getResources().getDisplayMetrics().density);
        root.setPadding(pad, pad, pad, pad);
        addButton(root, "1. Allow access to all files", v -> startActivity(new Intent(
                Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:" + getPackageName()))));
        addButton(root, "2. Allow installing apps", v -> startActivity(new Intent(
                Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:" + getPackageName()))));
        addButton(root, "3. Check storage and the game's OBB folder", v -> run(this::probeStorage));
        addButton(root, "4. Sign test splits (FF7FS/test) and reinstall the game", v -> run(this::signAndInstall));
        logView = new TextView(this);
        logView.setTextIsSelectable(true);
        logView.setTypeface(android.graphics.Typeface.MONOSPACE);
        scroll = new ScrollView(this);
        scroll.addView(logView);
        root.addView(scroll, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));
        setContentView(root);
        log("FF7FS VR Setup (probe). Android " + android.os.Build.VERSION.RELEASE + ", SDK " + android.os.Build.VERSION.SDK_INT);
    }

    private void addButton(LinearLayout root, String text, View.OnClickListener onClick) {
        Button b = new Button(this);
        b.setText(text);
        b.setAllCaps(false);
        b.setOnClickListener(onClick);
        root.addView(b);
    }

    private void run(ThrowingRunnable task) {
        worker.execute(() -> {
            try {
                task.run();
            } catch (Throwable t) {
                log("ERROR: " + t);
                Log.e(TAG, "task failed", t);
            }
        });
    }

    private interface ThrowingRunnable {
        void run() throws Exception;
    }

    void log(String line) {
        Log.i(TAG, line);
        ui.post(() -> {
            logView.append(line + "\n");
            scroll.post(() -> scroll.fullScroll(View.FOCUS_DOWN));
        });
    }

    private void probeStorage() throws Exception {
        log("--- storage");
        log("all files access: " + Environment.isExternalStorageManager());
        log("can request installs: " + getPackageManager().canRequestPackageInstalls());
        String[] names = FF7FS_DIR.list();
        log(FF7FS_DIR + ": " + (names == null ? "not readable / missing" : Arrays.toString(names)));
        File obb = new File(Environment.getExternalStorageDirectory(), "Android/obb/" + GameInstaller.GAME);
        log("game OBB dir: " + obb + " exists=" + obb.isDirectory() + " mkdirs=" + (obb.isDirectory() || obb.mkdirs()));
        File probe = new File(obb, "ff7fs_probe.bin");
        byte[] data = new byte[8 << 20];
        new java.util.Random(7).nextBytes(data);
        long t0 = System.nanoTime();
        try (OutputStream out = new FileOutputStream(probe)) {
            out.write(data);
        }
        byte[] back = new byte[data.length];
        try (InputStream in = new FileInputStream(probe)) {
            int off = 0, n;
            while (off < back.length && (n = in.read(back, off, back.length - off)) > 0) off += n;
        }
        log("OBB write+read 8 MB: " + (Arrays.equals(data, back) ? "OK" : "MISMATCH") + " in "
                + (System.nanoTime() - t0) / 1_000_000 + " ms; delete=" + probe.delete());
    }

    private void signAndInstall() throws Exception {
        log("--- sign + install");
        File[] p12s = TEST_DIR.listFiles((d, n) -> n.endsWith(".p12"));
        if (p12s == null || p12s.length != 1) throw new IllegalStateException("put exactly one .p12 in " + TEST_DIR);
        SigningKey key = SigningKey.load(p12s[0], "android".toCharArray());
        log("key: " + key.certificate.getSubjectX500Principal().getName() + " sha256 "
                + sha256(key.certificate.getEncoded()).substring(0, 16) + "...");
        File out = new File(getCacheDir(), "signed");
        if (!out.isDirectory() && !out.mkdirs()) throw new IllegalStateException("mkdir " + out);
        List<File> signed = new ArrayList<>();
        for (String name : new String[] {GameInstaller.GAME + ".unsigned.apk", "config.arm64_v8a.unsigned.apk"}) {
            File in = new File(TEST_DIR, name);
            File dst = new File(out, name.replace(".unsigned", ""));
            long t0 = System.nanoTime();
            GameInstaller.sign(key, in, dst);
            log("signed " + dst.getName() + " (" + (dst.length() >> 20) + " MB) in " + (System.nanoTime() - t0) / 1_000_000 + " ms");
            signed.add(dst);
        }
        GameInstaller.install(this, signed, true, this::log, intent -> ui.post(() -> startActivity(intent)));
    }

    static String sha256(byte[] data) throws Exception {
        StringBuilder sb = new StringBuilder();
        for (byte b : java.security.MessageDigest.getInstance("SHA-256").digest(data)) sb.append(String.format("%02x", b));
        return sb.toString();
    }
}
