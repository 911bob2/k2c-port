// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.PrintStream;
import java.nio.charset.StandardCharsets;

/**
 * Desktop test driver for {@link NoticeText} (tests/integration/test_notice_text_java.py): reads
 * a text from standard input and writes it reflowed, as UTF-8.
 */
public final class NoticeTextCheck {
    public static void main(String[] args) throws Exception {
        InputStream in = System.in;
        ByteArrayOutputStream bytes = new ByteArrayOutputStream();
        byte[] buffer = new byte[16384];
        for (int n; (n = in.read(buffer)) > 0; ) bytes.write(buffer, 0, n);
        PrintStream out = new PrintStream(System.out, true, "UTF-8");
        out.print(NoticeText.reflow(new String(bytes.toByteArray(), StandardCharsets.UTF_8)));
        out.flush();
    }
}
