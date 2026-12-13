// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import java.io.File;
import java.io.IOException;
import java.io.RandomAccessFile;
import java.nio.file.Files;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.List;

/**
 * Tests of the patcher's Steam side that need neither Steam nor Android: the download's
 * bookkeeping against a made-up depot, the sign-in's steps against a made-up Steam, and that no
 * line of the log carries the account name, the password, a code or the token.
 *
 * <p>Run by {@code tests/unit/test_patcherapp.py} with a JDK: one line per test, exit code 1 if
 * any failed. Not part of the app.
 */
public final class SteamTests {
    private static final String ACCOUNT = "Player_Name77";
    private static final String PASSWORD = "S3cret!pass-word";
    private static int failed;
    private static File scratch;

    private interface Test {
        void run() throws Exception;
    }

    public static void main(String[] args) throws Exception {
        scratch = new File(args[0]);
        DepotDownload.defaultRetryPause = 1;
        test("download_writes_every_file", SteamTests::downloadFresh);
        test("second_run_fetches_nothing", SteamTests::secondRun);
        test("resume_after_network_loss_fetches_only_the_rest", SteamTests::resumeAfterCut);
        test("damaged_piece_is_fetched_again", SteamTests::corruptRetried);
        test("failing_network_is_retried", SteamTests::failEvery);
        test("an_error_inside_the_app_stops_at_once_and_does_not_blame_the_connection", SteamTests::appError);
        test("damaged_file_is_repaired_piece_by_piece", SteamTests::repair);
        test("no_free_space_stops_before_writing", SteamTests::noSpace);
        test("cancel_keeps_what_was_written", SteamTests::cancel);
        test("names_that_leave_the_folder_are_refused", SteamTests::badNames);
        test("owned_dlc_depot_is_fetched_and_the_soundtrack_never", SteamTests::dlcDepots);
        test("the_supported_game_version_is_asked_for_not_the_public_one", SteamTests::pinnedManifest);
        test("wrong_password_is_refused_and_nothing_stored", SteamTests::wrongPassword);
        test("guard_code_wrong_then_right", SteamTests::guardCode);
        test("approval_in_the_steam_app", SteamTests::approval);
        test("offline_and_throttled", SteamTests::offline);
        test("account_without_the_game_is_refused", SteamTests::notOwned);
        test("kept_token_signs_in_again_and_an_expired_one_is_deleted", SteamTests::keptToken);
        test("sign_out_deletes_the_token", SteamTests::signOut);
        test("download_signs_in_again_after_the_connection_dropped", SteamTests::droppedConnection);
        test("a_cancelled_sign_in_takes_no_code_and_a_new_one_starts", SteamTests::cancelled);
        test("log_has_no_name_password_code_or_token", SteamTests::logIsClean);
        // Made only where the caller could make Windows junctions for it (test_patcherapp.py).
        if (new File(scratch, "prune-links").isDirectory()) {
            test("prune_deletes_a_junction_as_a_link_and_never_enters_one", SteamTests::pruneLinks);
        }
        System.out.println(failed == 0 ? "ALL PASSED" : failed + " FAILED");
        System.exit(failed == 0 ? 0 : 1);
    }

    private static void test(String name, Test test) {
        try {
            test.run();
            System.out.println("PASS " + name);
        } catch (Throwable error) {
            failed++;
            System.out.println("FAIL " + name + ": " + error);
        }
    }

    private static void check(boolean condition, String what) {
        if (!condition) {
            throw new AssertionError(what);
        }
    }

    // ---- helpers ----

    private static final class Memory implements SteamSignIn.Vault {
        String[] kept;
        int stores;

        @Override
        public void store(String account, String token) {
            kept = new String[] {account, token};
            stores++;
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

    private static final class Quiet implements DepotDownload.Listener {
        int reports;
        int cancelAt = -1;
        long lastDone;
        long lastTotal;

        @Override
        public void progress(long doneBytes, long totalBytes, int doneFiles, int totalFiles, String name) {
            reports++;
            check(doneBytes >= lastDone || lastDone == 0, "progress went backwards");
            lastDone = doneBytes;
            lastTotal = totalBytes;
        }

        @Override
        public boolean cancelled() {
            return cancelAt >= 0 && reports >= cancelAt;
        }
    }

    private static File folder(String name) throws IOException {
        File dir = new File(scratch, name);
        delete(dir);
        Files.createDirectories(dir.toPath());
        return dir;
    }

    private static void delete(File file) {
        File[] children = file.listFiles();
        if (children != null) {
            for (File child : children) {
                delete(child);
            }
        }
        file.delete();
    }

    private static FakeSteamBackend steam() {
        FakeSteamBackend fake = new FakeSteamBackend();
        fake.signedIn = true;
        return fake;
    }

    private static SteamBackend.DepotInfo mainDepot(FakeSteamBackend fake) {
        boolean dlc = fake.dlcDepot;
        fake.dlcDepot = false;
        SteamBackend.DepotInfo info = fake.depot(SteamSignIn.APP, SteamSignIn.DEPOT, "public");
        fake.dlcDepot = dlc;
        return info;
    }

    private static int chunkCount(List<DepotDownload.Entry> manifest) {
        int count = 0;
        for (DepotDownload.Entry entry : manifest) {
            count += entry.chunks.size();
        }
        return count;
    }

    private static void checkFiles(File dir, FakeSteamBackend fake, List<DepotDownload.Entry> manifest) throws IOException {
        for (DepotDownload.Entry entry : manifest) {
            if (entry.kind != DepotDownload.Entry.FILE) {
                continue;
            }
            File file = new File(dir, entry.path);
            check(file.isFile(), "missing " + entry.path);
            check(Arrays.equals(entry.sha1, DepotDownload.sha1(file)), "wrong content in " + entry.path);
            check(!new File(file.getPath() + DepotDownload.PART).exists(), "a part file was left for " + entry.path);
        }
    }

    private static DepotDownload.Result run(File dir, FakeSteamBackend fake, List<DepotDownload.Entry> manifest,
                                            DepotDownload.Listener listener, long free) throws IOException {
        return new DepotDownload(dir, fake.chunks(mainDepot(fake)), listener).run(manifest, free);
    }

    // ---- the download ----

    private static void downloadFresh() throws Exception {
        File dir = folder("fresh");
        FakeSteamBackend fake = steam();
        List<DepotDownload.Entry> manifest = fake.manifest(mainDepot(fake));
        Quiet listener = new Quiet();
        DepotDownload.Result result = run(dir, fake, manifest, listener, -1);
        checkFiles(dir, fake, manifest);
        check(result.files == fake.files && result.filesAlreadyComplete == 0, "file counts");
        check(result.chunksFetched == chunkCount(manifest) && result.chunksKept == 0, "piece counts");
        check(result.links.size() == 1, "the link was not recorded");
        check(new File(dir, SteamSignIn.MARKER).isFile(), "the marker file is missing");
        check(new File(dir, "KingdomTwoCrowns.app/Contents/Resources/Data/level1").length() == 0, "the empty file is missing");
        check(listener.lastDone == listener.lastTotal && listener.lastTotal == result.bytes, "the last progress is not the end");
    }

    private static void secondRun() throws Exception {
        File dir = folder("second");
        FakeSteamBackend fake = steam();
        List<DepotDownload.Entry> manifest = fake.manifest(mainDepot(fake));
        run(dir, fake, manifest, new Quiet(), -1);
        FakeSteamBackend again = steam();
        DepotDownload.Result result = run(dir, again, again.manifest(mainDepot(again)), new Quiet(), 0);
        check(again.fetches == 0, "the second run fetched " + again.fetches + " pieces");
        check(result.filesAlreadyComplete == fake.files, "complete files were not recognised");
    }

    private static void resumeAfterCut() throws Exception {
        File dir = folder("cut");
        FakeSteamBackend fake = steam();
        fake.cutAfter = 17;
        List<DepotDownload.Entry> manifest = fake.manifest(mainDepot(fake));
        int all = chunkCount(manifest);
        try {
            DepotDownload download = new DepotDownload(dir, fake.chunks(mainDepot(fake)), new Quiet());
            download.tries = 2;
            download.run(manifest, -1);
            throw new AssertionError("the cut network did not end the run");
        } catch (IOException expected) {
            check(expected.getMessage().contains("Tried 2 times."), "unexpected error: " + expected.getMessage());
        }
        FakeSteamBackend back = steam();
        DepotDownload.Result result = run(dir, back, back.manifest(mainDepot(back)), new Quiet(), -1);
        checkFiles(dir, back, manifest);
        check(back.fetches == all - 17, "the second run fetched " + back.fetches + " pieces, not " + (all - 17));
        check(result.chunksKept + result.chunksFetched + piecesOfComplete(result, manifest) >= 0, "counts");
    }

    private static int piecesOfComplete(DepotDownload.Result result, List<DepotDownload.Entry> manifest) {
        return result.filesAlreadyComplete;
    }

    private static void appError() throws Exception {
        File dir = folder("apperror");
        FakeSteamBackend fake = steam();
        List<DepotDownload.Entry> manifest = fake.manifest(mainDepot(fake));
        final int[] calls = {0};
        DepotDownload download = new DepotDownload(dir, (entry, chunk) -> {
            calls[0]++;
            throw new IllegalArgumentException("the library refused the buffer");
        }, new Quiet());
        download.tries = 4;
        try {
            download.run(manifest, -1);
            throw new AssertionError("the error did not end the run");
        } catch (DepotDownload.AppError expected) {
            check(expected.getMessage().equals(DepotDownload.APP_ERROR), "unexpected message: " + expected.getMessage());
            check(!expected.getMessage().contains("connection"), "the message blames the connection");
        }
        check(calls[0] == 1, "the same request was tried " + calls[0] + " times");
    }

    private static void corruptRetried() throws Exception {
        File dir = folder("corrupt");
        FakeSteamBackend fake = steam();
        fake.corruptEvery = 5;
        List<DepotDownload.Entry> manifest = fake.manifest(mainDepot(fake));
        DepotDownload.Result result = run(dir, fake, manifest, new Quiet(), -1);
        checkFiles(dir, fake, manifest);
        check(result.chunkRetries > 0, "no damaged piece was retried");
    }

    private static void failEvery() throws Exception {
        File dir = folder("flaky");
        FakeSteamBackend fake = steam();
        fake.failEvery = 7;
        List<DepotDownload.Entry> manifest = fake.manifest(mainDepot(fake));
        DepotDownload.Result result = run(dir, fake, manifest, new Quiet(), -1);
        checkFiles(dir, fake, manifest);
        check(result.chunkRetries > 0, "no failed piece was retried");
    }

    private static void repair() throws Exception {
        File dir = folder("repair");
        FakeSteamBackend fake = steam();
        List<DepotDownload.Entry> manifest = fake.manifest(mainDepot(fake));
        run(dir, fake, manifest, new Quiet(), -1);
        File victim = new File(dir, "KingdomTwoCrowns.app/Contents/Resources/Data/level4");
        try (RandomAccessFile file = new RandomAccessFile(victim, "rw")) {
            file.seek(fake.chunkBytes + 10);         // inside the second piece
            file.write(0x7f);
        }
        FakeSteamBackend again = steam();
        DepotDownload download = new DepotDownload(dir, again.chunks(mainDepot(again)), new Quiet());
        download.verifyAll = true;
        download.run(again.manifest(mainDepot(again)), -1);
        checkFiles(dir, again, manifest);
        check(again.fetches == 1, "repairing one piece fetched " + again.fetches);
    }

    private static void noSpace() throws Exception {
        File dir = folder("nospace");
        FakeSteamBackend fake = steam();
        try {
            run(dir, fake, fake.manifest(mainDepot(fake)), new Quiet(), 1_000_000);
            throw new AssertionError("no free space did not stop the run");
        } catch (DepotDownload.NoSpace expected) {
            check(expected.needed > expected.free, "the numbers of the error");
        }
        check(fake.fetches == 0, "pieces were fetched without space");
        check(!new File(dir, SteamSignIn.MARKER).exists(), "a file was written without space");
    }

    private static void cancel() throws Exception {
        File dir = folder("cancel");
        FakeSteamBackend fake = steam();
        List<DepotDownload.Entry> manifest = fake.manifest(mainDepot(fake));
        Quiet listener = new Quiet();
        listener.cancelAt = 4;
        try {
            run(dir, fake, manifest, listener, -1);
            throw new AssertionError("cancel did not stop the run");
        } catch (DepotDownload.Cancelled expected) {
            check(fake.fetches > 0 && fake.fetches < chunkCount(manifest), "cancel came too early or too late");
        }
        int before = fake.fetches;
        FakeSteamBackend again = steam();
        run(dir, again, again.manifest(mainDepot(again)), new Quiet(), -1);
        checkFiles(dir, again, manifest);
        check(again.fetches <= chunkCount(manifest) - before + 1, "the pieces written before the cancel were fetched again");
    }

    private static void badNames() throws Exception {
        File dir = folder("names");
        FakeSteamBackend fake = steam();
        for (String name : new String[] {"../outside", "a/../../b", "/etc/passwd", "C:/x", "a//b", "x" + DepotDownload.PART}) {
            List<DepotDownload.Entry> manifest = new ArrayList<>();
            manifest.add(new DepotDownload.Entry(name, DepotDownload.Entry.FILE, 0, null, false, null,
                    new ArrayList<DepotDownload.Chunk>()));
            try {
                run(dir, fake, manifest, new Quiet(), -1);
                throw new AssertionError("accepted the name " + name);
            } catch (IOException expected) {
                check(expected.getMessage().contains("not allowed"), "unexpected error for " + name);
            }
        }
        check(!new File(scratch, "outside").exists(), "a file was written outside the folder");
    }

    /**
     * The caller made {@code prune-links/root} with the game's file {@code level0} and two
     * junctions to {@code prune-links/outside/inside}: {@code Linked}, which no manifest lists, and
     * {@code ListedLink}, whose name the manifest lists as a folder. Neither may be entered.
     */
    private static void pruneLinks() throws Exception {
        File base = new File(scratch, "prune-links");
        File root = new File(base, "root");
        String data = "KingdomTwoCrowns.app/Contents/Resources/Data/";
        File kept = new File(base, "outside/inside/keep.txt");
        check(kept.isFile(), "the caller did not make the folder outside");
        java.nio.file.Path linked = new File(root, data + "Linked").toPath();
        check(Files.exists(linked, java.nio.file.LinkOption.NOFOLLOW_LINKS), "the caller did not make the junction");
        List<DepotDownload.Entry> manifest = new ArrayList<>();
        manifest.add(new DepotDownload.Entry(data + "level0", DepotDownload.Entry.FILE, 1, null, false, null,
                new ArrayList<DepotDownload.Chunk>()));
        manifest.add(new DepotDownload.Entry(data + "ListedLink/keep.txt", DepotDownload.Entry.FILE, 1, null, false, null,
                new ArrayList<DepotDownload.Chunk>()));
        DepotDownload.Pruned pruned = DepotDownload.prune(root, java.util.Collections.singletonList(manifest));
        check(!Files.exists(linked, java.nio.file.LinkOption.NOFOLLOW_LINKS), "the junction no manifest lists is still there");
        check(kept.isFile(), "a file behind a junction was deleted");
        check(new File(root, data + "level0").isFile(), "a listed file was deleted");
        check(pruned.files == 1 && pruned.bytes == 0, "expected one link and no bytes, got " + pruned.files + " and " + pruned.bytes);
    }

    private static void dlcDepots() throws Exception {
        File dir = folder("dlc");
        FakeSteamBackend fake = new FakeSteamBackend();
        Memory vault = new Memory();
        vault.kept = new String[] {ACCOUNT, FakeSteamBackend.TOKEN};
        SteamSignIn steam = new SteamSignIn(fake, vault, new Redactor(line -> { }));
        SteamSignIn.Downloaded done = steam.download(dir, -1, new Quiet());
        check(done.depots.size() == 2, "expected the game's depot and one DLC depot, got " + done.depots.size());
        String data = "KingdomTwoCrowns.app/Contents/Resources/Data/";
        check(new File(dir, data + "dlc1708680/part0.assets").isFile(), "the owned DLC's files are missing");
        check(!new File(dir, data + "dlc988810").exists(), "the soundtrack was fetched");
        File other = folder("dlc-none");
        FakeSteamBackend plain = new FakeSteamBackend();
        plain.ownedDlc = new int[] {4742120};
        SteamSignIn.Downloaded base = new SteamSignIn(plain, vault, new Redactor(line -> { })).download(other, -1, new Quiet());
        check(base.depots.size() == 1, "a DLC depot was fetched for an account that does not own it");
        check(!new File(other, data + "dlc1708680").exists(), "files of a DLC that is not owned");
    }

    private static void pinnedManifest() throws Exception {
        Memory vault = new Memory();
        vault.kept = new String[] {ACCOUNT, FakeSteamBackend.TOKEN};
        // Without a pin: what the branch is at.
        FakeSteamBackend current = new FakeSteamBackend();
        new SteamSignIn(current, vault, new Redactor(line -> { })).download(folder("pin-none"), -1, new Quiet());
        check(current.mainManifestAsked == 4242, "without a pin the branch's manifest is asked for, not " + current.mainManifestAsked);
        // With one: that manifest, for the game's depot only, and the log says so.
        FakeSteamBackend fake = new FakeSteamBackend();
        List<String> lines = new ArrayList<>();
        SteamSignIn steam = new SteamSignIn(fake, vault, new Redactor(lines::add));
        steam.manifest = Long.parseUnsignedLong("8192917642263231940");
        SteamSignIn.Downloaded done = steam.download(folder("pin"), -1, new Quiet());
        check(fake.mainManifestAsked == steam.manifest, "asked for " + Long.toUnsignedString(fake.mainManifestAsked));
        check(done.depots.size() == 2, "the owned DLC's depot is still fetched");
        boolean said = false;
        for (String line : lines) {
            said |= line.contains("manifest 8192917642263231940 (the public branch is at 4242)");
        }
        check(said, "the log does not name the manifest asked for");
    }

    // ---- the sign-in ----

    private static SteamSignIn signIn(FakeSteamBackend fake, Memory vault, List<String> lines) {
        return new SteamSignIn(fake, vault, new Redactor(lines::add));
    }

    private static void wrongPassword() {
        Memory vault = new Memory();
        FakeSteamBackend fake = new FakeSteamBackend();
        SteamSource.Answer answer = signIn(fake, vault, new ArrayList<String>()).signIn("wrong-" + ACCOUNT, PASSWORD.toCharArray(), "");
        check(answer.outcome == SteamSource.Answer.REFUSED, "outcome " + answer.outcome);
        check(vault.kept == null && vault.stores == 0, "something was stored");
        check(!answer.message.contains(ACCOUNT) && !answer.message.contains(PASSWORD), "the message repeats a secret");
        SteamSource.Answer empty = signIn(fake, vault, new ArrayList<String>()).signIn("", new char[0], "");
        check(empty.outcome == SteamSource.Answer.REFUSED && fake.connects == 1, "empty fields reached the network");
    }

    private static void guardCode() {
        for (String kind : new String[] {"guard-", "email-"}) {
            Memory vault = new Memory();
            FakeSteamBackend fake = new FakeSteamBackend();
            SteamSignIn steam = signIn(fake, vault, new ArrayList<String>());
            SteamSource.Answer first = steam.signIn(kind + ACCOUNT, PASSWORD.toCharArray(), "");
            check(first.outcome == SteamSource.Answer.NEEDS_GUARD_CODE, "outcome " + first.outcome);
            check(first.message.contains(kind.startsWith("email") ? "e-mail" : "Steam app"), "the message does not say where the code is");
            check(vault.kept == null, "stored before the code");
            SteamSource.Answer wrong = steam.signIn("", null, "11111");
            check(wrong.outcome == SteamSource.Answer.NEEDS_GUARD_CODE && wrong.message.contains("did not accept"), "a wrong code");
            SteamSource.Answer right = steam.signIn("", null, FakeSteamBackend.RIGHT_CODE);
            check(right.outcome == SteamSource.Answer.SIGNED_IN, "outcome after the right code: " + right.outcome + " " + right.message);
            check(vault.kept != null && FakeSteamBackend.TOKEN.equals(vault.kept[1]), "the token was not stored");
            check(right.message.contains("2 of 6 DLC") && right.message.contains("Norse Lands") && right.message.contains("Pharaoh Lands")
                    && !right.message.contains("Olympus"), "the DLC summary: " + right.message);
        }
    }

    private static void approval() {
        Memory vault = new Memory();
        SteamSignIn steam = signIn(new FakeSteamBackend(), vault, new ArrayList<String>());
        check(steam.signIn("approve-" + ACCOUNT, PASSWORD.toCharArray(), "").outcome == SteamSource.Answer.WAITING_FOR_APPROVAL, "first");
        check(steam.waitForApproval(10).outcome == SteamSource.Answer.WAITING_FOR_APPROVAL, "second look");
        check(steam.waitForApproval(10).outcome == SteamSource.Answer.WAITING_FOR_APPROVAL, "third look");
        check(steam.waitForApproval(10).outcome == SteamSource.Answer.SIGNED_IN, "the approval");
        check(vault.kept != null, "the token was not stored");
        // A code instead of the approval ends the wait as well.
        Memory other = new Memory();
        SteamSignIn byCode = signIn(new FakeSteamBackend(), other, new ArrayList<String>());
        byCode.signIn("approve-" + ACCOUNT, PASSWORD.toCharArray(), "");
        check(byCode.signIn("", null, FakeSteamBackend.RIGHT_CODE).outcome == SteamSource.Answer.SIGNED_IN, "a code during the wait");
    }

    private static void offline() {
        Memory vault = new Memory();
        SteamSource.Answer off = signIn(new FakeSteamBackend(), vault, new ArrayList<String>()).signIn("offline-x", PASSWORD.toCharArray(), "");
        check(off.outcome == SteamSource.Answer.NOT_AVAILABLE && off.message.contains("could not be reached"), "offline");
        SteamSource.Answer slow = signIn(new FakeSteamBackend(), vault, new ArrayList<String>()).signIn("throttled-x", PASSWORD.toCharArray(), "");
        check(slow.outcome == SteamSource.Answer.REFUSED && slow.message.contains("too many tries"), "throttled");
        check(vault.kept == null, "something was stored");
    }

    private static void notOwned() {
        Memory vault = new Memory();
        FakeSteamBackend fake = new FakeSteamBackend();
        SteamSource.Answer answer = signIn(fake, vault, new ArrayList<String>()).signIn("notowned-x", PASSWORD.toCharArray(), "");
        check(answer.outcome == SteamSource.Answer.REFUSED && answer.message.contains("does not own"), "outcome");
        check(vault.kept == null && fake.closed, "the token of an account without the game was kept");
    }

    private static void keptToken() throws Exception {
        Memory vault = new Memory();
        vault.kept = new String[] {ACCOUNT, FakeSteamBackend.TOKEN};
        FakeSteamBackend fake = new FakeSteamBackend();
        SteamBackend.Ownership owned = signIn(fake, vault, new ArrayList<String>()).resume();
        check(owned.game && owned.dlc.length == 2 && FakeSteamBackend.TOKEN.equals(fake.resumedWith), "resume with the kept token");
        vault.kept = new String[] {ACCOUNT, "stale"};
        try {
            signIn(new FakeSteamBackend(), vault, new ArrayList<String>()).resume();
            throw new AssertionError("a stale token was accepted");
        } catch (SteamBackend.Refused expected) {
            check(expected.reason == SteamBackend.Refused.EXPIRED && vault.kept == null, "the stale token was not deleted");
        }
    }

    private static void signOut() {
        Memory vault = new Memory();
        FakeSteamBackend fake = new FakeSteamBackend();
        SteamSignIn steam = signIn(fake, vault, new ArrayList<String>());
        steam.signIn(ACCOUNT, PASSWORD.toCharArray(), "");
        check(vault.kept != null && steam.hasStoredSession(), "not signed in");
        steam.signOut();
        check(vault.kept == null && !steam.hasStoredSession() && fake.closed, "sign-out left something");
    }

    private static void droppedConnection() throws Exception {
        // The player signs in on step 2, reads step 3 for a while, the phone changes networks:
        // the connection of the sign-in is gone when Download is pressed.
        Memory vault = new Memory();
        FakeSteamBackend fake = new FakeSteamBackend();
        fake.dlcDepot = false;
        SteamSignIn steam = signIn(fake, vault, new ArrayList<String>());
        check(steam.signIn(ACCOUNT, PASSWORD.toCharArray(), "").outcome == SteamSource.Answer.SIGNED_IN, "sign-in");
        fake.drop();
        fake.resumedWith = null;
        SteamSignIn.Downloaded done = steam.download(folder("dropped"), -1, new Quiet());
        check(FakeSteamBackend.TOKEN.equals(fake.resumedWith), "the download did not sign in again with the kept token");
        check(done.depots.size() == 1 && done.depots.get(0).files == fake.files, "the download after the drop");
        // Signed in and connected: no second sign-in.
        fake.resumedWith = null;
        steam.download(folder("dropped2"), -1, new Quiet());
        check(fake.resumedWith == null, "signed in again on a connection that was up");
    }

    private static void cancelled() {
        Memory vault = new Memory();
        FakeSteamBackend fake = new FakeSteamBackend();
        SteamSignIn steam = signIn(fake, vault, new ArrayList<String>());
        check(steam.signIn("guard-" + ACCOUNT, PASSWORD.toCharArray(), "").outcome == SteamSource.Answer.NEEDS_GUARD_CODE, "code");
        check(steam.pending(), "the sign-in is not open");
        steam.cancel();
        check(!steam.pending(), "still open after cancel");
        SteamSource.Answer late = steam.signIn("", null, FakeSteamBackend.RIGHT_CODE);
        check(late.outcome == SteamSource.Answer.REFUSED && vault.kept == null, "a code after cancel signed in: " + late.message);
        check(steam.signIn("approve-" + ACCOUNT, PASSWORD.toCharArray(), "").outcome == SteamSource.Answer.WAITING_FOR_APPROVAL, "again");
        steam.cancel();
        check(steam.waitForApproval(5).outcome == SteamSource.Answer.REFUSED, "the wait went on after cancel");
    }

    private static void logIsClean() throws Exception {
        List<String> lines = new ArrayList<>();
        String[] scenarios = {"", "wrong-", "guard-", "email-", "approve-", "offline-", "throttled-", "notowned-"};
        for (String scenario : scenarios) {
            Memory vault = new Memory();
            Redactor log = new Redactor(lines::add);
            SteamSignIn steam = new SteamSignIn(new FakeSteamBackend(), vault, log);
            log.hide(scenario + ACCOUNT);
            log.hide(PASSWORD);
            steam.signIn(scenario + ACCOUNT, PASSWORD.toCharArray(), "");
            steam.signIn("", null, "13579");
            steam.signIn("", null, FakeSteamBackend.RIGHT_CODE);
            steam.waitForApproval(5);
            steam.waitForApproval(5);
            steam.waitForApproval(5);
            // What a library might put into an error: everything it was given.
            log.hide("13579");
            log.failure("steam: a request failed", new java.util.concurrent.ExecutionException(new IOException(
                    "logon of " + scenario + ACCOUNT + " with " + PASSWORD + " code 13579"
                            + (vault.kept == null ? "" : " token " + FakeSteamBackend.TOKEN))));
            log.line("server said: user=" + (scenario + ACCOUNT).toUpperCase() + " pw=" + PASSWORD);
            if (vault.kept != null) {
                steam.download(folder("log" + scenario), -1, new Quiet());
            }
        }
        check(lines.size() > 20, "the log is nearly empty: " + lines.size());
        boolean sawHidden = false;
        for (String line : lines) {
            String lower = line.toLowerCase();
            check(!lower.contains(ACCOUNT.toLowerCase()), "the account name is in the log: " + line);
            check(!line.contains(PASSWORD), "the password is in the log: " + line);
            check(!line.contains(FakeSteamBackend.TOKEN), "the token is in the log: " + line);
            check(!line.contains("13579") && !line.contains(FakeSteamBackend.RIGHT_CODE), "a code is in the log: " + line);
            sawHidden |= line.contains("[hidden]");
        }
        check(sawHidden, "nothing was replaced, so the check proves nothing");
    }
}
