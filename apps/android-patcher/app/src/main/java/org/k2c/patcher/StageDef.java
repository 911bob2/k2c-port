// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;

/**
 * One stage of the pipeline, as data ({@code assets/pipeline.json}): what it is called, how much
 * of the overall bar it is, whether an interrupted run of it can go on, which outputs it needs
 * and the command that does it.
 */
final class StageDef {
    final String id;
    final String title;
    final double weight;
    final boolean resumable;
    /** The targets ("android", "web") whose runs include this stage. */
    final List<String> targets;
    /** Ids of the stages whose results this one reads. */
    final List<String> needs;
    /** "@tool:name", "@builtin:name", "@phonebuild:stage" or "@phoneweb:stage", then arguments with ${placeholders}. */
    final List<String> command;
    /**
     * What the stage reads besides the results of the stages it needs (StagePlan.INPUTS): the
     * values go into its fingerprint, so a change of any of them runs it again.
     */
    final List<String> inputs;
    /**
     * Files that hold its results and outlive a run, with ${placeholders}. A stage with an
     * unchanged fingerprint whose outputs are all there is not run again. Null: its results do not
     * outlive a run (they are in the work folder), so it always runs.
     */
    final List<String> outputs;

    private StageDef(JSONObject json) throws JSONException {
        id = json.getString("id");
        title = json.getString("title");
        weight = json.getDouble("weight");
        resumable = json.getBoolean("resumable");
        targets = strings(json.getJSONArray("targets"));
        needs = strings(json.getJSONArray("needs"));
        command = strings(json.getJSONArray("command"));
        inputs = json.has("inputs") ? strings(json.getJSONArray("inputs")) : new ArrayList<String>();
        outputs = json.has("outputs") ? strings(json.getJSONArray("outputs")) : null;
        if (command.isEmpty() || weight <= 0 || targets.isEmpty()) {
            throw new JSONException("stage " + id + " has no command, no weight or no target");
        }
        for (String input : inputs) {
            if (!StagePlan.INPUTS.contains(input)) {
                throw new JSONException("stage " + id + " reads an unknown input: " + input);
            }
        }
    }

    private static List<String> strings(JSONArray array) throws JSONException {
        List<String> out = new ArrayList<>();
        for (int i = 0; i < array.length(); i++) {
            out.add(array.getString(i));
        }
        return out;
    }

    boolean builtin() {
        return command.get(0).startsWith("@builtin:");
    }

    /** A stage of the build's Python: {@code python -m k2c.phonebuild stage <id> --config <file>}. */
    boolean phonebuild() {
        return command.get(0).startsWith("@phonebuild:");
    }

    /** A stage of the browser build's Python: {@code python -m k2c.phoneweb stage <id> --config <file>}. */
    boolean phoneweb() {
        return command.get(0).startsWith("@phoneweb:");
    }

    /** Either of the two: a stage of the build's Python, given the app's settings file. */
    boolean python() {
        return phonebuild() || phoneweb();
    }

    /** The Python module of such a stage. */
    String pythonModule() {
        return phoneweb() ? "k2c.phoneweb" : "k2c.phonebuild";
    }

    /** The stage's own name in that module (the part after the colon). */
    String pythonStage() {
        String first = command.get(0);
        return first.substring(first.indexOf(':') + 1);
    }

    /**
     * Where the module leaves its figures for the stage, under the run's work folder: phonebuild
     * in {@code stages/<id>.json}, phoneweb in its own folder, {@code web/stages/web-<id>.json}.
     */
    String markerPath() {
        return phoneweb() ? "web/stages/web-" + pythonStage() + ".json" : "stages/" + pythonStage() + ".json";
    }

    /** Preference (file "switches") that names another stage list than pipeline.json; test build only. */
    static final String PIPELINE_SWITCH = "pipeline";

    /** The asset of the stage list in use: pipeline.json, or pipeline-<name>.json when a test chose one. */
    static String asset(Context context) {
        String name = Tools.debuggable(context)
                ? context.getSharedPreferences("switches", Context.MODE_PRIVATE).getString(PIPELINE_SWITCH, "") : "";
        return name == null || !name.matches("[a-z0-9-]+") ? "pipeline.json" : "pipeline-" + name + ".json";
    }

    /** Whether a run for {@code target} ("android", "web" or "both") includes this stage. */
    boolean inTarget(String target) {
        return "both".equals(target) || targets.contains(target);
    }

    static String readAsset(Context context, String name) throws IOException {
        try (InputStream in = context.getAssets().open(name)) {
            ByteArrayOutputStream out = new ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            int count;
            while ((count = in.read(buffer)) > 0) {
                out.write(buffer, 0, count);
            }
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    /** Every stage, in order, by id. A stage that needs a later or unknown stage is an error. */
    static LinkedHashMap<String, StageDef> loadAll(Context context) {
        try {
            return parse(readAsset(context, asset(context)));
        } catch (IOException | JSONException broken) {
            throw new IllegalStateException("pipeline.json: " + broken.getMessage(), broken);
        }
    }

    /** The stages of a stage list's text, in order and checked. */
    static LinkedHashMap<String, StageDef> parse(String text) throws JSONException {
        JSONArray array = new JSONObject(text).getJSONArray("stages");
        LinkedHashMap<String, StageDef> all = new LinkedHashMap<>();
        for (int i = 0; i < array.length(); i++) {
            StageDef def = new StageDef(array.getJSONObject(i));
            for (String need : def.needs) {
                if (!all.containsKey(need)) {
                    throw new JSONException("stage " + def.id + " needs " + need + ", which does not come before it");
                }
            }
            if (all.put(def.id, def) != null) {
                throw new JSONException("stage " + def.id + " is defined twice");
            }
        }
        return all;
    }

    /** The stages of a run for {@code target}, in order. */
    static List<StageDef> forTarget(Map<String, StageDef> all, String target) {
        List<StageDef> out = new ArrayList<>();
        for (StageDef def : all.values()) {
            if (def.inTarget(target)) {
                out.add(def);
            }
        }
        return out;
    }
}
