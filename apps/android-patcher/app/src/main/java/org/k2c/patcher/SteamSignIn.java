// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import java.io.File;
import java.io.IOException;
import java.util.ArrayList;
import java.util.List;

/**
 * The Steam side of the patcher above the wire: the steps of a sign-in as the screen sees them,
 * what is kept afterwards (the token, sealed; never the password), what the account owns, and
 * the download of the game's macOS files with the files of the DLC the account owns.
 *
 * <p>It talks to Steam only through {@link SteamBackend} and keeps the token only through
 * {@link Vault}, so all of it runs on a PC against a fake of both.
 */
final class SteamSignIn {
    /** Kingdom Two Crowns and its macOS depot. */
    static final int APP = 701160;
    static final int DEPOT = 701162;
    static final String BRANCH = "public";
    /** Inside the depot: the file that only a complete macOS copy of the game has. */
    static final String MARKER = "KingdomTwoCrowns.app/Contents/Resources/Data/Managed/Assembly-CSharp.dll";
    /** The DLC the game itself knows (the build enables exactly the owned ones). Not the soundtrack. */
    static final int[] DLC = {1708680, 2736340, 3062350, 3062360, 3939430, 4742120};
    static final String[] DLC_NAMES = {"Norse Lands", "Call of Olympus", "Regent's Royal Wardrobe",
            "Archon's Royal Wardrobe", "Decennial Royal Wardrobe", "Pharaoh Lands"};

    /** Keeps the account name and the token of a sign-in, sealed. */
    interface Vault {
        void store(String account, String token) throws IOException;

        /** {account, token}, or null. */
        String[] load();

        void clear();
    }

    private final SteamBackend steam;
    private final Vault vault;
    private final Redactor log;
    private SteamBackend.Ownership owned;

    SteamSignIn(SteamBackend steam, Vault vault, Redactor log) {
        this.steam = steam;
        this.vault = vault;
        this.log = log;
    }

    boolean hasStoredSession() {
        return vault.load() != null;
    }

    /** What the account owns, once known in this session. */
    SteamBackend.Ownership owned() {
        return owned;
    }

    /**
     * A step of the sign-in. With an empty {@code guardCode} it starts one with the name and the
     * password; with a code it hands the code to the sign-in that is waiting for it.
     */
    synchronized SteamSource.Answer signIn(String account, char[] password, String guardCode) {
        boolean withCode = guardCode != null && !guardCode.trim().isEmpty();
        // Whatever the layers below put into an error text, these never reach a log.
        log.hide(account == null ? null : account.trim());
        log.hide(password == null ? null : new String(password));
        log.hide(withCode ? guardCode.trim() : null);
        try {
            if (withCode && pending) {
                return after(steam.code(guardCode.trim()));
            }
            if (account == null || account.trim().isEmpty() || password == null || password.length == 0) {
                return new SteamSource.Answer(SteamSource.Answer.REFUSED, "Enter your Steam account name and password.");
            }
            steam.connect();
            pending = true;
            return after(steam.begin(account.trim(), password));
        } catch (SteamBackend.Refused refused) {
            return refused(refused);
        } catch (IOException failed) {
            pending = false;
            steam.abandon();
            return new SteamSource.Answer(SteamSource.Answer.NOT_AVAILABLE, failed.getMessage());
        }
    }

    private boolean pending;

    /** Wait for the approval in the Steam app. */
    synchronized SteamSource.Answer waitForApproval(long millis) {
        if (!pending) {
            return new SteamSource.Answer(SteamSource.Answer.REFUSED, "The sign-in is no longer open. Start it again.");
        }
        try {
            return after(steam.await(millis));
        } catch (SteamBackend.Refused refused) {
            return refused(refused);
        } catch (IOException failed) {
            pending = false;
            steam.abandon();
            return new SteamSource.Answer(SteamSource.Answer.NOT_AVAILABLE, failed.getMessage());
        }
    }

    private SteamSource.Answer refused(SteamBackend.Refused refused) {
        if (refused.reason == SteamBackend.Refused.WRONG_CODE && pending) {
            // The sign-in stays open: another code can be tried.
            return new SteamSource.Answer(SteamSource.Answer.NEEDS_GUARD_CODE, refused.getMessage());
        }
        pending = false;
        steam.abandon();
        return new SteamSource.Answer(SteamSource.Answer.REFUSED, refused.getMessage());
    }

    private SteamSource.Answer after(SteamBackend.Step step) throws IOException, SteamBackend.Refused {
        if (step.kind == SteamBackend.Step.NEEDS_CODE) {
            String where = step.byEmail ? "Steam has sent a code to your e-mail address. Enter it and press Sign in."
                    : "Enter the Steam Guard code from the Steam app and press Sign in.";
            return new SteamSource.Answer(SteamSource.Answer.NEEDS_GUARD_CODE,
                    step.previousCodeWrong ? "Steam did not accept that code. " + where : where);
        }
        if (step.kind == SteamBackend.Step.WAITING_FOR_APPROVAL) {
            return new SteamSource.Answer(SteamSource.Answer.WAITING_FOR_APPROVAL,
                    "Open the Steam app on this phone and approve the sign-in, then come back here. "
                            + "Or enter the Steam Guard code from the Steam app and press Sign in.");
        }
        pending = false;
        log.hide(step.account);
        log.hide(step.refreshToken);
        steam.resume(step.account, step.refreshToken);
        owned = steam.ownership(APP, DLC);
        if (!owned.game) {
            steam.close();
            return new SteamSource.Answer(SteamSource.Answer.REFUSED,
                    "This Steam account does not own Kingdom Two Crowns. Nothing was stored.");
        }
        vault.store(step.account, step.refreshToken);
        log.line("steam: the sign-in is kept on this device (sealed); the password is not");
        return new SteamSource.Answer(SteamSource.Answer.SIGNED_IN, summary(owned));
    }

    /** "You own the game and 2 of 6 DLC: ..." */
    static String summary(SteamBackend.Ownership owned) {
        List<String> names = new ArrayList<>();
        for (int id : owned.dlc) {
            for (int i = 0; i < DLC.length; i++) {
                if (DLC[i] == id) {
                    names.add(DLC_NAMES[i]);
                }
            }
        }
        StringBuilder text = new StringBuilder("Signed in. This account owns Kingdom Two Crowns");
        if (names.isEmpty()) {
            text.append(" and none of its DLC. The build will have the base game.");
        } else {
            text.append(" and ").append(names.size()).append(" of ").append(DLC.length).append(" DLC: ");
            for (int i = 0; i < names.size(); i++) {
                text.append(i == 0 ? "" : ", ").append(names.get(i));
            }
            text.append(". The build will have exactly these.");
        }
        return text.toString();
    }

    /**
     * What the account owns as of now: the licence list of the open session (Steam sends a new
     * one when a purchase is made), else that of a new sign-in with the kept token.
     */
    synchronized SteamBackend.Ownership ownedNow() throws IOException, SteamBackend.Refused {
        if (owned == null || !steam.ready()) {
            return resume();
        }
        SteamBackend.Ownership now = steam.ownership(APP, DLC);
        if (!now.game) {
            throw new SteamBackend.Refused(SteamBackend.Refused.NOT_OWNED, "This Steam account does not own Kingdom Two Crowns.");
        }
        owned = now;
        return now;
    }

    /** Sign in again with the kept token (for the download, in a later run of the app). */
    SteamBackend.Ownership resume() throws IOException, SteamBackend.Refused {
        String[] kept = vault.load();
        if (kept == null) {
            throw new SteamBackend.Refused(SteamBackend.Refused.EXPIRED, "Not signed in to Steam. Sign in first.");
        }
        log.hide(kept[0]);
        log.hide(kept[1]);
        steam.connect();
        try {
            steam.resume(kept[0], kept[1]);
        } catch (SteamBackend.Refused refused) {
            if (refused.reason == SteamBackend.Refused.EXPIRED) {
                vault.clear();
            }
            throw refused;
        }
        owned = steam.ownership(APP, DLC);
        if (!owned.game) {
            throw new SteamBackend.Refused(SteamBackend.Refused.NOT_OWNED, "This Steam account does not own Kingdom Two Crowns.");
        }
        return owned;
    }

    /**
     * The manifest of the macOS depot to download: the one of the game version the patch is made
     * for, as the Steam console's {@code download_depot} with a manifest id fetches it. 0: whatever
     * the branch is at now, which stops matching the patch on the day the game is updated.
     */
    long manifest;

    /**
     * After a download, delete what none of its manifests lists from the folder (the files of an
     * earlier game version that the new one does not have). The phone app sets it: its folder holds
     * only the game copy. Off by default.
     */
    boolean prune;

    /** What a download did, for the log and the tests. */
    static final class Downloaded {
        final List<DepotDownload.Result> depots = new ArrayList<>();
        SteamBackend.Ownership owned;
        long bytes;
        /** What the prune deleted, or null when it did not run. */
        DepotDownload.Pruned pruned;
    }

    /**
     * Download the game's macOS files into {@code dest}, and into the same folder the files of
     * every owned DLC that has files of its own. Signs in with the kept token if needed.
     * {@code freeBytes} below zero skips the free-space check.
     */
    synchronized Downloaded download(File dest, long freeBytes, final DepotDownload.Listener listener)
            throws IOException, SteamBackend.Refused {
        if (owned == null || !steam.ready()) {
            // Not signed in on this connection: the first download of this process, or the
            // connection of the sign-in dropped meanwhile. The kept token signs in again.
            resume();
        }
        SteamBackend.DepotInfo main = steam.depot(APP, DEPOT, BRANCH);
        if (manifest != 0 && main.manifestId != manifest) {
            log.line("steam: depot " + main.depotId + ": manifest " + Long.toUnsignedString(manifest)
                    + " (the " + BRANCH + " branch is at " + Long.toUnsignedString(main.manifestId) + ")");
            main.manifestId = manifest;
            main.size = 0;
        }
        List<SteamBackend.DepotInfo> depots = new ArrayList<>();
        depots.add(main);
        for (SteamBackend.DepotInfo extra : main.dlcDepots) {
            for (int id : owned.dlc) {
                if (id == extra.dlcAppId) {
                    depots.add(extra);       // only DLC the game knows and the account owns; never the soundtrack
                }
            }
        }
        // The lists of files first: the total is known before the first byte, for the free-space
        // check and for one progress bar over all depots.
        List<List<DepotDownload.Entry>> manifests = new ArrayList<>();
        long total = 0;
        for (SteamBackend.DepotInfo depot : depots) {
            List<DepotDownload.Entry> manifest = steam.manifest(depot);
            manifests.add(manifest);
            for (DepotDownload.Entry entry : manifest) {
                total += entry.kind == DepotDownload.Entry.FILE ? entry.size : 0;
            }
        }
        Downloaded result = new Downloaded();
        result.owned = owned;
        result.bytes = total;
        final long all = total;
        long before = 0;
        long free = freeBytes;
        for (int i = 0; i < depots.size(); i++) {
            final long base = before;
            DepotDownload download = new DepotDownload(dest, steam.chunks(depots.get(i)), new DepotDownload.Listener() {
                @Override
                public void progress(long doneBytes, long totalBytes, int doneFiles, int totalFiles, String name) {
                    listener.progress(base + doneBytes, all, doneFiles, totalFiles, name);
                }

                @Override
                public boolean cancelled() {
                    return listener.cancelled();
                }
            });
            DepotDownload.Result one = download.run(manifests.get(i), free);
            result.depots.add(one);
            before += one.bytes;
            if (free >= 0) {
                free = Math.max(0, free - one.bytesFetched);
            }
            log.line("steam: depot " + depots.get(i).depotId + ": " + one.files + " files, " + one.filesAlreadyComplete
                    + " already complete, " + one.chunksFetched + " pieces fetched, " + one.chunksKept + " kept, "
                    + one.chunkRetries + " retries");
        }
        if (prune) {
            result.pruned = DepotDownload.prune(dest, manifests);
            log.line("steam: " + result.pruned.files + " files that the manifests do not list were deleted ("
                    + DepotDownload.mib(result.pruned.bytes) + " MB)");
        }
        return result;
    }

    /** The player gave up a sign-in that waits for the approval or a code: Steam's session is let go. */
    synchronized void cancel() {
        if (pending) {
            log.line("steam: the sign-in was cancelled on the screen");
        }
        pending = false;
        steam.abandon();
    }

    /** Whether a sign-in waits for the approval in the Steam app or for a code. */
    synchronized boolean pending() {
        return pending;
    }

    /** Forget the sign-in on this device and end the session. */
    synchronized void signOut() {
        pending = false;
        owned = null;
        vault.clear();
        steam.close();
        log.forget();
        log.line("steam: signed out; the kept sign-in was deleted from this device");
    }
}
