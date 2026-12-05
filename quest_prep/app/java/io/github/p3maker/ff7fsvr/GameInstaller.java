package io.github.p3maker.ff7fsvr;

import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.IntentFilter;
import android.content.pm.PackageInfo;
import android.content.pm.PackageInstaller;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.os.Build;

import com.android.apksig.ApkSigner;
import com.android.apksig.ApkVerifier;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.security.cert.CertificateFactory;
import java.security.cert.X509Certificate;
import java.util.Arrays;
import java.util.Collections;
import java.util.List;
import java.util.function.Consumer;

/** Signs the game's APK splits with apksig and installs them with a PackageInstaller session. */
public final class GameInstaller {
    public static final String GAME = "com.square_enix.android_googleplay.ff7fsww";
    static final String ACTION_STATUS = "io.github.p3maker.ff7fsvr.INSTALL_STATUS";

    private GameInstaller() {}

    /** The installed game: its signing certificate and whether it has the obbassets split. */
    static final class Installed {
        final X509Certificate signer;
        final boolean hasObbAssets;
        final String versionName;

        Installed(X509Certificate signer, boolean hasObbAssets, String versionName) {
            this.signer = signer;
            this.hasObbAssets = hasObbAssets;
            this.versionName = versionName;
        }

        boolean signedBy(SigningKey key) {
            return signer != null && signer.equals(key.certificate);
        }
    }

    /** null when the game is not installed. */
    static Installed installed(Context ctx) throws Exception {
        PackageInfo info;
        try {
            info = ctx.getPackageManager().getPackageInfo(GAME, PackageManager.GET_SIGNING_CERTIFICATES);
        } catch (PackageManager.NameNotFoundException e) {
            return null;
        }
        X509Certificate signer = null;
        if (info.signingInfo != null && !info.signingInfo.hasMultipleSigners()) {
            Signature[] history = info.signingInfo.getSigningCertificateHistory();
            if (history != null && history.length > 0) {
                signer = (X509Certificate) CertificateFactory.getInstance("X.509")
                        .generateCertificate(new java.io.ByteArrayInputStream(history[history.length - 1].toByteArray()));
            }
        }
        String[] splits = info.applicationInfo.splitNames;
        boolean obb = splits != null && Arrays.asList(splits).contains("obbassets");
        return new Installed(signer, obb, info.versionName);
    }

    /** v1 + v2 + v3 signature, like the PC build (apksigner --min-sdk-version 25). */
    public static void sign(SigningKey key, File unsigned, File signed) throws Exception {
        ApkSigner.SignerConfig signer = new ApkSigner.SignerConfig.Builder(
                "ff7fs-quest", key.privateKey, Collections.singletonList(key.certificate)).build();
        new ApkSigner.Builder(Collections.singletonList(signer))
                .setInputApk(unsigned)
                .setOutputApk(signed)
                .setMinSdkVersion(25)
                .setV1SigningEnabled(true)
                .setV2SigningEnabled(true)
                .setV3SigningEnabled(true)
                .setV4SigningEnabled(false)
                .build()
                .sign();
        ApkVerifier.Result result = new ApkVerifier.Builder(signed).setMinCheckedPlatformVersion(25).build().verify();
        if (!result.isVerified()) throw new IOException("apksig verify failed for " + signed.getName() + ": " + result.getErrors());
    }

    /**
     * Installs the splits as one session. inheritExisting keeps the installed splits that are not
     * given (like adb install-multiple -p), e.g. the unchanged 1.1 GB obbassets split.
     */
    public static void install(Context ctx, List<File> splits, boolean inheritExisting, Consumer<String> log,
                               Consumer<Intent> needsUserAction, Consumer<Boolean> onDone) throws IOException {
        PackageInstaller pi = ctx.getPackageManager().getPackageInstaller();
        PackageInstaller.SessionParams params = new PackageInstaller.SessionParams(
                inheritExisting ? PackageInstaller.SessionParams.MODE_INHERIT_EXISTING
                        : PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        params.setAppPackageName(GAME);
        if (Build.VERSION.SDK_INT >= 31) {
            params.setRequireUserAction(PackageInstaller.SessionParams.USER_ACTION_NOT_REQUIRED);
        }
        int id = pi.createSession(params);
        try (PackageInstaller.Session session = pi.openSession(id)) {
            byte[] buf = new byte[1 << 20];
            for (File split : splits) {
                long total = split.length(), done = 0, lastReport = 0;
                try (InputStream in = new FileInputStream(split);
                     OutputStream out = session.openWrite(split.getName(), 0, total)) {
                    int n;
                    while ((n = in.read(buf)) > 0) {
                        out.write(buf, 0, n);
                        done += n;
                        if (done - lastReport >= (64L << 20)) {
                            log.accept(String.format("  %s: %d / %d MB", split.getName(), done >> 20, total >> 20));
                            lastReport = done;
                        }
                    }
                    session.fsync(out);
                }
                log.accept("  written " + split.getName() + " (" + (total >> 20) + " MB)");
            }
            ctx.registerReceiver(new BroadcastReceiver() {
                @Override
                public void onReceive(Context c, Intent intent) {
                    int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
                    if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
                        log.accept("Android asks for confirmation...");
                        needsUserAction.accept(intent.getParcelableExtra(Intent.EXTRA_INTENT));
                        return;
                    }
                    boolean ok = status == PackageInstaller.STATUS_SUCCESS;
                    log.accept("Install result: " + (ok ? "SUCCESS" : "FAILED ("
                            + status + ") " + intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE)));
                    c.unregisterReceiver(this);
                    onDone.accept(ok);
                }
            }, new IntentFilter(ACTION_STATUS), Context.RECEIVER_NOT_EXPORTED);
            Intent status = new Intent(ACTION_STATUS).setPackage(ctx.getPackageName());
            PendingIntent pending = PendingIntent.getBroadcast(ctx, id, status,
                    PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_MUTABLE);
            session.commit(pending.getIntentSender());
            log.accept("Session " + id + " committed");
        }
    }
}
