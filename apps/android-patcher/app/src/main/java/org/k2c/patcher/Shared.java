// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.Manifest;
import android.content.Context;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Environment;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.List;

/**
 * The big files a player may keep or delete live in a public folder, {@code Download/K2C_Patcher},
 * where any file manager shows them:
 *
 * <pre>
 *     game/                       the game copy (downloaded from Steam, or brought as a zip or folder)
 *     k2c-port-VERSION.apk        the built game
 *     game.k2cweb                 the browser file
 *     .nomedia                    keeps the game's pictures and sounds out of the gallery and music apps
 * </pre>
 *
 * Unity's parts, the unpacked tools, the signing key, the Steam sign-in and the build's work stay
 * in the app's private storage: they hold links and programs, which shared storage cannot.
 *
 * <p>Android 11 and later: the app makes and uses its own files there by path, with no permission.
 * It cannot see files that another app or an earlier install of itself made there, unless the
 * player grants "All files access". Android 9 and 10: the storage permission is needed; without
 * it every file stays private, as before.
 */
final class Shared {
    static final String FOLDER = "K2C_Patcher";
    static final String GAME = "game";
    static final String APK_PREFIX = "k2c-port-";
    static final String PARTIAL = ".k2c-move";
    /** Test build: keep everything in private storage (switch "storage_private" = "1"). */
    static final String SWITCH_PRIVATE = "storage_private";

    private Shared() {
    }

    private static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences("storage", Context.MODE_PRIVATE);
    }

    /** {@code Download/K2C_Patcher}. */
    static File root(Context context) {
        return new File(Environment.getExternalStoragePublicDirectory(Environment.DIRECTORY_DOWNLOADS), FOLDER);
    }

    /** The folder as the player sees it in a file manager. */
    static String shownRoot() {
        return Environment.DIRECTORY_DOWNLOADS + "/" + FOLDER;
    }

    /** The public folder can be used now. */
    static boolean usable(Context context) {
        if (Tools.debuggable(context)
                && "1".equals(context.getSharedPreferences("switches", Context.MODE_PRIVATE).getString(SWITCH_PRIVATE, ""))) {
            return false;
        }
        if (!Environment.MEDIA_MOUNTED.equals(Environment.getExternalStorageState())) {
            return false;
        }
        return Build.VERSION.SDK_INT >= 30 || writeGranted(context);
    }

    /** Android 9 and 10 without the storage permission: the public folder needs it. */
    static boolean needsPermission(Context context) {
        return Build.VERSION.SDK_INT < 30 && Environment.MEDIA_MOUNTED.equals(Environment.getExternalStorageState())
                && !writeGranted(context);
    }

    private static boolean writeGranted(Context context) {
        return context.checkSelfPermission(Manifest.permission.WRITE_EXTERNAL_STORAGE) == PackageManager.PERMISSION_GRANTED;
    }

    /** "All files access" (Android 11 and later): the app sees files it did not make. */
    static boolean allFilesAccess() {
        return Build.VERSION.SDK_INT >= 30 && Environment.isExternalStorageManager();
    }

    /** Make the folder, with the file that keeps the media apps out of it. */
    static File ensureRoot(Context context) throws IOException {
        File root = root(context);
        if (!root.isDirectory() && !root.mkdirs()) {
            throw new IOException("cannot make " + root);
        }
        File quiet = new File(root, ".nomedia");
        if (!quiet.exists()) {
            try (FileOutputStream ignored = new FileOutputStream(quiet)) {
                // empty
            } catch (IOException notNeeded) {
                // without it the files still work; only the gallery may list the game's pictures
            }
        }
        return root;
    }

    // ---- where things are ----

    /** The name of the game folder: "game", or "game-2" and on after the player chose to download again. */
    static String gameName(Context context) {
        String name = prefs(context).getString("game_folder", GAME);
        return name == null || name.isEmpty() ? GAME : name;
    }

    /** The game copy's folder: public when it can be, else private as before. */
    static File game(Context context) {
        return usable(context) ? new File(root(context), gameName(context)) : privateGame(context);
    }

    static File privateGame(Context context) {
        return new File(context.getFilesDir(), "depot");
    }

    /** Where a brought copy is unpacked until it is accepted: next to the game folder, so that taking it is a rename. */
    static File importFolder(Context context) {
        return usable(context) ? new File(root(context), gameName(context) + ".import") : new File(context.getFilesDir(), "depot.import");
    }

    /** The finished APK where the player finds it: the newest {@code k2c-port-*.apk} the app can see, or null. */
    static File apk(Context context) {
        if (!usable(context)) {
            return null;
        }
        File newest = null;
        for (File file : builtApks(context)) {
            if (newest == null || file.lastModified() > newest.lastModified()) {
                newest = file;
            }
        }
        return newest;
    }

    /** Every built APK in the public folder that the app can see. */
    static List<File> builtApks(Context context) {
        List<File> found = new ArrayList<>();
        File[] files = root(context).listFiles();
        for (File file : files == null ? new File[0] : files) {
            String name = file.getName();
            if (file.isFile() && name.startsWith(APK_PREFIX) && name.endsWith(".apk")) {
                found.add(file);
            }
        }
        return found;
    }

    /** The browser file in the public folder, or null when the folder is not used. */
    static File bundle(Context context) {
        return usable(context) ? new File(root(context), Runs.BUNDLE_NAME) : null;
    }

    /** The name a built APK gets in the public folder: {@code k2c-port-2.4.7-0.1.0.apk}. */
    static String apkName(String version) {
        String clean = version == null ? "" : version.replaceAll("[^A-Za-z0-9._-]", "").replaceAll("\\.{2,}", ".")
                .replaceAll("^[.]+|[.]+$", "");
        return APK_PREFIX + (clean.isEmpty() ? "build" : clean) + ".apk";
    }

    /** Remove the results in the public folder (a new build replaces them). */
    static void deleteResults(Context context) {
        if (!usable(context)) {
            return;
        }
        for (File file : builtApks(context)) {
            file.delete();
        }
        new File(root(context), Runs.BUNDLE_NAME).delete();
    }

    // ---- files that cannot be seen ----

    /** The app has put the game copy in the public folder (a record kept with the app's data, gone after a reinstall). */
    static void markGameOwn(Context context) {
        prefs(context).edit().putString("game_own", gameName(context)).apply();
    }

    /**
     * The game folder holds files this install cannot see: made by an earlier install of the app,
     * or put there by hand. Android shows every app the folders; the files in them only to the app
     * that made them. True when the folder has folders in it, no file can be seen anywhere below,
     * and this install has not used it.
     */
    static boolean hidden(Context context) {
        if (!usable(context) || allFilesAccess() || Build.VERSION.SDK_INT < 30) {
            return false;
        }
        if (gameName(context).equals(prefs(context).getString("game_own", ""))) {
            return false;
        }
        File game = new File(root(context), gameName(context));
        return game.isDirectory() && anyFolder(game) && !anyFile(game, 0);
    }

    /** Download again: the next build puts the game into a new folder ("game-2"); the unreadable one stays for the player to delete. */
    static String useNewGameFolder(Context context) {
        File root = root(context);
        int n = 2;
        while (new File(root, GAME + "-" + n).exists() && n < 99) {
            n++;
        }
        String name = GAME + "-" + n;
        prefs(context).edit().putString("game_folder", name).apply();
        return name;
    }

    private static boolean anyFile(File folder, int depth) {
        File[] children = folder.listFiles();
        if (children == null || depth > 12) {
            return false;
        }
        for (File child : children) {
            if (child.isFile() || (child.isDirectory() && anyFile(child, depth + 1))) {
                return true;
            }
        }
        return false;
    }

    private static boolean anyFolder(File folder) {
        File[] children = folder.listFiles();
        if (children == null) {
            return false;
        }
        for (File child : children) {
            if (child.isDirectory()) {
                return true;
            }
        }
        return false;
    }

    // ---- moving ----

    /** Progress of a move: bytes done of all. */
    interface Progress {
        void moved(long done, long total);
    }

    /** Bytes in a folder or a file (links are not followed). */
    static long size(File file) {
        if (file == null || java.nio.file.Files.isSymbolicLink(file.toPath())) {
            return 0;
        }
        if (file.isFile()) {
            return file.length();
        }
        long total = 0;
        File[] children = file.listFiles();
        for (File child : children == null ? new File[0] : children) {
            total += size(child);
        }
        return total;
    }

    /**
     * Move a file or folder to {@code to}, over an existing folder of the same name. A rename when
     * both are on the same storage; else each file is copied under a temporary name, renamed, and
     * its source removed, so a move that is cut short goes on where it stopped the next time.
     * Symbolic links are left behind (shared storage has none).
     */
    static void move(File from, File to, Progress progress) throws IOException {
        if (!from.exists()) {
            return;
        }
        File parent = to.getParentFile();
        if (parent != null && !parent.isDirectory() && !parent.mkdirs()) {
            throw new IOException("cannot make " + parent);
        }
        if (!to.exists() && from.renameTo(to)) {
            return;
        }
        long total = size(from);
        long[] done = {0};
        copyOver(from, to, total, done, progress);
        Runs.delete(from);
    }

    private static void copyOver(File from, File to, long total, long[] done, Progress progress) throws IOException {
        if (from.isDirectory()) {
            if (!to.isDirectory() && !to.mkdirs()) {
                throw new IOException("cannot make " + to);
            }
            File[] children = from.listFiles();
            for (File child : children == null ? new File[0] : children) {
                if (!java.nio.file.Files.isSymbolicLink(child.toPath())) {
                    copyOver(child, new File(to, child.getName()), total, done, progress);
                }
            }
            return;
        }
        long length = from.length();
        if (!(to.isFile() && to.length() == length)) {
            File temp = new File(to.getPath() + PARTIAL);
            byte[] buffer = new byte[1 << 20];
            long at = 0;
            try (InputStream in = new FileInputStream(from); FileOutputStream out = new FileOutputStream(temp)) {
                while (true) {
                    int count = in.read(buffer);
                    if (count < 0) {
                        break;
                    }
                    out.write(buffer, 0, count);
                    at += count;
                    if (progress != null && at % (16 << 20) < count) {
                        progress.moved(done[0] + at, total);
                    }
                }
                out.getFD().sync();
            }
            to.delete();
            if (!temp.renameTo(to)) {
                temp.delete();
                throw new IOException("cannot rename " + temp + " to " + to);
            }
            to.setLastModified(from.lastModified());
        }
        if (!from.delete()) {
            throw new IOException("cannot remove " + from);
        }
        done[0] += length;
        if (progress != null) {
            progress.moved(done[0], total);
        }
    }

    /**
     * Put a finished result into the public folder under {@code name}. The older results of its
     * kind go first (two APKs of 3 GB would not fit on many phones). When a file of that name is
     * there but not this install's (an earlier install made it), the result gets "-2", "-3".
     * Returns where it is now: the public file, or {@code from} when the folder cannot be used.
     */
    static File publish(Context context, File from, String name, Progress progress, java.io.Writer log) throws IOException {
        if (!usable(context) || !from.isFile()) {
            return from;
        }
        File root = ensureRoot(context);
        if (name.endsWith(".apk")) {
            for (File old : builtApks(context)) {
                old.delete();
            }
        } else {
            new File(root, name).delete();
        }
        String stem = name.substring(0, name.lastIndexOf('.'));
        String ext = name.substring(name.lastIndexOf('.'));
        IOException last = null;
        for (int n = 1; n <= 5; n++) {
            File to = new File(root, n == 1 ? name : stem + "-" + n + ext);
            if (to.exists()) {
                continue;
            }
            try {
                move(from, to, progress);
                return to;
            } catch (IOException failed) {
                last = failed;
                new File(to.getPath() + PARTIAL).delete();
                if (log != null) {
                    log.write("could not put the file in " + to + ": " + failed.getMessage() + "\n");
                }
            }
        }
        if (log != null) {
            log.write("the file stays in the app's own storage: " + from + (last == null ? "" : " (" + last.getMessage() + ")") + "\n");
        }
        return from;
    }
}
