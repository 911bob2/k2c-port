// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * Everything that is known about a run: what was chosen, how far every stage got, how long it
 * took and how much memory its tool used. It is written to disk after every stage and every few
 * items, so a run whose process was killed goes on where it stopped.
 *
 * <p>All access goes through synchronized methods: the pipeline thread writes, the screen reads a
 * copy ({@link #copy()}).
 */
final class RunState {
    static final String IDLE = "idle";
    static final String RUNNING = "running";
    static final String FAILED = "failed";
    static final String DONE = "done";
    static final String CANCELLED = "cancelled";

    static final String STAGE_PENDING = "pending";
    static final String STAGE_RUNNING = "running";
    static final String STAGE_DONE = "done";
    static final String STAGE_FAILED = "failed";

    /** One stage's progress and measurements. */
    static final class Stage {
        String status = STAGE_PENDING;
        long done;
        long total;
        String text = "";
        /** Time the stage has run, over all its attempts. */
        long ms;
        /** Highest resident memory seen for the stage's tool (VmHWM), in kB. */
        long peakKb;
        /** Resident memory at the last look, in kB. */
        long rssKb;
        int exit;
        /** How many times the stage was started (2 after a resume or a retry). */
        int runs;
        /** Items already done when the last attempt started. */
        long resumedFrom;
        /** While the stage runs: the clock (SystemClock.elapsedRealtime) at which this attempt started; else 0. */
        long attemptStart;
        /** Not run: nothing it reads has changed since it last ended well, and its results are there (StagePlan). */
        boolean skipped;
        /** The fingerprint of its inputs for this run; recorded when it ends well (StageRecord). */
        String fingerprint = "";

        JSONObject toJson() throws JSONException {
            return new JSONObject().put("status", status).put("done", done).put("total", total).put("text", text)
                    .put("ms", ms).put("peak_kb", peakKb).put("rss_kb", rssKb).put("exit", exit).put("runs", runs)
                    .put("resumed_from", resumedFrom).put("attempt_start", attemptStart)
                    .put("skipped", skipped).put("fingerprint", fingerprint);
        }

        static Stage fromJson(JSONObject json) {
            Stage stage = new Stage();
            stage.status = json.optString("status", STAGE_PENDING);
            stage.done = json.optLong("done");
            stage.total = json.optLong("total");
            stage.text = json.optString("text");
            stage.ms = json.optLong("ms");
            stage.peakKb = json.optLong("peak_kb");
            stage.rssKb = json.optLong("rss_kb");
            stage.exit = json.optInt("exit");
            stage.runs = json.optInt("runs");
            stage.resumedFrom = json.optLong("resumed_from");
            stage.attemptStart = json.optLong("attempt_start");
            stage.skipped = json.optBoolean("skipped");
            stage.fingerprint = json.optString("fingerprint");
            return stage;
        }
    }

    String status = IDLE;
    /**
     * "build": a whole build. "prepare": only the stages that fetch what a build needs (the game
     * copy, the tools, Unity's parts), which the download step of the screens runs by itself.
     * "measure": only the tools and the calibration, which step 5 runs before it tells the time.
     */
    String kind = "build";
    /** "android", "web" or "both". */
    String target = "android";
    /** "local" (a copy already on the device) or "steam". */
    String source = "local";
    String deviceClass = "low";
    int jobs = 1;
    boolean diskBackedHeap;
    int convertHeapMb;
    long startedAtMs;
    /** Time spent building, over all process lifetimes (pauses between a kill and a resume do not count). */
    long activeMs;
    /**
     * While a pipeline runs in this process: the clock ({@code SystemClock.elapsedRealtime}) at
     * which it took the run up, and {@link #activeMs} at that moment. The screen adds the time
     * since then for a clock that ticks between saves. Meaningless in a state read from disk.
     */
    long segmentStart;
    long activeBase;
    /** Id of the stage that runs, or "". */
    String current = "";
    /** Process id of the running tool, or 0; used to stop a tool a dead app left behind. */
    int childPid;
    long lastOutputAtMs;
    String error = "";
    /** How many times the app's process took the run up again. */
    int resumes;
    /** The device's memory in MB, as the device check saw it. */
    long ramMb;
    /** Which stage list the run uses: "" for pipeline.json, else pipeline-<name>.json (test build). */
    String pipeline = "";
    /** "full" or "default": how generic code is compiled (see PhoneBuildConfig). */
    String generics = "";
    /** The relay's address for the built game, or "" for the build's default. */
    String relay = "";
    /** The ABI the game is built for: "" for this device's own, else "arm64-v8a" or "x86_64". */
    String abi = "";
    /**
     * How much slower than the reference device this one compiles (Estimate): 0 until the
     * calibration stage has measured it.
     */
    double speedFactor;
    /** The player agreed that Unity's parts are downloaded from Unity under Unity's terms. */
    boolean unityConsent;
    /** Test build: another address to fetch Unity's installers from (a local mirror), or "". */
    String unityMirror = "";
    /** Free storage when the run started and the least seen since, in bytes (0: not measured). */
    long freeAtStart;
    long minFree;
    /** Test build: run the stand-in k2c.phonebuild of the tool bundle. */
    boolean fakePhonebuild;
    // Switches of the stand-in pipeline (tests).
    double fakeSpeed = 1.0;
    String failStage = "";
    int failAt = -1;
    final LinkedHashMap<String, Stage> stages = new LinkedHashMap<>();

    synchronized JSONObject toJson() {
        try {
            JSONObject all = new JSONObject();
            for (Map.Entry<String, Stage> entry : stages.entrySet()) {
                all.put(entry.getKey(), entry.getValue().toJson());
            }
            return new JSONObject().put("status", status).put("kind", kind).put("target", target).put("source", source)
                    .put("device_class", deviceClass).put("jobs", jobs).put("disk_backed_heap", diskBackedHeap)
                    .put("convert_heap_mb", convertHeapMb).put("started_at_ms", startedAtMs)
                    .put("active_ms", activeMs).put("segment_start", segmentStart).put("active_base", activeBase)
                    .put("current", current).put("child_pid", childPid)
                    .put("last_output_at_ms", lastOutputAtMs).put("error", error).put("resumes", resumes)
                    .put("fake_speed", fakeSpeed).put("fail_stage", failStage).put("fail_at", failAt)
                    .put("ram_mb", ramMb).put("pipeline", pipeline).put("generics", generics).put("relay", relay)
                    .put("fake_phonebuild", fakePhonebuild)
                    .put("abi", abi).put("speed_factor", speedFactor).put("unity_consent", unityConsent)
                    .put("unity_mirror", unityMirror).put("free_at_start", freeAtStart).put("min_free", minFree)
                    .put("stage_order", new org.json.JSONArray(stages.keySet())).put("stages", all);
        } catch (JSONException impossible) {
            throw new IllegalStateException(impossible);
        }
    }

    static RunState fromJson(JSONObject json) {
        RunState state = new RunState();
        state.status = json.optString("status", IDLE);
        state.kind = json.optString("kind", "build");
        state.target = json.optString("target", "android");
        state.source = json.optString("source", "local");
        state.deviceClass = json.optString("device_class", "low");
        state.jobs = Math.max(1, json.optInt("jobs", 1));
        state.diskBackedHeap = json.optBoolean("disk_backed_heap");
        state.convertHeapMb = json.optInt("convert_heap_mb");
        state.startedAtMs = json.optLong("started_at_ms");
        state.activeMs = json.optLong("active_ms");
        state.segmentStart = json.optLong("segment_start");
        state.activeBase = json.optLong("active_base");
        state.current = json.optString("current");
        state.childPid = json.optInt("child_pid");
        state.lastOutputAtMs = json.optLong("last_output_at_ms");
        state.error = json.optString("error");
        state.resumes = json.optInt("resumes");
        state.fakeSpeed = json.optDouble("fake_speed", 1.0);
        state.failStage = json.optString("fail_stage");
        state.failAt = json.optInt("fail_at", -1);
        state.ramMb = json.optLong("ram_mb");
        state.pipeline = json.optString("pipeline");
        state.generics = json.optString("generics");
        state.relay = json.optString("relay");
        state.fakePhonebuild = json.optBoolean("fake_phonebuild");
        state.abi = json.optString("abi");
        state.speedFactor = json.optDouble("speed_factor", 0);
        state.unityConsent = json.optBoolean("unity_consent");
        state.unityMirror = json.optString("unity_mirror");
        state.freeAtStart = json.optLong("free_at_start");
        state.minFree = json.optLong("min_free");
        JSONObject all = json.optJSONObject("stages");
        org.json.JSONArray order = json.optJSONArray("stage_order");
        if (all != null && order != null) {
            for (int i = 0; i < order.length(); i++) {
                String id = order.optString(i);
                JSONObject one = all.optJSONObject(id);
                if (one != null) {
                    state.stages.put(id, Stage.fromJson(one));
                }
            }
        }
        return state;
    }

    /** A copy for the screen, so it never reads half-written values. */
    synchronized RunState copy() {
        return fromJson(toJson());
    }

    /** Share of the whole run that is done, 0 to 1, by the weights of the stages that run (a left-out stage counts for nothing). */
    double overall(Map<String, StageDef> defs) {
        double sum = 0;
        double done = 0;
        synchronized (this) {
            for (Map.Entry<String, Stage> entry : stages.entrySet()) {
                StageDef def = defs.get(entry.getKey());
                double weight = def == null ? 1 : def.weight;
                Stage stage = entry.getValue();
                if (stage.skipped) {
                    continue;
                }
                sum += weight;
                if (STAGE_DONE.equals(stage.status)) {
                    done += weight;
                } else if (stage.total > 0) {
                    done += weight * Math.min(1.0, (double) stage.done / (double) stage.total);
                }
            }
        }
        return sum <= 0 ? 0 : done / sum;
    }

    /** Write the state next to its old copy and swap, so a kill never leaves half a file. */
    void save(File file) throws IOException {
        byte[] bytes = toJson().toString().getBytes(StandardCharsets.UTF_8);
        File parent = file.getParentFile();
        if (parent != null && !parent.isDirectory() && !parent.mkdirs()) {
            throw new IOException("cannot create " + parent);
        }
        File fresh = new File(file.getPath() + ".new");
        try (FileOutputStream out = new FileOutputStream(fresh)) {
            out.write(bytes);
            out.getFD().sync();
        }
        if (!fresh.renameTo(file)) {
            throw new IOException("cannot replace " + file);
        }
    }

    /** The stored state, or null when there is none or it cannot be read. */
    static RunState load(File file) {
        if (!file.isFile()) {
            return null;
        }
        try (InputStream in = new FileInputStream(file)) {
            byte[] bytes = new byte[(int) file.length()];
            int read = 0;
            while (read < bytes.length) {
                int count = in.read(bytes, read, bytes.length - read);
                if (count < 0) {
                    break;
                }
                read += count;
            }
            return fromJson(new JSONObject(new String(bytes, 0, read, StandardCharsets.UTF_8)));
        } catch (IOException | JSONException unreadable) {
            return null;
        }
    }
}
