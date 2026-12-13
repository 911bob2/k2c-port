// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Collections;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * Whether a game copy on the device is the one this patcher builds: every file the pin
 * ({@code depot.json}: the game version, Steam's manifest id, and the name, size and SHA-256 of
 * every file a build reads) lists must be there with that size and that SHA-256.
 *
 * <ul>
 * <li>The full check ({@link #check}) hashes every listed file. When all of them match it writes
 *     {@link #RECORD} into the copy's folder: the pin's hash, and each listed file's size and time.
 *     It writes the record only when every listed file was hashed in that same check.</li>
 * <li>A later look ({@link #recorded}) takes the record instead of hashing again when it was made
 *     for this pin and every listed file still has the size and time it records. Any difference,
 *     or another pin, means the full check again.</li>
 * <li>A copy that does not pass may be used anyway when the player says so ({@link #allowAnyway}):
 *     {@link #ANYWAY} in the copy's folder holds the copy's {@link #identity} and the pin's hash, so
 *     the word holds for that copy and this pin only, and goes when the copy is deleted.</li>
 * </ul>
 *
 * <p>Neither file changes what {@link #identity} reads, so writing them never changes the
 * fingerprint of the stages that read the game copy (StageInputs).
 *
 * <p>No Android classes: the tests run it on the PC with made-up files.
 */
final class CopyCheck {
    /** In the copy's folder: the record of a full check that passed. */
    static final String RECORD = ".k2c-checked.json";
    /** In the copy's folder: the player's word to build with this copy although it did not pass. */
    static final String ANYWAY = ".k2c-use-anyway.json";
    /**
     * In the copy's folder: the note of a full check that did not pass, for this copy and this pin.
     * Only a copy known not to match (this note, the player's word, or an assembly of another
     * version) is ever offered for deletion as an old copy.
     */
    static final String FAILED = ".k2c-check-failed.json";

    /**
     * Where the record goes when the copy's own folder cannot take it (a folder this install may
     * read but not write): a folder of the app's own storage, one file per copy folder. Set by
     * LocalDepot; null (no spare place) in the tests that do not set it.
     */
    static volatile File spareRecords;

    private static File spareRecord(File copy) {
        File spare = spareRecords;
        return spare == null ? null : new File(spare, sha256(copy.getAbsolutePath().getBytes(StandardCharsets.UTF_8)) + ".json");
    }
    /** The file only a complete macOS copy of the game has. */
    static final String MARKER = SteamSignIn.MARKER;

    /** One file the pin lists. */
    static final class Expected {
        final long size;
        final String sha256;

        Expected(long size, String sha256) {
            this.size = size;
            this.sha256 = sha256;
        }
    }

    /** The copy a build must be made from: {@code depot.json}. */
    static final class Pin {
        final String gameVersion;
        final String manifest;
        final long bytes;
        /** SHA-256 of the list's text: another list (a new patcher, a test list) is another pin. */
        final String hash;
        final Map<String, Expected> files;

        Pin(String gameVersion, String manifest, long bytes, String hash, Map<String, Expected> files) {
            this.gameVersion = gameVersion;
            this.manifest = manifest;
            this.bytes = bytes;
            this.hash = hash;
            this.files = Collections.unmodifiableMap(files);
        }

        static Pin parse(String text) throws JSONException {
            JSONObject json = new JSONObject(text);
            Map<String, Expected> files = new LinkedHashMap<>();
            JSONArray list = json.getJSONArray("files");
            for (int i = 0; i < list.length(); i++) {
                JSONObject item = list.getJSONObject(i);
                files.put(item.getString("path"), new Expected(item.getLong("size"), item.getString("sha256").toLowerCase(Locale.ROOT)));
            }
            return new Pin(json.optString("game_version"), json.optString("manifest"), json.optLong("bytes"),
                    sha256(text.getBytes(StandardCharsets.UTF_8)), files);
        }

        /** For the stage plan: the version, the manifest and the list's hash. */
        String describe() {
            return gameVersion + " " + manifest + " " + hash.substring(0, 16);
        }
    }

    /** What a check found. */
    static final class Result {
        final boolean matches;
        final List<String> differ;
        final List<String> missing;
        /** Files hashed in this check (0 when the record was taken). */
        final int hashed;
        /** The copy's version when it does not match ("" when it cannot be told). */
        final String version;
        /** The record of an earlier full check was taken: nothing was hashed. */
        final boolean fromRecord;
        /** Why the record of a check that passed could not be written ("" when it was, or when nothing was to be written). */
        final String recordError;

        Result(boolean matches, List<String> differ, List<String> missing, int hashed, String version, boolean fromRecord) {
            this(matches, differ, missing, hashed, version, fromRecord, "");
        }

        Result(boolean matches, List<String> differ, List<String> missing, int hashed, String version, boolean fromRecord,
               String recordError) {
            this.matches = matches;
            this.differ = differ;
            this.missing = missing;
            this.hashed = hashed;
            this.version = version;
            this.fromRecord = fromRecord;
            this.recordError = recordError;
        }
    }

    /** Hears how far a full check is; throws (DepotDownload.Cancelled) to stop it. */
    interface Progress {
        void at(int files, int totalFiles, long bytes, long totalBytes) throws IOException;
    }

    private CopyCheck() {
    }

    // ---- the cheap look: the record ----

    /** The copy has a record of a full check for this pin, and no listed file changed size or time since. */
    static boolean recorded(File copy, Pin pin) {
        if (copy == null || pin == null) {
            return false;
        }
        JSONObject record = readJson(new File(copy, RECORD));
        if (record == null || !pin.hash.equals(record.optString("list_sha256"))) {
            File spare = spareRecord(copy);
            record = spare == null ? null : readJson(spare);
        }
        if (record == null || !pin.hash.equals(record.optString("list_sha256"))) {
            return false;
        }
        JSONObject files = record.optJSONObject("files");
        if (files == null || files.length() != pin.files.size()) {
            return false;
        }
        for (String path : pin.files.keySet()) {
            JSONArray known = files.optJSONArray(path);
            File file = new File(copy, path);
            if (known == null || known.length() != 2 || !file.isFile()
                    || known.optLong(0, -1) != file.length() || known.optLong(1, -1) != file.lastModified()) {
                return false;
            }
        }
        return true;
    }

    // ---- the full check ----

    /** The record if it holds, else the full check. Blocks for as long as hashing takes. */
    static Result verify(File copy, Pin pin, Progress progress) throws IOException {
        if (recorded(copy, pin)) {
            return new Result(true, Collections.<String>emptyList(), Collections.<String>emptyList(), 0, pin.gameVersion, true);
        }
        return check(copy, pin, progress);
    }

    /**
     * Hash every file the pin lists. When all match, the record is written; otherwise an earlier
     * record is deleted and the copy's version is read for the message. Blocks.
     */
    static Result check(File copy, Pin pin, Progress progress) throws IOException {
        List<String> differ = new ArrayList<>();
        List<String> missing = new ArrayList<>();
        Map<String, long[]> seen = new LinkedHashMap<>();
        int files = 0;
        long bytes = 0;
        int total = pin.files.size();
        if (progress != null) {
            progress.at(0, total, 0, pin.bytes);
        }
        for (Map.Entry<String, Expected> entry : pin.files.entrySet()) {
            File file = new File(copy, entry.getKey());
            Expected want = entry.getValue();
            if (!file.isFile()) {
                missing.add(entry.getKey());
            } else {
                long size = file.length();
                long time = file.lastModified();
                String sum = size == want.size ? sha256(file, progress, files, total, bytes, pin.bytes) : null;
                // A file that changed while it was read counts as one that differs: what was hashed is not what is there.
                if (sum == null || !sum.equals(want.sha256) || file.length() != size || file.lastModified() != time) {
                    differ.add(entry.getKey());
                } else {
                    seen.put(entry.getKey(), new long[] {size, time});
                }
                bytes += size;
            }
            files++;
            if (progress != null) {
                progress.at(files, total, bytes, pin.bytes);
            }
        }
        boolean matches = differ.isEmpty() && missing.isEmpty();
        if (matches) {
            new File(copy, FAILED).delete();
            // The copy passed: a record that cannot be written (a folder this install may not
            // write) costs only the full check again next time, never the copy.
            String error = "";
            try {
                writeRecord(copy, pin, seen);
            } catch (IOException failed) {
                error = failed.getMessage() == null ? failed.toString() : failed.getMessage();
            }
            return new Result(true, differ, missing, files, pin.gameVersion, false, error);
        }
        File record = new File(copy, RECORD);
        if (record.exists() && !record.delete()) {
            throw new IOException("cannot delete the old record of the game copy's check");
        }
        File spare = spareRecord(copy);
        if (spare != null && spare.exists() && !spare.delete()) {
            throw new IOException("cannot delete the old record of the game copy's check");
        }
        String version = GameVersion.of(copy);
        version = version == null ? "" : version;
        try {
            writeJson(new File(copy, FAILED), new JSONObject().put("version", 1).put("copy", identity(copy))
                    .put("list_sha256", pin.hash).put("copy_version", version)
                    .put("differ", differ.size()).put("missing", missing.size()));
        } catch (IOException | JSONException unwritten) {
            // Without the note the copy is not offered for deletion; the check still says what it found.
        }
        return new Result(false, differ, missing, files, version, false);
    }

    /**
     * The record of a check that passed, for a copy whose every listed file the caller hashed in
     * the same run and found right (the import of a brought copy hashes every file it writes).
     */
    static void writeRecord(File copy, Pin pin) throws IOException {
        Map<String, long[]> seen = new LinkedHashMap<>();
        for (Map.Entry<String, Expected> entry : pin.files.entrySet()) {
            File file = new File(copy, entry.getKey());
            if (!file.isFile() || file.length() != entry.getValue().size) {
                throw new IOException("a file of the game copy is not what was checked: " + entry.getKey());
            }
            seen.put(entry.getKey(), new long[] {file.length(), file.lastModified()});
        }
        writeRecord(copy, pin, seen);
    }

    private static void writeRecord(File copy, Pin pin, Map<String, long[]> seen) throws IOException {
        new File(copy, FAILED).delete();
        try {
            JSONObject files = new JSONObject();
            for (Map.Entry<String, long[]> entry : seen.entrySet()) {
                files.put(entry.getKey(), new JSONArray().put(entry.getValue()[0]).put(entry.getValue()[1]));
            }
            JSONObject record = new JSONObject().put("version", 1).put("game_version", pin.gameVersion)
                    .put("manifest", pin.manifest).put("list_sha256", pin.hash).put("files", files);
            try {
                writeJson(new File(copy, RECORD), record);
            } catch (IOException unwritable) {
                // The copy's folder does not take it: the app's own storage does, if there is one.
                File spare = spareRecord(copy);
                if (spare == null) {
                    throw unwritable;
                }
                File folder = spare.getParentFile();
                if (folder != null && !folder.isDirectory() && !folder.mkdirs()) {
                    throw unwritable;
                }
                writeJson(spare, record);
            }
        } catch (JSONException impossible) {
            throw new IOException(impossible);
        }
    }

    // ---- which copy it is ----

    /**
     * What tells this copy from another: its folder and the size and time of its marker file and
     * of Info.plist. A new copy (downloaded, brought, replaced) changes them; the check's own
     * files ({@link #RECORD}, {@link #ANYWAY}) do not.
     */
    static String identity(File copy) {
        File marker = new File(copy, MARKER);
        File plist = new File(copy, GameVersion.PLIST);
        return copy.getPath() + " " + stamp(marker) + " " + stamp(plist);
    }

    private static String stamp(File file) {
        return file.isFile() ? file.length() + "@" + file.lastModified() : "-";
    }

    // ---- the player's word ----

    /** The player chose to build with this copy, as it is now, against this pin. */
    static boolean anyway(File copy, Pin pin) {
        if (copy == null || pin == null) {
            return false;
        }
        JSONObject word = readJson(new File(copy, ANYWAY));
        return word != null && pin.hash.equals(word.optString("list_sha256")) && identity(copy).equals(word.optString("copy"));
    }

    static void allowAnyway(File copy, Pin pin, String version) throws IOException {
        try {
            writeJson(new File(copy, ANYWAY), new JSONObject().put("version", 1).put("copy", identity(copy))
                    .put("list_sha256", pin.hash).put("pinned_version", pin.gameVersion).put("copy_version", version == null ? "" : version));
        } catch (JSONException impossible) {
            throw new IOException(impossible);
        }
    }

    static void forgetAnyway(File copy) {
        new File(copy, ANYWAY).delete();
    }

    /** The version the player was told the copy is, when they chose to use it anyway ("" if unknown). */
    static String anywayVersion(File copy) {
        JSONObject word = readJson(new File(copy, ANYWAY));
        return word == null ? "" : word.optString("copy_version");
    }

    // ---- which copies are known not to match, and which may be deleted ----

    /** A full check of this copy, as it is now, against this pin did not pass ({@link #FAILED}). */
    static boolean failed(File copy, Pin pin) {
        if (copy == null || pin == null) {
            return false;
        }
        JSONObject note = readJson(new File(copy, FAILED));
        return note != null && pin.hash.equals(note.optString("list_sha256")) && identity(copy).equals(note.optString("copy"));
    }

    /** The version the failed check read from the copy ("" when it could not tell). */
    static String failedVersion(File copy) {
        JSONObject note = readJson(new File(copy, FAILED));
        return note == null ? "" : note.optString("copy_version");
    }

    /**
     * The copy is known not to be the pinned one: a full check of it failed, the player chose to
     * use it anyway (which is offered only for a copy that failed), or its assembly says another
     * version. Info.plist is not asked: the game's builds do not keep it up to date. A copy that
     * was never checked is not known to be wrong. Reads the assembly (a few MB): off the main thread.
     */
    static boolean knownWrong(File copy, Pin pin) {
        if (copy == null || pin == null || !new File(copy, MARKER).isFile() || recorded(copy, pin)) {
            return false;
        }
        if (failed(copy, pin) || anyway(copy, pin)) {
            return true;
        }
        String version = GameVersion.fromAssembly(new File(copy, GameVersion.MANAGED + GameVersion.ASSEMBLY));
        return version != null && !version.equals(pin.gameVersion);
    }

    /** The copies of {@code copies} that "Delete the old copy" deletes: only those {@link #knownWrong}. */
    static List<File> wrongCopies(List<File> copies, Pin pin) {
        List<File> out = new ArrayList<>();
        for (File copy : copies) {
            if (knownWrong(copy, pin)) {
                out.add(copy);
            }
        }
        return out;
    }

    /** It is known that a build uses this copy: it passed the check, or the player chose it anyway. */
    static boolean knownInUse(File used, Pin pin) {
        return used != null && (recorded(used, pin) || anyway(used, pin));
    }

    /**
     * The places the Storage page's "Other game copies" deletes: every place but the copy a build
     * uses, and nothing at all unless that copy is known ({@link #knownInUse}). Before the check
     * has run, the first copy found is only a guess, and the others may hold the good one.
     */
    static List<File> otherPlaces(List<File> places, File used, Pin pin) {
        List<File> out = new ArrayList<>();
        if (!knownInUse(used, pin)) {
            return out;
        }
        for (File place : places) {
            if (!place.equals(used)) {
                out.add(place);
            }
        }
        return out;
    }

    // ---- after a download that does not match ----

    /**
     * Delete the files that differ from the pin, so that the next download fetches them: the
     * download's own record cannot tell a file Steam's manifest calls complete from one the pin
     * wants (a file that is not there is never complete). Returns how many went.
     */
    static int deleteDiffering(File copy, Result result) {
        int deleted = 0;
        for (String path : result.differ) {
            File file = new File(copy, path);
            if (file.isFile() && file.delete()) {
                deleted++;
            }
        }
        return deleted;
    }

    /** The reason a download that did not match stops, true to what Retry then does. */
    static String afterDownload(Result result, Pin pin, int deleted) {
        StringBuilder text = new StringBuilder("The download finished, but its files do not match version ").append(pin.gameVersion)
                .append(": ").append(counts(result.differ.size(), result.missing.size()));
        if (deleted > 0) {
            text.append(deleted == result.differ.size() ? " The files that differ were deleted; Retry downloads them again."
                    : " " + deleted + " of the files that differ were deleted; Retry downloads those again.");
        }
        if (!result.missing.isEmpty()) {
            text.append(" Steam's list for this version does not have the missing files, so Retry cannot fetch them. Share the log.");
        } else if (deleted < result.differ.size()) {
            text.append(" Some files that differ could not be deleted, so Retry keeps them. Share the log.");
        }
        return text.toString();
    }

    // ---- for the stage plan and the screens ----

    static final String CHECKED = "checked";
    static final String USED_ANYWAY = "anyway";
    static final String UNCHECKED = "unchecked";
    static final String NO_COPY = "no copy";

    /**
     * Cheap: from the files of the check only, never hashing. {@code honourAnyway}: the player's
     * word counts (not on the Steam route, which downloads the pinned version over the copy).
     */
    static String status(File copy, Pin pin, boolean honourAnyway) {
        if (copy == null || !new File(copy, MARKER).isFile()) {
            return NO_COPY;
        }
        if (recorded(copy, pin)) {
            return CHECKED;
        }
        return honourAnyway && anyway(copy, pin) ? USED_ANYWAY : UNCHECKED;
    }

    /**
     * The copy may be built from: it passed the check, or (not on the Steam route, which downloads
     * the pinned version over it) the player chose to use it anyway.
     */
    static boolean accepted(File copy, Pin pin, boolean steamRoute) {
        String status = status(copy, pin, !steamRoute);
        return CHECKED.equals(status) || USED_ANYWAY.equals(status);
    }

    /**
     * Of the copies on the device (in the order they are looked for), the one a build uses: one
     * that passed the check, else one the player chose to use anyway, else the first. Null if none.
     */
    static File choose(List<File> copies, Pin pin) {
        for (File copy : copies) {
            if (recorded(copy, pin)) {
                return copy;
            }
        }
        for (File copy : copies) {
            if (anyway(copy, pin)) {
                return copy;
            }
        }
        return copies.isEmpty() ? null : copies.get(0);
    }

    /**
     * The reason a copy is not used, for the screen: "The game copy on this phone is version
     * 2.5.0; this patcher builds 2.5.3. 412 files differ and 3 are missing."
     */
    static String mismatch(Result result, Pin pin) {
        String counts = counts(result.differ.size(), result.missing.size());
        if (result.version.isEmpty()) {
            return "The game copy on this phone is another version; this patcher builds " + pin.gameVersion + ". " + counts;
        }
        if (result.version.equals(pin.gameVersion)) {
            return "The game copy on this phone does not pass the check for version " + pin.gameVersion + ". " + counts;
        }
        return "The game copy on this phone is version " + result.version + "; this patcher builds " + pin.gameVersion + ". " + counts;
    }

    /** "412 files differ and 3 are missing.", "1 file differs.", "3 files are missing." */
    static String counts(int differ, int missing) {
        String differing = String.format(Locale.ROOT, "%,d", differ) + (differ == 1 ? " file differs" : " files differ");
        String absent = String.format(Locale.ROOT, "%,d", missing);
        if (missing == 0) {
            return differing + ".";
        }
        if (differ == 0) {
            return absent + (missing == 1 ? " file is missing." : " files are missing.");
        }
        return differing + " and " + absent + (missing == 1 ? " is missing." : " are missing.");
    }

    // ---- helpers ----

    private static JSONObject readJson(File file) {
        if (!file.isFile() || file.length() > (16 << 20)) {
            return null;
        }
        try {
            return new JSONObject(new String(readAll(file), StandardCharsets.UTF_8));
        } catch (IOException | JSONException unreadable) {
            return null;                // an unreadable record is no record: the copy is checked again
        }
    }

    private static void writeJson(File file, JSONObject json) throws IOException {
        File temp = new File(file.getPath() + ".new");
        try (OutputStream out = new FileOutputStream(temp)) {
            out.write(json.toString().getBytes(StandardCharsets.UTF_8));
        }
        if (file.exists() && !file.delete()) {
            throw new IOException("cannot replace " + file.getName());
        }
        if (!temp.renameTo(file)) {
            throw new IOException("cannot write " + file.getName());
        }
    }

    private static byte[] readAll(File file) throws IOException {
        try (InputStream in = new FileInputStream(file)) {
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] buffer = new byte[1 << 14];
            for (int n = in.read(buffer); n >= 0; n = in.read(buffer)) {
                out.write(buffer, 0, n);
            }
            return out.toByteArray();
        }
    }

    static String sha256(byte[] data) {
        return hex(digest().digest(data));
    }

    private static String sha256(File file, Progress progress, int files, int totalFiles, long before, long totalBytes) throws IOException {
        MessageDigest digest = digest();
        byte[] buffer = new byte[1 << 20];
        long read = 0;
        long reported = 0;
        try (InputStream in = new FileInputStream(file)) {
            for (int n = in.read(buffer); n >= 0; n = in.read(buffer)) {
                digest.update(buffer, 0, n);
                read += n;
                if (progress != null && read - reported >= (32L << 20)) {
                    reported = read;
                    progress.at(files, totalFiles, before + read, totalBytes);
                }
            }
        }
        return hex(digest.digest());
    }

    private static MessageDigest digest() {
        try {
            return MessageDigest.getInstance("SHA-256");
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    private static String hex(byte[] bytes) {
        StringBuilder out = new StringBuilder(bytes.length * 2);
        for (byte b : bytes) {
            out.append(Character.forDigit((b >> 4) & 0xF, 16)).append(Character.forDigit(b & 0xF, 16));
        }
        return out.toString();
    }
}
