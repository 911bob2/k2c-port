// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import android.app.Activity;
import android.graphics.Typeface;
import android.os.Bundle;
import android.util.TypedValue;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;

/**
 * The "Licences" screen, opened from the saves screen: the port's licence, where its source is,
 * and the licences of the third-party software in the app, as the build wrote them. First
 * NOTICES.txt (k2c/notices.py, from apps/site/design/licences.json), then, in a build that carries the
 * direct path's library, the licence texts of what it links in (k2c/rtc.py, notices()).
 */
public class LicencesActivity extends Activity {
    /** The assets the build writes (k2c/notices.py ASSET and k2c/rtc.py NOTICES_ASSET, without "assets/"). */
    static final String NOTICES = "licenses/NOTICES.txt";
    static final String LIBRARY_NOTICES = "licenses/libk2c_rtc-NOTICES.txt";

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        int pad = Math.round(TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, 16,
                getResources().getDisplayMetrics()));
        TextView text = new TextView(this);
        text.setPadding(pad, pad, pad, pad);
        text.setTypeface(Typeface.MONOSPACE);
        text.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        text.setTextIsSelectable(true);
        String notices = read(NOTICES);
        if (notices == null) {
            notices = "This build carries no licence notices (" + NOTICES + " is missing).\n\n"
                    + "The port is free software under the GNU Affero General Public License, version 3 or later. "
                    + "Ask the person who gave you this app for its source code.\n";
        }
        String library = read(LIBRARY_NOTICES);
        // The build wraps the notices at 78 letters, wider than a phone shows in this font:
        // the paragraphs are joined again and the screen wraps them to its own width.
        text.setText(NoticeText.reflow(library == null ? notices : notices + "\n\n" + library));
        ScrollView scroll = new ScrollView(this);
        scroll.addView(text);
        SystemBars.pad(scroll);
        setContentView(scroll);
    }

    /** An asset as text, or null when the build did not write it. */
    private String read(String name) {
        try (InputStream in = getAssets().open(name)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[16384];
            for (int n; (n = in.read(buffer)) > 0; ) out.write(buffer, 0, n);
            return out.toString("UTF-8");
        } catch (IOException missing) {
            return null;
        }
    }
}
