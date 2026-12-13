// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;
import android.os.SystemClock;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStreamReader;
import java.io.OutputStreamWriter;
import java.io.Writer;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * Runs the stages of a build, one after the other, each as a child process started from the
 * app's native library directory (the only place Android lets an app run programs from).
 *
 * <p>A tool reports on its standard output, one line each:
 * <pre>
 *     {@literal @}pid &lt;n&gt;                         printed by the launcher (libk2crun.so)
 *     {@literal @}progress &lt;done&gt; &lt;total&gt; &lt;text&gt;   total 0: one long step without counts
 * </pre>
 * Every other line goes to the stage's log file. Exit code 0 is success.
 *
 * <p>The state is saved after every stage, and during a stage every {@link #SAVE_EVERY_ITEMS}
 * items or {@link #SAVE_EVERY_MS}, so a killed process loses little: stages that were done stay
 * done, and a resumable stage is started again with {@code K2C_RESUME_DONE} set to what it had
 * reached.
 */
final class Pipeline {
    static final int SAVE_EVERY_ITEMS = 25;
    /** In the results folder: whether the last build was made from a copy that did not pass the check ({@code use_anyway}). */
    static final String COPY_NOTE = "k2c-copy.json";
    static final long SAVE_EVERY_MS = 5000;
    static final String LAUNCHER = "libk2crun.so";
    /** The game folder holds files of an earlier install that this one cannot read (Shared.hidden). */
    static final String HIDDEN = "This app cannot read the game files in Download/K2C_Patcher: an earlier install made them. "
            + "Allow all files access, or download them again.";

    /** Told whenever something the screen or the notification shows has changed. */
    interface Listener {
        void changed();
    }

    private final Context context;
    private final RunState state;
    private final LinkedHashMap<String, StageDef> defs;
    private final Listener listener;
    private final File runDir;
    private final File workDir;
    private final File outDir;
    private final File logDir;
    private volatile boolean cancelled;
    private volatile Process child;
    /** Why the stage that is running failed, in words for the screen; null when only its log knows. */
    private volatile String reason;

    Pipeline(Context context, RunState state, LinkedHashMap<String, StageDef> defs, Listener listener) {
        this.context = context.getApplicationContext();
        this.state = state;
        this.defs = defs;
        this.listener = listener;
        runDir = Runs.runDir(context);
        workDir = new File(runDir, "work");
        outDir = Runs.outDir(context);
        logDir = Runs.logDir(context);
    }

    /** Stop the running tool; {@link #run()} then returns with the run marked cancelled. */
    void cancel() {
        cancelled = true;
        Process running = child;
        if (running != null) {
            running.destroy();
        }
        killLeftover(state.childPid);
    }

    /** Run every stage that is not done yet. Returns when the run is done, failed or cancelled. */
    void run() {
        int leftover;
        synchronized (state) {
            leftover = state.childPid;
            state.childPid = 0;
            state.status = RunState.RUNNING;
            state.error = "";
            state.segmentStart = SystemClock.elapsedRealtime();
            state.activeBase = state.activeMs;
        }
        killLeftover(leftover);
        for (File dir : new File[] {workDir, outDir, logDir}) {
            if (!dir.isDirectory() && !dir.mkdirs()) {
                fail("", "The patcher cannot create " + dir + ".");
                return;
            }
        }
        save();
        // A run of both targets makes two things: a stage that fails stops only what is built on
        // it, and the other half goes on (in either order), so a finished APK is not held back by
        // the browser half, or the other way round.
        boolean both = "both".equals(state.target);
        java.util.Set<String> blocked = new java.util.HashSet<>();
        String firstFailure = null;
        for (StageDef def : StageDef.forTarget(defs, state.target)) {
            RunState.Stage stage;
            synchronized (state) {
                stage = state.stages.get(def.id);
            }
            if (stage == null || RunState.STAGE_DONE.equals(stage.status)) {
                continue;
            }
            if (cancelled) {
                break;
            }
            if (blocked.contains(def.id)) {
                continue;                       // waits for a stage that failed; stays pending for Try again
            }
            reason = null;
            int exit = runStage(def, stage);
            if (cancelled) {
                break;
            }
            if (exit != 0) {
                String why = reason == null ? "" : reason.trim();
                String message = "\"" + def.title + "\" failed" + (why.isEmpty()
                        ? " (exit code " + exit + "). The log has the details."
                        : ": " + (why.length() > 400 ? why.substring(0, 400) : why));
                if (!both) {
                    fail(def.id, message);
                    return;
                }
                if (firstFailure == null) {
                    firstFailure = message;
                }
                blocked.addAll(StagePlan.dependents(defs.values(), def.id));
            }
        }
        if (!cancelled && "build".equals(state.kind)) {
            publishResults();
        }
        if (firstFailure != null && !cancelled) {
            fail("", firstFailure);
            return;
        }
        synchronized (state) {
            tick();
            state.current = "";
            state.childPid = 0;
            state.status = cancelled ? RunState.CANCELLED : RunState.DONE;
        }
        save();
        listener.changed();
    }

    private void fail(String stageId, String message) {
        synchronized (state) {
            tick();
            state.status = RunState.FAILED;
            state.error = message;
            state.childPid = 0;
        }
        save();
        listener.changed();
    }

    /** Bring the run's active time up to now (call with the state locked). */
    private void tick() {
        state.activeMs = state.activeBase + (SystemClock.elapsedRealtime() - state.segmentStart);
    }

    private void save() {
        try {
            long free = new android.os.StatFs(context.getFilesDir().getPath()).getAvailableBytes();
            synchronized (state) {
                if (state.freeAtStart == 0) {
                    state.freeAtStart = free;
                }
                state.minFree = state.minFree == 0 ? free : Math.min(state.minFree, free);
            }
        } catch (RuntimeException ignored) {
            // storage figures are for the report only
        }
        try {
            state.save(Runs.stateFile(context));
        } catch (IOException failed) {
            // The run goes on; a later save may work. The screen shows the live state anyway.
        }
    }

    private int runStage(StageDef def, RunState.Stage stage) {
        // Until this stage has ended well, neither it nor anything built on it is current.
        java.util.Set<String> stale = StagePlan.dependents(defs.values(), def.id);
        stale.add(def.id);
        StageRecord.forget(context, stale);
        long started = SystemClock.elapsedRealtime();
        long msBefore;
        long resumeFrom;
        synchronized (state) {
            resumeFrom = def.resumable && stage.total > 0 && stage.done < stage.total ? stage.done : 0;
            stage.status = RunState.STAGE_RUNNING;
            stage.runs++;
            stage.resumedFrom = resumeFrom;
            stage.done = resumeFrom;
            stage.exit = 0;
            stage.attemptStart = started;
            msBefore = stage.ms;
            state.current = def.id;
            state.lastOutputAtMs = System.currentTimeMillis();
        }
        save();
        listener.changed();
        int exit;
        File log = new File(logDir, def.id + ".log");
        try (Writer out = new OutputStreamWriter(new FileOutputStream(log, stage.runs > 1), StandardCharsets.UTF_8)) {
            out.write("== " + def.title + " (attempt " + stage.runs + ", from item " + resumeFrom + ") ==\n");
            exit = def.builtin() ? runBuiltin(def, stage, resumeFrom, out) : runTool(def, stage, resumeFrom, out);
            out.write("== exit code " + exit + " ==\n");
        } catch (IOException | RuntimeException broken) {
            exit = 126;
            appendLog(log, "the patcher could not run this stage: " + broken + "\n");
        }
        if (exit == 0 && def.python() && !state.fakePhonebuild) {
            keepMarker(def, stage);
        }
        // The fingerprint recorded for a stage that ended well is taken from the inputs as they are
        // now: the download of the game copy changes its own input ("no copy" before it), and with
        // the fingerprint of the start the next plan would run it again (and step 3 never be Done).
        String fresh = exit == 0 && !cancelled
                ? StagePlan.fingerprints(StageDef.forTarget(defs, state.target), StageInputs.collect(context, state)).get(def.id)
                : null;
        synchronized (state) {
            stage.ms = msBefore + (SystemClock.elapsedRealtime() - started);
            stage.exit = exit;
            stage.rssKb = 0;
            stage.attemptStart = 0;
            state.childPid = 0;
            tick();
            if (exit == 0 && !cancelled) {
                stage.status = RunState.STAGE_DONE;
                if (stage.total > 0) {
                    stage.done = stage.total;
                }
                if (fresh != null) {
                    stage.fingerprint = fresh;
                }
                StageRecord.put(context, def.id, stage.fingerprint);
                if ("@builtin:calibrate".equals(def.command.get(0)) && state.speedFactor > 0) {
                    StageRecord.setSpeed(context, state.speedFactor, "sample");
                }
            } else {
                stage.status = cancelled ? RunState.STAGE_PENDING : RunState.STAGE_FAILED;
            }
        }
        save();
        logEstimate(true);
        listener.changed();
        return exit;
    }

    private long lastEstimateAt;

    /**
     * One line of {@code logs/estimate.csv}: how long the run has been building, how far it is by
     * the stages' weights, how long the estimate says is left, and what the estimate rests on.
     * Read after a run to see how good the estimate was.
     */
    private void logEstimate(boolean force) {
        long now = SystemClock.elapsedRealtime();
        if (!force && now - lastEstimateAt < 5000) {
            return;
        }
        lastEstimateAt = now;
        try {
            Estimate estimate = Estimate.get(context);
            if (estimate == null) {
                return;
            }
            RunState snapshot = state.copy();
            long active = snapshot.activeBase + (now - snapshot.segmentStart);
            File file = new File(logDir, "estimate.csv");
            boolean fresh = !file.isFile();
            try (Writer out = new OutputStreamWriter(new FileOutputStream(file, true), StandardCharsets.UTF_8)) {
                if (fresh) {
                    out.write("active_ms,overall,left_ms,factor,factor_from,stage,done,total\n");
                }
                RunState.Stage current = snapshot.stages.get(snapshot.current);
                out.write(String.format(java.util.Locale.ROOT, "%d,%.4f,%d,%.3f,%s,%s,%d,%d\n", active,
                        snapshot.overall(defs), estimate.leftMs(snapshot), estimate.factor(snapshot),
                        estimate.factorSource(snapshot), snapshot.current, current == null ? 0 : current.done,
                        current == null ? 0 : current.total));
            }
        } catch (IOException | RuntimeException ignored) {
            // the estimate's log is for measuring, never a reason to stop a build
        }
    }

    /**
     * A finished stage of the build's Python left its own figures in the work folder (time, the
     * most memory its whole process tree used at once, bytes written). The work folder goes when
     * the run is done; the figures are kept with the logs, and the peak is shown on the screen.
     */
    private void keepMarker(StageDef def, RunState.Stage stage) {
        File marker = new File(workDir, def.markerPath());
        try {
            String text = DebugTool.readText(marker);
            try (Writer out = new OutputStreamWriter(new FileOutputStream(new File(logDir, "stage-" + def.id + ".json")),
                    StandardCharsets.UTF_8)) {
                out.write(text);
            }
            long tree = new org.json.JSONObject(text).optLong("peak_tree_kb");
            synchronized (state) {
                stage.peakKb = Math.max(stage.peakKb, tree);
            }
        } catch (IOException | org.json.JSONException missing) {
            // a stage that was done already when asked leaves its old marker; nothing to add
        }
    }

    private static void appendLog(File log, String text) {
        try (Writer out = new OutputStreamWriter(new FileOutputStream(log, true), StandardCharsets.UTF_8)) {
            out.write(text);
        } catch (IOException ignored) {
            // nothing more to do about a log that cannot be written
        }
    }

    private int runBuiltin(StageDef def, RunState.Stage stage, long resumeFrom, Writer log) throws IOException {
        String name = def.command.get(0).substring("@builtin:".length());
        if ("unity".equals(name)) {
            return runUnity(def, stage, log);
        }
        if ("calibrate".equals(name)) {
            return runCalibrate(def, stage, log);
        }
        if ("finish".equals(name)) {
            return runFinish(def, log);
        }
        if ("webtools".equals(name)) {
            return runWebTools(def, stage, log);
        }
        if ("sign".equals(name)) {
            progress(def.id, 0, 0, "signing");
            try {
                boolean made = SigningKey.ensure(context);
                log.write(made ? "made a new signing key on this device\n" : "using the signing key of this device\n");
                log.write("certificate SHA-256 " + SigningKey.fingerprint(context) + "\n");
            } catch (java.security.GeneralSecurityException failed) {
                log.write("the signing key could not be made: " + failed + "\n");
                return 1;
            }
            log.write("STUB: signing the APK is not built yet; the file is left as the packer wrote it\n");
            progress(def.id, 1, 1, "signing");
            return 0;
        }
        if ("source".equals(name)) {
            try {
                return runSource(def, log);
            } catch (DepotDownload.Cancelled stopped) {
                log.write("the check of the game copy was stopped\n");
                return 130;
            }
        }
        if ("tools".equals(name)) {
            return runTools(def, log);
        }
        log.write("unknown built-in stage: " + name + "\n");
        return 2;
    }

    /** The ABI the game is built for: the run's choice, else this device's own. */
    private String targetAbi() {
        return state.abi == null || state.abi.isEmpty() ? Tools.abi(context) : state.abi;
    }

    /**
     * Unity's parts: the files of Unity's editor and Android player the build needs. They are not
     * ours to ship; they are fetched from Unity's own servers (only the wanted pieces of the two
     * installers, about 50 MB), checked against the list of expected checksums the patcher
     * carries, and kept. Files that are there and correct are not fetched again. Nothing is
     * fetched before the player has agreed that these files come from Unity under Unity's terms.
     */
    private int runUnity(StageDef def, RunState.Stage stage, Writer log) throws IOException {
        Tools.prepare(workDir);
        File out = PhoneBuildConfig.unityRoot(context);
        List<String> argv = new ArrayList<>(Tools.argv(context, "python", workDir));
        argv.add("-m");
        argv.add("k2c.unityfetch");
        argv.add("ensure");
        argv.add("--out");
        argv.add(out.getPath());
        argv.add("--abi");
        argv.add(targetAbi());
        argv.add("--target");
        argv.add(target());
        if (Tools.debuggable(context) && state.unityMirror != null && !state.unityMirror.isEmpty()) {
            argv.add("--base-url");
            argv.add(state.unityMirror);
        }
        Map<String, String> environment = new LinkedHashMap<>(Tools.env(context, "python", workDir));
        environment.put("K2C_UNITY_CONSENT", state.unityConsent ? "1" : "0");
        File stamp = unityStamp();
        stamp.delete();
        int exit = runChild(def, stage, 0, log, argv, environment);
        if (exit == 0) {
            // What a later run looks for before it leaves this stage out (pipeline.json, "outputs").
            try (Writer mark = new OutputStreamWriter(new FileOutputStream(stamp), StandardCharsets.UTF_8)) {
                mark.write("Unity's parts for " + target() + " on " + targetAbi() + " were checked by the patcher\n");
            }
        }
        if (exit == 6) {
            log.write("Unity's parts are not on this device yet. They are downloaded from Unity under Unity's terms; "
                    + "agree to that first.\n");
        }
        return exit;
    }

    /** The file that says Unity's parts were checked for the run's target and ABI (pipeline.json, "outputs"). */
    private File unityStamp() {
        File root = PhoneBuildConfig.unityRoot(context);
        root.mkdirs();
        return new File(root, ".k2c-checked-" + target() + "-" + targetAbi());
    }

    /** What the run builds: "android", "web" or "both". */
    private String target() {
        return state.target == null || state.target.isEmpty() ? "android" : state.target;
    }

    /** Where the browser target's program links are made (k2c/webtools.py). */
    static File webToolsDir(Context context) {
        return new File(context.getFilesDir(), "webtools");
    }

    /**
     * The browser build's programs (only for a browser build): {@code python -m k2c.webtools ensure}
     * links node and wasm-opt, whose libraries are in the app's tool folder, and starts each once to
     * see that they load.
     */
    private int runWebTools(StageDef def, RunState.Stage stage, Writer log) throws IOException {
        Tools.prepare(workDir);
        File libs = new File(context.getApplicationInfo().nativeLibraryDir);
        List<String> argv = new ArrayList<>(Tools.argv(context, "python", workDir));
        argv.addAll(java.util.Arrays.asList("-m", "k2c.webtools", "ensure", "--tools", Tools.dir(context).getPath(),
                "--out", webToolsDir(context).getPath(), "--libs", libs.getPath(),
                "--library-path", new File(Tools.dir(context), "tc/lib").getPath()));
        Map<String, String> environment = new LinkedHashMap<>(Tools.env(context, "python", workDir));
        if (PatchOverlay.active(context)) {
            environment.put("PYTHONPATH", PatchOverlay.dir(context).getPath() + ":" + environment.get("PYTHONPATH"));
        }
        return runChild(def, stage, 0, log, argv, environment);
    }

    /**
     * Measure how fast this device compiles: the sample of the tool bundle is compiled three
     * times, one compiler at a time, and the shortest time counts (the first run also reads the
     * compiler from storage). Set against the reference device's time it gives the factor the
     * estimate scales the build's known work with.
     *
     * <p>A stage list may name another sample after {@code @builtin:calibrate}: a command that is
     * timed the same way (the stand-in list of the tests times the stand-in tool).
     */
    private int runCalibrate(StageDef def, RunState.Stage stage, Writer log) throws IOException {
        Tools.prepare(workDir);
        List<String> other = def.command.size() > 1 ? def.command.subList(1, def.command.size()) : null;
        File sample = new File(Tools.dir(context), "sample/calibrate.cpp");
        String triple = "arm64-v8a".equals(targetAbi()) ? "aarch64-linux-android25" : "x86_64-linux-android25";
        long best = Long.MAX_VALUE;
        int runs = 3;
        File libs = new File(context.getApplicationInfo().nativeLibraryDir);
        for (int run = 1; run <= runs; run++) {
            if (cancelled) {
                return 130;
            }
            List<String> argv = new ArrayList<>();
            Map<String, String> environment = new LinkedHashMap<>();
            if (other != null) {
                for (String part : other) {
                    argv.add(part.startsWith("@tool:") ? new File(libs, "libk2c" + part.substring(6) + ".so").getPath() : fill(part));
                }
            } else {
                argv.addAll(Tools.argv(context, "clang++", workDir));
                argv.addAll(java.util.Arrays.asList("-target", triple, "-Os", "-fPIC", "-std=c++17", "-c", sample.getPath(),
                        "-o", new File(workDir, "calibrate.o").getPath()));
                environment.putAll(Tools.env(context, "clang++", workDir));
            }
            progress(def.id, run - 1, runs, "measuring this device");
            long started = SystemClock.elapsedRealtime();
            int exit = runChild(def, stage, 0, log, argv, environment);
            long took = SystemClock.elapsedRealtime() - started;
            if (exit != 0) {
                return exit;
            }
            log.write("sample compiled in " + took + " ms\n");
            best = Math.min(best, took);
        }
        new File(workDir, "calibrate.o").delete();
        Estimate estimate = Estimate.get(context);
        if (estimate == null) {
            log.write("best " + best + " ms; this stage list has no reference time, so there is no factor\n");
            progress(def.id, runs, runs, "measured");
            return 0;
        }
        double factor = estimate.factorFromSample(best);
        synchronized (state) {
            state.speedFactor = factor;
        }
        log.write(String.format(java.util.Locale.ROOT, "best %d ms; the reference device takes %.0f ms: factor %.2f\n",
                best, estimate.sampleMs, factor));
        progress(def.id, runs, runs, "measured");
        return 0;
    }

    /**
     * The signed APK under the name the result screen installs it by, then into the public folder
     * ({@code Download/K2C_Patcher/k2c-port-VERSION.apk}), where the player can see and delete it.
     */
    private int runFinish(final StageDef def, Writer log) throws IOException {
        progress(def.id, 0, 1, "getting the APK ready");
        File newest = null;
        File[] files = outDir.listFiles();
        for (File file : files == null ? new File[0] : files) {
            if (file.getName().endsWith(".apk") && !file.getName().equals(Runs.APK_NAME)
                    && (newest == null || file.lastModified() > newest.lastModified())) {
                newest = file;
            }
        }
        File apk = Runs.builtApk(context);
        if (newest == null && !apk.isFile()) {
            if (Shared.apk(context) != null && new File(outDir, "k2c-port.json").isFile()) {
                progress(def.id, 1, 1, "ready");
                return 0;                       // a second run of this stage: already in the public folder
            }
            log.write("the build left no APK in " + outDir + "\n");
            return 1;
        }
        if (newest != null) {
            File report = new File(newest.getPath().replaceAll("\\.apk$", ".json"));
            if (!newest.renameTo(apk)) {
                log.write("cannot rename " + newest + " to " + apk + "\n");
                return 1;
            }
            if (report.isFile()) {
                report.renameTo(new File(outDir, "k2c-port.json"));
            }
        }
        log.write("the game's APK: " + apk + " (" + (apk.length() >> 20) + " MB)\n");
        File placed = Shared.publish(context, apk, Shared.apkName(builtVersion()), new Shared.Progress() {
            @Override
            public void moved(long done, long total) {
                progress(def.id, done >> 20, Math.max(1, total >> 20), "putting the APK into " + Shared.shownRoot() + ", MB");
            }
        }, log);
        if (!placed.equals(apk)) {
            log.write("the APK is now " + placed + "\n");
        }
        progress(def.id, 1, 1, "ready");
        return 0;
    }

    /** "2.5.3-0.2.0" from the build's report, or "" without one. */
    private String builtVersion() {
        try {
            org.json.JSONObject report = new org.json.JSONObject(DebugTool.readText(new File(outDir, "k2c-port.json")));
            String game = report.optString("game_version");
            String patch = report.optString("port_version");
            return game.isEmpty() || patch.isEmpty() ? "" : game + "-" + patch;
        } catch (IOException | org.json.JSONException missing) {
            return "";
        }
    }

    /**
     * At the end of a build, each finished result that is still in private storage goes to the
     * public folder: the browser file (no stage of its own does it), and the APK where no finish
     * stage did (the stand-in stage list of the tests). A half that failed keeps nothing to move.
     */
    private void publishResults() {
        File log = new File(logDir, "results.log");
        try (Writer out = new OutputStreamWriter(new FileOutputStream(log, true), StandardCharsets.UTF_8)) {
            if (halfDone("android") || halfDone("web")) {
                // For the result screen: whether this build was made from a copy that did not pass the check.
                boolean anyway = LocalDepot.usedAnyway(context);
                File copy = LocalDepot.find(context);
                try (Writer note = new OutputStreamWriter(new FileOutputStream(new File(outDir, COPY_NOTE)), StandardCharsets.UTF_8)) {
                    note.write(new org.json.JSONObject().put("use_anyway", anyway)
                            .put("copy_version", anyway && copy != null ? CopyCheck.anywayVersion(copy) : "").toString());
                } catch (org.json.JSONException impossible) {
                    throw new IOException(impossible);
                }
                if (anyway) {
                    out.write("WARNING: this build was made from a game copy that did not pass the check (the player's choice)\n");
                }
            }
            File apk = Runs.builtApk(context);
            if (apk.isFile() && halfDone("android")) {
                out.write("the APK is " + Shared.publish(context, apk, Shared.apkName(builtVersion()), null, out) + "\n");
            }
            File bundle = Runs.builtBundle(context);
            if (bundle.isFile() && halfDone("web")) {
                out.write("the browser file is " + Shared.publish(context, bundle, Runs.BUNDLE_NAME, null, out) + "\n");
            }
        } catch (IOException failed) {
            appendLog(log, "the results stay in the app's own storage: " + failed.getMessage() + "\n");
        }
    }

    /** Every stage of this run that belongs to [target] has ended well. */
    private boolean halfDone(String target) {
        synchronized (state) {
            boolean any = false;
            for (StageDef def : StageDef.forTarget(defs, state.target)) {
                RunState.Stage stage = state.stages.get(def.id);
                if (stage == null || !def.targets.contains(target)) {
                    continue;
                }
                any = true;
                if (!RunState.STAGE_DONE.equals(stage.status)) {
                    return false;
                }
            }
            return any;
        }
    }

    /** Unpack the build tools the APK carries into the app's storage (once per version of them). */
    private int runTools(final StageDef def, Writer log) throws IOException {
        progress(def.id, 0, 0, "unpacking the build tools");
        try {
            org.json.JSONObject manifest = Tools.ensure(context, new Tools.Progress() {
                private long shown = -1;

                @Override
                public void unpacked(long bytes) {
                    long mb = bytes >> 20;
                    if (mb / 8 != shown) {
                        shown = mb / 8;
                        progress(def.id, 0, 0, "unpacked " + mb + " MB of the build tools");
                    }
                }
            });
            log.write("build tools " + manifest.optString("id") + " for " + Tools.abi(context) + " in "
                    + Tools.dir(context) + "\n");
            org.json.JSONArray missing = manifest.optJSONArray("missing");
            if (missing != null && missing.length() > 0) {
                log.write("this tool bundle was made without: " + missing + "\n");
            }
            progress(def.id, 1, 1, "build tools ready");
            return 0;
        } catch (IOException failed) {
            log.write(failed.getMessage() + "\n");
            return 1;
        }
    }

    /** The source stage's exit code when the game copy on the device is not the pinned version (the screens offer delete or use anyway). */
    static final int EXIT_COPY = 7;
    /** The source stage's exit code when the app carries no list of the game's files. */
    static final int EXIT_NO_LIST = 8;

    /**
     * The game copy, checked against the pin (depot.json, {@link CopyCheck}):
     * <ul>
     * <li>A copy on the device whose record of an earlier check still holds is taken as it is.</li>
     * <li>On the Steam route (Steam chosen and signed in, or no copy at all and signed in), a copy
     *     in the download folder is checked in full; if it does not pass, the pinned manifest is
     *     downloaded over it (only what differs is fetched; files it does not list are deleted),
     *     and the result is checked in full.</li>
     * <li>Otherwise every copy is checked in full; the first that passes is taken. A copy the
     *     player chose to use anyway is taken with a warning. If none passes, the stage stops with
     *     {@link #EXIT_COPY} and a reason that names the copy's version and what differs.</li>
     * </ul>
     * A download that was interrupted goes on where it stopped.
     */
    private int runSource(final StageDef def, Writer log) throws IOException {
        CopyCheck.Pin pin = LocalDepot.pin(context);
        if (pin == null) {
            reason = "This patcher has no list of the game's files to check a copy against. Install the patcher again.";
            log.write(reason + "\n");
            return EXIT_NO_LIST;
        }
        log.write("the copy must be game version " + pin.gameVersion + " (Steam manifest " + pin.manifest + "): "
                + pin.files.size() + " files, " + DepotDownload.mib(pin.bytes) + " MB, list " + pin.hash + "\n");
        List<File> copies = LocalDepot.copies(context);
        for (File copy : copies) {
            if (CopyCheck.recorded(copy, pin)) {
                log.write("using the game copy in " + copy.getPath() + ": it passed the check before and no listed file has changed since\n");
                progress(def.id, 1, 1, "found on this device");
                return 0;
            }
        }
        RealSteamSource steam = RealSteamSource.get(context);
        boolean signedIn = steam.signedIn();
        boolean fromSteam = signedIn && ("steam".equals(state.source) || copies.isEmpty());
        if (!fromSteam) {
            for (File copy : copies) {
                if (CopyCheck.anyway(copy, pin)) {
                    String version = CopyCheck.anywayVersion(copy);
                    log.write("WARNING: the game copy in " + copy.getPath() + " did not pass the check"
                            + (version.isEmpty() ? "" : " (it is version " + version + ")") + "; it is used because the player chose "
                            + "to build with it anyway. The build may fail, the game may not work, and co-op players with version "
                            + pin.gameVersion + " will refuse it.\n");
                    progress(def.id, 1, 1, "found on this device, not checked");
                    return 0;
                }
            }
            CopyCheck.Result first = null;
            File firstCopy = null;
            for (File copy : copies) {
                CopyCheck.Result result = checkCopy(def, copy, pin, log);
                if (result.matches) {
                    return 0;
                }
                if (first == null) {
                    first = result;
                    firstCopy = copy;
                }
            }
            if (first != null) {
                reason = CopyCheck.mismatch(first, pin);
                log.write("the game copy in " + firstCopy.getPath() + " is not the one this patcher builds: " + reason + "\n");
                listFiles(log, first);
                log.write("Delete it and bring or download version " + pin.gameVersion + ", or build with it anyway.\n");
                return EXIT_COPY;
            }
            if (Shared.hidden(context)) {
                reason = HIDDEN;
                log.write(reason + "\n");
                return 6;
            }
            log.write("There is no game copy on this device and no Steam sign-in. Go back and sign in to Steam, "
                    + "or put a game copy into " + LocalDepot.whereToPut(context) + ".\n");
            reason = "There is no game copy on this device and no Steam sign-in. Go back to step 2.";
            return 3;
        }
        if (Shared.hidden(context)) {
            reason = HIDDEN;
            log.write(reason + "\n");
            return 6;
        }
        File dest = RealSteamSource.depotFolder(context);
        if (new File(dest, LocalDepot.MARKER).isFile()) {
            CopyCheck.Result before = checkCopy(def, dest, pin, log);
            if (before.matches) {
                return 0;
            }
            log.write("the game copy in " + dest.getPath() + " is not the one this patcher builds: " + CopyCheck.mismatch(before, pin)
                    + " Version " + pin.gameVersion + " is downloaded over it; files that are right are kept.\n");
            CopyCheck.forgetAnyway(dest);
        }
        progress(def.id, 0, 0, "asking Steam for the list of files");
        try {
            String summary = steam.download(new DepotDownload.Listener() {
                @Override
                public void progress(long doneBytes, long totalBytes, int doneFiles, int totalFiles, String name) {
                    Pipeline.this.progress(def.id, doneBytes >> 20, Math.max(1, DepotDownload.mib(totalBytes)), "downloading, MB");
                }

                @Override
                public boolean cancelled() {
                    return cancelled;
                }
            });
            log.write(summary + "\n");
            if (!new File(dest, LocalDepot.MARKER).isFile()) {
                log.write("the download finished, but the game's files are not what a macOS copy holds\n");
                reason = "The download finished, but the files are not the Mac version of the game.";
                return 4;
            }
            CopyCheck.Result after = checkCopy(def, dest, pin, log);
            if (!after.matches) {
                listFiles(log, after);
                // The download's record trusts Steam's SHA-1 of each file; a file the pin's SHA-256
                // refuses is deleted so that the next download really fetches it.
                int deleted = CopyCheck.deleteDiffering(dest, after);
                log.write(deleted + " of the " + after.differ.size() + " files that differ were deleted\n");
                reason = CopyCheck.afterDownload(after, pin, deleted);
                log.write(reason + "\n");
                return 4;
            }
            return 0;
        } catch (DepotDownload.Cancelled stopped) {
            log.write("the download was stopped; what was fetched is kept\n");
            return 130;
        } catch (SteamBackend.Refused refused) {
            log.write(refused.getMessage() + "\n");
            reason = refused.getMessage();
            return 5;
        } catch (DepotDownload.AppError broken) {
            // Not the connection: the same request fails the same way, so the screen says so and
            // points at the log instead of at the network.
            log.write(broken + "\nWhat was fetched is kept.\n");
            for (Throwable cause = broken.getCause(); cause != null; cause = cause.getCause()) {
                log.write("  caused by " + cause + "\n");
            }
            reason = broken.getMessage() + " What was fetched is kept.";
            return 1;
        } catch (IOException failed) {
            log.write(failed + "\nWhat was fetched is kept; trying again goes on from there.\n");
            for (Throwable cause = failed.getCause(); cause != null; cause = cause.getCause()) {
                log.write("  caused by " + cause + "\n");
            }
            String why = failed.getMessage() == null ? failed.getClass().getSimpleName() : failed.getMessage();
            why = Character.toUpperCase(why.charAt(0)) + why.substring(1) + (why.endsWith(".") ? "" : ".");
            reason = why + " What was fetched is kept; Retry goes on from there.";
            return 1;
        }
    }

    /** The full check of one copy, with "checking the game files, N of M" on the screen. Throws Cancelled when the run is stopped. */
    private CopyCheck.Result checkCopy(final StageDef def, File copy, CopyCheck.Pin pin, Writer log) throws IOException {
        log.write("checking every listed file of the game copy in " + copy.getPath() + " (SHA-256)\n");
        long started = SystemClock.elapsedRealtime();
        CopyCheck.Result result = CopyCheck.check(copy, pin, new CopyCheck.Progress() {
            @Override
            public void at(int files, int totalFiles, long bytes, long totalBytes) throws IOException {
                if (cancelled) {
                    throw new DepotDownload.Cancelled();
                }
                Pipeline.this.progress(def.id, files, Math.max(1, totalFiles), "checking the game files");
            }
        });
        log.write(String.format(java.util.Locale.ROOT, "checked %d files in %.1f s: %s\n", result.hashed,
                (SystemClock.elapsedRealtime() - started) / 1000.0,
                result.matches ? "all match version " + pin.gameVersion + (result.recordError.isEmpty()
                        ? "; the record of the check is written"
                        : "; the record of the check could not be written (" + result.recordError + "), so the next run checks it again")
                        : CopyCheck.counts(result.differ.size(), result.missing.size())
                        + (result.version.isEmpty() ? " Its version cannot be told." : " It is version " + result.version + ".")));
        return result;
    }

    private static void listFiles(Writer log, CopyCheck.Result result) throws IOException {
        int shown = 0;
        for (String path : result.differ) {
            if (shown++ < 40) {
                log.write("  differs: " + path + "\n");
            }
        }
        for (String path : result.missing) {
            if (shown++ < 40) {
                log.write("  missing: " + path + "\n");
            }
        }
        if (shown > 40) {
            log.write("  and " + (shown - 40) + " more\n");
        }
    }

    private int runTool(StageDef def, RunState.Stage stage, long resumeFrom, Writer log) throws IOException {
        File libs = new File(context.getApplicationInfo().nativeLibraryDir);
        List<String> argv = new ArrayList<>();
        Map<String, String> toolEnvironment = new java.util.LinkedHashMap<>();
        if (def.python()) {
            // A stage of the build's Python: python -m k2c.phonebuild (or k2c.phoneweb) stage <id> --config <file>.
            Tools.prepare(workDir);
            RunState snapshot = state.copy();
            if (def.phonebuild() && "sign".equals(def.pythonStage()) && !snapshot.fakePhonebuild) {
                // The key is the app's: made here on first use, exportable from the result screen.
                try {
                    if (SigningKey.ensure(context)) {
                        log.write("made a new signing key on this device\n");
                    }
                } catch (java.security.GeneralSecurityException failed) {
                    log.write("the signing key could not be made: " + failed + "\n");
                    return 1;
                }
            }
            File config = PhoneBuildConfig.write(context, snapshot);
            argv.addAll(Tools.argv(context, "python", workDir));
            argv.add("-m");
            argv.add(def.pythonModule());
            argv.add("stage");
            argv.add(def.pythonStage());
            argv.add("--config");
            argv.add(config.getPath());
            for (String part : def.command.subList(1, def.command.size())) {
                argv.add(fill(part));
            }
            toolEnvironment.putAll(Tools.env(context, "python", workDir));
            if (PatchOverlay.active(context) && !snapshot.fakePhonebuild) {
                // A newer, checked patch bundle: its build scripts come before the tool archive's.
                toolEnvironment.put("PYTHONPATH", PatchOverlay.dir(context).getPath() + ":" + toolEnvironment.get("PYTHONPATH"));
            }
            if (snapshot.fakePhonebuild) {
                toolEnvironment.put("PYTHONPATH", new File(Tools.dir(context), "python/fake").getPath()
                        + ":" + toolEnvironment.get("PYTHONPATH"));
            }
            if (def.phonebuild() && SigningKey.exists(context)) {
                toolEnvironment.put(PhoneBuildConfig.PASSWORD_VARIABLE, SigningKey.passwordForTool(context));
            }
        } else {
            for (String part : def.command) {
                if (part.startsWith("@tool:")) {
                    part = new File(libs, "libk2c" + part.substring("@tool:".length()) + ".so").getPath();
                }
                argv.add(fill(part));
            }
        }
        return runChild(def, stage, resumeFrom, log, argv, toolEnvironment);
    }

    /**
     * Start one tool through the launcher and follow it to its end: its progress lines move the
     * stage, its other lines go to the log, its memory is watched. Returns its exit code.
     */
    private int runChild(StageDef def, RunState.Stage stage, long resumeFrom, Writer log, List<String> tool,
                         Map<String, String> toolEnvironment) throws IOException {
        File libs = new File(context.getApplicationInfo().nativeLibraryDir);
        List<String> argv = new ArrayList<>();
        argv.add(new File(libs, LAUNCHER).getPath());
        argv.addAll(tool);
        ProcessBuilder builder = new ProcessBuilder(argv).directory(workDir).redirectErrorStream(true);
        Map<String, String> environment = builder.environment();
        environment.put("K2C_JOBS", String.valueOf(state.jobs));
        environment.put("K2C_DEVICE_CLASS", state.deviceClass);
        environment.put("K2C_DISK_BACKED_HEAP", state.diskBackedHeap ? "1" : "0");
        environment.put("K2C_CONVERT_HEAP_MB", String.valueOf(state.convertHeapMb));
        environment.put("K2C_WORK", workDir.getPath());
        environment.put("K2C_OUT", outDir.getPath());
        environment.put("K2C_RESUME_DONE", String.valueOf(resumeFrom));
        environment.put("K2C_FAKE_SPEED", String.valueOf(state.fakeSpeed));
        environment.put("K2C_FAKE_FAIL_STAGE", state.failStage == null ? "" : state.failStage);
        environment.put("K2C_FAKE_FAIL_AT", String.valueOf(state.failAt));
        environment.put("TMPDIR", workDir.getPath());
        environment.put("HOME", workDir.getPath());
        environment.put("LD_LIBRARY_PATH", libs.getPath());
        environment.putAll(toolEnvironment);        // a real tool's own library path and settings win
        log.write("$ " + argv + "\n");
        log.flush();

        final Process process = builder.start();
        child = process;
        Thread sampler = null;
        long lastSaveAt = SystemClock.elapsedRealtime();
        long lastSavedDone = resumeFrom;
        try (BufferedReader lines = new BufferedReader(new InputStreamReader(process.getInputStream(), StandardCharsets.UTF_8))) {
            String line;
            while ((line = lines.readLine()) != null) {
                if (line.startsWith("@pid ")) {
                    final int pid = parseInt(line.substring(5).trim());
                    synchronized (state) {
                        state.childPid = pid;
                    }
                    save();
                    sampler = sample(pid, stage);
                    continue;
                }
                long[] counts = new long[2];
                String text = parseProgress(line, counts);
                if (text == null) {
                    String known = reasonIn(line);
                    if (known != null) {
                        reason = known;
                    }
                    log.write(line);
                    log.write('\n');
                    synchronized (state) {
                        state.lastOutputAtMs = System.currentTimeMillis();
                    }
                    continue;
                }
                progress(def.id, counts[0], counts[1], text);
                long now = SystemClock.elapsedRealtime();
                if (counts[0] - lastSavedDone >= SAVE_EVERY_ITEMS || now - lastSaveAt >= SAVE_EVERY_MS) {
                    synchronized (state) {
                        tick();
                    }
                    save();
                    logEstimate(false);
                    lastSavedDone = counts[0];
                    lastSaveAt = now;
                }
            }
        } finally {
            if (sampler != null) {
                sampler.interrupt();
            }
        }
        int exit;
        try {
            exit = process.waitFor();
        } catch (InterruptedException interrupted) {
            process.destroy();
            Thread.currentThread().interrupt();
            exit = 130;
        }
        child = null;
        return exit;
    }

    /** Said when a tool found the storage full (Python's OSError, clang, the linker). */
    static final String NO_SPACE = "The phone's storage is full. Free up space (the Storage screen lists what this app keeps), then Retry.";

    /**
     * Why a tool failed, from one line of its output, when the line says it in words a player can
     * act on: the build scripts end with {@code error: <text>} (k2c.phonebuild, k2c.phoneweb) or
     * {@code webtools: <text>} (k2c.webtools), and a full storage is named as such. Null for any
     * other line; the last such line of a failed stage is what the screen shows.
     */
    static String reasonIn(String line) {
        if (line.contains("No space left on device") || line.contains("ENOSPC")) {
            return NO_SPACE;
        }
        for (String prefix : new String[] {"error: ", "webtools: "}) {
            if (line.startsWith(prefix) && line.length() > prefix.length()) {
                String text = line.substring(prefix.length()).trim();
                return Character.toUpperCase(text.charAt(0)) + text.substring(1) + (text.endsWith(".") ? "" : ".");
            }
        }
        return null;
    }

    /** Parse "@progress done total text" into {@code counts}; returns the text, or null for any other line. */
    static String parseProgress(String line, long[] counts) {
        if (!line.startsWith("@progress ")) {
            return null;
        }
        String[] parts = line.substring(10).trim().split(" +", 3);
        if (parts.length < 2) {
            return null;
        }
        try {
            counts[0] = Long.parseLong(parts[0]);
            counts[1] = Long.parseLong(parts[1]);
        } catch (NumberFormatException notNumbers) {
            return null;
        }
        if (counts[0] < 0 || counts[1] < 0 || (counts[1] > 0 && counts[0] > counts[1])) {
            return null;
        }
        return parts.length == 3 ? parts[2] : "";
    }

    private void progress(String stageId, long done, long total, String text) {
        synchronized (state) {
            RunState.Stage stage = state.stages.get(stageId);
            if (stage != null) {
                stage.done = done;
                stage.total = total;
                stage.text = text;
            }
            state.lastOutputAtMs = System.currentTimeMillis();
        }
        listener.changed();
    }

    /** Watch the tool's memory once a second: the peak (VmHWM) is kept for the report. */
    private Thread sample(final int pid, final RunState.Stage stage) {
        Thread thread = new Thread(new Runnable() {
            @Override
            public void run() {
                while (!Thread.currentThread().isInterrupted()) {
                    long[] memory = readMemory(pid);
                    if (memory != null) {
                        synchronized (state) {
                            stage.peakKb = Math.max(stage.peakKb, memory[0]);
                            stage.rssKb = memory[1];
                        }
                    }
                    try {
                        Thread.sleep(memory == null ? 200 : 1000);
                    } catch (InterruptedException stop) {
                        return;
                    }
                }
            }
        }, "k2c-memory");
        thread.setDaemon(true);
        thread.start();
        return thread;
    }

    /** {VmHWM, VmRSS} of a process in kB, or null when it is gone or has no memory yet. */
    static long[] readMemory(int pid) {
        long peak = -1;
        long now = -1;
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(
                new FileInputStream("/proc/" + pid + "/status"), StandardCharsets.US_ASCII))) {
            String line;
            while ((line = reader.readLine()) != null) {
                if (line.startsWith("VmHWM:")) {
                    peak = parseKb(line);
                } else if (line.startsWith("VmRSS:")) {
                    now = parseKb(line);
                }
            }
        } catch (IOException gone) {
            return null;
        }
        return peak < 0 || now < 0 ? null : new long[] {peak, now};
    }

    private static long parseKb(String line) {
        String digits = line.replaceAll("[^0-9]", "");
        return digits.isEmpty() ? -1 : Long.parseLong(digits);
    }

    private static int parseInt(String text) {
        try {
            return Integer.parseInt(text);
        } catch (NumberFormatException notANumber) {
            return 0;
        }
    }

    /** Placeholders of a command: "${out}", "${work}", "${jobs}", "${depot}", and those of StageInputs.fill: "${files}", "${unity}", "${tools}", "${abi}". */
    private String fill(String text) {
        File depot = LocalDepot.find(context);
        text = text.replace("${out}", outDir.getPath()).replace("${work}", workDir.getPath())
                .replace("${jobs}", String.valueOf(state.jobs))
                .replace("${depot}", depot == null ? "" : depot.getPath());
        return StageInputs.fill(context, state, text);
    }

    /** Stop a tool that a dead process of this app left running (same user, so the kill is allowed). */
    static void killLeftover(int pid) {
        if (pid <= 1 || pid == android.os.Process.myPid()) {
            return;
        }
        String command = "";
        try (BufferedReader reader = new BufferedReader(new InputStreamReader(
                new FileInputStream("/proc/" + pid + "/cmdline"), StandardCharsets.UTF_8))) {
            String line = reader.readLine();
            command = line == null ? "" : line;
        } catch (IOException gone) {
            return;
        }
        if (command.contains("libk2c")) {
            android.os.Process.killProcess(pid);
        }
    }
}
