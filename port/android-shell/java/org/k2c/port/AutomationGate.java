// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

package org.k2c.port;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;

/**
 * The check behind the test-only actions: the system property debug.k2c.automation holds
 * "&lt;port&gt;:sha256=&lt;64 hex digits&gt;", the SHA-256 of a token only the tester's computer knows.
 * Every app on the device can read that property, so it never holds the token itself, and an
 * action is honoured only when the caller presents the token. The game's own automation channel
 * (port/mod/K2C.Mod/Automation/Gate.cs) reads the same value the same way.
 */
final class AutomationGate {
    static final String HASH_PREFIX = "sha256=";

    private AutomationGate() {
    }

    /** True when {@code token} is the one whose SHA-256 {@code propertyValue} holds. */
    static boolean accepts(String propertyValue, String token) {
        if (propertyValue == null || token == null || token.isEmpty() || token.length() > 256) return false;
        String value = propertyValue.trim();
        int colon = value.indexOf(':');
        if (colon <= 0 || !value.startsWith(HASH_PREFIX, colon + 1)) return false;
        for (int i = 0; i < colon; i++) {
            if (value.charAt(i) < '0' || value.charAt(i) > '9') return false;
        }
        byte[] expected = fromHex(value.substring(colon + 1 + HASH_PREFIX.length()));
        if (expected == null || expected.length != 32) return false;
        try {
            byte[] given = MessageDigest.getInstance("SHA-256").digest(token.getBytes(StandardCharsets.UTF_8));
            return MessageDigest.isEqual(expected, given);
        } catch (NoSuchAlgorithmException impossible) {
            return false;
        }
    }

    private static byte[] fromHex(String text) {
        if (text.length() % 2 != 0) return null;
        byte[] bytes = new byte[text.length() / 2];
        for (int i = 0; i < bytes.length; i++) {
            int high = Character.digit(text.charAt(2 * i), 16);
            int low = Character.digit(text.charAt(2 * i + 1), 16);
            if (high < 0 || low < 0 || text.charAt(2 * i) > 'f' || text.charAt(2 * i + 1) > 'f') return null;
            bytes[i] = (byte) (high << 4 | low);
        }
        return bytes;
    }
}
