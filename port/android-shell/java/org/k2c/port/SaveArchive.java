// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.FilterInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.text.SimpleDateFormat;
import java.util.ArrayList;
import java.util.Date;
import java.util.Enumeration;
import java.util.HashSet;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.TimeZone;
import java.util.TreeMap;
import java.util.regex.Pattern;
import java.util.zip.CRC32;
import java.util.zip.GZIPInputStream;
import java.util.zip.ZipEntry;
import java.util.zip.ZipException;
import java.util.zip.ZipFile;
import java.util.zip.ZipInputStream;
import java.util.zip.ZipOutputStream;

/**
 * The ".k2csave" archive: the game's own save files, unchanged, under "Release/", plus a
 * manifest with a SHA-256 per file. The same format is written and read on the PC by
 * {@code k2c/saves.py}; the two implementations are tested against each other, including on
 * archives made to trip one of them.
 *
 * An archive is a file from someone else. Every size is bounded before anything is read into
 * memory, the archive is read through its central directory (as the PC tool does, so both see
 * the same entries), and nothing on disk is touched until the whole archive has been checked.
 *
 * No Android dependency, so this class runs on a desktop JVM in the tests.
 */
final class SaveArchive {
    static final int FORMAT = 1;
    static final String EXTENSION = ".k2csave";
    static final String MANIFEST = "k2c-save.json";
    static final String FOLDER = "Release";
    /** The one file the game loads (its save data version is part of the name). */
    static final String GLOBAL_NAME = "global-v35";
    /** The newest save-data version this game version can load. */
    static final int MAX_SAVE_VERSION = 16;
    static final int MAX_FILES = 64;
    static final int MAX_FILE_BYTES = 16 * 1024 * 1024;          // one save file as stored
    static final int MAX_TOTAL_BYTES = 64 * 1024 * 1024;         // all save files together
    static final int MAX_UNPACKED_BYTES = 128 * 1024 * 1024;     // one save file's JSON
    static final int MAX_MANIFEST_BYTES = 256 * 1024;
    static final int MAX_ARCHIVE_BYTES = MAX_TOTAL_BYTES + 4 * 1024 * 1024;

    private static final String VERSION_MEMBER = "serializedSaveDataVersion";
    private static final Pattern SAVE_NAME =
            Pattern.compile("(?:demo-)?global-v\\d{1,4}|island-v\\d{1,4}-(?:c\\d{1,4}|ch\\d{1,6})-l\\d{1,4}");

    /** A save file or archive that must not be installed; the message says why. */
    static final class SaveException extends IOException {
        SaveException(String message) {
            super(message);
        }
    }

    private SaveArchive() {
    }

    static boolean isSaveName(String name) {
        return SAVE_NAME.matcher(name).matches();
    }

    /** Checks one save file: its name, its size, that it holds one JSON object, and its save version. */
    static void checkFile(String name, byte[] raw) throws SaveException {
        if (!isSaveName(name)) throw new SaveException("'" + name + "' is not one of the game's save files");
        if (raw.length == 0) throw new SaveException(name + " is empty");
        if (raw.length > MAX_FILE_BYTES) throw new SaveException(name + " is too large");
        boolean compressed = raw.length > 2 && (raw[0] & 0xff) == 0x1f && (raw[1] & 0xff) == 0x8b;
        JsonScan.Member version;
        try {
            InputStream body = new ByteArrayInputStream(raw);
            if (compressed) body = new GZIPInputStream(body, 65536);
            try (InputStream bounded = new Bounded(body, MAX_UNPACKED_BYTES, name)) {
                version = JsonScan.scan(bounded, VERSION_MEMBER);
            }
        } catch (SaveException tooLarge) {
            throw tooLarge;
        } catch (IOException notASave) {
            throw new SaveException(name + " is not a save file of this game (" + notASave.getMessage() + ")");
        }
        if (name.equals(GLOBAL_NAME)) {
            if (version.present && version.value == null) throw new SaveException(name + " has no usable save version");
            long number = version.present ? version.value : 0L;
            if (number > MAX_SAVE_VERSION) {
                throw new SaveException(name + " was written by a newer game version (save version " + number
                        + ", this game reads up to " + MAX_SAVE_VERSION + ")");
            }
        }
    }

    /** The save files in a "Release" folder; other files in it (temporary ones) are left out. */
    static Map<String, byte[]> collect(File releaseDir) throws IOException {
        Map<String, byte[]> files = new TreeMap<>();
        long total = 0;
        File[] listed = releaseDir.listFiles();
        if (listed != null) {
            for (File file : listed) {
                if (!file.isFile() || !isSaveName(file.getName())) continue;
                if (file.length() > MAX_FILE_BYTES) throw new SaveException(file.getName() + " is too large");
                total += file.length();
                if (total > MAX_TOTAL_BYTES || files.size() >= MAX_FILES) throw new SaveException("the saves are too large to pack");
                try (InputStream in = new FileInputStream(file)) {
                    files.put(file.getName(), readAll(in, MAX_FILE_BYTES, file.getName()));
                }
            }
        }
        if (files.isEmpty()) throw new SaveException("there are no saves yet");
        return files;
    }

    /** Writes an archive holding {@code files}. Returns the names written. */
    static List<String> write(Map<String, byte[]> files, OutputStream out, String origin, String gameVersion,
                              String portVersion) throws IOException {
        Map<String, byte[]> sorted = new TreeMap<>(files);
        checkSet(sorted);

        SimpleDateFormat stamp = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
        stamp.setTimeZone(TimeZone.getTimeZone("UTC"));
        StringBuilder manifest = new StringBuilder("{\n");
        manifest.append("  \"format\": ").append(FORMAT).append(",\n");
        manifest.append("  \"origin\": ").append(MiniJson.quote(origin)).append(",\n");
        manifest.append("  \"game_version\": ").append(MiniJson.quote(gameVersion)).append(",\n");
        manifest.append("  \"port_version\": ").append(MiniJson.quote(portVersion)).append(",\n");
        manifest.append("  \"created\": ").append(MiniJson.quote(stamp.format(new Date()))).append(",\n");
        manifest.append("  \"files\": [");
        boolean first = true;
        for (Map.Entry<String, byte[]> file : sorted.entrySet()) {
            manifest.append(first ? "\n" : ",\n");
            first = false;
            manifest.append("    {\"name\": ").append(MiniJson.quote(file.getKey()))
                    .append(", \"bytes\": ").append(file.getValue().length)
                    .append(", \"sha256\": ").append(MiniJson.quote(sha256(file.getValue()))).append("}");
        }
        manifest.append("\n  ]\n}\n");

        ZipOutputStream zip = new ZipOutputStream(out);
        zip.putNextEntry(new ZipEntry(MANIFEST));
        zip.write(manifest.toString().getBytes(StandardCharsets.UTF_8));
        zip.closeEntry();
        for (Map.Entry<String, byte[]> file : sorted.entrySet()) {
            // The save files are gzip already; storing them keeps the archive trivially readable.
            byte[] raw = file.getValue();
            ZipEntry entry = new ZipEntry(FOLDER + "/" + file.getKey());
            CRC32 crc = new CRC32();
            crc.update(raw);
            entry.setMethod(ZipEntry.STORED);
            entry.setSize(raw.length);
            entry.setCompressedSize(raw.length);
            entry.setCrc(crc.getValue());
            zip.putNextEntry(entry);
            zip.write(raw);
            zip.closeEntry();
        }
        zip.finish();
        zip.flush();
        return new ArrayList<>(sorted.keySet());
    }

    /**
     * Reads and checks an archive that arrives as a stream. The stream is first copied to a
     * file in {@code scratchDir} (bounded), because a zip archive is read reliably only through
     * its directory at the end. Returns the save files (name to content).
     */
    static Map<String, byte[]> read(InputStream in, File scratchDir) throws IOException {
        if (!scratchDir.isDirectory() && !scratchDir.mkdirs()) throw new IOException("cannot create " + scratchDir);
        File copy = File.createTempFile("incoming", EXTENSION, scratchDir);
        try {
            try (OutputStream out = new FileOutputStream(copy)) {
                byte[] buffer = new byte[65536];
                long total = 0;
                int count;
                while ((count = in.read(buffer)) > 0) {
                    total += count;
                    if (total > MAX_ARCHIVE_BYTES) throw new SaveException("the file is too large to be a save archive");
                    out.write(buffer, 0, count);
                }
            }
            return read(copy);
        } finally {
            if (!copy.delete()) copy.deleteOnExit();
        }
    }

    /** Reads and checks an archive file. Returns the save files (name to content). */
    static Map<String, byte[]> read(File archive) throws IOException {
        if (archive.length() > MAX_ARCHIVE_BYTES) throw new SaveException("the file is too large to be a save archive");
        ZipFile zip;
        try {
            zip = new ZipFile(archive);
        } catch (ZipException notZip) {
            throw new SaveException("not a save archive (" + notZip.getMessage() + ")");
        }
        try {
            Map<String, ZipEntry> entries = new TreeMap<>();
            Enumeration<? extends ZipEntry> listed = zip.entries();
            while (listed.hasMoreElements()) {
                ZipEntry entry = listed.nextElement();
                if (entries.size() > MAX_FILES) throw new SaveException("the archive holds too many files");
                if (entries.put(entry.getName(), entry) != null) throw new SaveException("the archive lists a file twice");
            }
            ZipEntry manifestEntry = entries.remove(MANIFEST);
            if (manifestEntry == null) {
                throw new SaveException("the archive has no " + MANIFEST + "; it was not written by this port");
            }
            Object parsed;
            try {
                byte[] bytes = readEntry(zip, manifestEntry, MAX_MANIFEST_BYTES);
                parsed = MiniJson.parse(new String(bytes, StandardCharsets.UTF_8));
            } catch (SaveException tooLarge) {
                throw tooLarge;
            } catch (IOException unreadable) {
                throw new SaveException(MANIFEST + " is not readable");
            }
            if (!(parsed instanceof Map)) throw new SaveException(MANIFEST + " is not readable");
            Map<?, ?> manifest = (Map<?, ?>) parsed;
            Object format = manifest.get("format");
            if (!(format instanceof Long) || (Long) format != FORMAT) {
                throw new SaveException("unsupported archive format " + format + " (this app reads format " + FORMAT + ")");
            }
            Object files = manifest.get("files");
            if (!(files instanceof List) || ((List<?>) files).isEmpty()) throw new SaveException(MANIFEST + " lists no files");
            if (((List<?>) files).size() > MAX_FILES) throw new SaveException("the archive holds too many files");
            Map<String, String> expected = new TreeMap<>();
            for (Object item : (List<?>) files) {
                if (!(item instanceof Map)) throw new SaveException(MANIFEST + " has a malformed file entry");
                Object name = ((Map<?, ?>) item).get("name");
                Object digest = ((Map<?, ?>) item).get("sha256");
                if (!(name instanceof String) || !(digest instanceof String)) {
                    throw new SaveException(MANIFEST + " has a malformed file entry");
                }
                if (!isSaveName((String) name)) throw new SaveException("'" + name + "' is not one of the game's save files");
                if (expected.put((String) name, ((String) digest).toLowerCase(Locale.US)) != null) {
                    throw new SaveException(MANIFEST + " lists a file twice");
                }
            }
            Set<String> wanted = new HashSet<>();
            for (String name : expected.keySet()) wanted.add(FOLDER + "/" + name);
            if (!wanted.equals(entries.keySet())) {
                throw new SaveException("the archive's contents do not match its manifest");
            }
            checkLocalHeaders(archive, wanted);
            long total = 0;
            for (ZipEntry entry : entries.values()) {
                if (entry.getSize() > MAX_FILE_BYTES) throw new SaveException(entry.getName() + " is too large");
                total += Math.max(0, entry.getSize());
            }
            if (total > MAX_TOTAL_BYTES) throw new SaveException("the saves in the archive are too large");
            Map<String, byte[]> result = new TreeMap<>();
            total = 0;
            for (Map.Entry<String, String> file : expected.entrySet()) {
                byte[] raw = readEntry(zip, entries.get(FOLDER + "/" + file.getKey()), MAX_FILE_BYTES);
                total += raw.length;
                if (total > MAX_TOTAL_BYTES) throw new SaveException("the saves in the archive are too large");
                if (!sha256(raw).equals(file.getValue())) {
                    throw new SaveException(file.getKey() + " does not match its checksum; the archive is damaged");
                }
                result.put(file.getKey(), raw);
            }
            checkSet(result);
            return result;
        } catch (SaveException refused) {
            throw refused;
        } catch (ZipException damaged) {
            throw new SaveException("not a save archive (" + damaged.getMessage() + ")");
        } finally {
            zip.close();
        }
    }

    /**
     * A zip archive names each entry twice: in the directory at its end, which this class and
     * the PC tool go by, and in a header in front of the entry's data. They must agree, or two
     * readers could see two different archives in one file.
     */
    private static void checkLocalHeaders(File archive, Set<String> wantedSaves) throws IOException {
        Set<String> local = new HashSet<>();
        long budget = (long) MAX_TOTAL_BYTES + MAX_MANIFEST_BYTES;
        byte[] buffer = new byte[65536];
        try (ZipInputStream stream = new ZipInputStream(new FileInputStream(archive))) {
            ZipEntry entry;
            while ((entry = stream.getNextEntry()) != null) {
                if (local.size() > MAX_FILES) throw new SaveException("the archive holds too many files");
                if (!local.add(entry.getName())) throw new SaveException("the archive lists a file twice");
                int count;
                while ((count = stream.read(buffer)) > 0) {
                    budget -= count;
                    if (budget < 0) throw new SaveException("the saves in the archive are too large");
                }
            }
        } catch (SaveException refused) {
            throw refused;
        } catch (IOException damaged) {
            throw new SaveException("not a save archive (" + damaged.getMessage() + ")");
        }
        Set<String> wanted = new HashSet<>(wantedSaves);
        wanted.add(MANIFEST);
        if (!local.equals(wanted)) throw new SaveException("the archive's directory and its entries disagree");
    }

    private static void checkSet(Map<String, byte[]> files) throws SaveException {
        if (files.size() > MAX_FILES) throw new SaveException("too many save files");
        long total = 0;
        for (Map.Entry<String, byte[]> file : files.entrySet()) {
            checkFile(file.getKey(), file.getValue());
            total += file.getValue().length;
        }
        if (total > MAX_TOTAL_BYTES) throw new SaveException("the saves are too large");
        if (!files.containsKey(GLOBAL_NAME)) {
            throw new SaveException("there is no " + GLOBAL_NAME + " among the saves; it is the file the game loads");
        }
    }

    /**
     * Replaces the save files in {@code releaseDir}.
     *
     * The new files are first written completely to a staging folder. Only then are the files
     * that were there moved to a sibling "Release.backup" folder and the new ones moved in;
     * if moving in fails, the old files are put back. The backup is replaced only by saves
     * that include the file the game loads, so a second import after a bad one cannot replace
     * a good backup with nothing. Returns the backup folder, or null when there was nothing to
     * back up.
     */
    static File install(Map<String, byte[]> files, File releaseDir) throws IOException {
        checkSet(new TreeMap<>(files));
        File parent = releaseDir.getAbsoluteFile().getParentFile();
        File staging = new File(parent, releaseDir.getName() + ".incoming");
        File backup = new File(parent, releaseDir.getName() + ".backup");
        clear(staging);
        if (!staging.isDirectory() && !staging.mkdirs()) throw new IOException("cannot create " + staging);
        try {
            for (Map.Entry<String, byte[]> file : files.entrySet()) {
                try (FileOutputStream out = new FileOutputStream(new File(staging, file.getKey()))) {
                    out.write(file.getValue());
                    out.getFD().sync();
                }
            }
            if (!releaseDir.isDirectory() && !releaseDir.mkdirs()) throw new IOException("cannot create " + releaseDir);
            List<File> existing = saveFiles(releaseDir);
            boolean existingLoadable = new File(releaseDir, GLOBAL_NAME).isFile();
            boolean backupLoadable = new File(backup, GLOBAL_NAME).isFile();
            File keptIn = null;
            if (!existing.isEmpty()) {
                // Saves the game could not load never push a loadable backup out.
                keptIn = existingLoadable || !backupLoadable ? backup : new File(parent, releaseDir.getName() + ".backup-2");
                clear(keptIn);
                if (!keptIn.isDirectory() && !keptIn.mkdirs()) throw new IOException("cannot create " + keptIn);
                for (File file : existing) move(file, new File(keptIn, file.getName()));
            }
            List<String> placed = new ArrayList<>();
            try {
                for (String name : files.keySet()) {
                    move(new File(staging, name), new File(releaseDir, name));
                    placed.add(name);
                }
            } catch (IOException failed) {
                for (String name : placed) new File(releaseDir, name).delete();
                if (keptIn != null) {
                    for (File file : saveFiles(keptIn)) move(file, new File(releaseDir, file.getName()));
                }
                throw new IOException("could not write the new saves (" + failed.getMessage()
                        + "); the saves that were there have been put back");
            }
            return keptIn;
        } finally {
            clear(staging);
        }
    }

    private static List<File> saveFiles(File folder) {
        List<File> found = new ArrayList<>();
        File[] listed = folder.listFiles();
        if (listed != null) {
            for (File file : listed) {
                if (file.isFile() && isSaveName(file.getName())) found.add(file);
            }
        }
        return found;
    }

    /** Removes a folder this class owns (staging, backup): its plain files, then the folder. */
    private static void clear(File folder) throws IOException {
        File[] listed = folder.listFiles();
        if (listed != null) {
            for (File file : listed) {
                if (file.isFile() && !file.delete()) throw new IOException("cannot remove " + file);
            }
        }
        if (folder.isDirectory()) folder.delete();
    }

    private static void move(File from, File to) throws IOException {
        if (to.exists() && !to.delete()) throw new IOException("cannot replace " + to);
        if (from.renameTo(to)) return;
        try (InputStream in = new FileInputStream(from); FileOutputStream out = new FileOutputStream(to)) {
            out.write(readAll(in, MAX_FILE_BYTES, from.getName()));
            out.getFD().sync();
        }
        if (!from.delete()) throw new IOException("cannot remove " + from);
    }

    static String sha256(byte[] data) {
        try {
            byte[] digest = MessageDigest.getInstance("SHA-256").digest(data);
            StringBuilder hex = new StringBuilder(digest.length * 2);
            for (byte b : digest) hex.append(String.format(Locale.US, "%02x", b & 0xff));
            return hex.toString();
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    private static byte[] readEntry(ZipFile zip, ZipEntry entry, int limit) throws IOException {
        if (entry.getSize() > limit) throw new SaveException(entry.getName() + " is too large");
        byte[] data;
        try (InputStream in = zip.getInputStream(entry)) {
            data = readAll(in, limit, entry.getName());
        }
        // The directory's size and checksum must be those of the data actually there.
        CRC32 crc = new CRC32();
        crc.update(data);
        if (entry.getSize() != data.length || (entry.getCrc() != -1 && entry.getCrc() != crc.getValue())) {
            throw new SaveException("not a save archive (" + entry.getName() + " does not match the archive's directory)");
        }
        return data;
    }

    private static byte[] readAll(InputStream in, long limit, String name) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] buffer = new byte[65536];
        long total = 0;
        int read;
        while ((read = in.read(buffer)) > 0) {
            total += read;
            if (total > limit) throw new SaveException(name + " is too large");
            out.write(buffer, 0, read);
        }
        return out.toByteArray();
    }

    /** Fails once more than {@code limit} bytes have been read through it. */
    private static final class Bounded extends FilterInputStream {
        private final long limit;
        private final String name;
        private long total;

        Bounded(InputStream in, long limit, String name) {
            super(in);
            this.limit = limit;
            this.name = name;
        }

        private void count(long more) throws SaveException {
            total += more;
            if (total > limit) throw new SaveException(name + " unpacks to more than " + limit / (1024 * 1024) + " MiB");
        }

        @Override
        public int read() throws IOException {
            int value = super.read();
            if (value >= 0) count(1);
            return value;
        }

        @Override
        public int read(byte[] buffer, int offset, int length) throws IOException {
            int count = super.read(buffer, offset, length);
            if (count > 0) count(count);
            return count;
        }
    }
}
