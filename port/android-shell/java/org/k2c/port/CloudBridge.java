// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import android.content.Context;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.util.Log;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.ThreadFactory;

/**
 * The Java side of optional cloud saves (docs/port/cloud-saves.md), for the app's own screens
 * and for the game's mod (called from C# through Unity's JNI bridge, strings in and out).
 *
 * Linking happens on the saves screen ({@link SavesActivity}): the player types the server and a
 * link code from the site's account page, and {@link CloudLink} redeems it over HTTPS for a token
 * that reaches the account's saves and nothing else; the token is kept sealed with a Keystore
 * key ({@link TokenStore}). The mod only reports that the game has saved (and the relay address
 * in effect, which the saves screen offers as the server); the relay connection never carries
 * the token. Network work runs on one background thread; nothing here blocks the game's thread.
 * A device that was never linked makes no account request at all.
 *
 * Log lines (tag K2CCloud) never carry the token or a link code.
 */
public final class CloudBridge {
    static final String TAG = "K2CCloud";
    /** The relay address the game used last, as the saves screen's suggestion for the server. */
    private static final String RELAY_HINT = "relay.txt";

    private static Context app;
    private static final ExecutorService WORKER = Executors.newSingleThreadExecutor(new ThreadFactory() {
        @Override
        public Thread newThread(Runnable work) {
            Thread thread = new Thread(work, "k2c-cloud");
            thread.setDaemon(true);
            return thread;
        }
    });

    private CloudBridge() {
    }

    /** Called by the activities before anything else. */
    public static synchronized void attach(Context context) {
        if (app == null) app = context.getApplicationContext();
    }

    private static Context context() {
        if (app == null) {
            // The mod may ask before an activity attached: Unity's current activity.
            try {
                Object activity = Class.forName("com.unity3d.player.UnityPlayer").getField("currentActivity").get(null);
                if (activity instanceof Context) attach((Context) activity);
            } catch (ReflectiveOperationException | RuntimeException unavailable) {
                // stays null
            }
        }
        return app;
    }

    // -- where things are --------------------------------------------------------------------

    static File cloudDir(Context context) {
        return new File(context.getNoBackupFilesDir(), "cloud");
    }

    static TokenStore tokens(Context context) {
        return new TokenStore(cloudDir(context), new KeystoreSealer());
    }

    static CloudSync sync(Context context) {
        String game = metaData(context, "org.k2c.game-version");
        if (game.startsWith("v")) game = game.substring(1);
        File release = SaveFolders.releaseDir(context);
        CloudSync sync = new CloudSync(cloudDir(context), tokens(context),
                new CloudSync.Folder(release, context.getCacheDir(), game, versionName(context)));
        sync.userAgent = "K2C-Port/" + versionName(context) + " (Android " + Build.VERSION.RELEASE + ")";
        sync.localStamp = new File(release, SaveArchive.GLOBAL_NAME);
        return sync;
    }

    static boolean linked(Context context) {
        return tokens(context).info() != null;
    }

    /** The phone's model as the device's name on the site's account page. */
    static String deviceName() {
        String model = Build.MODEL != null ? Build.MODEL : "";
        String maker = Build.MANUFACTURER != null ? Build.MANUFACTURER : "";
        if (!maker.isEmpty() && !model.toLowerCase(java.util.Locale.ROOT).startsWith(maker.toLowerCase(java.util.Locale.ROOT))) {
            model = maker.substring(0, 1).toUpperCase(java.util.Locale.ROOT) + maker.substring(1) + " " + model;
        }
        return cleanName(model);
    }

    /** Printable characters only, spaces collapsed, at most 64; "Android phone" when nothing is left. */
    static String cleanName(String raw) {
        StringBuilder out = new StringBuilder();
        boolean space = false;
        for (int i = 0; raw != null && i < raw.length() && out.length() < 64; i++) {
            char c = raw.charAt(i);
            if (Character.isWhitespace(c)) {
                space = out.length() > 0;
                continue;
            }
            if (Character.isISOControl(c) || Character.getType(c) == Character.FORMAT) continue;
            if (space && out.length() < 63) out.append(' ');
            space = false;
            out.append(c);
        }
        return out.length() > 0 ? out.toString() : "Android phone";
    }

    /** The relay address the game reported last, or "" (never sent anywhere; a suggestion only). */
    static String relayHint(Context context) {
        try {
            File file = new File(cloudDir(context), RELAY_HINT);
            if (!file.isFile() || file.length() > 512) return "";
            return new String(Files.readAllBytes(file.toPath()), StandardCharsets.UTF_8).trim();
        } catch (IOException | RuntimeException unreadable) {
            return "";
        }
    }

    private static void rememberRelay(Context context, String relayUrl) {
        String url = relayUrl == null ? "" : relayUrl.trim();
        if (url.isEmpty() || url.length() > 512 || url.equals(relayHint(context))) return;
        File dir = cloudDir(context);
        if (!dir.isDirectory() && !dir.mkdirs()) return;
        try (FileOutputStream out = new FileOutputStream(new File(dir, RELAY_HINT))) {
            out.write(url.getBytes(StandardCharsets.UTF_8));
        } catch (IOException ignored) {
            // only a suggestion
        }
    }

    // -- called by the mod -------------------------------------------------------------------

    /**
     * The game has written its saves (it does when leaving the foreground): upload them if they
     * changed and the device is linked. {@code relayUrl} is the relay address in effect, kept as
     * the saves screen's suggestion for the server; it is not contacted here.
     */
    public static void gameSaved(final String relayUrl) {
        final Context context = context();
        if (context == null) return;
        WORKER.execute(new Runnable() {
            @Override
            public void run() {
                rememberRelay(context, relayUrl);
                if (!linked(context)) return;
                CloudSync.Outcome outcome = sync(context).uploadIfChanged();
                Log.i(TAG, "upload after the game saved: " + outcome.result + revisions(outcome));
            }
        });
    }

    /** The relay address in effect when the game started (the saves screen's suggestion). */
    public static void gameRelay(final String relayUrl) {
        final Context context = context();
        if (context == null) return;
        WORKER.execute(new Runnable() {
            @Override
            public void run() {
                rememberRelay(context, relayUrl);
            }
        });
    }

    static String revisions(CloudSync.Outcome outcome) {
        return " (cloud " + (outcome.cloud != null ? "r" + outcome.cloud : "none") + ", base "
                + (outcome.base != null ? "r" + outcome.base : "none") + ")";
    }

    // -- package metadata --------------------------------------------------------------------

    static String versionName(Context context) {
        try {
            String name = context.getPackageManager().getPackageInfo(context.getPackageName(), 0).versionName;
            return name != null ? name : "";
        } catch (PackageManager.NameNotFoundException impossible) {
            return "";
        }
    }

    static String metaData(Context context, String key) {
        try {
            Bundle data = context.getPackageManager()
                    .getApplicationInfo(context.getPackageName(), PackageManager.GET_META_DATA).metaData;
            Object value = data != null ? data.get(key) : null;
            return value != null ? value.toString() : "";
        } catch (PackageManager.NameNotFoundException impossible) {
            return "";
        }
    }
}
