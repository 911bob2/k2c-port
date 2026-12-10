// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.Reader;
import java.nio.charset.CodingErrorAction;
import java.nio.charset.StandardCharsets;

/**
 * Checks that a stream holds exactly one JSON object (RFC 8259, UTF-8) without building it in
 * memory, and picks out one integer member of the top-level object. Save files can be large;
 * the saves screen only needs to know that a file is well formed and which save version it has.
 *
 * Strict on purpose, and in step with what Python's json module accepts with NaN and Infinity
 * refused: the PC tool and the app must judge a file the same way.
 */
final class JsonScan {
    static final int MAX_DEPTH = 256;

    private final Reader in;
    private final String wanted;
    private int next = -2;          // one character of look-ahead; -2 means "not read yet"
    private Long found;
    private int seen;

    /** What {@link #scan} found: whether the member exists, and its value when it is an integer. */
    static final class Member {
        final boolean present;
        final Long value;

        Member(boolean present, Long value) {
            this.present = present;
            this.value = value;
        }
    }

    private JsonScan(Reader in, String wanted) {
        this.in = in;
        this.wanted = wanted;
    }

    /**
     * Validates the stream and reports the top-level member {@code name}. Throws IOException
     * when the stream is not one JSON object, is not valid UTF-8, nests deeper than
     * {@link #MAX_DEPTH}, or names the member twice.
     */
    static Member scan(InputStream utf8, String name) throws IOException {
        Reader reader = new InputStreamReader(utf8, StandardCharsets.UTF_8.newDecoder()
                .onMalformedInput(CodingErrorAction.REPORT).onUnmappableCharacter(CodingErrorAction.REPORT));
        JsonScan scan = new JsonScan(reader, name);
        scan.space();
        if (scan.peek() != '{') throw new IOException("JSON: not an object");
        scan.object(0);
        scan.space();
        if (scan.peek() != -1) throw new IOException("JSON: text after the object");
        return new Member(scan.seen > 0, scan.found);
    }

    private int peek() throws IOException {
        if (next == -2) next = in.read();
        return next;
    }

    private int take() throws IOException {
        int c = peek();
        next = -2;
        return c;
    }

    private void expect(char wantedChar) throws IOException {
        if (take() != wantedChar) throw new IOException("JSON: expected '" + wantedChar + "'");
    }

    private void space() throws IOException {
        while (true) {
            int c = peek();
            if (c != ' ' && c != '\n' && c != '\r' && c != '\t') return;
            take();
        }
    }

    private void value(int depth) throws IOException {
        int c = peek();
        if (c == '{') object(depth);
        else if (c == '[') array(depth);
        else if (c == '"') string(null);
        else if (c == 't') word("true");
        else if (c == 'f') word("false");
        else if (c == 'n') word("null");
        else number(null);
    }

    private void word(String text) throws IOException {
        for (int i = 0; i < text.length(); i++) {
            if (take() != text.charAt(i)) throw new IOException("JSON: bad literal");
        }
    }

    private void object(int depth) throws IOException {
        if (depth >= MAX_DEPTH) throw new IOException("JSON: nested too deeply");
        expect('{');
        space();
        if (peek() == '}') { take(); return; }
        while (true) {
            space();
            if (peek() != '"') throw new IOException("JSON: expected a member name");
            StringBuilder name = depth == 0 ? new StringBuilder() : null;
            string(name);
            space();
            expect(':');
            space();
            if (name != null && wanted.contentEquals(name)) {
                if (++seen > 1) throw new IOException("JSON: member '" + wanted + "' appears twice");
                int c = peek();
                if (c == '-' || (c >= '0' && c <= '9')) {
                    StringBuilder digits = new StringBuilder();
                    boolean whole = number(digits);
                    found = null;
                    if (whole) {
                        try {
                            found = Long.parseLong(digits.toString());
                        } catch (NumberFormatException tooLong) {
                            throw new IOException("JSON: member '" + wanted + "' is out of range");
                        }
                    }
                } else {
                    found = null;
                    value(depth + 1);
                }
            } else {
                value(depth + 1);
            }
            space();
            int c = take();
            if (c == '}') return;
            if (c != ',') throw new IOException("JSON: expected ',' or '}'");
        }
    }

    private void array(int depth) throws IOException {
        if (depth >= MAX_DEPTH) throw new IOException("JSON: nested too deeply");
        expect('[');
        space();
        if (peek() == ']') { take(); return; }
        while (true) {
            space();
            value(depth + 1);
            space();
            int c = take();
            if (c == ']') return;
            if (c != ',') throw new IOException("JSON: expected ',' or ']'");
        }
    }

    /** Reads a string; its text is appended to {@code out} when that is not null (short names only). */
    private void string(StringBuilder out) throws IOException {
        expect('"');
        while (true) {
            int c = take();
            if (c == -1) throw new IOException("JSON: unterminated string");
            if (c == '"') return;
            if (c < 0x20) throw new IOException("JSON: control character in a string");
            if (c != '\\') {
                if (out != null && out.length() < 256) out.append((char) c);
                continue;
            }
            int escaped = take();
            char decoded;
            switch (escaped) {
                case '"': decoded = '"'; break;
                case '\\': decoded = '\\'; break;
                case '/': decoded = '/'; break;
                case 'b': decoded = '\b'; break;
                case 'f': decoded = '\f'; break;
                case 'n': decoded = '\n'; break;
                case 'r': decoded = '\r'; break;
                case 't': decoded = '\t'; break;
                case 'u':
                    int code = 0;
                    for (int i = 0; i < 4; i++) {
                        int digit = Character.digit(take(), 16);
                        if (digit < 0) throw new IOException("JSON: bad \\u escape");
                        code = code * 16 + digit;
                    }
                    decoded = (char) code;
                    break;
                default: throw new IOException("JSON: bad escape");
            }
            if (out != null && out.length() < 256) out.append(decoded);
        }
    }

    /** Reads a number in JSON's grammar; returns true when it has no fraction and no exponent. */
    private boolean number(StringBuilder out) throws IOException {
        boolean whole = true;
        if (peek() == '-') append(out, take());
        int first = take();
        if (first < '0' || first > '9') throw new IOException("JSON: bad number");
        append(out, first);
        if (first != '0') {
            while (peek() >= '0' && peek() <= '9') append(out, take());
        } else if (peek() >= '0' && peek() <= '9') {
            throw new IOException("JSON: number with a leading zero");
        }
        if (peek() == '.') {
            whole = false;
            take();
            if (peek() < '0' || peek() > '9') throw new IOException("JSON: bad fraction");
            while (peek() >= '0' && peek() <= '9') take();
        }
        if (peek() == 'e' || peek() == 'E') {
            whole = false;
            take();
            if (peek() == '+' || peek() == '-') take();
            if (peek() < '0' || peek() > '9') throw new IOException("JSON: bad exponent");
            while (peek() >= '0' && peek() <= '9') take();
        }
        return whole;
    }

    private static void append(StringBuilder out, int c) {
        if (out == null) return;
        if (out.length() < 32) out.append((char) c);
        else if (out.length() == 32) out.append('9');   // overlong: parsing it fails as out of range
    }
}
