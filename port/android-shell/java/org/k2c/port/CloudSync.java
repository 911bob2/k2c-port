// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.channels.FileLock;
import java.nio.charset.StandardCharsets;
import java.text.SimpleDateFormat;
import java.util.Calendar;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.TreeMap;
import java.util.concurrent.locks.ReentrantLock;

/**
 * Keeps the device's saves in step with the account's cloud save, by the rule every client
 * follows (docs/services/accounts.md, "Cloud saves"). Beside the saves the device keeps {@code base}, the
 * cloud revision its copy was last synced with, and the checksum of its save set at that
 * moment; the copy is "changed" (dirty) when its checksum differs.
 *
 * <pre>
 * cloud current        local                     action
 * none                 none                      nothing
 * none                 exists                    PUT If-None-Match: *          (also when base is set: see below)
 * = base               unchanged                 nothing
 * = base               changed                   PUT If-Match: "base"
 * != base              unchanged (or none)       download, install, base = current
 * != base              changed                   conflict: the player chooses
 * </pre>
 *
 * The table in docs/services/accounts.md leaves out one case and names one that cannot be offered as written:
 * the cloud holds nothing while {@code base} is set (the save was deleted on the site). Then
 * "use the cloud copy" has nothing to use, so this device's copy is uploaded again with
 * If-None-Match, changed or not (docs/port/cloud-saves.md).
 *
 * Saves are replaced only through a {@link StartGate} (the app's start, before the game runs)
 * or by the saves screen after it has stopped the game; a sync without one (after the game
 * saved, or when linking) only records that a newer cloud copy or a conflict is waiting. A
 * conflict is never resolved without the player, and an upload never goes without a
 * precondition. One sync runs at a time, also across the app's two processes (a file lock).
 *
 * No Android types: it runs on a desktop JVM in the tests.
 */
final class CloudSync {
    static final String STATE_FILE = "sync.json";
    static final String LOCK_FILE = "sync.lock";

    // Results (Outcome.result).
    static final String NOT_LINKED = "not_linked";
    static final String UP_TO_DATE = "up_to_date";
    static final String UPLOADED = "uploaded";
    static final String DOWNLOADED = "downloaded";
    static final String CONFLICT = "conflict";
    static final String CLOUD_NEWER = "cloud_newer";
    static final String OFFLINE = "offline";
    static final String BUSY = "busy";
    static final String UNLINKED = "unlinked";
    static final String TOO_LARGE = "too_large";
    static final String REFUSED = "refused";
    static final String ABANDONED = "abandoned";
    static final String ERROR = "error";

    enum Action { NOTHING, UPLOAD_NEW, UPLOAD, DOWNLOAD, CONFLICT }

    enum Choice { USE_CLOUD, KEEP_LOCAL }

    /** The local save set: read, install (keeping the old one as a safety copy), pack and unpack. */
    interface Saves {
        Map<String, byte[]> read() throws IOException;

        void install(Map<String, byte[]> files) throws IOException;

        byte[] pack(Map<String, byte[]> files) throws IOException;

        Map<String, byte[]> unpack(byte[] archive) throws IOException;
    }

    /** The game's "Release" folder, through the archive code (docs/port/saves.md). */
    static final class Folder implements Saves {
        private final File release;
        private final File scratch;
        private final String gameVersion;
        private final String portVersion;

        Folder(File release, File scratch, String gameVersion, String portVersion) {
            this.release = release;
            this.scratch = scratch;
            this.gameVersion = gameVersion;
            this.portVersion = portVersion;
        }

        @Override
        public Map<String, byte[]> read() throws IOException {
            if (!new File(release, SaveArchive.GLOBAL_NAME).isFile()) return new TreeMap<>();
            return SaveArchive.collect(release);
        }

        @Override
        public void install(Map<String, byte[]> files) throws IOException {
            SaveArchive.install(files, release);
        }

        @Override
        public byte[] pack(Map<String, byte[]> files) throws IOException {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            SaveArchive.write(files, out, "android", gameVersion, portVersion);
            return out.toByteArray();
        }

        @Override
        public Map<String, byte[]> unpack(byte[] archive) throws IOException {
            return SaveArchive.read(new java.io.ByteArrayInputStream(archive), scratch);
        }
    }

    /**
     * The app's start: saves may be replaced until the start gives up waiting, and the start
     * waits for an installation that has begun (installing is local and quick).
     */
    static final class StartGate {
        private boolean abandoned;
        private boolean installing;

        synchronized boolean beginInstall() {
            if (abandoned) return false;
            installing = true;
            return true;
        }

        synchronized void endInstall() {
            installing = false;
            notifyAll();
        }

        /** No installation after this returns; waits for one that is under way. */
        synchronized void abandon() {
            abandoned = true;
            while (installing) {
                try {
                    wait();
                } catch (InterruptedException stop) {
                    Thread.currentThread().interrupt();
                    return;
                }
            }
        }
    }

    /** What the device remembers about its last sync (sync.json beside the token). */
    static final class State {
        String account;
        String server;
        Long base;
        String checksum;
        long lastSync;
        String lastAction;
        String pending;
        Long pendingCloud;
        String failure;
        long failedAt;
        long retryAfter;
        String refusedChecksum;
        String message;
    }

    /** What one sync did. */
    static final class Outcome {
        final String result;
        String message = "";
        Long cloud;
        Long base;
        Map<?, ?> cloudRevision;
        String localSummary;
        long localModified;

        Outcome(String result) {
            this.result = result;
        }
    }

    interface Clock {
        long now();
    }

    private static final ReentrantLock IN_PROCESS = new ReentrantLock();

    final File dir;
    final TokenStore tokens;
    final Saves saves;
    int connectTimeoutMs = 4000;
    int readTimeoutMs = 8000;
    String userAgent = "K2C-Port";
    Clock clock = new Clock() {
        @Override
        public long now() {
            return System.currentTimeMillis();
        }
    };
    /** For the "this device's copy" side of a conflict: when the local saves were last written. */
    File localStamp;

    CloudSync(File dir, TokenStore tokens, Saves saves) {
        this.dir = dir;
        this.tokens = tokens;
        this.saves = saves;
    }

    // -- the rule ----------------------------------------------------------------------------

    /** docs/services/accounts.md, "Cloud saves", as implemented (see the class comment for the one deviation). */
    static Action decide(Long cloud, boolean localExists, Long base, boolean dirty) {
        if (cloud == null) return localExists ? Action.UPLOAD_NEW : Action.NOTHING;
        if (base != null && cloud.longValue() == base.longValue()) return dirty ? Action.UPLOAD : Action.NOTHING;
        return dirty ? Action.CONFLICT : Action.DOWNLOAD;
    }

    /** The checksum of a save set: SHA-256 over its file names and their SHA-256, in name order. */
    static String checksum(Map<String, byte[]> files) {
        StringBuilder listing = new StringBuilder();
        for (Map.Entry<String, byte[]> file : new TreeMap<>(files).entrySet()) {
            listing.append(file.getKey()).append(' ').append(SaveArchive.sha256(file.getValue())).append('\n');
        }
        return SaveArchive.sha256(listing.toString().getBytes(StandardCharsets.UTF_8));
    }

    // -- entry points ------------------------------------------------------------------------

    /**
     * A full sync: ask the server, then follow the rule. With a {@code gate} (the app's start)
     * a newer cloud copy is installed; without one it is only noted as waiting.
     */
    Outcome sync(final StartGate gate) {
        return locked(new Work() {
            @Override
            public Outcome run(TokenStore.Link link, State state) throws IOException {
                CloudApi api = api(link);
                CloudApi.Reply reply;
                try {
                    reply = api.saves(link.token);
                } catch (IOException offline) {
                    return offline(state, offline);
                }
                if (reply.status != 200) return failed(state, reply);
                Map<?, ?> body = reply.json();
                Object current = body != null ? body.get("current") : null;
                Long cloud = revisionOf(current);
                Map<String, byte[]> local = saves.read();
                String sum = local.isEmpty() ? null : checksum(local);
                boolean dirty = sum != null && (state.base == null || !sum.equals(state.checksum));
                Action action = decide(cloud, sum != null, state.base, dirty);
                switch (action) {
                    case NOTHING: {
                        state.pending = null;
                        state.pendingCloud = null;
                        state.failure = null;
                        state.lastSync = clock.now();
                        state.lastAction = "checked";
                        Outcome done = new Outcome(UP_TO_DATE);
                        done.cloud = cloud;
                        return done;
                    }
                    case UPLOAD:
                        return upload(state, link, api, local, state.base);
                    case UPLOAD_NEW:
                        return upload(state, link, api, local, null);
                    case DOWNLOAD:
                        if (gate == null) {
                            state.pending = CLOUD_NEWER;
                            state.pendingCloud = cloud;
                            Outcome waiting = new Outcome(CLOUD_NEWER);
                            waiting.cloud = cloud;
                            waiting.cloudRevision = current instanceof Map ? (Map<?, ?>) current : null;
                            return waiting;
                        }
                        return download(state, link, api, gate, cloud);
                    default:
                        return conflict(state, current, local);
                }
            }
        });
    }

    /**
     * After the game has written its saves: upload them if they changed since the last sync,
     * straight with If-Match (one request; a 412 means the cloud moved on and becomes the
     * player's choice at the next start).
     */
    Outcome uploadIfChanged() {
        return locked(new Work() {
            @Override
            public Outcome run(TokenStore.Link link, State state) throws IOException {
                Map<String, byte[]> local = saves.read();
                if (local.isEmpty()) return new Outcome(UP_TO_DATE);
                String sum = checksum(local);
                if (state.base != null && sum.equals(state.checksum)) return new Outcome(UP_TO_DATE);
                if (CONFLICT.equals(state.pending)) {
                    Outcome waiting = new Outcome(CONFLICT);
                    waiting.cloud = state.pendingCloud;
                    return waiting;
                }
                return upload(state, link, api(link), local, state.base);
            }
        });
    }

    /** The player's choice in a conflict (or "load the cloud copy" on the saves screen). */
    Outcome resolve(final Choice choice, final StartGate gate) {
        return locked(new Work() {
            @Override
            public Outcome run(TokenStore.Link link, State state) throws IOException {
                CloudApi api = api(link);
                CloudApi.Reply reply;
                try {
                    reply = api.saves(link.token);
                } catch (IOException offline) {
                    return offline(state, offline);
                }
                if (reply.status != 200) return failed(state, reply);
                Map<?, ?> body = reply.json();
                Long cloud = revisionOf(body != null ? body.get("current") : null);
                if (choice == Choice.USE_CLOUD) {
                    if (cloud == null) {
                        Outcome none = new Outcome(ERROR);
                        none.message = "There is no cloud copy any more.";
                        return none;
                    }
                    if (gate == null) throw new IllegalStateException("saves are replaced only through a gate");
                    return download(state, link, api, gate, cloud);
                }
                Map<String, byte[]> local = saves.read();
                if (local.isEmpty()) {
                    Outcome none = new Outcome(ERROR);
                    none.message = "There are no saves on this device to keep.";
                    return none;
                }
                state.refusedChecksum = null;
                return upload(state, link, api, local, cloud);
            }
        });
    }

    // -- the steps ---------------------------------------------------------------------------

    private Outcome upload(State state, TokenStore.Link link, CloudApi api, Map<String, byte[]> local, Long precondition)
            throws IOException {
        String sum = checksum(local);
        if (sum.equals(state.refusedChecksum)) {
            // The server refused exactly this save set already; not again until it changes.
            Outcome again = new Outcome("too_large".equals(state.failure) ? TOO_LARGE : REFUSED);
            again.message = state.message != null ? state.message : "";
            return again;
        }
        byte[] archive = saves.pack(local);
        CloudApi.Reply reply;
        try {
            reply = api.upload(link.token, archive, precondition, SaveSummary.header(local));
        } catch (IOException offline) {
            return offline(state, offline);
        }
        if (reply.status == 201) {
            Map<?, ?> body = reply.json();
            Long revision = revisionOf(body);
            if (revision == null) revision = etagRevision(reply.etag);
            state.base = revision;
            state.checksum = sum;
            state.lastSync = clock.now();
            state.lastAction = "uploaded";
            state.pending = null;
            state.pendingCloud = null;
            state.failure = null;
            state.message = null;
            state.refusedChecksum = null;
            Outcome done = new Outcome(UPLOADED);
            done.cloud = revision;
            return done;
        }
        if (reply.status == 412) {
            Map<?, ?> body = reply.json();
            Object current = body != null ? body.get("current") : null;
            return conflict(state, current, local);
        }
        // 507: the server holds as many saves as its owner allows (docs/services/accounts.md);
        // like a refusal, not sent again until the saves change.
        if (reply.status == 413 || reply.status == 422 || reply.status == 507) {
            state.refusedChecksum = sum;
            state.failure = reply.status == 413 ? "too_large" : "refused";
            state.failedAt = clock.now();
            state.message = reply.status == 413
                    ? "The saves are larger than this server takes (" + archive.length / 1024 + " KB). They stay on this device."
                    : reply.status == 507
                    ? "The server has no room for more saves. They stay on this device."
                    : "The server refused the saves: " + reply.message() + ". They stay on this device.";
            Outcome refused = new Outcome(reply.status == 413 ? TOO_LARGE : REFUSED);
            refused.message = state.message;
            return refused;
        }
        return failed(state, reply);
    }

    private Outcome download(State state, TokenStore.Link link, CloudApi api, StartGate gate, Long expected)
            throws IOException {
        CloudApi.Reply reply;
        try {
            reply = api.download(link.token);
        } catch (IOException offline) {
            return offline(state, offline);
        }
        if (reply.status != 200) return failed(state, reply);
        if (reply.sha256 != null && !reply.sha256.equalsIgnoreCase(SaveArchive.sha256(reply.data))) {
            Outcome damaged = new Outcome(ERROR);
            damaged.message = "The cloud copy arrived damaged; nothing was changed.";
            return damaged;
        }
        Map<String, byte[]> files;
        try {
            files = saves.unpack(reply.data);
        } catch (SaveArchive.SaveException refused) {
            Outcome bad = new Outcome(ERROR);
            bad.message = "The cloud copy cannot be loaded here: " + refused.getMessage();
            return bad;
        }
        Long revision = parseLong(reply.revision);
        if (revision == null) revision = etagRevision(reply.etag);
        if (revision == null) revision = expected;
        if (!gate.beginInstall()) {
            state.pending = CLOUD_NEWER;
            state.pendingCloud = revision;
            Outcome late = new Outcome(ABANDONED);
            late.cloud = revision;
            return late;
        }
        try {
            saves.install(files);
        } finally {
            gate.endInstall();
        }
        state.base = revision;
        state.checksum = checksum(files);
        state.lastSync = clock.now();
        state.lastAction = "downloaded";
        state.pending = null;
        state.pendingCloud = null;
        state.failure = null;
        state.message = null;
        Outcome done = new Outcome(DOWNLOADED);
        done.cloud = revision;
        return done;
    }

    private Outcome conflict(State state, Object current, Map<String, byte[]> local) {
        Long cloud = revisionOf(current);
        state.pending = CONFLICT;
        state.pendingCloud = cloud;
        Outcome choose = new Outcome(CONFLICT);
        choose.cloud = cloud;
        choose.cloudRevision = current instanceof Map ? (Map<?, ?>) current : null;
        choose.localSummary = SaveSummary.json(local);
        choose.localModified = localStamp != null ? localStamp.lastModified() : 0L;
        return choose;
    }

    private Outcome offline(State state, IOException why) {
        state.failure = OFFLINE;
        state.failedAt = clock.now();
        Outcome offline = new Outcome(OFFLINE);
        offline.message = why.getClass().getSimpleName();
        return offline;
    }

    private Outcome failed(State state, CloudApi.Reply reply) {
        state.failedAt = clock.now();
        if (reply.status == 401) {
            // The device was unlinked on the site, or its account ended: forget the token, keep the saves.
            tokens.clear();
            state.failure = UNLINKED;
            state.message = "This device is no longer linked. Your saves stay on this device; link it again with a new code.";
            Outcome ended = new Outcome(UNLINKED);
            ended.message = state.message;
            return ended;
        }
        if (reply.status == 503 || reply.status == 429) {
            state.failure = BUSY;
            state.retryAfter = clock.now() + 1000L * CloudApi.retrySeconds(reply.retryAfter);
            Outcome busy = new Outcome(BUSY);
            busy.message = "The server is busy.";
            return busy;
        }
        state.failure = ERROR;
        state.message = "The server answered " + reply.status + (reply.error().isEmpty() ? "" : " (" + reply.error() + ")") + ".";
        Outcome error = new Outcome(ERROR);
        error.message = state.message;
        return error;
    }

    // -- locking and state -------------------------------------------------------------------

    private interface Work {
        Outcome run(TokenStore.Link link, State state) throws IOException;
    }

    private Outcome locked(Work work) {
        IN_PROCESS.lock();
        RandomAccessFile file = null;
        FileLock lock = null;
        try {
            if (!dir.isDirectory() && !dir.mkdirs()) throw new IOException("cannot create " + dir);
            file = new RandomAccessFile(new File(dir, LOCK_FILE), "rw");
            lock = file.getChannel().lock();
            State state = loadState();
            TokenStore.Link link = tokens.load();
            Outcome outcome;
            if (link == null) {
                outcome = new Outcome(NOT_LINKED);
            } else {
                adopt(state, link);
                if (state.retryAfter > clock.now()) {
                    outcome = new Outcome(BUSY);
                    outcome.message = "The server asked to wait.";
                } else {
                    outcome = work.run(link, state);
                }
            }
            outcome.base = state.base;
            saveState(state);
            return outcome;
        } catch (IOException | RuntimeException failed) {
            Outcome error = new Outcome(ERROR);
            error.message = String.valueOf(failed.getMessage());
            return error;
        } finally {
            try {
                if (lock != null) lock.release();
                if (file != null) file.close();
            } catch (IOException ignored) {
                // closing the lock file
            }
            IN_PROCESS.unlock();
        }
    }

    /** A link to another account or server starts from nothing: its base means nothing there. */
    private static void adopt(State state, TokenStore.Link link) {
        if (link.account.equals(state.account) && link.server.equals(state.server)) {
            if (UNLINKED.equals(state.failure)) state.failure = null;
            return;
        }
        State fresh = new State();
        state.account = link.account;
        state.server = link.server;
        state.base = fresh.base;
        state.checksum = null;
        state.lastSync = 0;
        state.lastAction = null;
        state.pending = null;
        state.pendingCloud = null;
        state.failure = null;
        state.retryAfter = 0;
        state.refusedChecksum = null;
        state.message = null;
    }

    private CloudApi api(TokenStore.Link link) {
        CloudApi api = new CloudApi(link.server);
        api.connectTimeoutMs = connectTimeoutMs;
        api.readTimeoutMs = readTimeoutMs;
        api.userAgent = userAgent;
        return api;
    }

    State loadState() {
        State state = new State();
        File file = new File(dir, STATE_FILE);
        if (!file.isFile()) return state;
        try {
            Object parsed = MiniJson.parse(new String(TokenStore.readWhole(file), StandardCharsets.UTF_8));
            if (!(parsed instanceof Map)) return state;
            Map<?, ?> map = (Map<?, ?>) parsed;
            state.account = string(map, "account");
            state.server = string(map, "server");
            state.base = number(map, "base");
            state.checksum = string(map, "checksum");
            state.lastSync = orZero(number(map, "last_sync"));
            state.lastAction = string(map, "last_action");
            state.pending = string(map, "pending");
            state.pendingCloud = number(map, "pending_cloud");
            state.failure = string(map, "failure");
            state.failedAt = orZero(number(map, "failed_at"));
            state.retryAfter = orZero(number(map, "retry_after"));
            state.refusedChecksum = string(map, "refused_checksum");
            state.message = string(map, "message");
        } catch (IOException unreadable) {
            // start from nothing
        }
        return state;
    }

    private void saveState(State state) throws IOException {
        String json = "{\"account\": " + quote(state.account) + ", \"server\": " + quote(state.server)
                + ", \"base\": " + state.base + ", \"checksum\": " + quote(state.checksum)
                + ", \"last_sync\": " + state.lastSync + ", \"last_action\": " + quote(state.lastAction)
                + ", \"pending\": " + quote(state.pending) + ", \"pending_cloud\": " + state.pendingCloud
                + ", \"failure\": " + quote(state.failure) + ", \"failed_at\": " + state.failedAt
                + ", \"retry_after\": " + state.retryAfter + ", \"refused_checksum\": " + quote(state.refusedChecksum)
                + ", \"message\": " + quote(state.message) + "}\n";
        TokenStore.writeWhole(new File(dir, STATE_FILE), json.getBytes(StandardCharsets.UTF_8));
    }

    /** Forgets the sync state (after unlinking): the next link starts from nothing. */
    void forget() {
        new File(dir, STATE_FILE).delete();
    }

    // -- what the player reads ---------------------------------------------------------------

    /**
     * Two lines for the screens: whether and to which account the device is linked, and how
     * its saves stand with the cloud ("Saved to the cloud Today 21:40", "Waiting for a
     * connection", ...).
     */
    String[] describe() {
        TokenStore.Link link = tokens.info();
        State state = loadState();
        long now = clock.now();
        if (link == null) {
            if (UNLINKED.equals(state.failure)) return new String[]{"Not linked", state.message};
            return new String[]{"Not linked", "Link this device to save your kingdoms to the cloud."};
        }
        String linked = "Linked to " + link.account + " on " + host(link.server);
        if (!link.account.equals(state.account) || !link.server.equals(state.server)) return new String[]{linked, "Not synced yet"};
        if (CONFLICT.equals(state.pending)) {
            return new String[]{linked, "The cloud copy and this device's copy both changed: you choose at the next start."};
        }
        if (CLOUD_NEWER.equals(state.pending)) return new String[]{linked, "A newer cloud copy is loaded at the next start."};
        if ((TOO_LARGE.equals(state.failure) || REFUSED.equals(state.failure)) && state.message != null) {
            return new String[]{linked, state.message};
        }
        if (BUSY.equals(state.failure) && state.retryAfter > now) {
            return new String[]{linked, "The server is busy; trying again after " + time(state.retryAfter) + "."};
        }
        String last = lastLine(state, now);
        if ((OFFLINE.equals(state.failure) || ERROR.equals(state.failure) || BUSY.equals(state.failure))
                && state.failedAt >= state.lastSync) {
            return new String[]{linked, "Waiting for a connection" + (last != null ? " (" + lower(last) + ")" : "")};
        }
        return new String[]{linked, last != null ? last : "Not synced yet"};
    }

    private String lastLine(State state, long now) {
        if (state.lastSync <= 0 || state.lastAction == null) return null;
        String when = when(state.lastSync, now);
        if ("uploaded".equals(state.lastAction)) return "Saved to the cloud " + when;
        if ("downloaded".equals(state.lastAction)) return "Loaded from the cloud " + when;
        return "In step with the cloud, checked " + when;
    }

    private static String lower(String text) {
        return Character.toLowerCase(text.charAt(0)) + text.substring(1);
    }

    /** "Today 21:40", "Yesterday 08:12", "3 Dec 21:40". */
    static String when(long at, long now) {
        Calendar then = Calendar.getInstance();
        then.setTimeInMillis(at);
        Calendar today = Calendar.getInstance();
        today.setTimeInMillis(now);
        String clockTime = time(at);
        if (sameDay(then, today)) return "Today " + clockTime;
        today.add(Calendar.DAY_OF_YEAR, -1);
        if (sameDay(then, today)) return "Yesterday " + clockTime;
        return new SimpleDateFormat("d MMM", Locale.getDefault()).format(new Date(at)) + " " + clockTime;
    }

    private static String time(long at) {
        return new SimpleDateFormat("HH:mm", Locale.getDefault()).format(new Date(at));
    }

    private static boolean sameDay(Calendar a, Calendar b) {
        return a.get(Calendar.YEAR) == b.get(Calendar.YEAR) && a.get(Calendar.DAY_OF_YEAR) == b.get(Calendar.DAY_OF_YEAR);
    }

    static String host(String server) {
        try {
            java.net.URI uri = new java.net.URI(server);
            return uri.getPort() >= 0 ? uri.getHost() + ":" + uri.getPort() : uri.getHost();
        } catch (java.net.URISyntaxException | RuntimeException bad) {
            return server;
        }
    }

    /**
     * The two sides of a conflict in words: the cloud's revision (who uploaded it, when, its
     * summary) and this device's copy (its summary, when it was written).
     */
    static String describeConflict(Outcome conflict, long now) {
        StringBuilder text = new StringBuilder();
        text.append("The cloud copy and the copy on this device both changed since they were last in step.\n\n");
        text.append("Cloud copy");
        Map<?, ?> cloud = conflict.cloudRevision;
        if (cloud != null) {
            Object label = cloud.get("label");
            if (label instanceof String && !((String) label).isEmpty()) text.append(", from ").append(label);
            long created = parseTime(cloud.get("created"));
            if (created > 0) text.append(", ").append(when(created, now));
            Object summary = cloud.get("summary");
            text.append(":\n").append(kingdomLines(summary instanceof Map ? ((Map<?, ?>) summary).get("kingdoms") : null));
        } else {
            text.append(": none\n");
        }
        text.append("\nThis device");
        if (conflict.localModified > 0) text.append(", ").append(when(conflict.localModified, now));
        Object local = null;
        try {
            Object parsed = conflict.localSummary != null ? MiniJson.parse(conflict.localSummary) : null;
            local = parsed instanceof Map ? ((Map<?, ?>) parsed).get("kingdoms") : null;
        } catch (IOException unreadable) {
            // shown without kingdoms
        }
        text.append(":\n").append(kingdomLines(local));
        text.append("\nThe copy you do not choose is kept as a safety copy.");
        return text.toString();
    }

    private static String kingdomLines(Object kingdoms) {
        if (!(kingdoms instanceof List) || ((List<?>) kingdoms).isEmpty()) return "  (no kingdoms listed)\n";
        StringBuilder lines = new StringBuilder();
        int shown = 0;
        for (Object entry : (List<?>) kingdoms) {
            if (!(entry instanceof Map) || shown == 6) continue;
            Map<?, ?> kingdom = (Map<?, ?>) entry;
            boolean challenge = "challenge".equals(kingdom.get("kind"));
            Object slot = kingdom.get("slot");
            lines.append("  ").append(challenge ? "Challenge " : "Campaign ")
                    .append(slot instanceof Long ? String.valueOf(challenge ? (Long) slot : (Long) slot + 1) : "?");
            Object title = kingdom.get("title");
            if (title instanceof String && !((String) title).isEmpty()) lines.append(" \"").append(title).append('"');
            Object day = kingdom.get("day");
            if (day instanceof Long) lines.append(": day ").append(day);
            Object island = kingdom.get("island");
            if (island instanceof Long) lines.append(", island ").append((Long) island + 1);
            if (Boolean.TRUE.equals(kingdom.get("cheated"))) lines.append(" (debug console used)");
            lines.append('\n');
            shown++;
        }
        return lines.toString();
    }

    /** An RFC 3339 UTC time as the API writes it ("2026-12-05T21:04:05Z"); 0 when it is not one. */
    static long parseTime(Object value) {
        if (!(value instanceof String)) return 0L;
        try {
            SimpleDateFormat format = new SimpleDateFormat("yyyy-MM-dd'T'HH:mm:ss'Z'", Locale.US);
            format.setTimeZone(java.util.TimeZone.getTimeZone("UTC"));
            Date parsed = format.parse((String) value);
            return parsed != null ? parsed.getTime() : 0L;
        } catch (java.text.ParseException bad) {
            return 0L;
        }
    }

    // -- small helpers -----------------------------------------------------------------------

    static Long revisionOf(Object revision) {
        if (!(revision instanceof Map)) return null;
        Object number = ((Map<?, ?>) revision).get("revision");
        return number instanceof Long && (Long) number > 0 ? (Long) number : null;
    }

    static Long etagRevision(String etag) {
        if (etag == null) return null;
        String text = etag.trim();
        if (text.length() >= 3 && text.startsWith("\"") && text.endsWith("\"")) return parseLong(text.substring(1, text.length() - 1));
        return null;
    }

    static Long parseLong(String text) {
        if (text == null) return null;
        try {
            long value = Long.parseLong(text.trim());
            return value > 0 ? value : null;
        } catch (NumberFormatException bad) {
            return null;
        }
    }

    private static String string(Map<?, ?> map, String key) {
        Object value = map.get(key);
        return value instanceof String ? (String) value : null;
    }

    private static Long number(Map<?, ?> map, String key) {
        Object value = map.get(key);
        return value instanceof Long ? (Long) value : null;
    }

    private static long orZero(Long value) {
        return value != null ? value : 0L;
    }

    private static String quote(String value) {
        return value == null ? "null" : MiniJson.quote(value);
    }
}
