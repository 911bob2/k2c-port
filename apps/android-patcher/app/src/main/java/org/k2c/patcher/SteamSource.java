// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

/**
 * Where the player's own copy of the game comes from when it is not on the device yet: a sign-in
 * to Steam with the account name, the password and Steam Guard (a code from the Steam app, or the
 * approval in the Steam app on the same phone), then a download of the macOS depot.
 *
 * <p>Rules for every implementation: the password goes to Steam and nowhere else; it is never
 * written to storage or to a log; only the sign-in token Steam hands back is kept, sealed with a
 * key of the device's keystore, until the player signs out.
 *
 * <p>Every method talks to the network: call them from a worker thread.
 */
interface SteamSource {
    /** The answer to a step of the sign-in. */
    final class Answer {
        static final int SIGNED_IN = 0;
        /** Steam wants a code: call {@code signIn} again with it (name and password are ignored then). */
        static final int NEEDS_GUARD_CODE = 1;
        static final int REFUSED = 2;
        static final int NOT_AVAILABLE = 3;
        /** Steam waits for the approval in the Steam app: call {@code waitForApproval}, or {@code signIn} with a code. */
        static final int WAITING_FOR_APPROVAL = 4;

        final int outcome;
        /** What to show the player. */
        final String message;

        Answer(int outcome, String message) {
            this.outcome = outcome;
            this.message = message;
        }
    }

    /**
     * Sign in, or hand in a Steam Guard code. {@code password} is wiped by the caller after the
     * call returns; do not keep a reference to it. {@code guardCode} is empty when the player has
     * not been asked for one yet.
     */
    Answer signIn(String account, char[] password, String guardCode);

    /** Wait up to {@code millis} for the approval in the Steam app. */
    Answer waitForApproval(long millis);

    /** Give up a sign-in that waits for the approval or a code. */
    void cancel();

    /** Whether a sign-in is kept on this device. */
    boolean signedIn();

    /** Forget the session: the kept token is deleted. */
    void signOut();
}
