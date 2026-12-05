package io.github.p3maker.ff7fsvr;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;

/**
 * Runs the Python build (quest_prep/prep_pipeline.py) in this process with the embedded CPython
 * (jni/ff7fs_prep.c) and answers the calls Python makes back into Java.
 *
 * The APK carries two tars, extracted into files/prep/ when their content changes:
 * assets/prep/python_base.tar (CPython's standard library, the game's server: the same base the
 * game's python.tar is made of) and assets/prep/repo.tar (the repository's build scripts).
 */
final class PrepBridge {
    static {
        System.loadLibrary("ff7fs_prep");  // and libpython3.14.so, which it links
    }

    interface Listener {
        void log(String line);

        void progress(int stage, int stages, String text);

        void error(String traceback);
    }

    static volatile Listener listener;

    private PrepBridge() {}

    private static native int nativeRun(String pythonHome, String[] argv);

    /** files/prep/: python/ (PYTHONHOME), repo/ (the scripts and their build/ outputs). */
    static File prepDir(Context ctx) {
        return new File(ctx.getFilesDir(), "prep");
    }

    /** Runs a script of the repository (path relative to it) with arguments; returns the exit code. */
    static int run(Context ctx, String script, String... args) throws IOException {
        File prep = prepDir(ctx);
        String apk = ctx.getApplicationInfo().sourceDir;
        extract(apk, "assets/prep/python_base.tar", prep, "python", "ff7fs/python/", null);
        extract(apk, "assets/prep/repo.tar", prep, "repo", "", "build");  // build/: outputs of earlier builds
        File python = new File(prep, "python/ff7fs/python");
        String[] argv = new String[args.length + 1];
        argv[0] = new File(new File(prep, "repo"), script).getPath();
        System.arraycopy(args, 0, argv, 1, args.length);
        return nativeRun(python.getPath(), argv);
    }

    /** Called from Python: _ff7fs_prep.call(name, arg), on the thread that runs nativeRun. */
    static String call(String name, String arg) throws Exception {
        Listener l = listener;
        switch (name) {
            case "log":
                if (l != null) l.log(arg);
                return "";
            case "progress": {
                JSONObject o = new JSONObject(arg);
                if (l != null) l.progress(o.getInt("stage"), o.getInt("stages"), o.getString("text"));
                return "";
            }
            case "error":
                if (l != null) l.error(arg);
                return "";
            case "dextool": {
                JSONArray a = new JSONArray(arg);
                String[] args = new String[a.length()];
                for (int i = 0; i < args.length; i++) args[i] = a.getString(i);
                DexTool.main(args);
                return "";
            }
            case "season_art":
                SeasonArt.render(new JSONObject(arg));
                return "";
            default:
                throw new IllegalArgumentException("unknown bridge call " + name);
        }
    }

    // ---------------------------------------------------------------- payloads

    /**
     * Extracts a tar asset of the APK into prep/<dir>/ when its SHA-256 differs from the one
     * recorded last time (prep/<dir>.id); the old tree is removed first, except the entry named
     * keep. Only members under the given prefix are extracted when one is given (the python base
     * also holds the server, which the prep app does not run).
     */
    private static void extract(String apk, String asset, File prep, String dir, String prefix, String keep)
            throws IOException {
        File out = new File(prep, dir);
        File idFile = new File(prep, dir + ".id");
        try (ZipFile zip = new ZipFile(apk)) {
            ZipEntry entry = zip.getEntry(asset);
            if (entry == null) throw new IOException(asset + " missing from the APK");
            String id = Long.toHexString(entry.getCrc()) + "-" + entry.getSize();
            if (out.isDirectory() && idFile.isFile() && id.equals(readText(idFile))) return;
            File[] old = out.listFiles();
            if (old != null) for (File f : old) if (!f.getName().equals(keep)) deleteTree(f);
            idFile.delete();
            Listener l = listener;
            if (l != null) l.log("[prep] extracting " + asset);
            try (InputStream in = new BufferedInputStream(zip.getInputStream(entry), 1 << 16)) {
                untar(in, out, prefix);
            }
            writeText(idFile, id);
        }
    }

    /** ustar reader (the tars are written by Python's tarfile, USTAR format, regular files only). */
    private static void untar(InputStream in, File out, String prefix) throws IOException {
        byte[] header = new byte[512];
        byte[] buf = new byte[1 << 16];
        String canonical = out.getCanonicalPath() + File.separator;
        while (readFully(in, header)) {
            if (header[0] == 0) break;  // end-of-archive blocks
            String name = field(header, 0, 100);
            String ustarPrefix = field(header, 345, 155);
            if (!ustarPrefix.isEmpty()) name = ustarPrefix + "/" + name;
            long size = Long.parseLong(field(header, 124, 12).trim().isEmpty() ? "0" : field(header, 124, 12).trim(), 8);
            char type = (char) header[156];
            boolean wanted = (type == '0' || type == 0) && name.startsWith(prefix);
            File target = new File(out, name);
            if (wanted && !target.getCanonicalPath().startsWith(canonical)) throw new IOException("bad tar path " + name);
            OutputStream os = null;
            if (wanted) {
                File parent = target.getParentFile();
                if (parent != null && !parent.isDirectory() && !parent.mkdirs()) throw new IOException("mkdir " + parent);
                os = new FileOutputStream(target);
            }
            long left = size;
            try {
                while (left > 0) {
                    int n = in.read(buf, 0, (int) Math.min(buf.length, left));
                    if (n < 0) throw new IOException("truncated tar at " + name);
                    if (os != null) os.write(buf, 0, n);
                    left -= n;
                }
            } finally {
                if (os != null) os.close();
            }
            long pad = (512 - size % 512) % 512;
            while (pad > 0) {
                long n = in.skip(pad);
                if (n <= 0) throw new IOException("truncated tar padding");
                pad -= n;
            }
        }
    }

    private static boolean readFully(InputStream in, byte[] b) throws IOException {
        int off = 0;
        while (off < b.length) {
            int n = in.read(b, off, b.length - off);
            if (n < 0) {
                if (off == 0) return false;
                throw new IOException("truncated tar header");
            }
            off += n;
        }
        return true;
    }

    private static String field(byte[] h, int off, int len) {
        int end = off;
        while (end < off + len && h[end] != 0) end++;
        return new String(h, off, end - off, StandardCharsets.UTF_8);
    }

    /** Deletes f and, for a directory, its content; a symbolic link is removed, never followed. */
    static void deleteTree(File f) {
        boolean link = java.nio.file.Files.isSymbolicLink(f.toPath());
        File[] children = !link && f.isDirectory() ? f.listFiles() : null;
        if (children != null) for (File c : children) deleteTree(c);
        //noinspection ResultOfMethodCallIgnored
        f.delete();
    }

    static String readText(File f) throws IOException {
        return new String(java.nio.file.Files.readAllBytes(f.toPath()), StandardCharsets.UTF_8).trim();
    }

    static void writeText(File f, String text) throws IOException {
        try (OutputStream os = new FileOutputStream(f)) {
            os.write(text.getBytes(StandardCharsets.UTF_8));
        }
    }

    static String sha256(byte[] data) throws Exception {
        StringBuilder sb = new StringBuilder();
        for (byte b : MessageDigest.getInstance("SHA-256").digest(data)) sb.append(String.format("%02x", b));
        return sb.toString();
    }
}
