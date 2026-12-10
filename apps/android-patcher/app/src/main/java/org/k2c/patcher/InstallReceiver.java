// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.app.PendingIntent;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageInstaller;
import android.os.Build;

import java.io.File;
import java.io.FileInputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;

/**
 * Hands a built APK to Android's installer and receives its answer. Android asks the player to
 * confirm (and, the first time, to allow this app to install apps); the answer arrives here.
 */
public final class InstallReceiver extends BroadcastReceiver {
    static final String ACTION = "org.k2c.patcher.action.INSTALL_STATUS";
    static final String PREFS = "install";
    static final String KEY_MESSAGE = "message";

    /** Told how much of the APK has been handed over, 0 to 1. */
    interface Progress {
        void at(double share);
    }

    /**
     * Copy {@code apk} into an install session and commit it. Blocks while copying (a few
     * gigabytes for the real game): call it off the main thread.
     */
    static void install(Context context, File apk, Progress progress) throws IOException {
        PackageInstaller installer = context.getPackageManager().getPackageInstaller();
        PackageInstaller.SessionParams params = new PackageInstaller.SessionParams(PackageInstaller.SessionParams.MODE_FULL_INSTALL);
        long size = apk.length();
        params.setSize(size);
        int id = installer.createSession(params);
        PackageInstaller.Session session = installer.openSession(id);
        try {
            try (InputStream in = new FileInputStream(apk); OutputStream out = session.openWrite("base.apk", 0, size)) {
                byte[] buffer = new byte[1 << 20];
                long written = 0;
                int count;
                while ((count = in.read(buffer)) > 0) {
                    out.write(buffer, 0, count);
                    written += count;
                    if (progress != null && size > 0) {
                        progress.at((double) written / (double) size);
                    }
                }
                session.fsync(out);
            }
            Intent answer = new Intent(context, InstallReceiver.class).setAction(ACTION);
            int flags = PendingIntent.FLAG_UPDATE_CURRENT | (Build.VERSION.SDK_INT >= 31 ? PendingIntent.FLAG_MUTABLE : 0);
            session.commit(PendingIntent.getBroadcast(context, id, answer, flags).getIntentSender());
        } catch (IOException | RuntimeException failed) {
            session.abandon();
            throw failed instanceof IOException ? (IOException) failed : new IOException(failed);
        } finally {
            session.close();
        }
    }

    static String lastMessage(Context context) {
        return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).getString(KEY_MESSAGE, "");
    }

    static void setMessage(Context context, String message) {
        context.getSharedPreferences(PREFS, Context.MODE_PRIVATE).edit().putString(KEY_MESSAGE, message).apply();
    }

    @Override
    public void onReceive(Context context, Intent intent) {
        int status = intent.getIntExtra(PackageInstaller.EXTRA_STATUS, PackageInstaller.STATUS_FAILURE);
        if (status == PackageInstaller.STATUS_PENDING_USER_ACTION) {
            Intent confirm = intent.getParcelableExtra(Intent.EXTRA_INTENT);
            if (confirm != null) {
                context.startActivity(confirm.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK));
            }
            setMessage(context, "Android is asking you to confirm the installation.");
        } else if (status == PackageInstaller.STATUS_SUCCESS) {
            setMessage(context, "The game is installed.");
        } else {
            String detail = intent.getStringExtra(PackageInstaller.EXTRA_STATUS_MESSAGE);
            setMessage(context, "Android did not install the APK (" + (detail == null ? "status " + status : detail) + ").");
        }
    }
}
