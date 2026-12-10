// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.nio.charset.StandardCharsets;

/**
 * Desktop test driver for {@link AutomationGate} (tests/integration/test_automation_gate_java.py).
 * Reads cases from standard input, one per line: the property value, a tab, the token. Either
 * may be the word "(null)". Prints "ACCEPTED" or "REFUSED" per line.
 */
public final class AutomationGateCheck {
    public static void main(String[] args) throws Exception {
        BufferedReader in = new BufferedReader(new InputStreamReader(System.in, StandardCharsets.UTF_8));
        String line;
        while ((line = in.readLine()) != null) {
            int tab = line.indexOf('\t');
            if (tab < 0) continue;
            String value = line.substring(0, tab);
            String token = line.substring(tab + 1);
            boolean accepted = AutomationGate.accepts("(null)".equals(value) ? null : value,
                    "(null)".equals(token) ? null : token);
            System.out.println(accepted ? "ACCEPTED" : "REFUSED");
        }
    }
}
