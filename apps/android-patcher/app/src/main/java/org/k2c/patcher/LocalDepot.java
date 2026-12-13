// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;

import java.io.File;
import java.util.ArrayList;
import java.util.List;

/**
 * A copy of the game that is already on the device: the macOS depot as Steam lays it out,
 * downloaded or brought by the player, or put there by a test (adb).
 *
 * <p>Looked for in {@code Download/K2C_Patcher/game} (Shared), then in
 * {@code Android/data/org.k2c.patcher/files/depot} on shared storage (where the tests put one with
 * adb) and {@code files/depot} in the app's private storage (where the copy is kept when the public
 * folder cannot be used).
 */
final class LocalDepot {
    /** Inside the depot: the file that only a complete macOS copy of the game has. */
    static final String MARKER = SteamSignIn.MARKER;

    private LocalDepot() {
    }

    /** The folders a depot may be in, the one the player is told about first. */
    static File[] places(Context context) {
        List<File> places = new ArrayList<>();
        places.add(Shared.game(context));
        File shared = context.getExternalFilesDir(null);
        if (shared != null) {
            places.add(new File(shared, "depot"));
        }
        File inside = Shared.privateGame(context);
        if (!places.contains(inside)) {
            places.add(inside);
        }
        return places.toArray(new File[0]);
    }

    /** The depot folder that holds a game copy, or null. */
    static File find(Context context) {
        for (File place : places(context)) {
            if (new File(place, MARKER).isFile()) {
                return place;
            }
        }
        return null;
    }

    /** Where to put a depot, for the message to the player. */
    static String whereToPut(Context context) {
        return places(context)[0].getPath();
    }
}
