// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.zip.GZIPInputStream;

/**
 * The summary sent with an upload (docs/services/accounts.md, the K2C-Save-Summary header), read from the game's
 * own global save: one row per kingdom with what the save file itself says.
 *
 * <ul>
 *   <li>campaigns: {@code campaigns[i]} of the global save, slot = i, kind "campaign", day =
 *       the day the game shows (its {@code totalGameDays} + 1: the days passed are stored, the
 *       game counts from day 1), island = its {@code currentLand} (the island the monarch is
 *       on, counted from 0), cheated = the debug console's mark in its {@code shownOracleHints}
 *       (docs/port/saves.md);</li>
 *   <li>challenges: {@code challenges[i]}, slot = its {@code challengeId} (0 to 999), kind
 *       "challenge", day and the mark as for campaigns.</li>
 * </ul>
 *
 * Kingdoms never played (no {@code playTimeDays} and no day passed: the game pads its campaign
 * list with empty slots) are left out. No title:
 * the save has no name for a kingdom. A value the API would refuse is left out rather than
 * sent. Returns null when the global save cannot be read; the upload then goes without one.
 */
final class SaveSummary {
    static final String CHEAT_MARK = "k2c.cheated";
    static final int MAX_ENTRIES = 32;
    static final int MAX_JSON_BYTES = 4096;
    /** A real global save unpacks to well under a megabyte; larger ones are not parsed for a summary. */
    static final int MAX_PARSE_BYTES = 8 * 1024 * 1024;

    private SaveSummary() {
    }

    /** The header value (unpadded base64url of the JSON), or null. */
    static String header(Map<String, byte[]> files) {
        String json = json(files);
        return json == null ? null : base64Url(json.getBytes(StandardCharsets.UTF_8));
    }

    /** The summary JSON, or null when the global save cannot be read. */
    static String json(Map<String, byte[]> files) {
        byte[] raw = files.get(SaveArchive.GLOBAL_NAME);
        if (raw == null) return null;
        Object parsed;
        try {
            parsed = MiniJson.parse(new String(unpack(raw), StandardCharsets.UTF_8));
        } catch (IOException | RuntimeException | OutOfMemoryError unreadable) {
            return null;
        }
        if (!(parsed instanceof Map)) return null;
        Map<?, ?> save = (Map<?, ?>) parsed;
        List<String> rows = new ArrayList<>();
        Object campaigns = save.get("campaigns");
        if (campaigns instanceof List) {
            List<?> list = (List<?>) campaigns;
            for (int slot = 0; slot < list.size() && slot <= 999; slot++) {
                String row = row(list.get(slot), slot, "campaign");
                if (row != null) rows.add(row);
            }
        }
        Object challenges = save.get("challenges");
        if (challenges instanceof List) {
            for (Object challenge : (List<?>) challenges) {
                if (!(challenge instanceof Map)) continue;
                Object id = ((Map<?, ?>) challenge).get("challengeId");
                if (!(id instanceof Long) || (Long) id < 0 || (Long) id > 999) continue;
                String row = row(challenge, (int) (long) (Long) id, "challenge");
                if (row != null) rows.add(row);
            }
        }
        while (true) {
            StringBuilder out = new StringBuilder("{\"kingdoms\": [");
            for (int i = 0; i < rows.size() && i < MAX_ENTRIES; i++) out.append(i == 0 ? "" : ", ").append(rows.get(i));
            String json = out.append("]}").toString();
            if (json.getBytes(StandardCharsets.UTF_8).length <= MAX_JSON_BYTES || rows.isEmpty()) return json;
            rows.remove(rows.size() - 1);
        }
    }

    private static String row(Object entry, int slot, String kind) {
        if (!(entry instanceof Map)) return null;
        Map<?, ?> kingdom = (Map<?, ?>) entry;
        Object passed = kingdom.get("totalGameDays");
        if (!(passed instanceof Long) || (Long) passed < 0) return null;
        Object played = kingdom.get("playTimeDays");
        boolean wasPlayed = (Long) passed > 0 || (played instanceof Number && ((Number) played).doubleValue() > 0);
        if (!wasPlayed) return null;
        long days = (Long) passed;
        StringBuilder row = new StringBuilder("{\"slot\": ").append(slot).append(", \"kind\": \"").append(kind).append('"');
        // Compared before the one is added: the largest long plus one is negative, would pass a
        // check made afterwards, and the server refuses a summary with such a day.
        if (days <= 999999L) row.append(", \"day\": ").append(days + 1);
        Object island = kingdom.get("currentLand");
        if ("campaign".equals(kind) && island instanceof Long && (Long) island >= 0 && (Long) island <= 99) {
            row.append(", \"island\": ").append(island);
        }
        Object hints = kingdom.get("shownOracleHints");
        boolean cheated = hints instanceof List && ((List<?>) hints).contains(CHEAT_MARK);
        return row.append(", \"cheated\": ").append(cheated).append('}').toString();
    }

    private static byte[] unpack(byte[] raw) throws IOException {
        boolean compressed = raw.length > 2 && (raw[0] & 0xff) == 0x1f && (raw[1] & 0xff) == 0x8b;
        if (!compressed) {
            if (raw.length > MAX_PARSE_BYTES) throw new IOException("too large");
            return raw;
        }
        try (InputStream in = new GZIPInputStream(new ByteArrayInputStream(raw), 65536)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[65536];
            int count;
            while ((count = in.read(buffer)) > 0) {
                out.write(buffer, 0, count);
                if (out.size() > MAX_PARSE_BYTES) throw new IOException("too large");
            }
            return out.toByteArray();
        }
    }

    private static final char[] ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-_".toCharArray();

    /** Unpadded base64url (RFC 4648, section 5); java.util.Base64 is missing below API 26. */
    static String base64Url(byte[] data) {
        StringBuilder out = new StringBuilder((data.length * 4 + 2) / 3);
        int i = 0;
        for (; i + 2 < data.length; i += 3) {
            int n = (data[i] & 0xff) << 16 | (data[i + 1] & 0xff) << 8 | (data[i + 2] & 0xff);
            out.append(ALPHABET[n >> 18 & 63]).append(ALPHABET[n >> 12 & 63]).append(ALPHABET[n >> 6 & 63]).append(ALPHABET[n & 63]);
        }
        int left = data.length - i;
        if (left == 1) {
            int n = (data[i] & 0xff) << 16;
            out.append(ALPHABET[n >> 18 & 63]).append(ALPHABET[n >> 12 & 63]);
        } else if (left == 2) {
            int n = (data[i] & 0xff) << 16 | (data[i + 1] & 0xff) << 8;
            out.append(ALPHABET[n >> 18 & 63]).append(ALPHABET[n >> 12 & 63]).append(ALPHABET[n >> 6 & 63]);
        }
        return out.toString();
    }
}
