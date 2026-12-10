// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import java.io.Closeable;
import java.io.IOException;
import java.util.List;

/**
 * What the patcher needs from Steam, and nothing else. The real one ({@code JavaSteamBackend})
 * speaks to Steam with the JavaSteam library; the tests have a fake. Everything above this
 * interface (the sign-in's steps, what is stored, the download's bookkeeping) is tested without
 * Steam and without an account.
 *
 * <p>Every method blocks and is called from a worker thread. {@link IOException} means the network
 * or Steam could not be reached; {@link Refused} means Steam answered and said no.
 */
interface SteamBackend extends Closeable {
    /** Steam said no. {@code reason} is one of the constants; the message is for the player. */
    final class Refused extends Exception {
        static final int WRONG_PASSWORD = 1;
        static final int WRONG_CODE = 2;
        static final int TOO_MANY_TRIES = 3;
        static final int EXPIRED = 4;
        static final int NOT_OWNED = 5;
        static final int OTHER = 9;

        final int reason;

        Refused(int reason, String message) {
            super(message);
            this.reason = reason;
        }
    }

    /** Where a sign-in stands after a step. */
    final class Step {
        static final int DONE = 0;
        /** Steam wants a code: from the Steam app ({@code byEmail} false) or from an e-mail. */
        static final int NEEDS_CODE = 1;
        /** Steam waits for the approval in the Steam app; a code from the app is accepted too. */
        static final int WAITING_FOR_APPROVAL = 2;

        final int kind;
        final boolean byEmail;
        final boolean previousCodeWrong;
        /** DONE: the account name as Steam writes it, and the token that signs in from now on. */
        final String account;
        final String refreshToken;

        private Step(int kind, boolean byEmail, boolean previousCodeWrong, String account, String refreshToken) {
            this.kind = kind;
            this.byEmail = byEmail;
            this.previousCodeWrong = previousCodeWrong;
            this.account = account;
            this.refreshToken = refreshToken;
        }

        static Step done(String account, String refreshToken) {
            return new Step(DONE, false, false, account, refreshToken);
        }

        static Step needsCode(boolean byEmail, boolean previousCodeWrong) {
            return new Step(NEEDS_CODE, byEmail, previousCodeWrong, null, null);
        }

        static Step waiting() {
            return new Step(WAITING_FOR_APPROVAL, false, false, null, null);
        }
    }

    /** What the account owns of the game. */
    final class Ownership {
        boolean game;
        /** The owned ones of the DLC app ids that were asked about, in the order asked. */
        int[] dlc = new int[0];
        int licences;
    }

    /** The public facts of the depot to download. */
    final class DepotInfo {
        int appId;
        int depotId;
        String branch;
        long manifestId;
        /** The size Steam states for the depot's content, or 0. */
        long size;
        /** The depot ids the app lists, for the log. */
        int[] depots = new int[0];
        String[] branches = new String[0];
        String os = "";
        /** 0 for the game's own depot; for a DLC's depot the DLC's app id. */
        int dlcAppId;
        /**
         * Depots of the same app that belong to a DLC and are not for another system only: their
         * files go into the same folder, for the DLC the account owns.
         */
        java.util.List<DepotInfo> dlcDepots = new java.util.ArrayList<>();
    }

    /** Connect to Steam. */
    void connect() throws IOException;

    /** Start a sign-in with name and password. The password is not kept after the call. */
    Step begin(String account, char[] password) throws IOException, Refused;

    /** Hand in a Steam Guard code. */
    Step code(String code) throws IOException, Refused;

    /** Wait up to {@code millis} for the approval in the Steam app; WAITING_FOR_APPROVAL if it has not come. */
    Step await(long millis) throws IOException, Refused;

    /** Give up a sign-in that has not finished. */
    void abandon();

    /** Sign in with the token of an earlier sign-in. EXPIRED if Steam no longer takes it. */
    void resume(String account, String refreshToken) throws IOException, Refused;

    /**
     * Whether the connection is up and an account is signed in on it right now. A connection can
     * drop between the sign-in and the download (the network changed, the phone slept); the
     * download then signs in again with the kept token. A backend that cannot tell says yes (the
     * PC patcher's, which signs in and downloads in one go).
     */
    default boolean ready() {
        return true;
    }

    /** Sign in as nobody: enough for an app's public facts, not for a download. */
    void anonymous() throws IOException;

    /** What the signed-in account owns: the game ({@code appId}) and which of {@code dlc}. */
    Ownership ownership(int appId, int[] dlc) throws IOException;

    /** The depot's current manifest on a branch. */
    DepotInfo depot(int appId, int depotId, String branch) throws IOException, Refused;

    /** The manifest's files. Needs a signed-in account that owns the game. */
    List<DepotDownload.Entry> manifest(DepotInfo depot) throws IOException, Refused;

    /** The source of the manifest's chunks. */
    DepotDownload.ChunkSource chunks(DepotInfo depot) throws IOException, Refused;

    /** End the session at Steam's side (the token stays valid until Steam is told otherwise). */
    @Override
    void close();
}
