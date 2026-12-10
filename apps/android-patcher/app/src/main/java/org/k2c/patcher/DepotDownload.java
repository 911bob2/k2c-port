// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.RandomAccessFile;
import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

/**
 * Writes a depot to a folder from its manifest: the part of the download that does not know
 * Steam. It gets a list of files, each a list of chunks named by the SHA-1 of their content, and
 * something that can fetch a chunk; it decides what still has to be fetched, checks everything it
 * writes and can be stopped and started again at any point.
 *
 * <p>Rules it keeps:
 * <ul>
 * <li>A file is written as {@code name.k2c-part} and gets its name only when the SHA-1 of the
 *     whole file equals the manifest's. A file under its final name is complete.</li>
 * <li>On a second run a complete file is recognised by a record of its size and time (and can be
 *     checked again in full with {@code verifyAll}); a part file is read chunk by chunk and only
 *     the chunks whose SHA-1 is wrong are fetched.</li>
 * <li>A chunk whose content does not hash to its name is thrown away and fetched again; after
 *     {@code tries} failures the run ends with the error, and the next run goes on from there.</li>
 * <li>Names come from the network: a name that would leave the folder is refused.</li>
 * <li>The free space is checked against what is still to be written before the first byte.</li>
 * </ul>
 *
 * <p>No Android and no Steam classes here, so it is tested on a PC against a fake chunk source.
 */
final class DepotDownload {
    /** One chunk of a file. {@code id} is the SHA-1 of its {@code length} bytes. */
    static final class Chunk {
        final byte[] id;
        final long offset;
        final int length;
        /** For the chunk source: whatever it needs to fetch this chunk. */
        final Object handle;

        Chunk(byte[] id, long offset, int length, Object handle) {
            this.id = id;
            this.offset = offset;
            this.length = length;
            this.handle = handle;
        }
    }

    /** One entry of the manifest. */
    static final class Entry {
        static final int FILE = 0;
        static final int DIRECTORY = 1;
        static final int LINK = 2;

        final String path;
        final int kind;
        final long size;
        /** SHA-1 of the whole file, or null if the manifest has none. */
        final byte[] sha1;
        final boolean executable;
        final String linkTarget;
        final List<Chunk> chunks;

        Entry(String path, int kind, long size, byte[] sha1, boolean executable, String linkTarget, List<Chunk> chunks) {
            this.path = path;
            this.kind = kind;
            this.size = size;
            this.sha1 = sha1;
            this.executable = executable;
            this.linkTarget = linkTarget;
            this.chunks = chunks;
        }
    }

    /** Fetches the plain bytes of a chunk (downloaded, decrypted, unpacked). */
    interface ChunkSource {
        byte[] fetch(Entry entry, Chunk chunk) throws IOException;
    }

    /** Hears how far the download is and says whether to stop. */
    interface Listener {
        void progress(long doneBytes, long totalBytes, int doneFiles, int totalFiles, String name);

        boolean cancelled();
    }

    /** The run was stopped by the listener; everything written so far is kept. */
    static final class Cancelled extends IOException {
        Cancelled() {
            super("the download was stopped");
        }
    }

    /**
     * An error inside the app (a library refusing an argument, say), not of the connection: the
     * download stops at once, as trying the same request again gives the same error.
     */
    static final class AppError extends IOException {
        AppError(String message, Throwable cause) {
            super(message, cause);
        }
    }

    static final String APP_ERROR = "The download stopped on an error inside the app. Share the log.";

    /** Not enough free space for what is still to be written. */
    static final class NoSpace extends IOException {
        final long needed;
        final long free;

        NoSpace(long needed, long free) {
            super("not enough free storage: " + mib(needed) + " MB are still to be written and " + mib(free)
                    + " MB are free");
            this.needed = needed;
            this.free = free;
        }
    }

    /** What a run did. */
    static final class Result {
        int files;
        int filesAlreadyComplete;
        long bytes;
        long bytesFetched;
        long bytesKept;
        int chunksFetched;
        int chunksKept;
        int chunkRetries;
        final List<String> links = new ArrayList<>();
    }

    /** Free space kept beyond what is to be written. */
    static final long MARGIN = 64L << 20;
    static final String PART = ".k2c-part";
    static final String RECORD = ".k2c-depot-files";

    private final File root;
    private final ChunkSource source;
    private final Listener listener;
    int tries = 4;
    /** Milliseconds before a second, third... try of a chunk (multiplied by the try's number). */
    long retryPause = defaultRetryPause;
    /** Tests shorten the pause. */
    static long defaultRetryPause = 1500;
    /** Check complete files again in full instead of trusting the record of size and time. */
    boolean verifyAll;

    DepotDownload(File root, ChunkSource source, Listener listener) {
        this.root = root;
        this.source = source;
        this.listener = listener;
    }

    /** The file an entry is written to; refuses names that leave the folder. */
    File target(String path) throws IOException {
        String clean = path.replace('\\', '/');
        if (clean.isEmpty() || clean.startsWith("/") || clean.indexOf('\0') >= 0 || clean.contains(":")) {
            throw new IOException("the manifest has a file name that is not allowed");
        }
        for (String part : clean.split("/")) {
            if (part.equals("..") || part.equals(".") || part.isEmpty()) {
                throw new IOException("the manifest has a file name that is not allowed");
            }
        }
        if (clean.endsWith(PART) || clean.equals(RECORD)) {
            throw new IOException("the manifest has a file name that is not allowed");
        }
        return new File(root, clean);
    }

    /**
     * Download what is missing. {@code freeBytes} is the free space of the folder's volume, or a
     * negative number to skip the check.
     */
    Result run(List<Entry> manifest, long freeBytes) throws IOException {
        if (!root.isDirectory() && !root.mkdirs()) {
            throw new IOException("cannot create the folder for the game copy");
        }
        Map<String, long[]> record = readRecord();
        Result result = new Result();
        List<Entry> files = new ArrayList<>();
        List<Entry> todo = new ArrayList<>();
        long total = 0;
        long done = 0;
        long toWrite = 0;
        for (Entry entry : manifest) {
            File file = target(entry.path);
            if (entry.kind == Entry.DIRECTORY) {
                if (!file.isDirectory() && !file.mkdirs()) {
                    throw new IOException("cannot create a folder of the game copy");
                }
                continue;
            }
            if (entry.kind == Entry.LINK) {
                result.links.add(entry.path + " -> " + entry.linkTarget);
                continue;
            }
            checkChunks(entry);
            files.add(entry);
            total += entry.size;
            if (complete(entry, file, record)) {
                done += entry.size;
                result.filesAlreadyComplete++;
            } else {
                todo.add(entry);
                File part = new File(file.getPath() + PART);
                toWrite += Math.max(0, entry.size - (part.isFile() ? Math.min(part.length(), entry.size) : 0));
            }
        }
        result.files = files.size();
        result.bytes = total;
        if (freeBytes >= 0 && toWrite > 0 && toWrite + MARGIN > freeBytes) {
            throw new NoSpace(toWrite + MARGIN, freeBytes);
        }
        int doneFiles = result.filesAlreadyComplete;
        listener.progress(done, total, doneFiles, files.size(), "");
        for (Entry entry : todo) {
            if (listener.cancelled()) {
                throw new Cancelled();
            }
            done = one(entry, done, total, doneFiles, files.size(), result);
            doneFiles++;
            File file = target(entry.path);
            record.put(entry.path, new long[] {file.length(), file.lastModified()});
            writeRecord(record);
            listener.progress(done, total, doneFiles, files.size(), entry.path);
        }
        writeLinks(result.links);
        return result;
    }

    private static void checkChunks(Entry entry) throws IOException {
        long covered = 0;
        for (Chunk chunk : entry.chunks) {
            if (chunk.id == null || chunk.id.length != 20 || chunk.length < 0 || chunk.offset < 0
                    || chunk.offset + chunk.length > entry.size) {
                throw new IOException("the manifest's chunks do not fit their file");
            }
            covered += chunk.length;
        }
        if (covered != entry.size) {
            throw new IOException("the manifest's chunks do not add up to their file");
        }
    }

    private boolean complete(Entry entry, File file, Map<String, long[]> record) throws IOException {
        if (!file.isFile() || file.length() != entry.size) {
            return false;
        }
        long[] known = record.get(entry.path);
        if (!verifyAll && known != null && known[0] == file.length() && known[1] == file.lastModified()) {
            return true;
        }
        // Not in the record (or asked to check): the file counts only if its content is right.
        if (fileMatches(entry, file)) {
            record.put(entry.path, new long[] {file.length(), file.lastModified()});
            return true;
        }
        // Wrong content under the final name: make it a part file, its good chunks are kept.
        File part = new File(file.getPath() + PART);
        if (part.exists() && !part.delete()) {
            throw new IOException("cannot replace a file of the game copy");
        }
        if (!file.renameTo(part)) {
            throw new IOException("cannot replace a file of the game copy");
        }
        record.remove(entry.path);
        return false;
    }

    private boolean fileMatches(Entry entry, File file) throws IOException {
        if (entry.sha1 != null) {
            return Arrays.equals(entry.sha1, sha1(file));
        }
        try (RandomAccessFile in = new RandomAccessFile(file, "r")) {
            for (Chunk chunk : entry.chunks) {
                if (!chunkPresent(in, chunk)) {
                    return false;
                }
            }
        }
        return true;
    }

    /** Bring one file to completion. Returns the new count of bytes done. */
    private long one(Entry entry, long done, long total, int doneFiles, int totalFiles, Result result) throws IOException {
        File file = target(entry.path);
        File parent = file.getParentFile();
        if (parent != null && !parent.isDirectory() && !parent.mkdirs()) {
            throw new IOException("cannot create a folder of the game copy");
        }
        File part = new File(file.getPath() + PART);
        boolean had = part.isFile();
        try (RandomAccessFile out = new RandomAccessFile(part, "rw")) {
            if (out.length() > entry.size) {
                out.setLength(entry.size);
            }
            long lastReport = 0;
            for (Chunk chunk : entry.chunks) {
                if (listener.cancelled()) {
                    throw new Cancelled();
                }
                if (had && chunkPresent(out, chunk)) {
                    result.chunksKept++;
                    result.bytesKept += chunk.length;
                } else {
                    byte[] data = fetchChecked(entry, chunk, result);
                    out.seek(chunk.offset);
                    out.write(data);
                    result.chunksFetched++;
                    result.bytesFetched += data.length;
                }
                done += chunk.length;
                long now = System.nanoTime();
                if (now - lastReport > 250_000_000L) {
                    lastReport = now;
                    listener.progress(done, total, doneFiles, totalFiles, entry.path);
                }
            }
            out.setLength(entry.size);
            out.getFD().sync();
        }
        if (entry.sha1 != null && !Arrays.equals(entry.sha1, sha1(part))) {
            // Every chunk was right and the whole is not: the manifest and the file disagree.
            // Nothing of it can be trusted; the next run starts this file again.
            if (!part.delete()) {
                part.deleteOnExit();
            }
            throw new IOException("a downloaded file did not pass its check: " + entry.path);
        }
        if (file.exists() && !file.delete()) {
            throw new IOException("cannot replace a file of the game copy");
        }
        if (!part.renameTo(file)) {
            throw new IOException("cannot put a downloaded file in place");
        }
        if (entry.executable) {
            file.setExecutable(true, false);
        }
        return done;
    }

    private static boolean chunkPresent(RandomAccessFile file, Chunk chunk) throws IOException {
        if (file.length() < chunk.offset + chunk.length) {
            return false;
        }
        byte[] data = new byte[chunk.length];
        file.seek(chunk.offset);
        file.readFully(data);
        return Arrays.equals(chunk.id, sha1(data));
    }

    private byte[] fetchChecked(Entry entry, Chunk chunk, Result result) throws IOException {
        IOException last = null;
        for (int attempt = 1; attempt <= tries; attempt++) {
            if (listener.cancelled()) {
                throw new Cancelled();
            }
            try {
                byte[] data = source.fetch(entry, chunk);
                if (data != null && data.length == chunk.length && Arrays.equals(chunk.id, sha1(data))) {
                    return data;
                }
                last = new IOException("A downloaded piece did not pass its check.");
            } catch (Cancelled stop) {
                throw stop;
            } catch (AppError broken) {
                throw new AppError(APP_ERROR, broken);
            } catch (IOException error) {
                last = error;
            } catch (RuntimeException broken) {
                throw new AppError(APP_ERROR, broken);
            }
            if (attempt < tries) {
                result.chunkRetries++;
                pause(retryPause * attempt);
            }
        }
        String why = last == null || last.getMessage() == null ? "A piece of the download failed." : last.getMessage();
        throw new IOException(why + (why.endsWith(".") ? "" : ".") + " Tried " + tries + " times.", last);
    }

    private void pause(long millis) throws IOException {
        long end = System.currentTimeMillis() + millis;
        while (System.currentTimeMillis() < end) {
            if (listener.cancelled()) {
                throw new Cancelled();
            }
            try {
                Thread.sleep(Math.min(100, Math.max(1, end - System.currentTimeMillis())));
            } catch (InterruptedException interrupted) {
                Thread.currentThread().interrupt();
                throw new Cancelled();
            }
        }
    }

    // ---- the record of complete files: "size time path" per line ----

    private Map<String, long[]> readRecord() {
        Map<String, long[]> record = new HashMap<>();
        File file = new File(root, RECORD);
        if (!file.isFile()) {
            return record;
        }
        try (InputStream in = new FileInputStream(file)) {
            byte[] all = readAll(in);
            for (String line : new String(all, StandardCharsets.UTF_8).split("\n")) {
                String[] parts = line.split(" ", 3);
                if (parts.length == 3) {
                    record.put(parts[2], new long[] {Long.parseLong(parts[0]), Long.parseLong(parts[1])});
                }
            }
        } catch (IOException | NumberFormatException broken) {
            record.clear();           // an unreadable record only means every file is checked again
        }
        return record;
    }

    private void writeRecord(Map<String, long[]> record) throws IOException {
        StringBuilder text = new StringBuilder();
        for (Map.Entry<String, long[]> one : record.entrySet()) {
            text.append(one.getValue()[0]).append(' ').append(one.getValue()[1]).append(' ').append(one.getKey()).append('\n');
        }
        File temp = new File(root, RECORD + ".new");
        try (FileOutputStream out = new FileOutputStream(temp)) {
            out.write(text.toString().getBytes(StandardCharsets.UTF_8));
        }
        File file = new File(root, RECORD);
        if (file.exists() && !file.delete()) {
            throw new IOException("cannot write the record of downloaded files");
        }
        if (!temp.renameTo(file)) {
            throw new IOException("cannot write the record of downloaded files");
        }
    }

    private void writeLinks(List<String> links) throws IOException {
        if (links.isEmpty()) {
            return;
        }
        StringBuilder text = new StringBuilder();
        for (String link : links) {
            text.append(link).append('\n');
        }
        try (FileOutputStream out = new FileOutputStream(new File(root, ".k2c-depot-links"))) {
            out.write(text.toString().getBytes(StandardCharsets.UTF_8));
        }
    }

    // ---- helpers ----

    static byte[] sha1(byte[] data) {
        try {
            return MessageDigest.getInstance("SHA-1").digest(data);
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    static byte[] sha1(File file) throws IOException {
        try (InputStream in = new FileInputStream(file)) {
            MessageDigest digest = MessageDigest.getInstance("SHA-1");
            byte[] buffer = new byte[1 << 16];
            for (int n = in.read(buffer); n >= 0; n = in.read(buffer)) {
                digest.update(buffer, 0, n);
            }
            return digest.digest();
        } catch (NoSuchAlgorithmException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    private static byte[] readAll(InputStream in) throws IOException {
        java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
        byte[] buffer = new byte[1 << 14];
        for (int n = in.read(buffer); n >= 0; n = in.read(buffer)) {
            out.write(buffer, 0, n);
        }
        return out.toByteArray();
    }

    static long mib(long bytes) {
        return (bytes + (1 << 20) - 1) >> 20;
    }
}
