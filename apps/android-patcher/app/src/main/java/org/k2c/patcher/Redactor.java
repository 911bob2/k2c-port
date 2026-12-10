// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import java.util.ArrayList;
import java.util.List;

/**
 * The only way a line about Steam reaches a log. It knows the values that must never be written
 * (the account name, the password, a Steam Guard code, a token) and replaces every occurrence
 * with {@code [hidden]} before the line goes on, whatever produced the line: our own messages,
 * an exception text of the Steam library, a server's answer.
 *
 * <p>Our code does not put those values into messages in the first place; this is the second
 * lock, for text we did not write.
 */
final class Redactor {
    /** Where the cleaned lines go. */
    interface Sink {
        void line(String text);
    }

    private final Sink sink;
    private final List<String> secrets = new ArrayList<>();

    Redactor(Sink sink) {
        this.sink = sink;
    }

    /** Never let this value through. Short values (under three characters) cannot be told from text. */
    synchronized void hide(CharSequence secret) {
        if (secret == null) {
            return;
        }
        String value = secret.toString();
        if (value.length() >= 3 && !secrets.contains(value)) {
            secrets.add(value);
            // Longest first, so a secret that contains another is replaced whole.
            secrets.sort((a, b) -> b.length() - a.length());
        }
    }

    /** Forget the values (after a sign-in is over; tokens that stay in use are hidden again). */
    synchronized void forget() {
        secrets.clear();
    }

    synchronized String clean(String text) {
        if (text == null) {
            return "";
        }
        String out = text;
        for (String secret : secrets) {
            out = replaceIgnoringCase(out, secret);
        }
        return out;
    }

    void line(String text) {
        sink.line(clean(text));
    }

    /** A line about a failure: the kind of the error and its cleaned message, never a stack trace. */
    void failure(String what, Throwable error) {
        Throwable cause = error;
        while (cause.getCause() != null && cause.getCause() != cause
                && (cause instanceof java.util.concurrent.ExecutionException
                || cause instanceof java.util.concurrent.CompletionException)) {
            cause = cause.getCause();
        }
        line(what + ": " + cause.getClass().getSimpleName() + (cause.getMessage() == null ? "" : " (" + cause.getMessage() + ")"));
    }

    private static String replaceIgnoringCase(String text, String secret) {
        String lowerText = text.toLowerCase(java.util.Locale.ROOT);
        String lowerSecret = secret.toLowerCase(java.util.Locale.ROOT);
        if (lowerText.length() != text.length() || lowerSecret.length() != secret.length()) {
            return text.replace(secret, "[hidden]");
        }
        StringBuilder out = new StringBuilder();
        int from = 0;
        for (int at = lowerText.indexOf(lowerSecret); at >= 0; at = lowerText.indexOf(lowerSecret, from)) {
            out.append(text, from, at).append("[hidden]");
            from = at + secret.length();
        }
        return out.append(text.substring(from)).toString();
    }
}
