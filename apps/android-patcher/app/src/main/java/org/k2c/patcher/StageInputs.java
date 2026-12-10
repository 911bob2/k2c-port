// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.os.Build;

import java.io.File;
import java.io.IOException;
import java.util.Arrays;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * The values of the inputs a stage can read (StagePlan.INPUTS), for a run about to start, and the
 * plan that follows from them: which stages are left as an earlier run left them.
 */
final class StageInputs {
    private StageInputs() {
    }

    /** The values of every input for this run. Cheap: sizes and dates of files, never their contents (except small ones). */
    static Map<String, String> collect(Context context, RunState state) {
        Map<String, String> out = new LinkedHashMap<>();
        String abi = state.abi == null || state.abi.isEmpty() ? Tools.abi(context) : state.abi;
        String dlc = Arrays.toString(PhoneBuildConfig.ownedDlc(context, state));
        out.put("game", state.source + " | " + expectedCopy(context) + " | " + copyOnDevice(context)
                + ("steam".equals(state.source) ? " | dlc " + dlc : ""));
        out.put("patch", patch(context));
        out.put("tools", "tools " + toolsId(context) + " | app " + appVersion(context));
        out.put("abi", abi);
        out.put("options", "target " + state.target + " | relay " + state.relay + " | generics " + state.generics
                + " | dlc " + dlc + " | fake build " + state.fakePhonebuild);
        out.put("device", Build.FINGERPRINT + " | " + Build.SUPPORTED_ABIS.length + " | ram " + state.ramMb);
        return out;
    }

    /** The game version and Steam manifest the copy must match (depot.json), or "none". */
    private static String expectedCopy(Context context) {
        try {
            org.json.JSONObject depot = new org.json.JSONObject(StageDef.readAsset(context, "depot.json"));
            return depot.optString("game_version") + " " + depot.optString("manifest");
        } catch (IOException | org.json.JSONException none) {
            return "none";
        }
    }

    /** Which copy is on the device: the size and date of its marker file and of Info.plist. A new copy changes them. */
    private static String copyOnDevice(Context context) {
        File depot = LocalDepot.find(context);
        if (depot == null) {
            return "no copy";
        }
        File marker = new File(depot, LocalDepot.MARKER);
        File plist = new File(depot, "KingdomTwoCrowns.app/Contents/Info.plist");
        return depot.getPath() + " " + marker.length() + "@" + marker.lastModified() + " " + plist.length() + "@" + plist.lastModified();
    }

    /** A downloaded patch bundle's version and the hash of its manifest (which holds every file's hash); else the app's own patch. */
    private static String patch(Context context) {
        if (PatchOverlay.active(context)) {
            try {
                String manifest = DebugTool.readText(new File(PatchOverlay.dir(context), "patch.json"));
                String version = new org.json.JSONObject(manifest).optString("patch_version");
                return "bundle " + version + " " + StagePlan.sha256(manifest);
            } catch (IOException | org.json.JSONException unreadable) {
                return "bundle unreadable";
            }
        }
        return "inside the app " + BuildConfig.PATCH_VERSION + " | tools " + toolsId(context);
    }

    static String toolsId(Context context) {
        String id = Tools.wantedId(context);
        return id == null ? "none" : id;
    }

    private static String appVersion(Context context) {
        try {
            PackageInfo info = context.getPackageManager().getPackageInfo(context.getPackageName(), 0);
            return info.versionName + " (" + info.getLongVersionCode() + ")";
        } catch (PackageManager.NameNotFoundException impossible) {
            return "?";
        }
    }

    /** ${placeholders} of a stage's outputs. */
    static String fill(Context context, RunState state, String text) {
        File depot = LocalDepot.find(context);
        String abi = state.abi == null || state.abi.isEmpty() ? Tools.abi(context) : state.abi;
        return text.replace("${files}", context.getFilesDir().getPath())
                .replace("${unity}", PhoneBuildConfig.unityRoot(context).getPath())
                .replace("${tools}", Tools.dir(context).getPath())
                .replace("${abi}", abi)
                .replace("${target}", state.target == null || state.target.isEmpty() ? "android" : state.target)
                .replace("${depot}", depot == null ? "/nonexistent" : depot.getPath());
    }

    /** Whether every output of a stage is on the device. */
    static boolean outputsPresent(Context context, RunState state, StageDef def) {
        if (def.outputs == null) {
            return false;
        }
        for (String output : def.outputs) {
            if (!new File(fill(context, state, output)).exists()) {
                return false;
            }
        }
        return true;
    }

    /**
     * Mark the stages of a fresh run that need not run as done and left out ("skipped"), and give
     * every stage its fingerprint. {@code all}: every stage of the stage list (a run limited to a
     * few stages still needs the fingerprints of what they need). Returns the ids left out.
     */
    static Set<String> plan(final Context context, LinkedHashMap<String, StageDef> all, final RunState state) {
        List<StageDef> forTarget = StageDef.forTarget(all, state.target);
        Map<String, String> prints = StagePlan.fingerprints(forTarget, collect(context, state));
        List<StageDef> mine = new java.util.ArrayList<>();
        for (StageDef def : forTarget) {
            if (state.stages.containsKey(def.id)) {
                mine.add(def);
            }
        }
        Set<String> skip = StagePlan.skippable(mine, prints, StageRecord.fingerprints(context), new StagePlan.Outputs() {
            @Override
            public boolean present(StageDef def) {
                return outputsPresent(context, state, def);
            }
        });
        synchronized (state) {
            for (Map.Entry<String, RunState.Stage> entry : state.stages.entrySet()) {
                RunState.Stage stage = entry.getValue();
                stage.fingerprint = prints.get(entry.getKey()) == null ? "" : prints.get(entry.getKey());
                if (skip.contains(entry.getKey())) {
                    stage.status = RunState.STAGE_DONE;
                    stage.skipped = true;
                }
            }
            if (skip.contains("calibrate")) {
                state.speedFactor = StageRecord.speedFactor(context);
            }
        }
        return skip;
    }
}
