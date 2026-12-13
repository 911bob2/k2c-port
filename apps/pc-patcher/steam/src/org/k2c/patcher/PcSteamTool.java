// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import java.io.File;
import java.io.FileDescriptor;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.io.PrintStream;
import java.io.Reader;
import java.io.UnsupportedEncodingException;
import java.nio.charset.StandardCharsets;
import java.util.Arrays;
import java.util.List;

/**
 * The PC patcher's Steam sign-in and download: the phone app's {@link SteamSignIn},
 * {@link DepotDownload} and {@link Redactor} driven over a line protocol on stdin and stdout, so
 * {@code k2c/pcpatcher.py} can ask the player on its console. The backend is handed in: the
 * real one ({@code PcSteamMain}) or, in the tests only, the made-up Steam.
 *
 * <p>Lines out (one each, UTF-8):
 * <pre>
 * &#64;ask account | password | code app|email [wrong] | approval [waiting]   one answer line is read
 * &#64;say TEXT                     for the player
 * &#64;log TEXT                     for the log file; passed through the Redactor
 * &#64;owned {"app":..,"game":..,"dlc":[..]}   what the account's licences name (the phone's owned.json)
 * &#64;progress DONE TOTAL downloading      in MB
 * &#64;done {...}                   the download is complete; exit code 0
 * &#64;probe {...}                  the anonymous probe's facts (PcSteamMain probe)
 * &#64;error KIND TEXT              KIND: cancelled offline wrong-password wrong-code throttled expired
 *                                 not-owned refused no-space failed; exit code 1
 * </pre>
 *
 * <p>Nothing is kept: the token Steam hands back lives in this process only and is gone when it
 * ends. The password and the codes arrive on stdin and are never echoed, logged or written.
 */
public final class PcSteamTool {
    static final int MAX_CODES = 5;
    static final long APPROVAL_LOOK_MILLIS = 5_000;
    static final int APPROVAL_LOOKS = 12;

    private final Reader in;
    private final PrintStream out;
    final Redactor log;

    PcSteamTool(InputStream in, PrintStream out) {
        this.in = new InputStreamReader(in, StandardCharsets.UTF_8);
        this.out = out;
        this.log = new Redactor(text -> send("@log " + (text.equals(PHONE_KEPT) ? PC_KEPT : text)));
    }

    /** SteamSignIn's line after a sign-in speaks of the phone's sealed store; the PC keeps nothing. */
    private static final String PHONE_KEPT = "steam: the sign-in is kept on this device (sealed); the password is not";
    private static final String PC_KEPT = "steam: signed in; the token stays in this process and is not saved";

    /** The tool on this process's stdin and stdout; anything written to stderr goes to the log, cleaned. */
    static PcSteamTool start() {
        PrintStream out;
        try {
            out = new PrintStream(new FileOutputStream(FileDescriptor.out), true, "UTF-8");
        } catch (UnsupportedEncodingException impossible) {
            throw new IllegalStateException(impossible);
        }
        PcSteamTool tool = new PcSteamTool(System.in, out);
        System.setOut(new PrintStream(new LineSink(tool.log, "out: "), true));
        System.setErr(new PrintStream(new LineSink(tool.log, "err: "), true));
        return tool;
    }

    /** Lines a library writes to stdout or stderr: into the log, through the Redactor. */
    private static final class LineSink extends OutputStream {
        private final Redactor log;
        private final String prefix;
        private final java.io.ByteArrayOutputStream line = new java.io.ByteArrayOutputStream();

        LineSink(Redactor log, String prefix) {
            this.log = log;
            this.prefix = prefix;
        }

        @Override
        public synchronized void write(int b) {
            if (b == '\n') {
                flushLine();
            } else if (b != '\r') {
                line.write(b);
            }
            if (line.size() > 4000) {
                flushLine();
            }
        }

        private void flushLine() {
            if (line.size() > 0) {
                log.line(prefix + new String(line.toByteArray(), StandardCharsets.UTF_8));
                line.reset();
            }
        }
    }

    // ---- the protocol ----

    /** A line as it is: for lines our code makes of numbers and fixed words only. */
    void send(String line) {
        synchronized (out) {
            out.print(line.replace('\n', ' ').replace('\r', ' ') + "\n");
            out.flush();
        }
    }

    void say(String text) {
        send("@say " + log.clean(text));
    }

    void error(String kind, String text) {
        send("@error " + kind + " " + log.clean(text == null || text.isEmpty() ? "Steam refused." : text));
    }

    /** Ask for one answer line. The answer is returned as characters, never as a String; null when stdin has ended. */
    char[] ask(String what) throws IOException {
        send("@ask " + what);
        char[] buffer = new char[64];
        int length = 0;
        while (true) {
            int c = in.read();
            if (c < 0) {
                if (length == 0) {
                    return null;
                }
                break;
            }
            if (c == '\n') {
                break;
            }
            if (length == buffer.length) {
                char[] bigger = Arrays.copyOf(buffer, length * 2);
                Arrays.fill(buffer, '\0');
                buffer = bigger;
            }
            buffer[length++] = (char) c;
        }
        if (length > 0 && buffer[length - 1] == '\r') {
            length--;
        }
        char[] answer = Arrays.copyOf(buffer, length);
        Arrays.fill(buffer, '\0');
        return answer;
    }

    private String askText(String what) throws IOException {
        char[] answer = ask(what);
        return answer == null ? null : new String(answer).trim();
    }

    // ---- the run ----

    /**
     * Sign in, then download the game's macOS depot (and the depots of owned DLC that have files of
     * their own) into {@code dest}. {@code manifest} is the game version's manifest of the macOS
     * depot that the patcher supports (0: the one Steam's public branch is at now). Returns the exit code.
     */
    int download(SteamBackend backend, File dest, long manifest) {
        Recorder steam = new Recorder(backend, log);
        SteamSignIn signIn = new SteamSignIn(steam, new Memory(), log);
        signIn.manifest = manifest;
        // The folder is the patcher's own (<storage>/steam/depot) and holds only the game copy: a
        // pinned download deletes the files of an earlier version that the manifests do not list.
        signIn.prune = manifest != 0;
        try {
            SteamSource.Answer answer = signInSteps(steam, signIn);
            if (answer == null) {
                return 1;
            }
            SteamBackend.Ownership owned = signIn.owned();
            send("@owned " + ownedJson(owned));
            say(answer.message);
            return fetch(signIn, dest);
        } catch (Throwable failed) {
            error("failed", failed.getClass().getSimpleName() + (failed.getMessage() == null ? "" : ": " + failed.getMessage()));
            return 1;
        } finally {
            try {
                steam.close();
            } catch (RuntimeException ignored) {
                // ending anyway
            }
            log.forget();
        }
    }

    private SteamSource.Answer signInSteps(Recorder steam, SteamSignIn signIn) throws IOException {
        String account = askText("account");
        if (account == null || account.isEmpty()) {
            error("cancelled", "No account name was given. Nothing was downloaded.");
            return null;
        }
        log.hide(account);
        char[] password = ask("password");
        if (password == null || password.length == 0) {
            error("cancelled", "No password was given. Nothing was downloaded.");
            return null;
        }
        SteamSource.Answer answer;
        try {
            log.hide(new String(password));
            answer = signIn.signIn(account, password, "");
        } finally {
            Arrays.fill(password, '\0');
        }
        int codes = 0;
        boolean looked = false;
        while (true) {
            if (answer.outcome == SteamSource.Answer.SIGNED_IN) {
                return answer;
            }
            if (answer.outcome == SteamSource.Answer.NEEDS_GUARD_CODE) {
                if (codes >= MAX_CODES) {
                    error("wrong-code", "Steam did not accept the code " + MAX_CODES + " times. Start the sign-in again.");
                    return null;
                }
                boolean byEmail = steam.lastStep != null && steam.lastStep.byEmail;
                String code = askText("code " + (byEmail ? "email" : "app") + (codes > 0 ? " wrong" : ""));
                if (code == null || code.isEmpty()) {
                    error("cancelled", "No code was given. Nothing was downloaded.");
                    return null;
                }
                log.hide(code);
                codes++;
                answer = signIn.signIn(account, null, code);
            } else if (answer.outcome == SteamSource.Answer.WAITING_FOR_APPROVAL) {
                String code = askText("approval" + (looked ? " waiting" : ""));
                if (code == null) {
                    error("cancelled", "The sign-in was stopped. Nothing was downloaded.");
                    return null;
                }
                if (code.isEmpty()) {
                    looked = true;
                    for (int look = 0; look < APPROVAL_LOOKS; look++) {
                        answer = signIn.waitForApproval(APPROVAL_LOOK_MILLIS);
                        if (answer.outcome != SteamSource.Answer.WAITING_FOR_APPROVAL) {
                            break;
                        }
                    }
                } else {
                    log.hide(code);
                    codes++;
                    answer = signIn.signIn(account, null, code);
                }
            } else {
                refused(steam, signIn, answer);
                return null;
            }
        }
    }

    private void refused(Recorder steam, SteamSignIn signIn, SteamSource.Answer answer) {
        String kind = "refused";
        if (answer.outcome == SteamSource.Answer.NOT_AVAILABLE) {
            kind = "offline";
        } else if (signIn.owned() != null && !signIn.owned().game) {
            kind = "not-owned";
        } else if (steam.lastRefusal == SteamBackend.Refused.WRONG_PASSWORD) {
            kind = "wrong-password";
        } else if (steam.lastRefusal == SteamBackend.Refused.WRONG_CODE) {
            kind = "wrong-code";
        } else if (steam.lastRefusal == SteamBackend.Refused.TOO_MANY_TRIES) {
            kind = "throttled";
        } else if (steam.lastRefusal == SteamBackend.Refused.EXPIRED) {
            kind = "expired";
        } else if (steam.lastRefusal == SteamBackend.Refused.NOT_OWNED) {
            kind = "not-owned";
        }
        error(kind, answer.message);
    }

    private int fetch(SteamSignIn signIn, File dest) {
        long free = usableSpace(dest);
        DepotDownload.Listener listener = new DepotDownload.Listener() {
            private long lastMb = -1;
            private long lastAt;

            @Override
            public void progress(long doneBytes, long totalBytes, int doneFiles, int totalFiles, String name) {
                long mb = doneBytes >> 20;
                long now = System.currentTimeMillis();
                if (mb != lastMb && (now - lastAt >= 250 || doneBytes >= totalBytes)) {
                    lastMb = mb;
                    lastAt = now;
                    send("@progress " + mb + " " + DepotDownload.mib(totalBytes) + " downloading");
                }
            }

            @Override
            public boolean cancelled() {
                return false;      // Ctrl+C ends the process; what was written is checked by the next run
            }
        };
        try {
            SteamSignIn.Downloaded done = signIn.download(dest, free, listener);
            long fetched = 0;
            long kept = 0;
            int retries = 0;
            int files = 0;
            int complete = 0;
            StringBuilder depots = new StringBuilder();
            for (DepotDownload.Result one : done.depots) {
                fetched += one.bytesFetched;
                kept += one.bytesKept;
                retries += one.chunkRetries;
                files += one.files;
                complete += one.filesAlreadyComplete;
            }
            send("@done {\"depots\":" + done.depots.size() + ",\"bytes\":" + done.bytes + ",\"fetched\":" + fetched
                    + ",\"kept\":" + kept + ",\"files\":" + files + ",\"already_complete\":" + complete
                    + ",\"retries\":" + retries + "}");
            return 0;
        } catch (DepotDownload.NoSpace full) {
            error("no-space", "Not enough space: " + gb(full.needed - full.free) + " GB more needed in " + dest + ".");
        } catch (DepotDownload.Cancelled stopped) {
            error("cancelled", "The download was stopped. What was downloaded is kept.");
        } catch (SteamBackend.Refused refused) {
            error(refused.reason == SteamBackend.Refused.NOT_OWNED ? "not-owned" : "refused", refused.getMessage());
        } catch (IOException failed) {
            error("failed", failed.getMessage());
        }
        return 1;
    }

    private static String gb(long bytes) {
        return String.format(java.util.Locale.ROOT, "%.1f", Math.max(0.1, bytes / (double) (1L << 30)));
    }

    static long usableSpace(File dest) {
        File existing = dest.getAbsoluteFile();
        while (existing != null && !existing.exists()) {
            existing = existing.getParentFile();
        }
        return existing == null ? -1 : existing.getUsableSpace();
    }

    static String ownedJson(SteamBackend.Ownership owned) {
        StringBuilder json = new StringBuilder("{\"app\":").append(SteamSignIn.APP).append(",\"game\":")
                .append(owned.game).append(",\"dlc\":[");
        for (int i = 0; i < owned.dlc.length; i++) {
            json.append(i == 0 ? "" : ",").append(owned.dlc[i]);
        }
        return json.append("]}").toString();
    }

    // ---- helpers ----

    /** The PC keeps no sign-in: the token stays in this process and is gone when it ends. */
    private static final class Memory implements SteamSignIn.Vault {
        private String[] kept;

        @Override
        public void store(String account, String token) {
            kept = new String[] {account, token};
        }

        @Override
        public String[] load() {
            return kept;
        }

        @Override
        public void clear() {
            kept = null;
        }
    }

    /**
     * The backend, with the last step and the last refusal noted: the protocol tells the player
     * where the code comes from (app or e-mail) and why a sign-in ended, which the answers of
     * {@link SteamSignIn} carry only as phone-worded text.
     */
    static final class Recorder implements SteamBackend {
        private final SteamBackend inner;
        volatile Step lastStep;
        volatile int lastRefusal;

        Recorder(SteamBackend inner, Redactor log) {
            this.inner = inner;
        }

        private Step noted(Step step) {
            lastStep = step;
            lastRefusal = 0;
            return step;
        }

        private Refused noted(Refused refused) {
            lastRefusal = refused.reason;
            return refused;
        }

        @Override
        public void connect() throws IOException {
            inner.connect();
        }

        @Override
        public Step begin(String account, char[] password) throws IOException, Refused {
            try {
                return noted(inner.begin(account, password));
            } catch (Refused refused) {
                throw noted(refused);
            }
        }

        @Override
        public Step code(String code) throws IOException, Refused {
            try {
                return noted(inner.code(code));
            } catch (Refused refused) {
                throw noted(refused);
            }
        }

        @Override
        public Step await(long millis) throws IOException, Refused {
            try {
                return noted(inner.await(millis));
            } catch (Refused refused) {
                throw noted(refused);
            }
        }

        @Override
        public void abandon() {
            inner.abandon();
        }

        @Override
        public void resume(String account, String refreshToken) throws IOException, Refused {
            try {
                inner.resume(account, refreshToken);
            } catch (Refused refused) {
                throw noted(refused);
            }
        }

        @Override
        public void anonymous() throws IOException {
            inner.anonymous();
        }

        @Override
        public Ownership ownership(int appId, int[] dlc) throws IOException {
            return inner.ownership(appId, dlc);
        }

        @Override
        public DepotInfo depot(int appId, int depotId, String branch) throws IOException, Refused {
            return inner.depot(appId, depotId, branch);
        }

        @Override
        public List<DepotDownload.Entry> manifest(DepotInfo depot) throws IOException, Refused {
            return inner.manifest(depot);
        }

        @Override
        public DepotDownload.ChunkSource chunks(DepotInfo depot) throws IOException, Refused {
            return inner.chunks(depot);
        }

        @Override
        public void close() {
            inner.close();
        }
    }
}
