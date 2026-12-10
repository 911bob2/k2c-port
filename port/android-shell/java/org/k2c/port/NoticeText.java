// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.util.ArrayList;
import java.util.List;

/**
 * Joins the hard line breaks of the licence notices back into paragraphs, so the licences screen
 * wraps them to the width of the phone instead of breaking every 72 to 80-letter line once more.
 *
 * The notices (k2c/notices.py) and the licence texts in them were wrapped by a program at a fixed
 * width, which differs between texts. Within each block of lines between blank lines, that width
 * is taken as the block's longest line (at least {@link #MIN_WIDTH}), and a line break is joined
 * only where the wrapping made it: the next line's first word would not have fitted on the line.
 * Everything else stays as written: blank lines, underlines of headings, list items ("- ", "* "),
 * lines indented differently from their paragraph, and short lines a text ends on purpose
 * (addresses, copyright lines, signatures).
 */
final class NoticeText {
    /** Shorter blocks were not wrapped by width: their line breaks are all kept. */
    static final int MIN_WIDTH = 60;

    private NoticeText() {
    }

    static String reflow(String text) {
        if (text == null) return null;
        String[] lines = text.replace("\r\n", "\n").split("\n", -1);
        StringBuilder out = new StringBuilder(text.length());
        List<String> block = new ArrayList<String>();
        for (int i = 0; i < lines.length; i++) {
            if (blank(lines[i])) {
                flush(block, out);
                if (i > 0) out.append('\n');   // a blank line, written empty
            } else {
                block.add(lines[i]);
            }
        }
        flush(block, out);
        return out.toString();
    }

    /** Writes a block of non-blank lines, joined where the wrapping broke them; empties the block. */
    private static void flush(List<String> block, StringBuilder out) {
        if (block.isEmpty()) return;
        int width = MIN_WIDTH;
        for (String line : block) width = Math.max(width, trimEnd(line).length());
        String previous = null;
        int first = 0;           // indent of the paragraph's first line
        int continuation = -1;   // the indent its next lines have; -1 until known
        for (String line : block) {
            boolean join = previous != null && !isRule(previous) && !isRule(line) && !isListItem(line)
                    && (continuation < 0 ? indent(line) <= first : indent(line) == continuation)
                    && trimEnd(previous).length() + 1 + firstWord(line).length() > width;
            if (join) {
                out.append(' ').append(line.trim());
                if (continuation < 0) continuation = indent(line);
            } else {
                if (out.length() > 0) out.append('\n');
                out.append(narrow(trimEnd(line)));
                first = indent(line);
                continuation = isListItem(line) ? first + 2 : -1;
            }
            previous = line;
        }
        block.clear();
    }

    /**
     * A line as wide as a phone shows it: a separator of {@link #MAX_RULE} letters at most (a
     * heading's underline is as long as its heading, shorter than that), and a line centred by
     * spaces moved to {@link #MAX_INDENT} (a phone would wrap it and leave its end at the left).
     */
    private static String narrow(String line) {
        if (isRule(line)) {
            String rule = line.trim();
            return rule.length() > MAX_RULE ? rule.substring(0, MAX_RULE) : line;
        }
        int indent = indent(line);
        return indent > MAX_INDENT ? line.substring(indent - MAX_INDENT) : line;
    }

    /** See {@link #narrow}. */
    static final int MAX_RULE = 32, MAX_INDENT = 4;

    private static boolean blank(String line) {
        return line.trim().isEmpty();
    }

    /** A heading's underline or a separator: only '=', '-', '*' or '_'. */
    private static boolean isRule(String line) {
        String trimmed = line.trim();
        if (trimmed.length() < 3) return false;
        for (int i = 0; i < trimmed.length(); i++) {
            char c = trimmed.charAt(i);
            if (c != '=' && c != '-' && c != '*' && c != '_') return false;
        }
        return true;
    }

    private static boolean isListItem(String line) {
        String trimmed = line.trim();
        return trimmed.startsWith("- ") || trimmed.startsWith("* ");
    }

    private static String firstWord(String line) {
        String trimmed = line.trim();
        int space = trimmed.indexOf(' ');
        return space > 0 ? trimmed.substring(0, space) : trimmed;
    }

    private static int indent(String line) {
        int n = 0;
        while (n < line.length() && line.charAt(n) == ' ') n++;
        return n;
    }

    private static String trimEnd(String line) {
        int end = line.length();
        while (end > 0 && Character.isWhitespace(line.charAt(end - 1))) end--;
        return line.substring(0, end);
    }
}
