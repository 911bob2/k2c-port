// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.app.ActivityManager;
import android.content.Context;
import android.os.Build;
import android.os.StatFs;

import org.json.JSONArray;
import org.json.JSONException;
import org.json.JSONObject;

import java.io.IOException;
import java.util.Locale;

/**
 * What the device is and what that means for a build: memory, cores, chip and free storage,
 * mapped to a class (low-end, mid-range, high-end) by {@code assets/device_classes.json}. The
 * class decides how many compilers run at once and whether the big single steps keep their
 * memory on storage.
 */
final class DeviceCheck {
    static final double GIB = 1024.0 * 1024.0 * 1024.0;
    /** The most of the required space that downloads already on the phone may stand for. */
    static final double DOWNLOADS_GIB = 3.5;

    double ramGib;
    int cores;
    String chip;
    double freeGib;
    String classId;
    String classTitle;
    int jobs;
    boolean diskBackedHeap;
    int convertHeapMb;
    boolean warn;
    double requiredFreeGib;

    /** Read the device and classify it. {@code fakeRamGib} above 0 replaces the measured memory (tests). */
    static DeviceCheck read(Context context, String target, double fakeRamGib) {
        DeviceCheck check = new DeviceCheck();
        ActivityManager.MemoryInfo memory = new ActivityManager.MemoryInfo();
        ((ActivityManager) context.getSystemService(Context.ACTIVITY_SERVICE)).getMemoryInfo(memory);
        check.ramGib = fakeRamGib > 0 ? fakeRamGib : memory.totalMem / GIB;
        check.cores = Math.max(1, Runtime.getRuntime().availableProcessors());
        check.chip = chipName();
        StatFs storage = new StatFs(context.getFilesDir().getPath());
        check.freeGib = storage.getAvailableBytes() / GIB;
        try {
            JSONObject spec = new JSONObject(StageDef.readAsset(context, "device_classes.json"));
            check.classify(spec);
            // The figure counts the downloads (game copy, Unity's parts, tools: about 3.1 GB). Once
            // they are on the phone their space is taken already: asking for it again stopped step 5
            // on a phone that had room for the build itself.
            double present = Math.min(DOWNLOADS_GIB, (Shared.size(LocalDepot.find(context))
                    + Shared.size(PhoneBuildConfig.unityRoot(context)) + Shared.size(Tools.dir(context))) / GIB);
            check.requiredFreeGib = Math.max(0, spec.getJSONObject("required_free_gib").optDouble(target, 16) - present);
        } catch (IOException | JSONException broken) {
            throw new IllegalStateException("device_classes.json: " + broken.getMessage(), broken);
        }
        return check;
    }

    /**
     * The same rule as {@code device_class()} in k2c/patcherapp.py: the first class whose memory
     * limit holds the device; jobs are what the memory left after a reserve pays for, at most the
     * class's limit and one fewer than the cores.
     */
    void classify(JSONObject spec) throws JSONException {
        JSONArray classes = spec.getJSONArray("classes");
        JSONObject chosen = classes.getJSONObject(classes.length() - 1);
        for (int i = 0; i < classes.length(); i++) {
            JSONObject one = classes.getJSONObject(i);
            if (one.isNull("max_ram_gib") || ramGib <= one.getDouble("max_ram_gib")) {
                chosen = one;
                break;
            }
        }
        classId = chosen.getString("id");
        classTitle = chosen.getString("title");
        diskBackedHeap = chosen.getBoolean("disk_backed_heap");
        convertHeapMb = chosen.getInt("convert_heap_mb");
        warn = chosen.getBoolean("warn");
        int byMemory = (int) Math.floor((ramGib - spec.getDouble("reserve_gib")) / spec.getDouble("job_memory_gib"));
        jobs = Math.max(1, Math.min(Math.min(chosen.getInt("max_jobs"), Math.max(1, cores - 1)), byMemory));
    }

    boolean enoughStorage() {
        return freeGib >= requiredFreeGib;
    }

    String deviceLine() {
        return String.format(Locale.ROOT, "Memory %.1f GB · %d cores · %s", ramGib, cores, chip);
    }

    String storageLine() {
        return String.format(Locale.ROOT, "Free storage %.1f GB · this build needs about %.0f GB", freeGib, requiredFreeGib);
    }

    String classLine() {
        String plan = jobs == 1 ? "one compiler at a time" : jobs + " compilers at a time";
        if (diskBackedHeap) {
            plan += ", the big steps keep their memory on storage";
        }
        return "Device class: " + classTitle + " · " + plan;
    }

    private static String chipName() {
        if (Build.VERSION.SDK_INT >= 31) {
            String maker = Build.SOC_MANUFACTURER;
            String model = Build.SOC_MODEL;
            if (model != null && !model.isEmpty() && !Build.UNKNOWN.equals(model)) {
                return (maker == null || Build.UNKNOWN.equals(maker) ? "" : maker + " ") + model;
            }
        }
        return Build.HARDWARE == null || Build.HARDWARE.isEmpty() ? "unknown chip" : Build.HARDWARE;
    }
}
