// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.content.Context;
import android.os.SystemClock;
import android.util.Log;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.HashMap;
import java.util.HashSet;
import java.util.Iterator;
import java.util.List;
import java.util.Map;
import java.util.Set;

/**
 * Test build only: runs named tools with given arguments in the app's own process tree, started
 * by the app's service, and writes what happened to a file. This is how the tools are proven
 * inside the app's sandbox without the screen.
 *
 * <pre>
 *   adb shell am start-foreground-service -n org.k2c.patcher/.PatchService \
 *       -a org.k2c.patcher.action.DEBUG_TOOL --es spec NAME
 * </pre>
 *
 * reads {@code files/debug/NAME.json} (private, put there with run-as) or else
 * {@code <external files>/debug/NAME.json}:
 * <pre>
 *   {"steps": [
 *     {"id": "hello", "tool": "dotnet", "args": ["${tools}/dotnet/hello.dll"], "env": {}, "cwd": "${work}",
 *      "timeout_s": 600},
 *     {"id": "raw", "argv": ["/system/bin/ls", "-l", "${tools}"]},
 *     {"id": "lib", "load": "${files}/x/libfoo.so"},
 *     {"id": "tools", "unpack": true}
 *   ]}
 * </pre>
 * and writes {@code debug/NAME.result.json} (rewritten after every step) and each step's output to
 * {@code debug/NAME.<id>.out}. {@code tool} takes the program, fixed arguments and environment
 * from the bundle's recipes ({@code tools.json}). Placeholders: {@code ${tools} ${libs} ${work}
 * ${files} ${ext}}. Every step is started through {@code libk2crun.so}, as the pipeline does.
 */
final class DebugTool {
    private static final String TAG = "K2CDebugTool";

    private DebugTool() {
    }

    static void run(Context context, String name) {
        File folder = new File(context.getExternalFilesDir(null), "debug");
        // A folder adb's shell made in the external files folder may be closed to the app (newer
        // Android): the app makes it itself, and a spec may also be put into the private
        // files/debug (run-as) instead.
        folder.mkdirs();
        File privateSpec = new File(context.getFilesDir(), "debug/" + name + ".json");
        File result = new File(folder, name + ".result.json");
        JSONObject report = new JSONObject();
        JSONArray done = new JSONArray();
        try {
            report.put("spec", name).put("finished", false).put("steps", done);
            JSONObject spec = new JSONObject(readText(privateSpec.isFile() ? privateSpec : new File(folder, name + ".json")));
            JSONArray steps = spec.getJSONArray("steps");
            write(result, report);
            for (int i = 0; i < steps.length(); i++) {
                JSONObject step = steps.getJSONObject(i);
                JSONObject outcome = new JSONObject().put("id", step.optString("id", "step" + i));
                try {
                    one(context, step, outcome, new File(folder, name + "." + outcome.getString("id") + ".out"));
                } catch (IOException | RuntimeException | UnsatisfiedLinkError failed) {
                    outcome.put("error", String.valueOf(failed));
                }
                Log.i(TAG, name + ": " + outcome);
                done.put(outcome);
                write(result, report);
                if (outcome.has("error") && step.optBoolean("stop_on_error", false)) {
                    break;
                }
            }
            report.put("finished", true);
            write(result, report);
        } catch (IOException | JSONException broken) {
            Log.e(TAG, name + " failed", broken);
            try {
                report.put("finished", true).put("error", String.valueOf(broken));
                write(result, report);
            } catch (JSONException | IOException ignored) {
                // nothing more to report with
            }
        }
    }

    private static void one(Context context, JSONObject step, JSONObject outcome, File output)
            throws IOException, JSONException {
        File work = new File(context.getFilesDir(), "debug-work/" + outcome.getString("id"));
        if (!step.optBoolean("keep_work", false)) {
            Runs.delete(work);
        }
        if (!work.isDirectory() && !work.mkdirs()) {
            throw new IOException("cannot create " + work);
        }
        Tools.prepare(work);
        long started = SystemClock.elapsedRealtime();
        if (step.optBoolean("unpack", false)) {
            JSONObject manifest = Tools.ensure(context, null);
            outcome.put("bundle", manifest.optString("id")).put("abi", Tools.abi(context))
                    .put("seconds", (SystemClock.elapsedRealtime() - started) / 1000.0);
            return;
        }
        if (step.has("load")) {
            // In this process: what the game's own start does with a library that was just linked.
            String path = Tools.fill(context, step.getString("load"), work);
            File file = new File(path);
            outcome.put("path", path).put("bytes", file.length()).put("writable_before", file.canWrite());
            if (step.optBoolean("read_only", true)) {
                file.setWritable(false, false);
            }
            outcome.put("writable", file.canWrite());
            System.load(path);
            outcome.put("loaded", true).put("seconds", (SystemClock.elapsedRealtime() - started) / 1000.0);
            return;
        }
        List<String> argv = new ArrayList<>();
        argv.add(new File(Tools.libs(context), Pipeline.LAUNCHER).getPath());
        Map<String, String> extra = new HashMap<>();
        if (step.has("tool")) {
            argv.addAll(Tools.argv(context, step.getString("tool"), work));
            extra.putAll(Tools.env(context, step.getString("tool"), work));
        }
        JSONArray args = step.optJSONArray(step.has("argv") ? "argv" : "args");
        for (int i = 0; args != null && i < args.length(); i++) {
            argv.add(Tools.fill(context, args.getString(i), work));
        }
        JSONObject env = step.optJSONObject("env");
        if (env != null) {
            for (Iterator<String> keys = env.keys(); keys.hasNext(); ) {
                String key = keys.next();
                extra.put(key, Tools.fill(context, env.getString(key), work));
            }
        }
        File cwd = new File(Tools.fill(context, step.optString("cwd", "${work}"), work));
        ProcessBuilder builder = new ProcessBuilder(argv).directory(cwd).redirectErrorStream(true);
        builder.environment().putAll(extra);
        outcome.put("argv", new JSONArray(argv));
        final Process process = builder.start();
        final long[] peaks = new long[4];          // largest VmHWM, largest sum of VmRSS, most processes, pid
        final long limit = started + (long) (step.optDouble("timeout_s", 1800) * 1000);
        final boolean[] timedOut = new boolean[1];
        Thread watcher = new Thread(new Runnable() {
            @Override
            public void run() {
                while (!Thread.currentThread().isInterrupted()) {
                    if (peaks[3] > 0) {
                        sample((int) peaks[3], peaks);
                    }
                    if (SystemClock.elapsedRealtime() > limit) {
                        timedOut[0] = true;
                        for (int pid : tree((int) peaks[3])) {
                            android.os.Process.killProcess(pid);
                        }
                        process.destroy();
                        return;
                    }
                    try {
                        Thread.sleep(300);
                    } catch (InterruptedException stop) {
                        return;
                    }
                }
            }
        }, "k2c-debug-watch");
        watcher.setDaemon(true);
        watcher.start();
        long bytes = 0;
        StringBuilder tail = new StringBuilder();
        try (OutputStream out = new FileOutputStream(output);
             BufferedReader lines = new BufferedReader(new InputStreamReader(process.getInputStream(), StandardCharsets.UTF_8))) {
            String line;
            while ((line = lines.readLine()) != null) {
                if (line.startsWith("@pid ") && peaks[3] == 0) {
                    try {
                        peaks[3] = Long.parseLong(line.substring(5).trim());
                    } catch (NumberFormatException ignored) {
                        // not the launcher's line
                    }
                    continue;
                }
                byte[] data = (line + "\n").getBytes(StandardCharsets.UTF_8);
                out.write(data);
                bytes += data.length;
                tail.append(line).append('\n');
                if (tail.length() > 6000) {
                    tail.delete(0, tail.length() - 4000);
                }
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
        watcher.interrupt();
        outcome.put("exit", exit).put("seconds", (SystemClock.elapsedRealtime() - started) / 1000.0)
                .put("peak_kb", peaks[0]).put("tree_rss_peak_kb", peaks[1]).put("most_processes", peaks[2])
                .put("timed_out", timedOut[0]).put("output_bytes", bytes).put("tail", tail.toString());
    }

    /** The process and everything it started (this app's processes only; /proc shows no others). */
    static List<Integer> tree(int root) {
        Map<Integer, Integer> parents = new HashMap<>();
        File[] entries = new File("/proc").listFiles();
        if (entries != null) {
            for (File entry : entries) {
                int pid;
                try {
                    pid = Integer.parseInt(entry.getName());
                } catch (NumberFormatException notAProcess) {
                    continue;
                }
                try {
                    String stat = readText(new File(entry, "stat"));
                    String[] fields = stat.substring(stat.lastIndexOf(')') + 2).split(" ");
                    parents.put(pid, Integer.parseInt(fields[1]));
                } catch (IOException | RuntimeException gone) {
                    // not ours, or gone
                }
            }
        }
        List<Integer> out = new ArrayList<>();
        Set<Integer> seen = new HashSet<>();
        out.add(root);
        seen.add(root);
        for (int i = 0; i < out.size(); i++) {
            for (Map.Entry<Integer, Integer> entry : parents.entrySet()) {
                if (entry.getValue().equals(out.get(i)) && seen.add(entry.getKey())) {
                    out.add(entry.getKey());
                }
            }
        }
        return out;
    }

    private static void sample(int root, long[] peaks) {
        long sum = 0;
        int count = 0;
        for (int pid : tree(root)) {
            long[] memory = Pipeline.readMemory(pid);
            if (memory != null) {
                peaks[0] = Math.max(peaks[0], memory[0]);
                sum += memory[1];
                count++;
            }
        }
        peaks[1] = Math.max(peaks[1], sum);
        peaks[2] = Math.max(peaks[2], count);
    }

    static String readText(File file) throws IOException {
        try (InputStream in = new FileInputStream(file)) {
            java.io.ByteArrayOutputStream out = new java.io.ByteArrayOutputStream();
            byte[] buffer = new byte[8192];
            int count;
            while ((count = in.read(buffer)) > 0) {
                out.write(buffer, 0, count);
            }
            return new String(out.toByteArray(), StandardCharsets.UTF_8);
        }
    }

    private static void write(File file, JSONObject json) throws IOException, JSONException {
        File folder = file.getParentFile();
        if (!folder.isDirectory()) {
            folder.mkdirs();
        }
        File fresh = new File(file.getPath() + ".new");
        try (OutputStream out = new FileOutputStream(fresh)) {
            out.write(json.toString(1).getBytes(StandardCharsets.UTF_8));
        }
        if (!fresh.renameTo(file)) {
            throw new IOException("cannot write " + file);
        }
    }
}
