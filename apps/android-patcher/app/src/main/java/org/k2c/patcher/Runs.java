// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;

import java.io.File;
import java.util.List;
import java.util.Map;

/**
 * Where a run keeps its files, and the one state object the service and the screen share.
 *
 * <pre>
 *     files/run/state.json     the run's state (RunState), rewritten as the run goes on
 *     files/run/work/          scratch space of the tools; removed on cancel and on a new run
 *     files/run/logs/          one log per stage
 *     files/out/               results as the build leaves them: k2c-port.apk, game.k2cweb (the browser
 *                              file), k2c-port.json (the build's report, which stays); the APK and the
 *                              browser file then go to Download/K2C_Patcher (Shared)
 * </pre>
 */
final class Runs {
    static final String APK_NAME = "k2c-port.apk";
    static final String BUNDLE_NAME = "game.k2cweb";

    /** The state of the run the service is working on; null when no service runs in this process. */
    private static volatile RunState live;

    private Runs() {
    }

    static File runDir(Context context) {
        return new File(context.getFilesDir(), "run");
    }

    static File stateFile(Context context) {
        return new File(runDir(context), "state.json");
    }

    static File logDir(Context context) {
        return new File(runDir(context), "logs");
    }

    static File outDir(Context context) {
        return new File(context.getFilesDir(), "out");
    }

    /** The APK as the build leaves it, in private storage, before it is put into the public folder (Shared). */
    static File builtApk(Context context) {
        return new File(outDir(context), APK_NAME);
    }

    static File builtBundle(Context context) {
        return new File(outDir(context), BUNDLE_NAME);
    }

    /** The built APK: still in private storage (not moved yet, or the public folder cannot be used), else in the public folder. */
    static File apk(Context context) {
        File mine = builtApk(context);
        if (mine.isFile()) {
            return mine;
        }
        File shared = Shared.apk(context);
        return shared == null ? mine : shared;
    }

    static File bundle(Context context) {
        File mine = builtBundle(context);
        if (mine.isFile()) {
            return mine;
        }
        File shared = Shared.bundle(context);
        return shared == null ? mine : shared;
    }

    /** The results of the last build, wherever they are (a new build and Delete remove them). */
    static void deleteResults(Context context) {
        delete(outDir(context));
        Shared.deleteResults(context);
    }

    static void setLive(RunState state) {
        live = state;
    }

    static RunState live() {
        return live;
    }

    /** The run as it is now: the service's state if it works in this process, else what is on disk, else an idle one. */
    static RunState current(Context context) {
        RunState running = live;
        if (running != null) {
            return running.copy();
        }
        RunState stored = RunState.load(stateFile(context));
        return stored == null ? new RunState() : stored;
    }

    /** A fresh state for a new run: every stage of the target pending. */
    static RunState fresh(Map<String, StageDef> defs, String target) {
        RunState state = new RunState();
        state.target = target;
        List<StageDef> stages = StageDef.forTarget(defs, target);
        for (StageDef def : stages) {
            state.stages.put(def.id, new RunState.Stage());
        }
        return state;
    }

    /**
     * Remove a folder and everything in it. A symbolic link is removed and never followed: the
     * work folder of a build holds links to Unity's sources and to the compiler's headers, which
     * are kept for the next build. (Following them emptied both after every finished build.)
     */
    static void delete(File file) {
        if (!java.nio.file.Files.isSymbolicLink(file.toPath())) {
            File[] children = file.listFiles();
            if (children != null) {
                for (File child : children) {
                    delete(child);
                }
            }
        }
        file.delete();
    }
}
