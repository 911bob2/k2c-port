// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;

/**
 * The settings of a run as the build's Python reads them ({@code k2c/phonebuild.py},
 * docs/patchers/phone-patcher-build.md): one JSON file, written before every stage that is run as
 * {@code python -m k2c.phonebuild stage <id> --config <file>}. Nothing is searched for by the
 * build; everything it is given is named here.
 *
 * <pre>
 *   depot          the folder of the game copy (it holds KingdomTwoCrowns.app)
 *   use_anyway     true when the copy did not pass the app's check against depot.json and the
 *                  player chose to build with it anyway (CopyCheck); false otherwise. The build
 *                  stops on a copy of another game version unless it is true
 *   unity          the folder of Unity's parts, with the sub-paths of the editor's Data folder
 *   parts          what the patcher ships: files/tools/parts (prebuilt mod and plans, own dex, shell.apk)
 *   tools          dotnet (runtime/ and host/, and phonepatch/), clang (bin/, lib/), python, java
 *                  (the tool jars and android.jar), phonepatch, glslang, sysroot, rt, java_vm,
 *                  and dotnet_host: the words that start a .NET program here
 *                  ("libk2cdotnet.so &lt;app.dll&gt; ..."), because an app cannot start the
 *                  starter programs the build writes into its work folder
 *   work, out      folders of the run
 *   abi            the ABI to build the game for: this device's, unless the run names another
 *   dlc            Steam app ids of the DLC the account owns (from the sign-in), as numbers
 *   relay          the relay's address without a key (a closed server's key is never built in), or
 *                  null for the build's default
 *   release_url    the release file the game's patch notice reads: the patcher's own release
 *                  address, or null (the game then asks the relay's host for /release.json)
 *   jobs, memory_mb, low_memory, generics
 *                  compilers at once, the memory they may use together, one big step at a time
 *                  on a low-end device, "full" (full generic sharing: less to compile) or "default"
 *   key            the signing key's PKCS#12 file; its password is in the stage's environment
 *                  (K2C_KS_PASS), never in this file
 *   target, ram_mb, convert_heap_mb, device_class, logs, key_alias, key_password_env
 *                  for the stages that want them
 * </pre>
 */
final class PhoneBuildConfig {
    static final String PASSWORD_VARIABLE = "K2C_KS_PASS";

    private PhoneBuildConfig() {
    }

    static File file(Context context) {
        return new File(Runs.runDir(context), "phonebuild.json");
    }

    /** A folder the app fills itself, or (test build) one pushed to the external files folder. */
    private static File fetched(Context context, String name) {
        File own = new File(context.getFilesDir(), name);
        File pushed = new File(context.getExternalFilesDir(null), name);
        return !own.exists() && pushed.exists() && Tools.debuggable(context) ? pushed : own;
    }

    /** Where Unity's parts are fetched to: laid out like a Unity install, {@code Editor/Data/...}. */
    static File unityRoot(Context context) {
        return fetched(context, "unity");
    }

    /** Unity's parts as the build reads them: the folder with the sub-paths of the editor's Data folder. */
    static File unityFolder(Context context) {
        File root = unityRoot(context);
        File data = new File(root, "Editor/Data");
        return data.isDirectory() || !new File(root, "il2cpp").isDirectory() ? data : root;
    }

    /**
     * The folder of the Java tools as the build wants it: the bundle's jars, and beside them
     * android.jar, the small jar of API signatures the bundle carries in place of the SDK's file.
     */
    static File javaFolder(Context context) {
        return new File(Tools.dir(context), "java");
    }

    static JSONObject build(Context context, RunState state) throws JSONException {
        File depot = LocalDepot.find(context);
        File tools = Tools.dir(context);
        File libs = Tools.libs(context);
        JSONArray dlc = new JSONArray();
        for (int id : ownedDlc(context, state)) {
            if (id > 0) {
                dlc.put(id);
            }
        }
        long ramMb = state.ramMb > 0 ? state.ramMb : 4096;
        boolean relay = state.relay != null && (state.relay.startsWith("ws://") || state.relay.startsWith("wss://"));
        String release = new Choices(context).getReleaseUrl().trim();
        boolean releaseKnown = (release.startsWith("https://") || release.startsWith("http://")) && release.indexOf('@') < 0;
        JSONObject toolFolders = new JSONObject()
                .put("dotnet", new File(tools, "dotnet").getPath())
                .put("dotnet_host", new JSONArray().put(new File(libs, "libk2cdotnet.so").getPath()))
                .put("phonepatch", new File(tools, "dotnet/phonepatch").getPath())
                .put("clang", new File(tools, "tc").getPath())
                .put("sysroot", new File(tools, "ndk/sysroot").getPath())
                .put("rt", new File(tools, "ndk/rt").getPath())
                .put("python", new File(tools, "python").getPath())
                .put("glslang", new File(tools, "bin/glslangValidator").getPath())
                .put("java", javaFolder(context).getPath())
                .put("java_vm", new JSONArray().put("dalvikvm"))
                .put("root", tools.getPath()).put("libs", libs.getPath())
                .put("manifest", new File(tools, "tools.json").getPath());
        return new JSONObject().put("version", 1)
                .put("target", state.target)
                .put("abi", state.abi == null || state.abi.isEmpty() ? Tools.abi(context) : state.abi)
                .put("depot", depot == null ? "" : depot.getPath())
                .put("use_anyway", LocalDepot.usedAnyway(context))
                .put("unity", unityFolder(context).getPath())
                .put("parts", PatchOverlay.parts(context).getPath())
                .put("tools", toolFolders)
                .put("work", new File(Runs.runDir(context), "work").getPath())
                .put("out", Runs.outDir(context).getPath())
                .put("logs", Runs.logDir(context).getPath())
                .put("dlc", dlc)
                .put("relay", relay ? state.relay : JSONObject.NULL)
                .put("release_url", releaseKnown ? release : JSONObject.NULL)
                .put("jobs", Math.max(1, state.jobs))
                .put("memory_mb", (int) Math.max(700, ramMb - 2560))
                .put("ram_mb", ramMb)
                .put("low_memory", state.diskBackedHeap)
                .put("convert_heap_mb", state.convertHeapMb)
                .put("device_class", state.deviceClass)
                .put("generics", "default".equals(state.generics) ? "default" : "full")
                // Storage is what a phone is short of: what a later stage does not read is deleted
                // as soon as the stage that reads it is done.
                .put("keep_intermediates", false)
                .put("key", SigningKey.storeFile(context).getPath())
                .put("key_alias", SigningKey.ALIAS)
                .put("key_password_env", PASSWORD_VARIABLE);
    }

    static File write(Context context, RunState state) throws IOException {
        File file = file(context);
        try (OutputStream out = new FileOutputStream(file)) {
            out.write(build(context, state).toString(1).getBytes(StandardCharsets.UTF_8));
        } catch (JSONException impossible) {
            throw new IOException(impossible);
        }
        return file;
    }

    /**
     * The DLC to enable: exactly what the Steam sign-in found the account to own
     * ({@code files/steam/owned.json}), and nothing else: no list can be passed to a build, not
     * even by the test build (the made-up Steam's licence list is how tests reach DLC).
     */
    static int[] ownedDlc(Context context, RunState state) {
        if (!"steam".equals(state.source)) {
            // A game copy the player brought: which DLC the account owns cannot be told from
            // files, so the build has the base game. Only the sign-in route enables DLC.
            return new int[0];
        }
        try {
            JSONObject owned = new JSONObject(DebugTool.readText(new File(context.getFilesDir(), "steam/owned.json")));
            JSONArray dlc = owned.getJSONArray("dlc");
            int[] ids = new int[dlc.length()];
            for (int i = 0; i < ids.length; i++) {
                ids[i] = dlc.getInt(i);
            }
            return ids;
        } catch (IOException | JSONException none) {
            return new int[0];
        }
    }
}
