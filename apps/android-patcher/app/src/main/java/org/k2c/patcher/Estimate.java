// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;
import android.os.SystemClock;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * How long a build will take on this device.
 *
 * <p>The amount of work of every stage is known: it was measured on a reference device
 * ({@code assets/estimate.json}). What is not known is how fast this device is. So the build
 * first compiles a small sample ({@code calibrate} stage) and sets the time against the reference
 * device's time for the same sample: that is the device's <em>factor</em>. Until the sample has
 * been compiled the factor is a guess from the device class. Once real stages have finished,
 * their own times replace the sample's (they are the same work the rest of the build is).
 *
 * <p>A stage's time on this device:
 * <pre>
 *   cpu        seconds on the reference device x factor
 *   parallel   processor-seconds on the reference device x factor / (compilers at once x efficiency)
 *   io         seconds x (1 + (factor - 1) x io_share): reading and writing, which a slower
 *              processor slows down less
 *   fixed      seconds, whatever the device
 * </pre>
 * The stage that is running is extrapolated from its own counter once it has moved far enough.
 */
final class Estimate {
    private static final class Work {
        String kind = "cpu";
        double seconds;
        double secondsFull = -1;
    }

    /** Asset name to its figures; a stage list without figures maps to null. */
    private static final Map<String, Estimate> LOADED = new java.util.HashMap<>();

    private final Map<String, Work> stages = new LinkedHashMap<>();
    private final JSONObject classFactor;
    private final double efficiency;
    private final double ioShare;
    /** Time of the calibration sample on the reference device, in milliseconds. */
    final double sampleMs;

    private Estimate(JSONObject json) throws JSONException {
        JSONObject all = json.getJSONObject("stages");
        for (Iterator<String> ids = all.keys(); ids.hasNext(); ) {
            String id = ids.next();
            JSONObject one = all.getJSONObject(id);
            Work work = new Work();
            work.kind = one.optString("kind", "cpu");
            work.seconds = one.has("cpu_s") ? one.getDouble("cpu_s") : one.getDouble("s");
            work.secondsFull = one.has("cpu_s_full") ? one.getDouble("cpu_s_full") : one.optDouble("s_full", -1);
            stages.put(id, work);
        }
        classFactor = json.getJSONObject("class_factor");
        efficiency = json.optDouble("parallel_efficiency", 0.9);
        ioShare = json.optDouble("io_share", 0.5);
        sampleMs = json.getJSONObject("reference").getDouble("sample_ms");
    }

    /**
     * The figures of the stage list in use: {@code estimate.json} for {@code pipeline.json},
     * {@code estimate-<name>.json} for {@code pipeline-<name>.json} (the stand-in list of the tests
     * has its own). Null for a stage list without figures.
     */
    static synchronized Estimate get(Context context) {
        String name = StageDef.asset(context).replaceFirst("^pipeline", "estimate");
        if (!LOADED.containsKey(name)) {
            String text;
            try {
                text = StageDef.readAsset(context, name);
            } catch (IOException absent) {
                LOADED.put(name, null);
                return null;
            }
            try {
                LOADED.put(name, parse(text));
            } catch (JSONException broken) {
                throw new IllegalStateException(name + ": " + broken.getMessage(), broken);
            }
        }
        return LOADED.get(name);
    }

    /** Figures from the text of an estimate file (tests). */
    static Estimate parse(String text) throws JSONException {
        return new Estimate(new JSONObject(text));
    }

    /** The factor from a calibration: the sample's time here over its time on the reference device. */
    double factorFromSample(long sampleMsHere) {
        return Math.max(0.2, sampleMsHere / Math.max(1.0, sampleMs));
    }

    private double work(String stageId, RunState state, double factor) {
        Work work = stages.get(stageId);
        if (work == null) {
            return 0;
        }
        boolean full = !"default".equals(state.generics);
        double seconds = full && work.secondsFull >= 0 ? work.secondsFull : work.seconds;
        if ("fixed".equals(work.kind)) {
            return seconds * 1000;
        }
        if ("io".equals(work.kind)) {
            return seconds * (1 + (factor - 1) * ioShare) * 1000;
        }
        if ("parallel".equals(work.kind)) {
            return seconds * factor / (Math.max(1, state.jobs) * efficiency) * 1000;
        }
        return seconds * factor * 1000;
    }

    private boolean measuresSpeed(String stageId) {
        Work work = stages.get(stageId);
        return work != null && ("cpu".equals(work.kind) || "parallel".equals(work.kind)) && !"calibrate".equals(stageId);
    }

    /** The factor in use: from finished stages when they add up to enough work, else from the sample, else from the class. */
    double factor(RunState state) {
        double actual = 0;
        double reference = 0;
        for (Map.Entry<String, RunState.Stage> entry : state.stages.entrySet()) {
            RunState.Stage stage = entry.getValue();
            if (RunState.STAGE_DONE.equals(stage.status) && stage.ms > 0 && stage.runs == 1 && measuresSpeed(entry.getKey())) {
                actual += stage.ms;
                reference += work(entry.getKey(), state, 1.0);
            }
        }
        if (reference >= 20000) {
            return actual / reference;
        }
        if (state.speedFactor > 0) {
            return state.speedFactor;
        }
        return classFactor.optDouble(state.deviceClass, 4.0);
    }

    /** Where the factor comes from, for the log: "stages", "sample" or "class". */
    String factorSource(RunState state) {
        double reference = 0;
        for (Map.Entry<String, RunState.Stage> entry : state.stages.entrySet()) {
            RunState.Stage stage = entry.getValue();
            if (RunState.STAGE_DONE.equals(stage.status) && stage.ms > 0 && stage.runs == 1 && measuresSpeed(entry.getKey())) {
                reference += work(entry.getKey(), state, 1.0);
            }
        }
        return reference >= 20000 ? "stages" : state.speedFactor > 0 ? "sample" : "class";
    }

    /** Milliseconds the rest of the run will take, as far as can be told now. */
    long leftMs(RunState state) {
        return leftMs(state, SystemClock.elapsedRealtime());
    }

    /** {@link #leftMs(RunState)} at the clock reading {@code now} (SystemClock.elapsedRealtime). */
    long leftMs(RunState state, long now) {
        double factor = factor(state);
        double left = 0;
        for (Map.Entry<String, RunState.Stage> entry : state.stages.entrySet()) {
            RunState.Stage stage = entry.getValue();
            if (RunState.STAGE_DONE.equals(stage.status)) {
                continue;
            }
            double predicted = work(entry.getKey(), state, factor);
            double share = stage.total > 0 ? Math.min(1.0, (double) stage.done / (double) stage.total) : 0;
            if (RunState.STAGE_RUNNING.equals(stage.status) && stage.attemptStart > 0) {
                left += runningLeft(stage, predicted, share, Math.max(0, now - stage.attemptStart));
            } else {
                left += predicted * (1 - share);
            }
        }
        return Math.round(left);
    }

    /**
     * What is left of the stage that is running, given its known work ({@code predicted}), the
     * share of its counter that is done and the time this attempt has run.
     *
     * <p>The counter alone misleads: the compile takes the largest files first, so the share of
     * files done runs behind the share of work done (halfway through its time it had counted a
     * sixth of its files), and a pace taken from it comes out far too long. The clock alone
     * misleads the other way when the stage is slower than its known work says. So the two are
     * averaged; once the clock has used up the prediction, the smaller of the counter's two
     * readings is taken.
     */
    static double runningLeft(RunState.Stage stage, double predicted, double share, double elapsed) {
        boolean counted = stage.total > 0;
        long moved = stage.done - stage.resumedFrom;
        double pace = counted && moved >= Math.max(3, stage.total / 50) && elapsed >= 3000
                ? elapsed * (stage.total - stage.done) / (double) moved : -1;
        if (predicted <= 0) {
            return Math.max(0, pace);                                   // a stage of unknown work: its own pace
        }
        double startShare = counted ? Math.min(1.0, (double) stage.resumedFrom / (double) stage.total) : 0;
        double byClock = predicted * (1 - startShare) - elapsed;
        if (!counted) {
            return Math.max(predicted * 0.05, byClock);
        }
        double byCount = predicted * (1 - share);
        if (byClock <= 0) {
            return pace >= 0 ? Math.min(pace, byCount) : byCount;
        }
        return (byCount + byClock) / 2;
    }

    /** Milliseconds a whole run would take from its start, for the text before a build. */
    long totalMs(RunState state) {
        double factor = state.speedFactor > 0 ? state.speedFactor : classFactor.optDouble(state.deviceClass, 4.0);
        double total = 0;
        for (String id : state.stages.keySet()) {
            total += work(id, state, factor);
        }
        return Math.round(total);
    }
}
