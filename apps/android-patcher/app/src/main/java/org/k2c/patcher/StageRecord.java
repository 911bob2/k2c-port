// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;

import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.util.Collection;
import java.util.Iterator;
import java.util.LinkedHashMap;
import java.util.Map;

/**
 * What the stages that ended well were run with ({@code files/stages.json}), kept across runs so
 * that a later run leaves out what has not changed (StagePlan). It lies outside {@code files/run},
 * which a new run deletes:
 *
 * <pre>
 *     {"stages": {"source": {"fingerprint": "...", "at": 1765180000000}, ...},
 *      "speed_factor": 1.07, "speed_from": "sample"}
 * </pre>
 *
 * The speed factor is this device's, as the calibration (or, better, a finished build) measured
 * it; it belongs to the calibration's record and is forgotten with it.
 */
final class StageRecord {
    private StageRecord() {
    }

    static File file(Context context) {
        return new File(context.getFilesDir(), "stages.json");
    }

    private static JSONObject read(Context context) {
        File file = file(context);
        if (!file.isFile()) {
            return new JSONObject();
        }
        try {
            return new JSONObject(DebugTool.readText(file));
        } catch (IOException | JSONException unreadable) {
            return new JSONObject();       // an unreadable record is no record: everything runs
        }
    }

    private static void write(Context context, JSONObject json) {
        File file = file(context);
        File fresh = new File(file.getPath() + ".new");
        try (FileOutputStream out = new FileOutputStream(fresh)) {
            out.write(json.toString().getBytes(StandardCharsets.UTF_8));
            out.getFD().sync();
        } catch (IOException failed) {
            return;                         // without a record the next run runs everything
        }
        if (!fresh.renameTo(file)) {
            fresh.delete();
        }
    }

    /** Stage id to the fingerprint it last ended well with. */
    static synchronized Map<String, String> fingerprints(Context context) {
        Map<String, String> out = new LinkedHashMap<>();
        JSONObject stages = read(context).optJSONObject("stages");
        if (stages != null) {
            for (Iterator<String> ids = stages.keys(); ids.hasNext(); ) {
                String id = ids.next();
                JSONObject one = stages.optJSONObject(id);
                if (one != null && !one.optString("fingerprint").isEmpty()) {
                    out.put(id, one.optString("fingerprint"));
                }
            }
        }
        return out;
    }

    /** A stage ended well with this fingerprint. */
    static synchronized void put(Context context, String id, String fingerprint) {
        if (fingerprint == null || fingerprint.isEmpty()) {
            return;
        }
        JSONObject json = read(context);
        try {
            JSONObject stages = json.optJSONObject("stages");
            if (stages == null) {
                stages = new JSONObject();
                json.put("stages", stages);
            }
            stages.put(id, new JSONObject().put("fingerprint", fingerprint).put("at", System.currentTimeMillis()));
        } catch (JSONException impossible) {
            return;
        }
        write(context, json);
    }

    /** Forget these stages: they are running again, or what they made is gone. */
    static synchronized void forget(Context context, Collection<String> ids) {
        JSONObject json = read(context);
        JSONObject stages = json.optJSONObject("stages");
        boolean changed = false;
        for (String id : ids) {
            if (stages != null && stages.remove(id) != null) {
                changed = true;
            }
            if ("calibrate".equals(id) && json.has("speed_factor")) {
                json.remove("speed_factor");
                json.remove("speed_from");
                changed = true;
            }
        }
        if (changed) {
            write(context, json);
        }
    }

    static synchronized void clear(Context context) {
        file(context).delete();
    }

    /** The device's speed factor as last measured, or 0. */
    static synchronized double speedFactor(Context context) {
        return read(context).optDouble("speed_factor", 0);
    }

    /** Where the kept factor comes from: "sample" (the calibration) or "stages" (a finished build), or "". */
    static synchronized String speedFrom(Context context) {
        return read(context).optString("speed_from");
    }

    static synchronized void setSpeed(Context context, double factor, String from) {
        if (!(factor > 0)) {
            return;
        }
        JSONObject json = read(context);
        try {
            json.put("speed_factor", factor).put("speed_from", from);
        } catch (JSONException impossible) {
            return;
        }
        write(context, json);
    }
}
