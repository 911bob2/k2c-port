// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;
import android.content.pm.ApplicationInfo;
import android.os.StatFs;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStreamWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.security.Security;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

/**
 * The sign-in and the download on the device: {@link SteamSignIn} over the JavaSteam library,
 * with the token in the {@link TokenVault}. One per process ({@link #get}).
 *
 * <p>In the debuggable test build, {@code useFake} puts a made-up Steam in the library's place
 * (see {@link FakeSteamBackend}); the release build has no such switch.
 */
final class RealSteamSource implements SteamSource {
    private static RealSteamSource instance;

    private final Context context;
    private final File logFile;
    private final Redactor log;
    private final TokenVault vault;
    private SteamBackend backend;
    private SteamSignIn signIn;
    private boolean fake;

    private RealSteamSource(Context context) {
        this.context = context.getApplicationContext();
        File dir = new File(this.context.getFilesDir(), "steam");
        dir.mkdirs();
        logFile = new File(dir, "steam.log");
        log = new Redactor(this::append);
        vault = new TokenVault(this.context);
        // Test build: the switch to the made-up Steam outlives the process, so a kept made-up
        // sign-in is never offered to the real Steam.
        fake = debuggable() && new File(dir, "fake").isFile();
    }

    private boolean debuggable() {
        return (context.getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0;
    }

    static synchronized RealSteamSource get(Context context) {
        if (instance == null) {
            instance = new RealSteamSource(context);
        }
        return instance;
    }

    /** Test build only: a made-up Steam instead of the real one. True when the switch changed. */
    synchronized boolean useFake(boolean on) {
        boolean debuggable = (context.getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0;
        if (!debuggable || on == fake) {
            return false;
        }
        fake = on;
        File marker = new File(logFile.getParentFile(), "fake");
        try {
            if (on) {
                new FileOutputStream(marker).close();
            } else {
                marker.delete();
            }
        } catch (IOException ignored) {
            // the switch still holds for this process
        }
        vault.clear();                  // a sign-in of one Steam is never shown to the other
        new File(logFile.getParentFile(), "owned.json").delete();
        if (backend != null) {
            backend.close();
        }
        backend = null;
        signIn = null;
        return true;
    }

    /**
     * The manifest of the game version this patcher's patch is made for (the pin, depot.json), so
     * that a game update on Steam does not hand the build files the patch does not fit. 0 if not known.
     */
    private long supportedManifest() {
        CopyCheck.Pin pin = LocalDepot.pin(context);
        try {
            return pin == null || pin.manifest.isEmpty() ? 0 : Long.parseUnsignedLong(pin.manifest);
        } catch (NumberFormatException error) {
            return 0;
        }
    }

    private synchronized SteamSignIn steam() {
        if (signIn == null) {
            if (fake) {
                backend = new FakeSteamBackend();
            } else {
                // The library asks for the provider "BC" by name; Android's own one of that name
                // lacks what it needs, so the full one takes its place in this process.
                Security.removeProvider("BC");
                Security.addProvider(new org.bouncycastle.jce.provider.BouncyCastleProvider());
                backend = new JavaSteamBackend(log);
            }
            signIn = new SteamSignIn(backend, vault, log);
            signIn.manifest = supportedManifest();
            // The game folder holds only the game copy: what the new version does not list goes.
            signIn.prune = true;
        }
        return signIn;
    }

    private synchronized void append(String line) {
        try (Writer out = new OutputStreamWriter(new FileOutputStream(logFile, logFile.length() < (256 << 10)), StandardCharsets.UTF_8)) {
            out.write(line);
            out.write('\n');
        } catch (IOException ignored) {
            // a log that cannot be written is not a reason to stop
        }
    }

    File logFile() {
        return logFile;
    }

    @Override
    public Answer signIn(String account, char[] password, String guardCode) {
        Answer answer = steam().signIn(account, password, guardCode);
        if (answer.outcome == Answer.SIGNED_IN) {
            remember(steam().owned());
        }
        return answer;
    }

    @Override
    public Answer waitForApproval(long millis) {
        Answer answer = steam().waitForApproval(millis);
        if (answer.outcome == Answer.SIGNED_IN) {
            remember(steam().owned());
        }
        return answer;
    }

    @Override
    public void cancel() {
        steam().cancel();
    }

    @Override
    public boolean signedIn() {
        return vault.load() != null;
    }

    @Override
    public void signOut() {
        steam().signOut();
        new File(logFile.getParentFile(), "owned.json").delete();
    }

    /**
     * Read the account's licences again with the kept sign-in (step 2, each visit and "Check
     * again"): a DLC bought or refunded since then shows, and the next build has exactly that.
     * Returns the new summary. Blocks for a moment; throws when Steam cannot be reached or the
     * kept sign-in is no longer accepted.
     */
    String recheck() throws IOException, SteamBackend.Refused {
        SteamBackend.Ownership now = steam().ownedNow();
        remember(now);
        return SteamSignIn.summary(now);
    }

    /** What the last sign-in found the account to own, for the screen; null if unknown. */
    String ownedSummary() {
        File file = new File(logFile.getParentFile(), "owned.json");
        if (!file.isFile()) {
            return null;
        }
        try {
            JSONObject json = new JSONObject(new String(java.nio.file.Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8));
            SteamBackend.Ownership owned = new SteamBackend.Ownership();
            owned.game = json.getBoolean("game");
            JSONArray dlc = json.getJSONArray("dlc");
            owned.dlc = new int[dlc.length()];
            for (int i = 0; i < owned.dlc.length; i++) {
                owned.dlc[i] = dlc.getInt(i);
            }
            return SteamSignIn.summary(owned);
        } catch (IOException | JSONException unreadable) {
            return null;
        }
    }

    /**
     * {@code files/steam/owned.json}: what the build stages read to enable exactly the owned DLC.
     * App ids only; nothing that identifies the account.
     */
    private void remember(SteamBackend.Ownership owned) {
        if (owned == null) {
            return;
        }
        try {
            JSONObject json = new JSONObject();
            json.put("app", SteamSignIn.APP);
            json.put("game", owned.game);
            JSONArray dlc = new JSONArray();
            for (int id : owned.dlc) {
                dlc.put(id);
            }
            json.put("dlc", dlc);
            try (FileOutputStream out = new FileOutputStream(new File(logFile.getParentFile(), "owned.json"))) {
                out.write(json.toString(1).getBytes(StandardCharsets.UTF_8));
            }
        } catch (JSONException | IOException failed) {
            log.line("steam: could not write what the account owns");
        }
    }

    /** Where a downloaded copy goes: {@code Download/K2C_Patcher/game} when it can (Shared), else the app's private storage. */
    static File depotFolder(Context context) {
        return Shared.game(context);
    }

    /**
     * Download the game copy (the pipeline's first stage). Signs in with the kept token.
     * Returns a line for the stage's log.
     */
    String download(DepotDownload.Listener listener) throws IOException, SteamBackend.Refused {
        File dest = depotFolder(context);
        if (Shared.usable(context)) {
            Shared.ensureRoot(context);
        }
        if (!dest.isDirectory() && !dest.mkdirs()) {
            throw new IOException("cannot create the folder for the game copy");
        }
        if (Shared.usable(context)) {
            Shared.markGameOwn(context);
        }
        long free = new StatFs(dest.getPath()).getAvailableBytes();
        steam().manifest = supportedManifest();
        SteamSignIn.Downloaded done = steam().download(dest, free, listener);
        remember(done.owned);
        long fetched = 0;
        long kept = 0;
        int retries = 0;
        for (DepotDownload.Result one : done.depots) {
            fetched += one.bytesFetched;
            kept += one.bytesKept;
            retries += one.chunkRetries;
        }
        String pruned = done.pruned == null ? "" : ", " + done.pruned.files + " files of an earlier version deleted ("
                + DepotDownload.mib(done.pruned.bytes) + " MB)";
        return done.depots.size() + " depot(s), " + DepotDownload.mib(done.bytes) + " MB in all, "
                + DepotDownload.mib(fetched) + " MB fetched now, " + DepotDownload.mib(kept) + " MB kept from before, "
                + retries + " retries" + pruned;
    }

    /**
     * Test: connect to the real Steam as nobody and read the game's public facts. No account.
     * Returns JSON for the test to read.
     */
    String probeAnonymous() {
        JSONObject json = new JSONObject();
        JavaSteamBackend steam = null;
        in.dragonbra.javasteam.util.log.LogListener diagnostics = JavaSteamBackend.diagnostics(log);
        try {
            long started = System.currentTimeMillis();
            Security.removeProvider("BC");
            Security.addProvider(new org.bouncycastle.jce.provider.BouncyCastleProvider());
            steam = new JavaSteamBackend(log);
            steam.connect();
            steam.anonymous();
            SteamBackend.DepotInfo info = steam.depot(SteamSignIn.APP, SteamSignIn.DEPOT, SteamSignIn.BRANCH);
            json.put("ok", true);
            json.put("ms", System.currentTimeMillis() - started);
            json.put("manifest", Long.toUnsignedString(info.manifestId));
            json.put("size", info.size);
            json.put("os", info.os);
            json.put("depots", new JSONArray(info.depots));
            json.put("branches", new JSONArray(info.branches));
            JSONArray dlc = new JSONArray();
            for (SteamBackend.DepotInfo extra : info.dlcDepots) {
                dlc.put(extra.dlcAppId);
            }
            json.put("dlc_depots", dlc);
            try {
                steam.manifest(info);
                json.put("anonymous_got_manifest", true);
            } catch (SteamBackend.Refused expected) {
                json.put("anonymous_got_manifest", false);
                json.put("refusal", expected.getMessage());
            }
        } catch (Throwable failed) {
            try {
                json.put("ok", false);
                json.put("error", failed.getClass().getName() + ": " + log.clean(String.valueOf(failed.getMessage())));
                StackTraceElement[] trace = failed.getStackTrace();
                JSONArray where = new JSONArray();
                for (int i = 0; i < Math.min(8, trace.length); i++) {
                    where.put(trace[i].toString());
                }
                json.put("where", where);
                if (failed.getCause() != null) {
                    json.put("cause", failed.getCause().getClass().getName() + ": " + log.clean(String.valueOf(failed.getCause().getMessage())));
                }
            } catch (JSONException impossible) {
                // nothing to report with
            }
        } finally {
            if (steam != null) {
                steam.close();
            }
            in.dragonbra.javasteam.util.log.LogManager.removeListener(diagnostics);
        }
        String text = json.toString();
        try (FileOutputStream out = new FileOutputStream(new File(logFile.getParentFile(), "probe.json"))) {
            out.write(text.getBytes(StandardCharsets.UTF_8));
        } catch (IOException ignored) {
            // the caller still gets the text
        }
        return text;
    }
}
