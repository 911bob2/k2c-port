// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import android.content.Context;
import android.os.Environment;

import java.io.File;

/** Where the game keeps its saves on the device (Unity's persistent data path). */
final class SaveFolders {
    private SaveFolders() {
    }

    /**
     * Unity's persistent data path: the app's external files folder when storage is mounted,
     * else its internal one. A folder that already holds saves wins, so saves written while the
     * external storage was absent (or present) are found again.
     */
    static File dataRoot(Context context) {
        File external = Environment.MEDIA_MOUNTED.equals(Environment.getExternalStorageState())
                ? context.getExternalFilesDir(null) : null;
        File internal = context.getFilesDir();
        if (external != null && new File(external, SaveArchive.FOLDER).isDirectory()) return external;
        if (new File(internal, SaveArchive.FOLDER).isDirectory()) return internal;
        return external != null ? external : internal;
    }

    /** The game's save folder ("Release") under {@link #dataRoot}. */
    static File releaseDir(Context context) {
        return new File(dataRoot(context), SaveArchive.FOLDER);
    }
}
