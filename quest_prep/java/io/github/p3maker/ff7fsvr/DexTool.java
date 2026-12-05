package io.github.p3maker.ff7fsvr;

import com.android.tools.smali.baksmali.Baksmali;
import com.android.tools.smali.baksmali.BaksmaliOptions;
import com.android.tools.smali.dexlib2.DexFileFactory;
import com.android.tools.smali.dexlib2.dexbacked.DexBackedDexFile;
import com.android.tools.smali.dexlib2.iface.ClassDef;
import com.android.tools.smali.dexlib2.writer.io.FileDataStore;
import com.android.tools.smali.dexlib2.writer.pool.DexPool;
import com.android.tools.smali.smali.Smali;
import com.android.tools.smali.smali.SmaliOptions;

import java.io.File;
import java.io.IOException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

/**
 * Edits single classes of a dex file without apktool: disassembles them to smali, and after the
 * smali text has been patched, assembles them back and writes a dex with the original classes
 * plus the patched ones in their place. Runs on the PC (java -cp) and inside the Quest app.
 *
 * <pre>
 *   disassemble &lt;in.dex&gt; &lt;out dir&gt; &lt;Lclass/Descriptor;&gt;... | --all
 *   assemble    &lt;in.dex&gt; &lt;smali dir&gt; &lt;out.dex&gt;
 * </pre>
 * The baksmali options are the ones apktool uses, so the smali text matches what the patches in
 * patches/apk/ expect.
 */
public final class DexTool {
    private DexTool() {}

    /** classes: type descriptors to write, or null for every class. */
    public static void disassemble(File dex, File outDir, List<String> classes) throws IOException {
        DexBackedDexFile file = DexFileFactory.loadDexFile(dex, null);
        if (classes == null) {
            classes = new ArrayList<>();
            for (ClassDef c : file.getClasses()) classes.add(c.getType());
        }
        Set<String> found = new HashSet<>();
        for (ClassDef c : file.getClasses()) {
            if (classes.contains(c.getType())) found.add(c.getType());
        }
        if (found.size() != classes.size()) {
            Set<String> missing = new HashSet<>(classes);
            missing.removeAll(found);
            throw new IOException("Classes not in " + dex.getName() + ": " + missing);
        }
        // apktool 3 (brut.androlib.smali.SmaliDecoder): the defaults plus these three.
        BaksmaliOptions options = new BaksmaliOptions();
        options.localsDirective = true;
        options.sequentialLabels = true;
        options.debugInfo = true;
        if (!Baksmali.disassembleDexFile(file, outDir, 1, options, classes)) {
            throw new IOException("baksmali failed on " + dex.getName());
        }
    }

    public static void assemble(File dex, File smaliDir, File outDex) throws IOException {
        DexBackedDexFile original = DexFileFactory.loadDexFile(dex, null);
        List<String> sources = new ArrayList<>();
        collectSmali(smaliDir, sources);
        if (sources.isEmpty()) throw new IOException("No .smali files under " + smaliDir);
        File patchedDex = new File(outDex.getPath() + ".classes.tmp");
        SmaliOptions options = new SmaliOptions();
        options.apiLevel = original.getOpcodes().api;
        options.outputDexFile = patchedDex.getPath();
        options.jobs = 1;
        options.verboseErrors = true;
        if (!Smali.assemble(options, sources)) throw new IOException("smali failed on " + smaliDir);
        try {
            DexBackedDexFile patched = DexFileFactory.loadDexFile(patchedDex, original.getOpcodes());
            Set<String> replaced = new HashSet<>();
            for (ClassDef c : patched.getClasses()) replaced.add(c.getType());
            DexPool pool = new DexPool(original.getOpcodes());
            int kept = 0;
            for (ClassDef c : original.getClasses()) {
                if (!replaced.contains(c.getType())) {
                    pool.internClass(c);
                    kept++;
                }
            }
            for (ClassDef c : patched.getClasses()) pool.internClass(c);
            if (kept + replaced.size() < original.getClasses().size()) {
                throw new IOException("A patched class is not in " + dex.getName());
            }
            pool.writeTo(new FileDataStore(outDex));
        } finally {
            if (!patchedDex.delete()) patchedDex.deleteOnExit();
        }
    }

    private static void collectSmali(File dir, List<String> out) {
        File[] entries = dir.listFiles();
        if (entries == null) return;
        Arrays.sort(entries);
        for (File f : entries) {
            if (f.isDirectory()) collectSmali(f, out);
            else if (f.getName().endsWith(".smali")) out.add(f.getPath());
        }
    }

    public static void main(String[] args) throws IOException {
        if (args.length >= 4 && args[0].equals("disassemble")) {
            List<String> classes = args[3].equals("--all") ? null : Arrays.asList(args).subList(3, args.length);
            disassemble(new File(args[1]), new File(args[2]), classes);
        } else if (args.length == 4 && args[0].equals("assemble")) {
            assemble(new File(args[1]), new File(args[2]), new File(args[3]));
        } else {
            System.err.println("usage: disassemble <in.dex> <out dir> <Lclass;>... | assemble <in.dex> <smali dir> <out.dex>");
            System.exit(2);
        }
    }
}
