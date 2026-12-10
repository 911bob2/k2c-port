// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.Intent;
import android.graphics.Color;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.util.Log;
import android.util.TypedValue;
import android.view.Gravity;
import android.widget.FrameLayout;
import android.widget.TextView;

/**
 * The launcher entry. Before the game starts (and reads its saves) it brings the saves in step
 * with the cloud when the device is linked: a newer cloud copy is installed, changed local
 * saves are uploaded, and when both changed the player chooses. It never holds the game back
 * for long: without a link it starts the game at once, and with one it waits at most
 * {@link #WAIT_MS} for the network; after that the game starts and nothing replaces its saves
 * until the next start.
 *
 * The game itself (PortActivity) can still be started directly (adb, the test tools); that
 * skips this check.
 */
public class StartActivity extends Activity {
    static final long WAIT_MS = 5000;
    /** How long a choice the player made may take on the network before the game starts anyway. */
    static final long RESOLVE_WAIT_MS = 15000;

    private final Handler main = new Handler(Looper.getMainLooper());
    private TextView status;
    private boolean started;
    private long since;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        CloudBridge.attach(this);
        if (PortActivity.running || !CloudBridge.linked(this)) {
            play(null);
            return;
        }
        status = new TextView(this);
        status.setTextColor(Color.WHITE);
        status.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
        status.setGravity(Gravity.CENTER);
        status.setText("Checking the cloud save…");
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(Color.BLACK);
        root.addView(status, new FrameLayout.LayoutParams(FrameLayout.LayoutParams.MATCH_PARENT,
                FrameLayout.LayoutParams.MATCH_PARENT));
        SystemBars.pad(root);   // the text stays clear of the bars and a camera cutout
        setContentView(root);
        check();
    }

    private void check() {
        since = SystemClock.elapsedRealtime();
        final CloudSync.StartGate gate = new CloudSync.StartGate();
        final CloudSync sync = CloudBridge.sync(this);
        new Thread(new Runnable() {
            @Override
            public void run() {
                final CloudSync.Outcome outcome = sync.sync(gate);
                main.post(new Runnable() {
                    @Override
                    public void run() {
                        checked(outcome);
                    }
                });
            }
        }, "k2c-cloud-start").start();
        main.postDelayed(new Runnable() {
            @Override
            public void run() {
                if (started || isFinishing()) return;
                gate.abandon();
                Log.i(CloudBridge.TAG, "start: no answer within " + WAIT_MS + " ms; the game starts, the cloud waits");
                play(null);
            }
        }, WAIT_MS);
    }

    private void checked(CloudSync.Outcome outcome) {
        if (started || isFinishing()) {
            Log.i(CloudBridge.TAG, "start (late): " + outcome.result + CloudBridge.revisions(outcome));
            return;
        }
        Log.i(CloudBridge.TAG, "start: " + outcome.result + CloudBridge.revisions(outcome) + " in "
                + (SystemClock.elapsedRealtime() - since) + " ms");
        if (CloudSync.CONFLICT.equals(outcome.result)) {
            main.removeCallbacksAndMessages(null);
            ask(outcome);
            return;
        }
        play(notice(outcome));
    }

    /** Both copies changed: the player chooses, in plain words, with both sides shown. */
    private void ask(final CloudSync.Outcome outcome) {
        status.setText("");
        new AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert)
                .setTitle("Which copy of your kingdoms?")
                .setMessage(CloudSync.describeConflict(outcome, System.currentTimeMillis()))
                .setCancelable(false)
                .setPositiveButton("Use the cloud copy", new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface dialog, int which) {
                        resolve(CloudSync.Choice.USE_CLOUD);
                    }
                })
                .setNegativeButton("Keep this device's copy", new DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(DialogInterface dialog, int which) {
                        resolve(CloudSync.Choice.KEEP_LOCAL);
                    }
                })
                .show();
    }

    private void resolve(final CloudSync.Choice choice) {
        status.setText(choice == CloudSync.Choice.USE_CLOUD ? "Loading the cloud copy…" : "Saving this device's copy to the cloud…");
        since = SystemClock.elapsedRealtime();
        final CloudSync.StartGate gate = new CloudSync.StartGate();
        final CloudSync sync = CloudBridge.sync(this);
        new Thread(new Runnable() {
            @Override
            public void run() {
                final CloudSync.Outcome outcome = sync.resolve(choice, gate);
                main.post(new Runnable() {
                    @Override
                    public void run() {
                        Log.i(CloudBridge.TAG, "start: the player chose " + choice + ": " + outcome.result
                                + CloudBridge.revisions(outcome));
                        if (!started) play(notice(outcome));
                    }
                });
            }
        }, "k2c-cloud-choice").start();
        main.postDelayed(new Runnable() {
            @Override
            public void run() {
                if (started || isFinishing()) return;
                gate.abandon();
                Log.i(CloudBridge.TAG, "start: the choice did not finish within " + RESOLVE_WAIT_MS + " ms; asked again next time");
                play("No connection: you will be asked again at the next start.");
            }
        }, RESOLVE_WAIT_MS);
    }

    private static String notice(CloudSync.Outcome outcome) {
        switch (outcome.result) {
            case CloudSync.DOWNLOADED:
                return "Loaded your kingdoms from the cloud.";
            case CloudSync.UNLINKED:
            case CloudSync.TOO_LARGE:
            case CloudSync.REFUSED:
                return outcome.message;
            default:
                return null;
        }
    }

    private void play(String notice) {
        if (started) return;
        started = true;
        main.removeCallbacksAndMessages(null);
        if (notice != null && !notice.isEmpty()) {
            android.widget.Toast.makeText(getApplicationContext(), notice, android.widget.Toast.LENGTH_LONG).show();
        }
        Intent game = new Intent(this, PortActivity.class);
        game.addFlags(Intent.FLAG_ACTIVITY_NO_ANIMATION);
        startActivity(game);
        finish();
        overridePendingTransition(0, 0);
    }
}
