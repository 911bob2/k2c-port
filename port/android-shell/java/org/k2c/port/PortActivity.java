// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import android.os.Bundle;

import com.unity3d.player.UnityPlayerActivity;

/**
 * The game's activity. It is Unity's stock player activity (compiled at build time from the
 * user's own Unity install); this subclass exists so the port has one place of its own on the
 * Java side for things the stock activity does not do. The launcher entry is
 * {@link StartActivity}, which brings the saves in step with the cloud first on a linked device.
 */
public class PortActivity extends UnityPlayerActivity {
    /** True while the game runs in this process: its saves must not be replaced now. */
    static volatile boolean running;

    @Override
    protected void onCreate(Bundle state) {
        running = true;
        CloudBridge.attach(this);
        super.onCreate(state);
    }

    @Override
    protected void onDestroy() {
        running = false;
        super.onDestroy();
    }
}
