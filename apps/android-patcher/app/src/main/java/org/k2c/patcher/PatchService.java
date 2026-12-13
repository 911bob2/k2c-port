// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.PowerManager;
import android.os.SystemClock;
import android.util.Log;

import java.util.LinkedHashMap;
import java.util.Locale;

/**
 * Owns a run. The build goes on while the screen is closed: a foreground service with a
 * progress notification, the device kept awake. If Android kills the process, the service is
 * started again and takes the run up from the state on disk.
 */
public final class PatchService extends Service implements Pipeline.Listener {
    static final String TAG = "K2CPatcher";
    static final String ACTION_START = "org.k2c.patcher.action.START";
    static final String ACTION_RESUME = "org.k2c.patcher.action.RESUME";
    static final String ACTION_CANCEL = "org.k2c.patcher.action.CANCEL";
    /** Test build only: run the steps of a spec file in the app's own process tree (see DebugTool). */
    static final String ACTION_DEBUG_TOOL = "org.k2c.patcher.action.DEBUG_TOOL";
    static final String EXTRA_TARGET = "target";
    static final String EXTRA_SOURCE = "source";
    static final String EXTRA_FAKE_SPEED = "fake_speed";
    static final String EXTRA_FAIL_STAGE = "fail_stage";
    static final String EXTRA_FAIL_AT = "fail_at";
    static final String EXTRA_FAKE_RAM = "fake_ram_gib";
    /** Stage ids, comma separated: run only these (the download step: "source,tools,unity"). */
    static final String EXTRA_ONLY = "only";
    /** With EXTRA_ONLY: the run's kind, "prepare" (the default) or "measure" (step 5's calibration). */
    static final String EXTRA_KIND = "kind";
    /** On the notification's intent: open the run's screen. */
    static final String EXTRA_SHOW = "show";
    private static final String CHANNEL = "run";
    private static final int NOTIFICATION = 1;

    private final Handler main = new Handler(Looper.getMainLooper());
    private LinkedHashMap<String, StageDef> defs;
    private volatile Pipeline pipeline;
    private Thread worker;
    private PowerManager.WakeLock wakeLock;
    private long lastNotifiedAt;
    private int debugRuns;

    static Intent start(Context context, String target, String source) {
        return new Intent(context, PatchService.class).setAction(ACTION_START)
                .putExtra(EXTRA_TARGET, target).putExtra(EXTRA_SOURCE, source);
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        defs = StageDef.loadAll(this);
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        manager.createNotificationChannel(new NotificationChannel(CHANNEL, getString(R.string.channel_run),
                NotificationManager.IMPORTANCE_LOW));
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent == null ? ACTION_RESUME : intent.getAction();
        if (ACTION_START.equals(action) && (worker == null || !worker.isAlive())) {
            if (Tools.debuggable(this)) {
                // The test build takes the run's switches with the start itself (adb, no screen).
                android.content.SharedPreferences.Editor switches = getSharedPreferences("switches", MODE_PRIVATE).edit();
                for (String name : new String[] {StageDef.PIPELINE_SWITCH, "relay", "generics", "abi", "unity_mirror"}) {
                    String value = intent.getStringExtra(name);
                    if (value != null) {
                        if (value.isEmpty() || value.equals("-")) {
                            switches.remove(name);
                        } else {
                            switches.putString(name, value);
                        }
                    }
                }
                if (intent.hasExtra("phonebuild_fake")) {
                    switches.putBoolean("phonebuild_fake", "1".equals(String.valueOf(intent.getExtras().get("phonebuild_fake"))));
                }
                if (intent.hasExtra("unity_consent")) {
                    switches.putBoolean("unity_consent", "1".equals(String.valueOf(intent.getExtras().get("unity_consent"))));
                }
                switches.commit();
            }
            defs = StageDef.loadAll(this);      // a test may have chosen another stage list since onCreate
        }
        if (ACTION_CANCEL.equals(action)) {
            cancel();
            return START_NOT_STICKY;
        }
        if (ACTION_DEBUG_TOOL.equals(action)) {
            debugTool(intent.getStringExtra("spec"));
            return START_NOT_STICKY;
        }
        if (worker != null && worker.isAlive()) {
            return START_STICKY;            // a run is going on already
        }
        RunState state;
        final boolean fresh = ACTION_START.equals(action);
        if (fresh) {
            String target = intent.getStringExtra(EXTRA_TARGET);
            target = target == null ? "android" : target;
            if (!"android".equals(target) && !browserOffered(this)) {
                target = "android";             // the browser stages are not reachable in a build that does not offer them
            }
            String source = intent.getStringExtra(EXTRA_SOURCE) == null ? "local" : intent.getStringExtra(EXTRA_SOURCE);
            String only = intent.getStringExtra(EXTRA_ONLY);
            String kind = only == null || only.isEmpty() ? "build"
                    : "measure".equals(intent.getStringExtra(EXTRA_KIND)) ? "measure" : "prepare";
            Pipeline.killLeftover(storedPid());
            Runs.delete(Runs.runDir(this));
            if ("build".equals(kind)) {
                Runs.deleteResults(this);     // a run that only fetches or measures leaves the last build's results
            }
            state = newState(this, defs, target, source, only, kind, intent.getDoubleExtra(EXTRA_FAKE_RAM, 0));
            state.fakeSpeed = intent.getDoubleExtra(EXTRA_FAKE_SPEED, 1.0);
            state.failStage = intent.getStringExtra(EXTRA_FAIL_STAGE) == null ? "" : intent.getStringExtra(EXTRA_FAIL_STAGE);
            state.failAt = intent.getIntExtra(EXTRA_FAIL_AT, -1);
            // The plan (which stages are left out) runs on the worker below: it reads the game
            // copy's record and every listed file's size and time, and a patch bundle's first
            // look verifies its signature and hashes its files. None of that on the main thread.
        } else {
            state = RunState.load(Runs.stateFile(this));
            if (state == null || !(RunState.RUNNING.equals(state.status) || RunState.FAILED.equals(state.status))) {
                stopSelf();                 // nothing to take up
                return START_NOT_STICKY;
            }
            state.resumes++;
            if (RunState.FAILED.equals(state.status)) {
                state.failStage = "";       // the stand-in's failure switch fires once; "try again" then goes through
            }
            // A stage that was running or had failed is tried again.
            for (RunState.Stage stage : state.stages.values()) {
                if (!RunState.STAGE_DONE.equals(stage.status)) {
                    stage.status = RunState.STAGE_PENDING;
                }
            }
        }
        state.status = RunState.RUNNING;
        Runs.setLive(state);
        goForeground(state);
        if (wakeLock == null) {
            wakeLock = ((PowerManager) getSystemService(POWER_SERVICE)).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "k2c:build");
            wakeLock.setReferenceCounted(false);
        }
        wakeLock.acquire();
        final Pipeline run = new Pipeline(this, state, defs, this);
        final RunState planned = state;
        final LinkedHashMap<String, StageDef> stageList = defs;
        pipeline = run;
        worker = new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    if (fresh) {
                        logSkipped(StageInputs.plan(PatchService.this, stageList, planned), stageList);
                    }
                    run.run();
                } catch (RuntimeException broken) {
                    Log.e(TAG, "the pipeline stopped", broken);
                    RunState live = Runs.live();
                    if (live != null) {
                        synchronized (live) {
                            live.status = RunState.FAILED;
                            live.error = "The patcher itself failed: " + broken;
                        }
                        try {
                            live.save(Runs.stateFile(PatchService.this));
                        } catch (java.io.IOException ignored) {
                            // the screen still shows the live state
                        }
                    }
                }
                main.post(new Runnable() {
                    @Override
                    public void run() {
                        finished();
                    }
                });
            }
        }, "k2c-pipeline");
        worker.start();
        return START_STICKY;
    }

    /** The tool a stored run names, so that a new run never leaves one running beside its own. */
    private int storedPid() {
        RunState stored = RunState.load(Runs.stateFile(this));
        return stored == null ? 0 : stored.childPid;
    }

    /**
     * The browser build (targets "web" and "both") is offered: by the build's setting
     * (k2c/patcherapp.py --browser), or in the test build by the switch "browser". Off, step 1
     * shows it as not available and a run is never started for it.
     */
    static boolean browserOffered(Context context) {
        return BuildConfig.BROWSER_TARGET || (Tools.debuggable(context)
                && "1".equals(context.getSharedPreferences("switches", MODE_PRIVATE).getString("browser", "")));
    }

    /**
     * A fresh run's record, filled in from the device check, the player's choices and (test build)
     * the switches. The screens make the same record to tell the time before a build.
     */
    static RunState newState(Context context, LinkedHashMap<String, StageDef> defs, String target, String source,
                             String only, String kind, double fakeRamGib) {
        RunState state = Runs.fresh(defs, target);
        state.source = source;
        state.kind = kind;
        if (only != null && !only.isEmpty()) {
            state.stages.keySet().retainAll(java.util.Arrays.asList(only.split(",")));
        }
        DeviceCheck device = DeviceCheck.read(context, target, fakeRamGib);
        state.deviceClass = device.classId;
        state.jobs = device.jobs;
        // The Advanced page's override; never more than twice what the device check allows.
        int wantedJobs = context.getSharedPreferences("choices", MODE_PRIVATE).getInt("jobs_override", 0);
        if (wantedJobs > 0) {
            state.jobs = Math.max(1, Math.min(wantedJobs, Math.max(1, device.jobs * 2)));
        }
        state.diskBackedHeap = device.diskBackedHeap;
        state.convertHeapMb = device.convertHeapMb;
        state.startedAtMs = System.currentTimeMillis();
        state.ramMb = Math.round(device.ramGib * 1024);
        android.content.SharedPreferences switches = context.getSharedPreferences("switches", MODE_PRIVATE);
        state.generics = switches.getString("generics", "");
        state.relay = switches.getString("relay", "");
        // What the player agreed to on the screen; the test build may also be told by a switch.
        state.unityConsent = context.getSharedPreferences("choices", MODE_PRIVATE).getBoolean("unity_consent", false);
        if (Tools.debuggable(context)) {
            state.pipeline = switches.getString(StageDef.PIPELINE_SWITCH, "");
            state.fakePhonebuild = switches.getBoolean("phonebuild_fake", false);
            state.abi = switches.getString("abi", "");
            state.unityMirror = switches.getString("unity_mirror", "");
            state.unityConsent = state.unityConsent || switches.getBoolean("unity_consent", false);
        }
        return state;
    }

    /** Each stage left out says so in its log, so the log of a run tells which stages ran. */
    private void logSkipped(java.util.Set<String> skipped, LinkedHashMap<String, StageDef> defs) {
        java.io.File logs = Runs.logDir(this);
        if (skipped.isEmpty() || (!logs.isDirectory() && !logs.mkdirs())) {
            return;
        }
        for (String id : skipped) {
            StageDef def = defs.get(id);
            try (java.io.Writer out = new java.io.OutputStreamWriter(new java.io.FileOutputStream(new java.io.File(logs, id + ".log")),
                    java.nio.charset.StandardCharsets.UTF_8)) {
                out.write("== " + (def == null ? id : def.title) + ": not run; nothing it reads has changed since it last ran, "
                        + "and what it made is still there ==\n");
            } catch (java.io.IOException ignored) {
                // the log is for the player's information only
            }
        }
    }

    /** Test build only: the tools started here are children of the app, under its foreground service. */
    private void debugTool(final String spec) {
        if (!Tools.debuggable(this) || spec == null || !spec.matches("[A-Za-z0-9._-]+")) {
            if (debugRuns == 0 && (worker == null || !worker.isAlive())) {
                stopSelf();
            }
            return;
        }
        Notification notification = new Notification.Builder(this, CHANNEL)
                .setSmallIcon(android.R.drawable.stat_sys_download).setContentTitle("Patcher tool test")
                .setContentText(spec).setOngoing(true).build();
        try {
            if (Build.VERSION.SDK_INT >= 34) {
                startForeground(NOTIFICATION + 2, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
            } else {
                startForeground(NOTIFICATION + 2, notification);
            }
        } catch (RuntimeException refused) {
            Log.w(TAG, "tool test without a foreground notification: " + refused);
        }
        final PowerManager.WakeLock awake = ((PowerManager) getSystemService(POWER_SERVICE))
                .newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "k2c:tooltest");
        awake.acquire();
        debugRuns++;
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    DebugTool.run(PatchService.this, spec);
                } finally {
                    awake.release();
                    main.post(new Runnable() {
                        @Override
                        public void run() {
                            debugRuns--;
                            if (debugRuns == 0 && (worker == null || !worker.isAlive())) {
                                if (Build.VERSION.SDK_INT >= 24) {
                                    stopForeground(STOP_FOREGROUND_REMOVE);
                                }
                                stopSelf();
                            }
                        }
                    });
                }
            }
        }, "k2c-tooltest").start();
    }

    private void cancel() {
        Pipeline running = pipeline;
        if (running != null && worker != null && worker.isAlive()) {
            running.cancel();               // finished() cleans up when the worker ends
            return;
        }
        RunState stored = RunState.load(Runs.stateFile(this));
        if (stored != null) {
            Pipeline.killLeftover(stored.childPid);
        }
        Runs.delete(Runs.runDir(this));
        if (stored == null || "build".equals(stored.kind)) {
            Runs.deleteResults(this);     // a download or a measurement leaves the last build's results
        }
        Runs.setLive(null);
        stopSelf();
    }

    private void finished() {
        RunState state = Runs.live();
        String status = state == null ? RunState.IDLE : state.copy().status;
        boolean build = state != null && "build".equals(state.copy().kind);
        if (RunState.CANCELLED.equals(status)) {
            Runs.delete(Runs.runDir(this));
            if (build) {
                Runs.deleteResults(this);     // a download or a measurement leaves the last build's results
            }
        } else if (RunState.DONE.equals(status)) {
            Runs.delete(new java.io.File(Runs.runDir(this), "work"));
            rememberSpeed(state.copy());
        }
        Runs.setLive(null);
        pipeline = null;
        if (wakeLock != null && wakeLock.isHeld()) {
            wakeLock.release();
        }
        NotificationManager manager = (NotificationManager) getSystemService(NOTIFICATION_SERVICE);
        if (Build.VERSION.SDK_INT >= 24) {
            stopForeground(STOP_FOREGROUND_REMOVE);
        } else {
            stopForeground(true);
        }
        // The player may be elsewhere: the end of a build or of the downloads is told in a
        // notification. A measurement (a few seconds, on step 5) is not.
        boolean prepare = state != null && "prepare".equals(state.copy().kind);
        if ((build || prepare) && (RunState.DONE.equals(status) || RunState.FAILED.equals(status))) {
            boolean done = RunState.DONE.equals(status);
            // A run of both targets may stop with one half finished: that half is told first.
            boolean both = build && "both".equals(state.copy().target);
            String half = !done && both && Runs.apk(this).isFile() ? "The Android game is ready; the browser build stopped"
                    : !done && both && Runs.bundle(this).isFile() ? "The browser file is ready; the Android build stopped" : null;
            String title = half != null ? half : build ? (done ? "The build is finished" : "The build stopped with an error")
                    : (done ? "The downloads are finished" : "The download stopped with an error");
            manager.notify(NOTIFICATION + 1, new Notification.Builder(this, CHANNEL)
                    .setSmallIcon(done ? android.R.drawable.stat_sys_download_done : android.R.drawable.stat_notify_error)
                    .setContentTitle(title)
                    .setContentText(done ? "Open the patcher to go on." : "Open the patcher to see why and try again.")
                    .setContentIntent(open()).setAutoCancel(true).build());
        }
        stopSelf();
    }

    /**
     * After a whole build: the speed its own stages showed is a better guess for the next
     * estimate than the sample, and it is kept with the calibration's record.
     */
    private void rememberSpeed(RunState done) {
        Estimate estimate = Estimate.get(this);
        if (estimate == null || !"build".equals(done.kind) || !"stages".equals(estimate.factorSource(done))) {
            return;
        }
        if (StageRecord.fingerprints(this).containsKey("calibrate")) {
            StageRecord.setSpeed(this, estimate.factor(done), "stages");
        }
    }

    private PendingIntent open() {
        // "show": the screen of the run, wherever the player was in the app.
        Intent intent = new Intent(this, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP)
                .putExtra(EXTRA_SHOW, "run");
        return PendingIntent.getActivity(this, 0, intent, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE);
    }

    private Notification notification(RunState snapshot) {
        double overall = snapshot.overall(defs);
        String text = "Starting";
        RunState.Stage stage = snapshot.stages.get(snapshot.current);
        StageDef def = defs.get(snapshot.current);
        if (stage != null && def != null) {
            text = def.title + (stage.total > 0 ? String.format(Locale.ROOT, " · %d of %d", stage.done, stage.total) : "");
        }
        Intent stop = new Intent(this, PatchService.class).setAction(ACTION_CANCEL);
        Notification.Builder builder = new Notification.Builder(this, CHANNEL)
                .setSmallIcon(android.R.drawable.stat_sys_download)
                .setContentTitle("measure".equals(snapshot.kind) ? "Measuring this phone"
                        : "prepare".equals(snapshot.kind) ? String.format(Locale.ROOT, "Downloading · %d%%", (int) Math.floor(overall * 100))
                        : String.format(Locale.ROOT, "Building the game · %d%%", (int) Math.floor(overall * 100)))
                .setContentText(text)
                .setProgress(1000, (int) Math.round(overall * 1000), false)
                .setOngoing(true).setOnlyAlertOnce(true)
                .setContentIntent(open());
        // A build of hours is stopped on its screen, which asks first; a download can be stopped
        // from here: what it fetched is kept and Download goes on from there.
        if ("prepare".equals(snapshot.kind)) {
            builder.addAction(new Notification.Action.Builder(null, "Stop",
                    PendingIntent.getService(this, 1, stop, PendingIntent.FLAG_UPDATE_CURRENT | PendingIntent.FLAG_IMMUTABLE)).build());
        }
        return builder.build();
    }

    private void goForeground(RunState state) {
        Notification notification = notification(state.copy());
        try {
            if (Build.VERSION.SDK_INT >= 34) {
                startForeground(NOTIFICATION, notification, ServiceInfo.FOREGROUND_SERVICE_TYPE_SPECIAL_USE);
            } else {
                startForeground(NOTIFICATION, notification);
            }
        } catch (RuntimeException refused) {
            // Android does not let a service that it restarted in the background go to the
            // foreground. The run goes on as a plain service until the player opens the app.
            Log.w(TAG, "running without a foreground notification: " + refused);
        }
    }

    /** Called from the pipeline's threads; at most one notification update a second. */
    @Override
    public void changed() {
        long now = SystemClock.elapsedRealtime();
        if (now - lastNotifiedAt < 1000) {
            return;
        }
        lastNotifiedAt = now;
        final RunState state = Runs.live();
        if (state == null) {
            return;
        }
        final RunState snapshot = state.copy();
        if (!RunState.RUNNING.equals(snapshot.status)) {
            return;
        }
        main.post(new Runnable() {
            @Override
            public void run() {
                if (Runs.live() != null) {
                    ((NotificationManager) getSystemService(NOTIFICATION_SERVICE)).notify(NOTIFICATION, notification(snapshot));
                }
            }
        });
    }

    @Override
    public void onDestroy() {
        if (wakeLock != null && wakeLock.isHeld()) {
            wakeLock.release();
        }
        super.onDestroy();
    }
}
