// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Iterator;
import java.util.List;
import java.util.Locale;
import java.util.zip.ZipEntry;
import java.util.zip.ZipFile;

/**
 * A patch bundle newer than the one the tool archive carries, unpacked in {@code files/patch/current}
 * after its signature and every file in it were checked (PatchBundle, Updates.kt). It holds the same
 * two things the tool archive holds for a patch: the {@code parts} folder the build's stages read
 * and the {@code k2c} package of the build's Python, and beside them the bundle itself
 * ({@code bundle.zip}) with its signature ({@code bundle.sig}) and its manifest ({@code patch.json},
 * written last). When it is there and passes {@link #problem}, a build uses it instead.
 *
 * <p>One rule decides, here, for the Java engine (Pipeline, PhoneBuildConfig, StageInputs) and for
 * the Kotlin side (PatchBundle.current, PatchBundle.installInto): an overlay is used only when its
 * manifest reads, names this app's game version, is a newer patch than the one the app carries,
 * needs no newer patcher, speaks the app's co-op protocol or a newer one, its signature still verifies with the
 * app's patch key and every file it lists is there with the listed SHA-256. One that fails is
 * removed at its first use in the process, with one log line saying why (when no run is live; while
 * one is, it is only not used), so a bundle left from an older patcher is never built with.
 */
public final class PatchOverlay {
    /**
     * The co-op protocol the patch this app carries speaks: {@code PROTOCOL_VERSION} of
     * {@code k2c/version.py} (and {@code Session.ModNetVersion} of the mod). A bundle that names a
     * lower one is not used; a newer patch may raise it.
     */
    static final int PROTOCOL = 1;

    static final String MANIFEST = "patch.json";
    static final String BUNDLE = "bundle.zip";
    static final String SIGNATURE = "bundle.sig";

    private static final Object LOCK = new Object();
    /** The last check: overlay folder, its manifest's size and time, and what was asked. */
    private static String checkedKey;
    /** Its answer: null when the overlay is usable. */
    private static String checkedProblem;
    /** Its patch version when usable. */
    private static String checkedVersion;
    /** Whether the log line for a refused overlay kept during a run was written. */
    private static boolean checkedLogged;

    private PatchOverlay() {
    }

    /** What an app accepts of a patch bundle: its own game version, patch, patcher version, protocol and key. */
    public static final class Accepts {
        final String game;
        final String patch;
        final String patcher;
        final int protocol;
        final String key;

        public Accepts(String game, String patch, String patcher, int protocol, String key) {
            this.game = game;
            this.patch = patch;
            this.patcher = patcher;
            this.protocol = protocol;
            this.key = key == null ? "" : key;
        }

        /** This app's: BuildConfig's game and patch version, version name and patch key. */
        static Accepts app() {
            return new Accepts(BuildConfig.GAME_VERSION, BuildConfig.PATCH_VERSION, BuildConfig.VERSION_NAME, PROTOCOL,
                    BuildConfig.PATCH_KEY);
        }

        String id() {
            return game + "|" + patch + "|" + patcher + "|" + protocol + "|" + StagePlan.sha256(key);
        }
    }

    static File root(Context context) {
        return new File(context.getFilesDir(), "patch");
    }

    static File dir(Context context) {
        return new File(root(context), "current");
    }

    /** Whether a downloaded bundle is in place and passes the rule; one that fails is removed (see {@link #usable}). */
    static boolean active(Context context) {
        return usable(dir(context), Accepts.app(), Runs.live() != null);
    }

    /** The patch version of the overlay a build uses now, or null when it uses the one the app carries. */
    static String version(Context context) {
        return version(dir(context), Accepts.app(), Runs.live() != null);
    }

    /** The parts folder a build reads: the overlay's, else the tool archive's. */
    static File parts(Context context) {
        return active(context) ? new File(dir(context), "parts") : new File(Tools.dir(context), "parts");
    }

    /**
     * Whether the overlay in {@code dir} may be used by an app that {@code accepts} it. One that fails the rule
     * is removed with a log line, unless {@code runLive}: a build might be reading it then, so it is only
     * not used, and removed at the next check with no run going. The answer is kept for the process
     * while {@code patch.json} keeps its size and time, so the many callers do not hash again.
     */
    static boolean usable(File dir, Accepts accepts, boolean runLive) {
        return version(dir, accepts, runLive) != null;
    }

    static String version(File dir, Accepts accepts, boolean runLive) {
        synchronized (LOCK) {
            File manifest = new File(dir, MANIFEST);
            if (!manifest.isFile()) {
                return null;                  // none downloaded, or an install that did not finish
            }
            String key = dir.getAbsolutePath() + "|" + manifest.length() + "|" + manifest.lastModified() + "|" + accepts.id();
            if (!key.equals(checkedKey)) {
                String[] version = new String[1];
                checkedProblem = problem(dir, accepts, version);
                checkedVersion = version[0];
                checkedKey = key;
                checkedLogged = false;
            }
            if (checkedProblem == null) {
                return checkedVersion;
            }
            if (runLive) {
                if (!checkedLogged) {
                    log("the downloaded patch is not used (it is removed when no build runs): " + checkedProblem);
                    checkedLogged = true;
                }
            } else {
                Runs.delete(dir);
                checkedKey = null;
                log("the downloaded patch was removed: " + checkedProblem);
            }
            return null;
        }
    }

    /** Forget the kept answer: a bundle was installed or removed. */
    static void forget() {
        synchronized (LOCK) {
            checkedKey = null;
        }
    }

    /**
     * Why the overlay in {@code dir} may not be used, or null when it may; {@code version} receives its patch
     * version. Cheap checks first, so a bundle of another game or an older patch costs no hashing.
     */
    static String problem(File dir, Accepts accepts, String[] version) {
        byte[] manifestBytes;
        try {
            manifestBytes = Files.readAllBytes(new File(dir, MANIFEST).toPath());
        } catch (IOException unreadable) {
            return "The patch's manifest cannot be read.";
        }
        String text = new String(manifestBytes, StandardCharsets.UTF_8);
        String wrong = manifestProblem(text, accepts);
        if (wrong != null) {
            return wrong;
        }
        JSONObject json;
        try {
            json = new JSONObject(text);
        } catch (JSONException unreadable) {
            return "The patch's manifest cannot be read.";
        }
        if (!new File(dir, "parts").isDirectory() || !new File(dir, "k2c/phonebuild.py").isFile()) {
            return "The downloaded patch is not complete.";
        }
        File bundle = new File(dir, BUNDLE);
        File signature = new File(dir, SIGNATURE);
        if (!bundle.isFile() || !signature.isFile()) {
            return "The downloaded patch was kept without its signature.";
        }
        try {
            String signed = new String(Files.readAllBytes(signature.toPath()), StandardCharsets.US_ASCII).trim();
            if (!PatchBundle.INSTANCE.verify(bundle, signed, accepts.key)) {
                return "The patch's signature does not verify.";
            }
            if (!Arrays.equals(manifestBytes, zipEntry(bundle, MANIFEST))) {
                return "The downloaded patch's manifest is not the signed one.";
            }
            JSONObject files = json.optJSONObject("files");
            if (files == null || files.length() == 0) {
                return "The patch's manifest cannot be read.";
            }
            for (Iterator<String> names = files.keys(); names.hasNext(); ) {
                String name = names.next();
                if (!safeName(name)) {
                    return "The patch holds a bad file name.";
                }
                File file = new File(dir, name);
                if (!file.isFile() || !sha256(file).equals(files.optString(name))) {
                    return "The downloaded patch's files were changed.";
                }
            }
        } catch (IOException unreadable) {
            return "The downloaded patch's files cannot be read.";
        }
        version[0] = json.optString("patch_version");
        return null;
    }

    /**
     * Why a bundle with this manifest is not for an app that {@code accepts} it, or null: the player's line.
     * The same for an overlay already in place and for a download before it is put in place.
     */
    static String manifestProblem(String text, Accepts accepts) {
        JSONObject json;
        String version;
        try {
            json = new JSONObject(text);
            version = json.getString("patch_version");
        } catch (JSONException unreadable) {
            return "The patch's manifest cannot be read.";
        }
        if (Versions.INSTANCE.parse(version) == null) {
            return "The patch's manifest cannot be read.";
        }
        String least = json.optString("min_patcher");
        if (!least.isEmpty() && Versions.INSTANCE.isNewer(least, accepts.patcher)) {
            return "This patch needs patcher " + least + " or newer.";
        }
        List<String> games = new ArrayList<>();
        JSONArray list = json.optJSONArray("game_versions");
        if (list != null) {
            for (int i = 0; i < list.length(); i++) {
                games.add(list.optString(i));
            }
        }
        if (!games.contains(accepts.game)) {
            return games.isEmpty() ? "This patch names no game version; this patcher builds " + accepts.game + "."
                    : "This patch is for game " + String.join(", ", games) + "; this patcher builds " + accepts.game + ".";
        }
        // Compared as Compat compares (Versions): numbers only; a carried "0.2.1-dev" is older than
        // a bundle's "0.2.1", and an equal or older bundle is never used.
        if (!Versions.INSTANCE.isNewer(version, accepts.patch)) {
            return "This patch, " + version + ", is not newer than the one in the app, " + accepts.patch + ".";
        }
        if (json.has("protocol")) {
            Object protocol = json.opt("protocol");
            // A newer patch may raise the protocol (every player then needs it); a lower one would
            // be an old patch, which the version rule above already refuses.
            if (!(protocol instanceof Integer) || (Integer) protocol < accepts.protocol) {
                return "This patch is for co-op protocol " + protocol + "; the patch in this patcher speaks protocol "
                        + accepts.protocol + ".";
            }
        }
        return null;
    }

    /** A name inside the bundle: relative, forward slashes, no empty, "." or ".." part. */
    static boolean safeName(String name) {
        if (name.isEmpty() || name.startsWith("/") || name.contains("\\") || name.contains(":")) {
            return false;
        }
        for (String part : name.split("/", -1)) {
            if (part.isEmpty() || part.equals(".") || part.equals("..")) {
                return false;
            }
        }
        return true;
    }

    private static byte[] zipEntry(File zip, String name) throws IOException {
        try (ZipFile file = new ZipFile(zip)) {
            ZipEntry entry = file.getEntry(name);
            if (entry == null) {
                return null;
            }
            // Not InputStream.readAllBytes: Android has it only from API 33, the app runs from 28.
            try (InputStream in = file.getInputStream(entry)) {
                java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
                byte[] buffer = new byte[1 << 16];
                for (int count; (count = in.read(buffer)) >= 0; ) {
                    out.write(buffer, 0, count);
                }
                return out.toByteArray();
            }
        }
    }

    static String sha256(File file) throws IOException {
        MessageDigest digest;
        try {
            digest = MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
        try (InputStream in = new FileInputStream(file)) {
            byte[] buffer = new byte[1 << 16];
            int count;
            while ((count = in.read(buffer)) >= 0) {
                digest.update(buffer, 0, count);
            }
        }
        StringBuilder hex = new StringBuilder();
        for (byte b : digest.digest()) {
            hex.append(String.format(Locale.ROOT, "%02x", b));
        }
        return hex.toString();
    }

    private static void log(String line) {
        try {
            Log.w(PatchService.TAG, line);
        } catch (RuntimeException noAndroid) {
            // the JVM unit tests, where android.util.Log is only a stub: no log there
        }
    }
}
