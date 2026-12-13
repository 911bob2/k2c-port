// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import java.io.IOException;
import java.util.ArrayList;
import java.util.List;
import java.util.Random;

/**
 * A Steam that is not there: for the tests on the PC and, in the debuggable test build only, for
 * trying the screens on a device. It contacts nobody. The account name chooses what happens:
 *
 * <pre>
 * wrong      Steam refuses the name and password
 * guard      Steam asks for a code from the Steam app; 24680 is right, anything else is wrong
 * email      the same, with the code sent by e-mail
 * approve    Steam waits for the approval in the Steam app; it comes at the third look
 * slowapprove  the same, and the approval comes a minute after the sign-in began (each look
 *            waits like Steam does): time to leave the app, come back or have it closed
 * cut        the download loses the network after 20 pieces for 4 tries, then works again
 * broken     the download meets an error inside the app after 20 pieces (the library refusing
 *            an argument), every time
 * offline    the network is not there
 * throttled  too many tries
 * notowned   the sign-in works, the account does not own the game
 * buyer      owns the game and no DLC at the sign-in; from the next look at its licences on, it
 *            owns Norse Lands too (a DLC bought meanwhile)
 * flaky      the sign-in works; every later look at the licences finds Steam out of reach
 * (other)    the sign-in works at once
 * </pre>
 *
 * Its depot is made up from a seed: small files of numbered bytes, the first of them the file a
 * game copy is recognised by. {@code failEvery}, {@code corruptEvery} and {@code cutAfter} make
 * the download misbehave.
 */
final class FakeSteamBackend implements SteamBackend {
    static final String RIGHT_CODE = "24680";
    static final String TOKEN = "fake-refresh-token-0123456789";

    /** Every n-th fetch fails once with a network error (0: never). */
    int failEvery;
    /** Every n-th fetch returns damaged bytes once (0: never). */
    int corruptEvery;
    /** After this many fetches the network is gone for good (0: never). */
    int cutAfter;
    int files = 12;
    int fileBytes = 300_000;
    int chunkBytes = 65_536;
    int[] ownedDlc = {1708680, 4742120};
    boolean dlcDepot = true;

    int fetches;
    int connects;
    boolean signedIn;
    boolean closed;
    String resumedWith;
    private String scenario = "";
    private String account;
    private int looks;
    private boolean pending;
    private long begun;
    static final long SLOW_APPROVAL_MILLIS = 60_000;

    @Override
    public void connect() throws IOException {
        connects++;
        closed = false;
    }

    @Override
    public Step begin(String account, char[] password) throws IOException, Refused {
        this.account = account;
        scenario = account.toLowerCase(java.util.Locale.ROOT);
        looks = 0;
        licenceLooks = 0;
        pending = false;
        if (scenario.startsWith("offline")) {
            throw new IOException("Steam could not be reached. Check the internet connection and try again.");
        }
        if (scenario.startsWith("wrong")) {
            // What a careless library would do: repeat what it was given in its error.
            throw new Refused(Refused.WRONG_PASSWORD, "Steam did not accept the account name or the password.");
        }
        if (scenario.startsWith("throttled")) {
            throw new Refused(Refused.TOO_MANY_TRIES, "Steam is refusing sign-ins from here for a while (too many tries). Wait before trying again.");
        }
        pending = true;
        if (scenario.startsWith("guard")) {
            return Step.needsCode(false, false);
        }
        if (scenario.startsWith("email")) {
            return Step.needsCode(true, false);
        }
        if (scenario.startsWith("approve") || scenario.startsWith("slowapprove")) {
            begun = System.currentTimeMillis();
            return Step.waiting();
        }
        pending = false;
        return Step.done(account, TOKEN);
    }

    @Override
    public Step code(String code) throws IOException, Refused {
        if (!pending) {
            throw new Refused(Refused.EXPIRED, "The sign-in is no longer open. Start it again.");
        }
        if (!RIGHT_CODE.equals(code)) {
            throw new Refused(Refused.WRONG_CODE, "Steam did not accept that code. Codes change every 30 seconds; try the current one.");
        }
        pending = false;
        return Step.done(account, TOKEN);
    }

    @Override
    public Step await(long millis) throws IOException, Refused {
        if (!pending) {
            throw new Refused(Refused.EXPIRED, "The sign-in is no longer open. Start it again.");
        }
        if (scenario.startsWith("slowapprove")) {
            if (System.currentTimeMillis() - begun < SLOW_APPROVAL_MILLIS) {
                try {
                    Thread.sleep(Math.min(millis, 3000));
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                }
                return Step.waiting();
            }
        } else if (++looks < 3) {
            return Step.waiting();
        }
        pending = false;
        return Step.done(account, TOKEN);
    }

    @Override
    public void abandon() {
        pending = false;
    }

    @Override
    public void resume(String account, String refreshToken) throws IOException, Refused {
        if (!TOKEN.equals(refreshToken)) {
            throw new Refused(Refused.EXPIRED, "Steam no longer accepts the stored sign-in. Sign in again.");
        }
        this.account = account;
        scenario = account.toLowerCase(java.util.Locale.ROOT);
        resumedWith = refreshToken;
        signedIn = true;
    }

    @Override
    public boolean ready() {
        return signedIn && !closed;
    }

    /** Tests: the connection drops (the network changed); the sign-in on it is gone. */
    void drop() {
        signedIn = false;
    }

    @Override
    public void anonymous() {
        signedIn = false;
    }

    /** How many times the licences were read (the scenarios "buyer" and "flaky" change after the first). */
    private int licenceLooks;

    @Override
    public Ownership ownership(int appId, int[] dlc) throws IOException {
        if (!signedIn) {
            throw new IOException("Steam has not sent the account's licences. Sign in again.");
        }
        licenceLooks++;
        if (scenario.startsWith("flaky") && licenceLooks > 1) {
            throw new IOException("Steam could not be reached.");
        }
        int[] mineNow = !scenario.startsWith("buyer") ? ownedDlc : licenceLooks > 1 ? new int[] {1708680} : new int[0];
        Ownership owned = new Ownership();
        owned.licences = 3;
        owned.game = !scenario.startsWith("notowned");
        List<Integer> have = new ArrayList<>();
        for (int one : dlc) {
            for (int mine : mineNow) {
                if (one == mine) {
                    have.add(one);
                }
            }
        }
        owned.dlc = new int[have.size()];
        for (int i = 0; i < have.size(); i++) {
            owned.dlc[i] = have.get(i);
        }
        return owned;
    }

    @Override
    public DepotInfo depot(int appId, int depotId, String branch) {
        DepotInfo info = new DepotInfo();
        info.appId = appId;
        info.depotId = depotId;
        info.branch = branch;
        info.manifestId = 4242;
        info.os = "macos";
        info.depots = new int[] {701161, depotId, 701163, 988810, 1708680};
        info.branches = new String[] {"public", "legacy"};
        info.size = (long) files * fileBytes;
        if (dlcDepot) {
            // One DLC of the game with files of its own, and the soundtrack, which is never fetched.
            DepotInfo norse = new DepotInfo();
            norse.appId = appId;
            norse.depotId = 1708680;
            norse.dlcAppId = 1708680;
            norse.branch = branch;
            norse.manifestId = 4343;
            info.dlcDepots.add(norse);
            DepotInfo music = new DepotInfo();
            music.appId = appId;
            music.depotId = 988810;
            music.dlcAppId = 988810;
            music.branch = branch;
            music.manifestId = 4444;
            info.dlcDepots.add(music);
        }
        return info;
    }

    /** The made-up content of a file. */
    static byte[] content(int depotId, int index, int length) {
        byte[] data = new byte[length];
        new Random(depotId * 31L + index).nextBytes(data);
        return data;
    }

    /**
     * The list of expected files (as {@code depot.json} is written) of the made-up game depot of a
     * Steam with the default settings: what the test build checks a download from this Steam
     * against when the switch {@code depot_list} says {@code fake-steam}. Made-up bytes only.
     */
    static String depotList(String gameVersion) {
        FakeSteamBackend fake = new FakeSteamBackend();
        String base = "KingdomTwoCrowns.app/Contents/Resources/Data/";
        StringBuilder files = new StringBuilder();
        long bytes = 0;
        for (int i = 0; i < fake.files; i++) {
            String path = i == 0 ? SteamSignIn.MARKER : base + "level" + i + (i % 3 == 0 ? ".resS" : "");
            int length = i == 1 ? 0 : fake.fileBytes + i * 1000;
            byte[] digest;
            try {
                digest = java.security.MessageDigest.getInstance("SHA-256").digest(content(SteamSignIn.DEPOT, i, length));
            } catch (java.security.NoSuchAlgorithmException impossible) {
                throw new IllegalStateException(impossible);
            }
            StringBuilder hex = new StringBuilder();
            for (byte b : digest) {
                hex.append(Character.forDigit((b >> 4) & 0xF, 16)).append(Character.forDigit(b & 0xF, 16));
            }
            files.append(i == 0 ? "" : ",").append("{\"path\":\"").append(path).append("\",\"size\":").append(length)
                    .append(",\"sha256\":\"").append(hex).append("\"}");
            bytes += length;
        }
        return "{\"version\":1,\"app\":" + SteamSignIn.APP + ",\"depot\":" + SteamSignIn.DEPOT + ",\"manifest\":\"4242\","
                + "\"game_version\":\"" + gameVersion + "\",\"bytes\":" + bytes + ",\"files\":[" + files + "]}";
    }

    /** The manifest id the game's own depot was last asked for, for the tests. */
    long mainManifestAsked;

    @Override
    public List<DepotDownload.Entry> manifest(DepotInfo depot) throws IOException, Refused {
        if (!signedIn) {
            throw new Refused(Refused.NOT_OWNED, "This Steam account does not own the game's macOS files.");
        }
        List<DepotDownload.Entry> entries = new ArrayList<>();
        boolean main = depot.dlcAppId == 0;
        if (main) {
            mainManifestAsked = depot.manifestId;
        }
        String base = "KingdomTwoCrowns.app/Contents/Resources/Data/";
        entries.add(new DepotDownload.Entry(base + (main ? "Managed" : "dlc" + depot.depotId), DepotDownload.Entry.DIRECTORY,
                0, null, false, null, new ArrayList<DepotDownload.Chunk>()));
        int count = main ? files : 2;
        for (int i = 0; i < count; i++) {
            String path = main ? (i == 0 ? SteamSignIn.MARKER : base + "level" + i + (i % 3 == 0 ? ".resS" : ""))
                    : base + "dlc" + depot.depotId + "/part" + i + ".assets";
            int length = i == 1 ? 0 : fileBytes + i * 1000;
            byte[] data = content(depot.depotId, i, length);
            List<DepotDownload.Chunk> chunks = new ArrayList<>();
            for (int at = 0; at < length; at += chunkBytes) {
                int size = Math.min(chunkBytes, length - at);
                byte[] piece = java.util.Arrays.copyOfRange(data, at, at + size);
                chunks.add(new DepotDownload.Chunk(DepotDownload.sha1(piece), at, size, new int[] {depot.depotId, i}));
            }
            entries.add(new DepotDownload.Entry(path, DepotDownload.Entry.FILE, length, DepotDownload.sha1(data),
                    false, null, chunks));
        }
        if (main) {
            entries.add(new DepotDownload.Entry("KingdomTwoCrowns.app/Contents/Frameworks/Current", DepotDownload.Entry.LINK,
                    0, null, false, "A", new ArrayList<DepotDownload.Chunk>()));
        }
        return entries;
    }

    @Override
    public DepotDownload.ChunkSource chunks(DepotInfo depot) {
        final boolean cut = scenario.startsWith("cut");
        final boolean broken = scenario.startsWith("broken");
        return (entry, chunk) -> {
            fetches++;
            if (cut && fetches > 20 && fetches <= 24) {
                throw new IOException("the network is unreachable");
            }
            if (broken && fetches > 20) {
                throw new IllegalArgumentException("the destination buffer is shorter than the piece");
            }
            if (cutAfter > 0 && fetches > cutAfter) {
                throw new IOException("the network is unreachable");
            }
            if (failEvery > 0 && fetches % failEvery == 0) {
                throw new IOException("connection reset");
            }
            int[] where = (int[]) chunk.handle;
            byte[] whole = content(where[0], where[1], (int) entry.size);
            byte[] piece = java.util.Arrays.copyOfRange(whole, (int) chunk.offset, (int) chunk.offset + chunk.length);
            if (corruptEvery > 0 && fetches % corruptEvery == 0) {
                piece[0] ^= 0x55;
            }
            return piece;
        };
    }

    @Override
    public void close() {
        signedIn = false;
        closed = true;
    }
}
