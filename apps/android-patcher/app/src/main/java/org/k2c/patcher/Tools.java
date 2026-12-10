// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;
import android.os.Build;
import android.system.ErrnoException;
import android.system.Os;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedInputStream;
import java.io.BufferedOutputStream;
import java.io.ByteArrayOutputStream;
import java.io.DataInputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.zip.GZIPInputStream;

/**
 * The build tools on the device (made by {@code k2c/patcherbundle.py}).
 *
 * <p>Android lets an app start programs only from its installed native library directory, so
 * the programs come in the APK as {@code lib/<abi>/lib*.so}. Everything else they need (shared
 * libraries, managed assemblies, Python's library, headers, a sysroot) comes as one archive in
 * the APK's assets and is unpacked once into {@code files/tools/}:
 *
 * <pre>
 *     assets/tools-&lt;abi&gt;.k2cb.xz    the archive ("K2CB1": folders, files, links)
 *     assets/tools-&lt;abi&gt;.id         its id; the unpacked copy keeps it in files/tools/.id
 *     files/tools/tools.json         links to make and the environment of every tool
 * </pre>
 *
 * The debuggable test build also takes an archive pushed to the app's external files folder
 * ({@code sideload/}), so a new bundle does not need a new APK. Links from {@code files/tools/}
 * to the programs are made again at every start: the native library directory moves when the
 * app is updated.
 */
final class Tools {
    static final String FOLDER = "tools";
    private static final byte[] MAGIC = "K2CB1\n".getBytes(StandardCharsets.US_ASCII);
    private static JSONObject manifest;

    /** Told how many bytes of the archive's contents have been written. */
    interface Progress {
        void unpacked(long bytes);
    }

    private Tools() {
    }

    static File dir(Context context) {
        return new File(context.getFilesDir(), FOLDER);
    }

    /** The test build (android:debuggable): only it takes test switches and sideloaded tools. */
    static boolean debuggable(Context context) {
        return (context.getApplicationInfo().flags & android.content.pm.ApplicationInfo.FLAG_DEBUGGABLE) != 0;
    }

    static File libs(Context context) {
        return new File(context.getApplicationInfo().nativeLibraryDir);
    }

    /** The ABI of the programs Android installed for this app (the folder name under lib/). */
    static String abi(Context context) {
        String name = libs(context).getName();
        if ("arm64".equals(name)) {
            return "arm64-v8a";
        }
        if ("x86_64".equals(name) || "arm64-v8a".equals(name)) {
            return name;
        }
        return Build.SUPPORTED_ABIS.length > 0 ? Build.SUPPORTED_ABIS[0] : name;
    }

    private static String read(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buffer = new byte[8192];
        int count;
        while ((count = in.read(buffer)) > 0) {
            out.write(buffer, 0, count);
        }
        return new String(out.toByteArray(), StandardCharsets.UTF_8).trim();
    }

    private static String readFile(File file) {
        try (InputStream in = new FileInputStream(file)) {
            return read(in);
        } catch (IOException missing) {
            return null;
        }
    }

    /** {name of the archive, its id, "asset" or the folder it lies in}; null when there is none. */
    private static String[] find(Context context) {
        String abi = abi(context);
        if (debuggable(context)) {
            File side = new File(context.getExternalFilesDir(null), "sideload");
            String id = readFile(new File(side, "tools-" + abi + ".id"));
            if (id != null) {
                for (String suffix : new String[] {".k2cb.xz", ".k2cb.gz", ".k2cb"}) {
                    if (new File(side, "tools-" + abi + suffix).isFile()) {
                        return new String[] {"tools-" + abi + suffix, id, side.getPath()};
                    }
                }
            }
        }
        try (InputStream in = context.getAssets().open("tools-" + abi + ".id")) {
            String id = read(in);
            for (String suffix : new String[] {".k2cb.xz", ".k2cb.gz", ".k2cb"}) {
                try (InputStream probe = context.getAssets().open("tools-" + abi + suffix)) {
                    return new String[] {"tools-" + abi + suffix, id, "asset"};
                } catch (IOException next) {
                    // try the next suffix
                }
            }
        } catch (IOException none) {
            // this APK carries no tools
        }
        return null;
    }

    /** The id of the tool archive this app would use (the one it carries, else the unpacked one), or null. */
    static String wantedId(Context context) {
        String[] source = find(context);
        return source != null ? source[1] : readFile(new File(dir(context), ".id"));
    }

    /** Whether this build of the app has the tools at all (the plain test build does not). */
    static boolean available(Context context) {
        return find(context) != null || new File(dir(context), "tools.json").isFile();
    }

    /**
     * Make sure the tools are unpacked and linked; returns {@code tools.json}.
     * Unpacks when the archive this app carries is another one than the unpacked copy.
     */
    static synchronized JSONObject ensure(Context context, Progress progress) throws IOException {
        File dir = dir(context);
        String[] source = find(context);
        String have = readFile(new File(dir, ".id"));
        if (source != null && !source[1].equals(have)) {
            File fresh = new File(context.getFilesDir(), FOLDER + ".new");
            Runs.delete(fresh);
            if (!fresh.mkdirs()) {
                throw new IOException("cannot create " + fresh);
            }
            InputStream raw = "asset".equals(source[2]) ? context.getAssets().open(source[0])
                    : new FileInputStream(new File(source[2], source[0]));
            try (InputStream in = raw) {
                unpack(open(new BufferedInputStream(in, 1 << 16), source[0]), fresh, progress);
            }
            try (OutputStream out = new FileOutputStream(new File(fresh, ".id"))) {
                out.write(source[1].getBytes(StandardCharsets.UTF_8));
            }
            makeWritable(dir);
            Runs.delete(dir);
            if (!fresh.renameTo(dir)) {
                throw new IOException("cannot move the unpacked tools into place");
            }
            manifest = null;
        }
        if (manifest == null) {
            String text = readFile(new File(dir, "tools.json"));
            if (text == null) {
                throw new IOException("This build of the patcher carries no build tools.");
            }
            try {
                manifest = new JSONObject(text);
            } catch (JSONException broken) {
                throw new IOException("tools.json: " + broken.getMessage());
            }
            link(context, manifest);
        }
        return manifest;
    }

    private static InputStream open(InputStream in, String name) throws IOException {
        if (name.endsWith(".xz")) {
            return new BufferedInputStream(new org.tukaani.xz.XZInputStream(in), 1 << 16);
        }
        if (name.endsWith(".gz")) {
            return new BufferedInputStream(new GZIPInputStream(in, 1 << 16), 1 << 16);
        }
        return in;
    }

    /** Folders unpacked read-only cannot be emptied; give the owner the write bit back first. */
    private static void makeWritable(File file) {
        if (java.nio.file.Files.isSymbolicLink(file.toPath())) {
            return;                         // a link is not ours to follow
        }
        File[] children = file.listFiles();
        if (children != null) {
            file.setWritable(true, true);
            for (File child : children) {
                makeWritable(child);
            }
        }
    }

    private static void unpack(InputStream stream, File root, Progress progress) throws IOException {
        DataInputStream in = new DataInputStream(stream);
        byte[] magic = new byte[MAGIC.length];
        in.readFully(magic);
        if (!java.util.Arrays.equals(magic, MAGIC)) {
            throw new IOException("the tool archive is not what this patcher reads");
        }
        byte[] buffer = new byte[1 << 16];
        long written = 0;
        String base = root.getCanonicalPath() + File.separator;
        while (true) {
            int kind = in.readUnsignedByte();
            if (kind == 0) {
                return;
            }
            int mode = in.readUnsignedShort();
            byte[] name = new byte[in.readUnsignedShort()];
            in.readFully(name);
            File target = new File(root, new String(name, StandardCharsets.UTF_8));
            if (!target.getCanonicalPath().startsWith(base)) {
                throw new IOException("the tool archive names a file outside its folder");
            }
            try {
                if (kind == 2) {
                    if (!target.isDirectory() && !target.mkdirs()) {
                        throw new IOException("cannot create " + target);
                    }
                } else if (kind == 1) {
                    long size = in.readLong();
                    try (OutputStream out = new BufferedOutputStream(new FileOutputStream(target), 1 << 16)) {
                        long left = size;
                        while (left > 0) {
                            int count = in.read(buffer, 0, (int) Math.min(buffer.length, left));
                            if (count < 0) {
                                throw new IOException("the tool archive ends early");
                            }
                            out.write(buffer, 0, count);
                            left -= count;
                        }
                    }
                    // Read-only: from target API 37 Android refuses to load a writable library.
                    Os.chmod(target.getPath(), mode & 0555);
                    written += size;
                    if (progress != null) {
                        progress.unpacked(written);
                    }
                } else if (kind == 3) {
                    byte[] link = new byte[in.readUnsignedShort()];
                    in.readFully(link);
                    Os.symlink(new String(link, StandardCharsets.UTF_8), target.getPath());
                } else {
                    throw new IOException("the tool archive has an entry of an unknown kind");
                }
            } catch (ErrnoException failed) {
                throw new IOException(target + ": " + failed.getMessage());
            }
        }
    }

    /** (Re)make the links from files/tools/ to the programs in the native library directory. */
    private static void link(Context context, JSONObject manifest) throws IOException {
        JSONObject links = manifest.optJSONObject("links");
        if (links == null) {
            return;
        }
        File dir = dir(context);
        File libs = libs(context);
        for (Iterator<String> names = links.keys(); names.hasNext(); ) {
            String name = names.next();
            File link = new File(dir, name);
            File parent = link.getParentFile();
            if (!parent.isDirectory() && !parent.mkdirs()) {
                throw new IOException("cannot create " + parent);
            }
            String target = new File(libs, links.optString(name)).getPath();
            try {
                try {
                    if (target.equals(Os.readlink(link.getPath()))) {
                        continue;
                    }
                } catch (ErrnoException notALink) {
                    // made below
                }
                link.delete();
                Os.symlink(target, link.getPath());
            } catch (ErrnoException failed) {
                throw new IOException(link + ": " + failed.getMessage());
            }
        }
    }

    static String fill(Context context, String text, File work) {
        File external = context.getExternalFilesDir(null);
        return text.replace("${tools}", dir(context).getPath()).replace("${libs}", libs(context).getPath())
                .replace("${work}", work.getPath()).replace("${files}", context.getFilesDir().getPath())
                .replace("${ext}", external == null ? "" : external.getPath());
    }

    private static JSONObject recipe(Context context, String tool) throws IOException {
        JSONObject recipes = ensure(context, null).optJSONObject("recipes");
        JSONObject tools = recipes == null ? null : recipes.optJSONObject("tools");
        JSONObject recipe = tools == null ? null : tools.optJSONObject(tool);
        if (recipe == null) {
            throw new IOException("the tool bundle has no recipe for " + tool);
        }
        return recipe;
    }

    /** The first arguments of a tool (its program and fixed options), placeholders filled in. */
    static List<String> argv(Context context, String tool, File work) throws IOException {
        JSONArray array = recipe(context, tool).optJSONArray("argv");
        List<String> out = new ArrayList<>();
        for (int i = 0; array != null && i < array.length(); i++) {
            out.add(fill(context, array.optString(i), work));
        }
        return out;
    }

    /** The environment a tool needs on top of the process's own, placeholders filled in. */
    static Map<String, String> env(Context context, String tool, File work) throws IOException {
        Map<String, String> out = new LinkedHashMap<>();
        JSONObject recipes = ensure(context, null).optJSONObject("recipes");
        JSONObject common = recipes == null ? null : recipes.optJSONObject("common");
        for (JSONObject part : new JSONObject[] {common, recipe(context, tool).optJSONObject("env")}) {
            if (part != null) {
                for (Iterator<String> keys = part.keys(); keys.hasNext(); ) {
                    String key = keys.next();
                    out.put(key, fill(context, part.optString(key), work));
                }
            }
        }
        return out;
    }

    /** Folders the recipes expect under a work folder. */
    static void prepare(File work) {
        for (String name : new String[] {"tmp", "art/dalvik-cache", "pyc"}) {
            File folder = new File(work, name);
            if (!folder.isDirectory()) {
                folder.mkdirs();
            }
        }
    }
}
