package io.github.p3maker.ff7fsvr;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.content.res.ColorStateList;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.Typeface;
import android.net.Uri;
import android.os.Bundle;
import android.os.Environment;
import android.os.Handler;
import android.os.Looper;
import android.os.Process;
import android.os.StatFs;
import android.provider.Settings;
import android.text.Editable;
import android.text.InputType;
import android.util.Log;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.zip.ZipFile;

import io.github.p3maker.ff7fsvr.Style.State;

/**
 * FF7FS VR Setup: builds the game for this headset from the user's own files and installs it.
 *
 *  1. Permissions: all files access (read FF7FS/, write the game's OBB folder) and installing
 *     apps; the process restarts once after the second one (RestartActivity).
 *  2. FF7FS/ff7fs-1.0.28-dlc.zip: the XAPK of version 1.0.28 and the 35 DLC paks; or a NoxPlayer
 *     backup (.npbk, or its extracted .vmdk) of the user's install, read without making the zip.
 *  3. The game's signing key: kept in the app (files/keys/game.p12) with a copy in FF7FS/, or
 *     imported from a .p12 in FF7FS/ (e.g. the key of a game installed from a PC build). Android
 *     only updates an installed app with the key that signed it.
 *  4. Build (quest_prep/prep_pipeline.py in the embedded CPython), sign (apksig), install
 *     (PackageInstaller): an update keeps the installed 1.1 GB obbassets split.
 */
public final class MainActivity extends Activity implements PrepBridge.Listener {
    static final String TAG = "FF7FS_PREP";
    static final String EXTRA_RESTARTED = "restarted";
    static final File SDCARD = Environment.getExternalStorageDirectory();
    static final File FF7FS_DIR = new File(SDCARD, "FF7FS");
    static final File OBB_DIR = new File(SDCARD, "Android/obb/" + GameInstaller.GAME);
    static final String ZIP_NAME = "ff7fs-1.0.28-dlc.zip";
    static final String[] BACKUP_SUFFIXES = {".npbk", ".vmdk"};
    static final String XAPK_MEMBER = "ff7fs-1.0.28.xapk";
    static final String KEY_BACKUP = "ff7fs-game-key.p12";
    static final char[] KEY_PASSWORD = "android".toCharArray();
    static final long GB = 1L << 30;
    static final String[] STAGES = {"Game files", "Catalog and paks", "In-game server", "Game APK", "DLC and install"};
    private static final int MAX_LOG_CHARS = 60_000;

    /** A build is running (kept across activity instances of the same process). */
    private static volatile boolean busy;
    /** Result of the last build in this process: null (none), true or false. */
    private static volatile Boolean lastResult;

    private final Handler ui = new Handler(Looper.getMainLooper());
    private Style style;
    private Style.Step permStep, zipStep, keyStep, gameStep, spaceStep;
    private Button buildBtn, openBtn, detailsBtn;
    private TextView hintView, stageTitle, stageDetail, logView;
    private LinearLayout progressCard, logCard;
    private ProgressBar progressBar;
    private ScrollView logScroll;

    // The state shown by refresh()
    private File zip;
    private SigningKey key;
    private File keyToImport;
    private GameInstaller.Installed game;
    private boolean full, blocked;

    // ---------------------------------------------------------------- screen

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        style = new Style(this);
        getWindow().setStatusBarColor(Style.BG);
        getWindow().setNavigationBarColor(Style.BG);

        LinearLayout column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);
        int widthPx = Math.min(getResources().getDisplayMetrics().widthPixels - style.dp(48), style.dp(760));
        ScrollView page = new ScrollView(this);
        page.setBackgroundColor(Style.BG);
        page.setFillViewport(true);
        FrameLayout center = new FrameLayout(this);
        center.setPadding(0, style.dp(28), 0, style.dp(28));
        center.addView(column, new FrameLayout.LayoutParams(widthPx, FrameLayout.LayoutParams.WRAP_CONTENT,
                Gravity.CENTER_HORIZONTAL));
        page.addView(center);

        column.addView(header());
        TextView intro = style.text(this, 14.5f, Style.MUTED, Typeface.DEFAULT);
        intro.setText("Builds the game for this headset from your own copy of it (" + ZIP_NAME
                + ", or a NoxPlayer backup of your install, in the FF7FS folder) and installs it. Nothing is downloaded: everything happens here, offline.");
        column.addView(intro, style.spaced(14));

        LinearLayout steps = style.card(this);
        permStep = addStep(steps, "Permissions", false);
        zipStep = addStep(steps, "Game files", true);
        keyStep = addStep(steps, "Signing key", true);
        gameStep = addStep(steps, "Game on this headset", true);
        spaceStep = addStep(steps, "Free space", true);
        column.addView(steps, style.spaced(20));

        buildBtn = style.button(this, "Build and install the game", true);
        buildBtn.setOnClickListener(v -> startBuild());
        column.addView(buildBtn, style.spaced(22));
        hintView = style.text(this, 13, Style.MUTED, Typeface.DEFAULT);
        hintView.setGravity(Gravity.CENTER_HORIZONTAL);
        column.addView(hintView, style.spaced(8));

        progressCard = style.card(this);
        stageTitle = style.text(this, 15.5f, Style.TEXT, Style.MEDIUM);
        progressCard.addView(stageTitle);
        progressBar = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progressBar.setProgressTintList(ColorStateList.valueOf(Style.ACCENT));
        progressBar.setProgressBackgroundTintList(ColorStateList.valueOf(Style.DISABLED));
        progressBar.setMax(STAGES.length * 100);
        progressCard.addView(progressBar, style.spaced(10));
        stageDetail = style.text(this, 13, Style.MUTED, Typeface.DEFAULT);
        progressCard.addView(stageDetail, style.spaced(6));
        progressCard.setVisibility(View.GONE);
        column.addView(progressCard, style.spaced(18));

        openBtn = style.button(this, "Open the game", false);
        openBtn.setOnClickListener(v -> {
            Intent launch = getPackageManager().getLaunchIntentForPackage(GameInstaller.GAME);
            if (launch != null) startActivity(launch);
        });
        LinearLayout.LayoutParams openLp = style.spaced(14);
        openLp.width = LinearLayout.LayoutParams.WRAP_CONTENT;
        openLp.gravity = Gravity.CENTER_HORIZONTAL;
        column.addView(openBtn, openLp);

        detailsBtn = style.button(this, "Show details", false);
        detailsBtn.setBackground(null);
        detailsBtn.setTextColor(Style.MUTED);
        detailsBtn.setOnClickListener(v -> showDetails(logCard.getVisibility() != View.VISIBLE));
        LinearLayout.LayoutParams detailsLp = style.spaced(18);
        detailsLp.width = LinearLayout.LayoutParams.WRAP_CONTENT;
        detailsLp.gravity = Gravity.CENTER_HORIZONTAL;
        column.addView(detailsBtn, detailsLp);

        logCard = style.card(this);
        logView = style.text(this, 11, Style.MUTED, Typeface.MONOSPACE);
        logView.setTextIsSelectable(true);
        logView.setText("", TextView.BufferType.EDITABLE);
        logScroll = new ScrollView(this);
        logScroll.setNestedScrollingEnabled(true);
        logScroll.addView(logView);
        logCard.addView(logScroll, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT, style.dp(300)));
        logCard.setVisibility(View.GONE);
        column.addView(logCard, style.spaced(6));

        TextView footer = style.text(this, 12, Style.MUTED, Typeface.DEFAULT);
        footer.setGravity(Gravity.CENTER_HORIZONTAL);
        footer.setText("A community preservation project, free and open source (GPL-3.0). Not affiliated with "
                + "Square Enix. Uses your own copy of the game.");
        column.addView(footer, style.spaced(24));

        setContentView(page);
        PrepBridge.listener = this;
        log("FF7FS VR Setup " + versionName() + " on Android " + android.os.Build.VERSION.RELEASE);
    }

    /** The optional banner (assets/prep/banner.jpg, see build_prep_app.py), then the title. */
    private View header() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        Bitmap banner = null;
        try (java.io.InputStream in = getAssets().open("prep/banner.jpg")) {
            banner = BitmapFactory.decodeStream(in);
        } catch (IOException ignored) {
            // no banner in this build: the title row has the emblem
        }
        if (banner != null) {
            ImageView image = new ImageView(this);
            image.setImageBitmap(banner);
            image.setAdjustViewBounds(true);
            image.setScaleType(ImageView.ScaleType.FIT_CENTER);
            image.setBackground(style.rounded(android.graphics.Color.WHITE, 16, 0));
            image.setClipToOutline(true);
            box.addView(image, new LinearLayout.LayoutParams(LinearLayout.LayoutParams.MATCH_PARENT,
                    LinearLayout.LayoutParams.WRAP_CONTENT));
        }
        LinearLayout row = new LinearLayout(this);
        row.setGravity(Gravity.CENTER_VERTICAL);
        if (banner == null) {
            TextView emblem = style.text(this, 26, Style.ACCENT, Style.BOLD);
            emblem.setText("◆");
            emblem.setGravity(Gravity.CENTER);
            emblem.setBackground(style.rounded(Style.CARD, 14, Style.ACCENT_DIM));
            row.addView(emblem, new LinearLayout.LayoutParams(style.dp(52), style.dp(52)));
        }
        LinearLayout texts = new LinearLayout(this);
        texts.setOrientation(LinearLayout.VERTICAL);
        texts.setPadding(banner == null ? style.dp(16) : 0, 0, 0, 0);
        TextView title = style.text(this, 26, Style.TEXT, Style.BOLD);
        title.setText("FF7FS VR Setup");
        TextView subtitle = style.text(this, 13, Style.ACCENT, Style.MEDIUM);
        subtitle.setText("FINAL FANTASY VII THE FIRST SOLDIER · Meta Quest");
        subtitle.setLetterSpacing(0.04f);
        texts.addView(title);
        texts.addView(subtitle);
        row.addView(texts);
        box.addView(row, style.spaced(banner == null ? 0 : 18));
        return box;
    }

    private Style.Step addStep(LinearLayout card, String name, boolean divider) {
        if (divider) card.addView(style.divider(this));
        Style.Step step = style.new Step(this, name);
        card.addView(step.root);
        return step;
    }

    private void showDetails(boolean show) {
        logCard.setVisibility(show ? View.VISIBLE : View.GONE);
        detailsBtn.setText(show ? "Hide details" : "Show details");
        if (show) logScroll.post(() -> logScroll.fullScroll(View.FOCUS_DOWN));
    }

    @Override
    protected void onResume() {
        super.onResume();
        refresh();
    }

    private String versionName() {
        try {
            return getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
        } catch (Exception e) {
            return "?";
        }
    }

    // ---------------------------------------------------------------- state

    private void refresh() {
        boolean storage = Environment.isExternalStorageManager();
        boolean installs = getPackageManager().canRequestPackageInstalls();
        boolean obb = storage && installs && obbWritable();
        if (storage && installs && !obb && !busy && !getIntent().getBooleanExtra(EXTRA_RESTARTED, false)) {
            log("Restarting to reach the game's OBB folder...");
            startActivity(new Intent(this, RestartActivity.class).putExtra(RestartActivity.EXTRA_PID, Process.myPid()));
            return;
        }

        // 1. Permissions
        if (!storage) {
            permStep.set(State.TODO, "Allow access to all files: the app reads the FF7FS folder and writes the game's data.");
            permStep.action("Allow", v -> startActivity(new Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION,
                    Uri.parse("package:" + getPackageName()))));
        } else if (!installs) {
            permStep.set(State.TODO, "Allow this app to install apps: it installs the game it builds.");
            permStep.action("Allow", v -> startActivity(new Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES,
                    Uri.parse("package:" + getPackageName()))));
        } else if (!obb) {
            permStep.set(State.ERROR, "The game's data folder is not writable. Close and reopen this app.");
            permStep.action(null, null);
        } else {
            permStep.set(State.OK, "Files and installs allowed.");
            permStep.action(null, null);
        }

        // 2. Game files
        zip = null;
        if (!storage) {
            zipStep.set(State.WAIT, "Waiting for file access.");
        } else {
            String[] problem = new String[1];
            zip = findZip(problem);
            if (zip != null) zipStep.set(State.OK, "FF7FS/" + zip.getName() + " · "
                    + (isBackup(zip.getName()) ? "NoxPlayer backup · " : "") + gb(zip.length()));
            else zipStep.set(State.TODO, problem[0]);
        }

        // 3. Signing key
        key = null;
        keyToImport = null;
        boolean keyOk = false;
        if (!storage) {
            keyStep.set(State.WAIT, "Waiting for file access.");
        } else {
            try {
                String text = chooseKey();
                keyOk = keyToImport == null;
                keyStep.set(keyOk ? State.OK : State.TODO, text);
            } catch (Exception e) {
                keyStep.set(State.ERROR, e.getMessage());
            }
        }
        keyStep.action(keyToImport != null ? "Import" : null, v -> askKeyPassword());

        // 4. Game on this headset
        blocked = false;
        full = true;
        try {
            game = GameInstaller.installed(this);
        } catch (Exception e) {
            game = null;
        }
        if (game == null) {
            gameStep.set(State.OK, "Not installed yet: it will be installed.");
        } else if (key == null && keyToImport == null) {
            blocked = true;
            gameStep.set(State.ERROR, "Installed and signed with a key this app does not have. Put that key (.p12) in "
                    + "FF7FS, or uninstall the game in the headset's Settings (this deletes its data on the headset).");
        } else if (key != null && !game.signedBy(key)) {
            blocked = true;
            gameStep.set(State.ERROR, "Installed and signed with another key (" + fingerprint(game.signer) + "). Put "
                    + "that key (.p12) in FF7FS, or uninstall the game in the headset's Settings (this deletes its "
                    + "data on the headset).");
        } else {
            full = !game.hasObbAssets;
            gameStep.set(State.OK, "Version " + game.versionName + " installed: "
                    + (full ? "it will be reinstalled." : "it will be updated (your data stays)."));
        }

        // 5. Free space
        long free = new StatFs(getFilesDir().getPath()).getAvailableBytes();
        long need = (full ? 5 : 3) * GB + (dlcCopied() ? 0 : 3 * GB);
        spaceStep.set(free >= need ? State.OK : State.TODO, gb(free) + " free · about " + gb(need) + " needed");

        boolean ready = storage && installs && obb && zip != null && keyOk && !blocked;
        buildBtn.setEnabled(ready && !busy);
        buildBtn.setText(busy ? "Working…" : game != null && !blocked ? "Rebuild and update the game"
                : "Build and install the game");
        if (busy) hintView.setText("Keep the headset on. This takes a few minutes.");
        else if (Boolean.TRUE.equals(lastResult)) hintView.setText("Done. The game is installed and ready.");
        else if (Boolean.FALSE.equals(lastResult)) hintView.setText("The last build stopped. Show details to see why.");
        else if (ready) hintView.setText("Takes a few minutes. The first build also copies the DLC (about 3 GB).");
        else hintView.setText("Complete the steps above to continue.");
        openBtn.setVisibility(game != null && !busy && !blocked ? View.VISIBLE : View.GONE);
    }

    private static String gb(long bytes) {
        return String.format(Locale.US, "%.1f GB", bytes / (double) GB);
    }

    private static String fingerprint(java.security.cert.X509Certificate cert) {
        try {
            return "SHA-256 " + PrepBridge.sha256(cert.getEncoded()).substring(0, 16).toUpperCase(Locale.ROOT) + "…";
        } catch (Exception e) {
            return "unknown";
        }
    }

    private static boolean obbWritable() {
        if (!OBB_DIR.isDirectory() && !OBB_DIR.mkdirs()) return false;
        File probe = new File(OBB_DIR, ".ff7fs_probe");
        try (FileOutputStream out = new FileOutputStream(probe)) {
            out.write(1);
        } catch (IOException e) {
            return false;
        }
        return probe.delete();
    }

    private static boolean dlcCopied() {
        String[] names = new File(OBB_DIR, "PersistentDownloadDir").list();
        return names != null && names.length >= 35;
    }

    static boolean isBackup(String name) {
        String lower = name.toLowerCase(Locale.ROOT);
        for (String suffix : BACKUP_SUFFIXES) if (lower.endsWith(suffix)) return true;
        return false;
    }

    /** The game files: FF7FS/ff7fs-1.0.28-dlc.zip, another single .zip, or else a single NoxPlayer backup. */
    private static File findZip(String[] problem) {
        File named = new File(FF7FS_DIR, ZIP_NAME);
        File[] zips = named.isFile() ? new File[] {named}
                : FF7FS_DIR.listFiles((d, n) -> n.toLowerCase(Locale.ROOT).endsWith(".zip"));
        if (zips == null || zips.length == 0) {
            File[] backups = FF7FS_DIR.listFiles((d, n) -> isBackup(n));
            if (backups != null && backups.length == 1) return backups[0];
            problem[0] = backups != null && backups.length > 1
                    ? "Several NoxPlayer backups in FF7FS: keep only the one with the game."
                    : "Copy " + ZIP_NAME + ", or a NoxPlayer backup (.npbk) of your install, into the FF7FS "
                    + "folder of the headset (see the README).";
            return null;
        }
        if (zips.length > 1) {
            problem[0] = "Several .zip files in FF7FS: name yours " + ZIP_NAME + ".";
            return null;
        }
        try (ZipFile z = new ZipFile(zips[0])) {
            if (z.getEntry(XAPK_MEMBER) == null) {
                problem[0] = zips[0].getName() + " does not contain " + XAPK_MEMBER + ".";
                return null;
            }
        } catch (IOException e) {
            problem[0] = zips[0].getName() + " cannot be read: " + e.getMessage();
            return null;
        }
        return zips[0];
    }

    private File appKeyFile() {
        return new File(getFilesDir(), "keys/game.p12");
    }

    /** Sets key or keyToImport; returns the step's text. */
    private String chooseKey() throws Exception {
        File appKey = appKeyFile();
        if (appKey.isFile()) {
            key = SigningKey.load(appKey, KEY_PASSWORD);
            return fingerprint(key.certificate);
        }
        File backup = new File(FF7FS_DIR, KEY_BACKUP);
        File[] p12s = backup.isFile() ? new File[] {backup}
                : FF7FS_DIR.listFiles((d, n) -> n.toLowerCase(Locale.ROOT).endsWith(".p12"));
        if (p12s == null || p12s.length == 0) {
            return "A new key will be created, with a copy in FF7FS/" + KEY_BACKUP + ".";
        }
        if (p12s.length > 1) throw new Exception("Several .p12 files in FF7FS: keep only the game's key.");
        try {
            importKey(p12s[0], KEY_PASSWORD);
            return "Imported from FF7FS/" + p12s[0].getName() + " · " + fingerprint(key.certificate);
        } catch (Exception e) {
            keyToImport = p12s[0];
            return "FF7FS/" + p12s[0].getName() + " is protected by a password.";
        }
    }

    private void importKey(File p12, char[] password) throws Exception {
        SigningKey k = SigningKey.load(p12, password);
        k.save(appKeyFile(), KEY_PASSWORD);
        key = k;
        log("Key imported from " + p12 + ": " + fingerprint(k.certificate));
    }

    private void askKeyPassword() {
        File p12 = keyToImport;
        if (p12 == null) return;
        EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        new AlertDialog.Builder(this)
                .setTitle("Password of " + p12.getName())
                .setView(input)
                .setPositiveButton("Import", (d, w) -> {
                    try {
                        importKey(p12, input.getText().toString().toCharArray());
                    } catch (Exception e) {
                        log("Could not open " + p12.getName() + ": " + e.getMessage());
                    }
                    refresh();
                })
                .setNegativeButton("Cancel", null)
                .show();
    }

    // ---------------------------------------------------------------- build and install

    private void startBuild() {
        if (busy) return;
        busy = true;
        lastResult = null;
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        progressCard.setVisibility(View.VISIBLE);
        progressBar.setProgress(0);
        progress(0, STAGES.length, "Starting");
        refresh();
        File zipFile = zip;
        boolean fullInstall = full;
        new Thread(null, () -> {
            boolean started = false;
            try {
                started = buildAndInstall(zipFile, fullInstall);
            } catch (Throwable t) {
                log("ERROR: " + t);
                Log.e(TAG, "build failed", t);
            }
            if (!started) finished(false);
        }, "ff7fs-prep", 8L << 20).start();  // the stack size CPython expects of a main thread
    }

    /** Returns true when the install session was committed (finished() comes from its callback). */
    private boolean buildAndInstall(File zipFile, boolean fullInstall) throws Exception {
        SigningKey signingKey = key;
        if (signingKey == null) {
            signingKey = SigningKey.generate(appKeyFile(), KEY_PASSWORD);
            File backup = new File(FF7FS_DIR, KEY_BACKUP);
            signingKey.save(backup, KEY_PASSWORD);
            log("New signing key " + fingerprint(signingKey.certificate) + ", copy in " + backup + ". Keep a copy of "
                    + "it: updating the game needs this key.");
        }
        List<String> args = new ArrayList<>(Arrays.asList("--apk", getApplicationInfo().sourceDir, "--zip",
                zipFile.getPath(), "--obb", OBB_DIR.getPath()));
        if (fullInstall) args.add("--full");
        File preview = getExternalFilesDir("season-art");  // readable over USB, for checking the art
        if (preview != null) args.add("--preview-dir=" + preview.getPath());
        File settings = new File(FF7FS_DIR, "settings.ini");
        if (settings.isFile()) args.add("--settings=" + settings.getPath());
        long t0 = System.nanoTime();
        int code = PrepBridge.run(this, "quest_prep/prep_pipeline.py", args.toArray(new String[0]));
        if (code != 0) {
            log("The build failed (exit code " + code + ").");
            return false;
        }
        File prep = PrepBridge.prepDir(this);
        JSONObject report = new JSONObject(PrepBridge.readText(new File(prep, "repo/build/prep/report.json")));
        JSONObject splits = report.getJSONObject("splits");
        File apks = new File(prep, "repo/build/prep/apks");
        File signedDir = new File(getCacheDir(), "signed");
        PrepBridge.deleteTree(signedDir);
        if (!signedDir.isDirectory() && !signedDir.mkdirs()) throw new IOException("mkdir " + signedDir);
        List<File> signed = new ArrayList<>();
        for (Iterator<String> it = splits.keys(); it.hasNext(); ) {
            String name = it.next();
            File unsigned = new File(apks, splits.getJSONObject(name).getString("file"));
            File out = new File(signedDir, name);
            progress(4, STAGES.length, "Signing " + name);
            GameInstaller.sign(signingKey, unsigned, out);
            //noinspection ResultOfMethodCallIgnored
            unsigned.delete();
            signed.add(out);
        }
        log(String.format(Locale.US, "Built and signed in %.0f s", (System.nanoTime() - t0) / 1e9));
        progress(4, STAGES.length, "Installing: confirm in the dialog if Android asks");
        GameInstaller.install(this, signed, !fullInstall, this::log, intent -> ui.post(() -> startActivity(intent)),
                ok -> {
                    PrepBridge.deleteTree(signedDir);
                    finished(ok);
                });
        return true;
    }

    private void finished(boolean ok) {
        // The unwrapped XAPK (1.3 GB) is rebuilt from the zip or the backup when needed.
        PrepBridge.deleteTree(new File(PrepBridge.prepDir(this), "repo/build/cache"));
        busy = false;
        lastResult = ok;
        ui.post(() -> {
            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            stageTitle.setText(ok ? "✓  The game is installed" : "✕  The build stopped");
            stageTitle.setTextColor(ok ? Style.ACCENT : Style.ERROR);
            stageDetail.setText(ok ? "Open it from here or from the headset's library." : "Show details for the log.");
            progressBar.setProgress(ok ? progressBar.getMax() : progressBar.getProgress());
            if (!ok) showDetails(true);
            refresh();
        });
    }

    // ---------------------------------------------------------------- PrepBridge.Listener

    @Override
    public void log(String line) {
        Log.i(TAG, line);
        ui.post(() -> {
            Editable text = logView.getEditableText();
            text.append(line).append('\n');
            if (text.length() > MAX_LOG_CHARS) text.delete(0, text.length() - MAX_LOG_CHARS);
            if (logCard.getVisibility() == View.VISIBLE) logScroll.post(() -> logScroll.fullScroll(View.FOCUS_DOWN));
        });
    }

    /** stage: 0-based, of the pipeline's stages (prep_pipeline.STAGES); the last one also covers install. */
    @Override
    public void progress(int stage, int stages, String text) {
        ui.post(() -> {
            int s = Math.min(stage, STAGES.length - 1);
            stageTitle.setTextColor(Style.TEXT);
            stageTitle.setText("Step " + (s + 1) + " of " + STAGES.length + " · " + STAGES[s]);
            stageDetail.setText(text);
            progressBar.setProgress(Math.max(progressBar.getProgress(), s * 100 + 50));
        });
    }

    @Override
    public void error(String traceback) {
        Log.e(TAG, traceback);
        ui.post(() -> showDetails(true));
    }
}
