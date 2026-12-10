// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;

import java.io.File;

/**
 * A patch bundle newer than the one the tool archive carries, unpacked in {@code files/patch/current}
 * after its signature and every file in it were checked (PatchBundle.kt). It holds the same two
 * things the tool archive holds for a patch: the {@code parts} folder the build's stages read and
 * the {@code k2c} package of the build's Python. When it is there, a build uses it instead.
 */
final class PatchOverlay {
    private PatchOverlay() {
    }

    static File root(Context context) {
        return new File(context.getFilesDir(), "patch");
    }

    static File dir(Context context) {
        return new File(root(context), "current");
    }

    /** Whether an unpacked, checked bundle is in place (its manifest is written last). */
    static boolean active(Context context) {
        File dir = dir(context);
        return new File(dir, "patch.json").isFile() && new File(dir, "parts").isDirectory()
                && new File(dir, "k2c/phonebuild.py").isFile();
    }

    /** The parts folder a build reads: the overlay's, else the tool archive's. */
    static File parts(Context context) {
        return active(context) ? new File(dir(context), "parts") : new File(Tools.dir(context), "parts");
    }
}
