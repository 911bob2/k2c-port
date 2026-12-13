// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;

import org.json.JSONException;

import java.io.File;
import java.io.IOException;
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
 *
 * <p>Which copy a build may use is decided against the pin ({@link #pin}, {@code depot.json}) by
 * {@link CopyCheck}: a copy that passed the check is preferred wherever it is, so an old copy in
 * one place never hides a good one in another.
 */
final class LocalDepot {
    /** Inside the depot: the file that only a complete macOS copy of the game has. */
    static final String MARKER = SteamSignIn.MARKER;
    /** The test build's switch: another list of expected files (a file the app can read), or "fake-steam". */
    static final String LIST_SWITCH = "depot_list";
    static final String FAKE_STEAM_LIST = "fake-steam";

    private static CopyCheck.Pin assetPin;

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

    /** Every folder that holds a game copy (its marker file), in the order of {@link #places}. */
    static List<File> copies(Context context) {
        List<File> out = new ArrayList<>();
        for (File place : places(context)) {
            if (new File(place, MARKER).isFile()) {
                out.add(place);
            }
        }
        return out;
    }

    /**
     * The depot folder a build uses, or null: one that passed the check, else one the player chose
     * to use anyway, else the first copy found (the source stage checks it). Cheap: no hashing.
     */
    static File find(Context context) {
        return CopyCheck.choose(copies(context), pin(context));
    }

    /**
     * The copy the build must be made from: {@code depot.json} of the app. The test build can be
     * given another list (switch {@code depot_list}: a file the app can read, or {@code fake-steam}
     * for the made-up Steam's depot). Null only if the app carries no list.
     */
    static CopyCheck.Pin pin(Context context) {
        if (CopyCheck.spareRecords == null) {
            CopyCheck.spareRecords = new File(context.getFilesDir(), "copy-checks");
        }
        if (Tools.debuggable(context)) {
            String other = context.getSharedPreferences("switches", Context.MODE_PRIVATE).getString(LIST_SWITCH, "");
            if (FAKE_STEAM_LIST.equals(other)) {
                try {
                    return CopyCheck.Pin.parse(FakeSteamBackend.depotList(BuildConfig.GAME_VERSION));
                } catch (JSONException impossible) {
                    return null;
                }
            }
            if (other != null && !other.isEmpty()) {
                try {
                    return CopyCheck.Pin.parse(DebugTool.readText(new File(other)));
                } catch (IOException | JSONException unreadable) {
                    return null;
                }
            }
        }
        synchronized (LocalDepot.class) {
            if (assetPin == null) {
                try {
                    assetPin = CopyCheck.Pin.parse(StageDef.readAsset(context, "depot.json"));
                } catch (IOException | JSONException absent) {
                    return null;
                }
            }
            return assetPin;
        }
    }

    /**
     * The game copy comes from Steam in this run: the player chose Steam and is signed in. On that
     * route a copy that does not pass is brought to the pinned version by downloading over it, and
     * the player's "use anyway" does not count.
     */
    static boolean steamRoute(Context context, String source) {
        return "steam".equals(source) && RealSteamSource.get(context).signedIn();
    }

    /** The state of the copy a build would use, for the stage plan and the screens ({@link CopyCheck#status}). */
    static String status(Context context, String source) {
        return CopyCheck.status(find(context), pin(context), !steamRoute(context, source));
    }

    /** The copy may be built from: it passed the check, or (not on the Steam route) the player chose to use it anyway. */
    static boolean accepted(Context context, String source) {
        return CopyCheck.accepted(find(context), pin(context), steamRoute(context, source));
    }

    /** The build uses a copy that did not pass the check, by the player's word ({@code "use_anyway"} of the build's settings). */
    static boolean usedAnyway(Context context) {
        File copy = find(context);
        CopyCheck.Pin pin = pin(context);
        return copy != null && !CopyCheck.recorded(copy, pin) && CopyCheck.anyway(copy, pin);
    }

    /** Where to put a depot, for the message to the player. */
    static String whereToPut(Context context) {
        return places(context)[0].getPath();
    }
}
