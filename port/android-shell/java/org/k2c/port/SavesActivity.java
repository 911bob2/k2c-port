// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.port;

import android.app.Activity;
import android.app.ActivityManager;
import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Process;
import android.util.Log;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.text.InputType;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.text.SimpleDateFormat;
import java.util.Date;
import java.util.List;
import java.util.Locale;
import java.util.Map;

/**
 * The port's "saves" screen: writes the game's saves to a file the player picks, and installs
 * saves from such a file. It has its own launcher entry and runs in its own process, so it
 * works whether or not the game is running; before it replaces saves it stops the game, which
 * would otherwise write its in-memory copy back over them.
 *
 * Files are picked with the system's document picker, so the app needs no storage permission.
 *
 * Optional cloud saves (docs/port/cloud-saves.md) are linked here: the player types the server
 * and a link code from the site's account page. Until then the app makes no account request.
 *
 * Two extra actions exist for the automated tests. They read and write archives in the app's
 * own "transfer" folder and are honoured only for a caller that presents the token whose
 * SHA-256 the system property debug.k2c.automation holds (see AutomationGate). Setting that
 * property needs adb; reading it does not, which is why it holds a hash.
 */
public class SavesActivity extends Activity {
    static final String ACTION_EXPORT = "org.k2c.port.saves.EXPORT";
    static final String ACTION_IMPORT = "org.k2c.port.saves.IMPORT";
    static final String AUTOMATION_PROPERTY = "debug.k2c.automation";
    static final String TRANSFER_FOLDER = "transfer";
    private static final String TAG = "K2CSaves";
    private static final int REQUEST_EXPORT = 1;
    private static final int REQUEST_IMPORT = 2;

    private TextView status;
    private Button exportButton;
    private Button importButton;
    private TextView cloudLink;
    private TextView cloudSync;
    private Button linkButton;
    private Button syncButton;
    private Button unlinkButton;

    @Override
    protected void onCreate(Bundle state) {
        super.onCreate(state);
        CloudBridge.attach(this);
        String action = getIntent() != null ? getIntent().getAction() : null;
        if (ACTION_EXPORT.equals(action) || ACTION_IMPORT.equals(action)) {
            runAutomation(getIntent());
            finish();
            return;
        }
        setContentView(buildScreen());
    }

    @Override
    protected void onResume() {
        super.onResume();
        showCloud();
    }

    // -- screen ------------------------------------------------------------------------------

    private View buildScreen() {
        int pad = dp(20);
        LinearLayout column = new LinearLayout(this);
        column.setOrientation(LinearLayout.VERTICAL);
        column.setPadding(pad, pad, pad, pad);
        column.setGravity(Gravity.CENTER_HORIZONTAL);

        TextView intro = new TextView(this);
        intro.setPadding(0, dp(8), 0, 0);
        intro.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        intro.setText("Save your kingdoms to a file, or bring them in from a file: a backup, another phone, "
                + "or the PC version of the game.\n\nThe game writes its progress at every daybreak and when you "
                + "leave to the menu. A file made here holds the progress written so far.");
        column.addView(intro);

        Button export = new Button(this);
        export.setText("Save to a file");
        export.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                pickExportTarget();
            }
        });
        column.addView(export, buttonLayout());
        exportButton = export;

        Button load = new Button(this);
        load.setText("Load from a file");
        load.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                pickImportSource();
            }
        });
        column.addView(load, buttonLayout());
        importButton = load;

        status = new TextView(this);
        status.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        status.setPadding(0, dp(16), 0, 0);
        status.setVisibility(View.GONE);   // shown once there is something to say (say())
        column.addView(status);

        // Optional cloud saves: link state, last sync, Link / Sync now / Unlink.
        cloudLink = new TextView(this);
        cloudLink.setTextSize(TypedValue.COMPLEX_UNIT_SP, 17);
        cloudLink.setPadding(0, dp(24), 0, 0);
        column.addView(cloudLink);
        cloudSync = new TextView(this);
        cloudSync.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        cloudSync.setPadding(0, dp(4), 0, 0);
        column.addView(cloudSync);
        linkButton = new Button(this);
        linkButton.setText("Link to an account");
        linkButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                askLink();
            }
        });
        column.addView(linkButton, buttonLayout());
        syncButton = new Button(this);
        syncButton.setText("Sync now");
        syncButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                syncNow();
            }
        });
        column.addView(syncButton, buttonLayout());
        unlinkButton = new Button(this);
        unlinkButton.setText("Unlink this device");
        unlinkButton.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                confirmUnlink();
            }
        });
        column.addView(unlinkButton, buttonLayout());

        // The port's licence, where its source is, and the third-party licences (LicencesActivity).
        Button licences = new Button(this);
        licences.setText("Licences");
        licences.setOnClickListener(new View.OnClickListener() {
            @Override
            public void onClick(View view) {
                startActivity(new Intent(SavesActivity.this, LicencesActivity.class));
            }
        });
        LinearLayout.LayoutParams licencesLayout = buttonLayout();
        licencesLayout.topMargin = dp(32);
        column.addView(licences, licencesLayout);

        ScrollView scroll = new ScrollView(this);
        scroll.addView(column);
        SystemBars.pad(scroll);   // drawn edge to edge from Android 15: keep clear of the bars
        return scroll;
    }

    private LinearLayout.LayoutParams buttonLayout() {
        LinearLayout.LayoutParams layout = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        layout.topMargin = dp(16);
        return layout;
    }

    private int dp(int value) {
        return Math.round(TypedValue.applyDimension(TypedValue.COMPLEX_UNIT_DIP, value,
                getResources().getDisplayMetrics()));
    }

    private void say(String message) {
        if (status == null) return;
        status.setText(message);
        status.setVisibility(message == null || message.isEmpty() ? View.GONE : View.VISIBLE);
    }

    private void pickExportTarget() {
        if (!hasSaves()) {
            say("There are no saves yet. Play until the first daybreak, then come back.");
            return;
        }
        String name = "kingdom-saves-" + new SimpleDateFormat("yyyyMMdd-HHmm", Locale.US).format(new Date())
                + SaveArchive.EXTENSION;
        Intent pick = new Intent(Intent.ACTION_CREATE_DOCUMENT);
        pick.addCategory(Intent.CATEGORY_OPENABLE);
        pick.setType("application/octet-stream");
        pick.putExtra(Intent.EXTRA_TITLE, name);
        startPicker(pick, REQUEST_EXPORT);
    }

    private void pickImportSource() {
        Intent pick = new Intent(Intent.ACTION_OPEN_DOCUMENT);
        pick.addCategory(Intent.CATEGORY_OPENABLE);
        pick.setType("*/*");
        startPicker(pick, REQUEST_IMPORT);
    }

    private void startPicker(Intent pick, int request) {
        try {
            startActivityForResult(pick, request);
        } catch (RuntimeException noPicker) {
            say("This device has no file picker.");
        }
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (result != RESULT_OK || data == null || data.getData() == null) return;
        final Uri uri = data.getData();
        if (request == REQUEST_EXPORT) {
            inBackground("Saving…", "Could not save: ", new Task() {
                @Override
                public Runnable run() throws IOException {
                    final List<String> written;
                    try (OutputStream out = getContentResolver().openOutputStream(uri, "w")) {
                        if (out == null) throw new IOException("the file cannot be written");
                        written = exportTo(out);
                    }
                    return message("Saved (" + written.size() + (written.size() == 1 ? " save file)." : " save files)."));
                }
            });
        } else if (request == REQUEST_IMPORT) {
            inBackground("Checking the file…", "This file cannot be loaded: ", new Task() {
                @Override
                public Runnable run() throws IOException {
                    final Map<String, byte[]> files;
                    try (InputStream in = getContentResolver().openInputStream(uri)) {
                        if (in == null) throw new IOException("the file cannot be read");
                        files = SaveArchive.read(in, getCacheDir());
                    }
                    return new Runnable() {
                        @Override
                        public void run() {
                            say("");
                            confirmImport(files);
                        }
                    };
                }
            });
        }
    }

    private void confirmImport(final Map<String, byte[]> files) {
        new AlertDialog.Builder(this)
                .setTitle("Replace the saves on this device?")
                .setMessage("The game will be closed and its saves replaced by the ones in the file. "
                        + "The saves that are on the device now are kept as a backup next to them.")
                .setNegativeButton("Cancel", null)
                .setPositiveButton("Replace", new android.content.DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(android.content.DialogInterface dialog, int which) {
                        inBackground("Loading…", "Could not load: ", new Task() {
                            @Override
                            public Runnable run() throws IOException {
                                installSaves(files);
                                return message("Loaded. Start the game to continue with these saves.");
                            }
                        });
                    }
                })
                .show();
    }

    /** Work that must not run on the UI thread; what it returns is then run on the UI thread. */
    // -- optional cloud saves (docs/port/cloud-saves.md) ---------------------------------------

    private void showCloud() {
        if (cloudLink == null) return;
        String[] lines = CloudBridge.sync(this).describe();
        boolean linked = CloudBridge.linked(this);
        cloudLink.setText(linked ? lines[0] : "Cloud saves: off (optional)");
        cloudSync.setText(linked ? lines[1]
                : (lines[1] != null && lines[1].startsWith("This device is no longer linked") ? lines[1] + "\n\n" : "")
                + "With an account on a K2C Port server, your kingdoms are also kept there, so another phone or the "
                + "browser game can carry on. On the server's site, open Account, choose Link a phone, then "
                + "press Link to an account here and type the code. Without a link, nothing is sent.");
        cloudSync.setVisibility(cloudSync.getText().length() == 0 ? View.GONE : View.VISIBLE);
        linkButton.setVisibility(linked ? View.GONE : View.VISIBLE);
        syncButton.setVisibility(linked ? View.VISIBLE : View.GONE);
        unlinkButton.setVisibility(linked ? View.VISIBLE : View.GONE);
    }

    /** The server (prefilled with the relay the game uses) and the code from the site. */
    private void askLink() {
        LinearLayout form = new LinearLayout(this);
        form.setOrientation(LinearLayout.VERTICAL);
        form.setPadding(dp(20), dp(8), dp(20), 0);
        TextView serverLabel = new TextView(this);
        serverLabel.setText("Server (the site's address)");
        form.addView(serverLabel);
        final EditText server = new EditText(this);
        server.setSingleLine(true);
        server.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        server.setText(CloudApi.hostOf(CloudBridge.relayHint(this)));
        form.addView(server);
        TextView codeLabel = new TextView(this);
        codeLabel.setText("Link code (8 letters and digits, from Link a phone on the account page)");
        codeLabel.setPadding(0, dp(12), 0, 0);
        form.addView(codeLabel);
        final EditText code = new EditText(this);
        code.setSingleLine(true);
        code.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_FLAG_CAP_CHARACTERS
                | InputType.TYPE_TEXT_FLAG_NO_SUGGESTIONS | InputType.TYPE_TEXT_VARIATION_VISIBLE_PASSWORD);
        code.setHint("K7MP-3QXA");
        form.addView(code);
        new AlertDialog.Builder(this)
                .setTitle("Link to an account")
                .setView(form)
                .setNegativeButton("Cancel", null)
                .setPositiveButton("Link", new android.content.DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(android.content.DialogInterface dialog, int which) {
                        link(server.getText().toString(), code.getText().toString());
                    }
                })
                .show();
    }

    private void link(final String server, final String code) {
        final Context context = this;
        inBackground("Linking…", "Could not link: ", new Task() {
            @Override
            public Runnable run() {
                final CloudLink.Result result = CloudLink.link(CloudBridge.tokens(context), code, server,
                        CloudBridge.deviceName(), 5000, 10000);
                Log.i(CloudBridge.TAG, "link: " + result.result + (result.account.isEmpty() ? "" : " (account " + result.account + ")"));
                CloudSync.Outcome first = null;
                if (CloudLink.LINKED.equals(result.result)) {
                    // A first look: uploads this device's saves when the cloud has none; anything
                    // that would replace saves is offered below or waits for the next start.
                    first = CloudBridge.sync(context).sync(null);
                    Log.i(CloudBridge.TAG, "sync after linking: " + first.result + CloudBridge.revisions(first));
                }
                final CloudSync.Outcome outcome = first;
                return new Runnable() {
                    @Override
                    public void run() {
                        showCloud();
                        if (outcome == null) {
                            say(linkMessage(result.result, CloudApi.hostOf(server)));
                            return;
                        }
                        synced(outcome);
                        if (CloudSync.UPLOADED.equals(outcome.result) || CloudSync.UP_TO_DATE.equals(outcome.result)) {
                            say("Linked to " + result.account + ". " + (CloudSync.UPLOADED.equals(outcome.result)
                                    ? "This device's kingdoms are saved to the cloud." : "The cloud and this device hold the same kingdoms."));
                        }
                    }
                };
            }
        });
    }

    /** What a link attempt's outcome means for the player. */
    static String linkMessage(String result, String host) {
        String server = host == null || host.isEmpty() ? "the server" : host;
        if (result == null) result = "";
        switch (result) {
            case CloudLink.BAD_CODE:
                return "That is not a link code: it has 8 letters and digits, like K7MP-3QXA.";
            case CloudLink.INVALID_CODE:
                return "That link code does not work: used already, older than 10 minutes, or mistyped. Get a new one on the site.";
            case CloudLink.THROTTLED:
                return "Too many wrong codes. Wait a few minutes, then try again.";
            case CloudLink.NO_ACCOUNTS:
                return server + " keeps no accounts. Check the server's address.";
            case CloudLink.OFFLINE:
                return "Could not reach " + server + ". Check the connection and the address, then try again.";
            case CloudLink.NO_RELAY:
                return "Type the server's address, such as the address of its site.";
            case CloudLink.BAD_RELAY:
                return "That is not a server address. Type the address of the server's site.";
            case CloudLink.INSECURE:
                return "The server must be reached over https.";
            case CloudLink.WRONG_HOST:
                return server + " does not answer to that name. Type the address of the server's site.";
            case CloudLink.BUSY:
                return "The server is busy. Try again in a minute.";
            default:
                return "Could not link (" + result + ").";
        }
    }

    /** "Sync now": the same rule as at the start; replacing the saves asks first and closes the game. */
    private void syncNow() {
        final CloudSync sync = CloudBridge.sync(this);
        inBackground("Syncing…", "Could not sync: ", new Task() {
            @Override
            public Runnable run() {
                final CloudSync.Outcome outcome = sync.sync(null);
                Log.i(CloudBridge.TAG, "sync now: " + outcome.result + CloudBridge.revisions(outcome));
                return new Runnable() {
                    @Override
                    public void run() {
                        showCloud();
                        synced(outcome);
                    }
                };
            }
        });
    }

    private void synced(CloudSync.Outcome outcome) {
        switch (outcome.result) {
            case CloudSync.UPLOADED:
                say("Saved to the cloud.");
                return;
            case CloudSync.UP_TO_DATE:
                say("The saves on this device and in the cloud are the same.");
                return;
            case CloudSync.OFFLINE:
                say("No connection to the server. The saves stay on this device; the next start tries again.");
                return;
            case CloudSync.BUSY:
                say("The server is busy. Try again in a minute.");
                return;
            case CloudSync.CLOUD_NEWER:
                say("");
                new AlertDialog.Builder(this)
                        .setTitle("Load the cloud copy?")
                        .setMessage("The cloud has a newer copy of your kingdoms. The game will be closed and its saves "
                                + "replaced by the cloud copy; the saves on this device now are kept as a backup next to them.")
                        .setNegativeButton("Not now", null)
                        .setPositiveButton("Use the cloud copy", new android.content.DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(android.content.DialogInterface dialog, int which) {
                                choose(CloudSync.Choice.USE_CLOUD);
                            }
                        })
                        .show();
                return;
            case CloudSync.CONFLICT:
                say("");
                new AlertDialog.Builder(this)
                        .setTitle("Which copy of your kingdoms?")
                        .setMessage(CloudSync.describeConflict(outcome, System.currentTimeMillis())
                                + "\n\nUsing the cloud copy closes the game.")
                        .setPositiveButton("Use the cloud copy", new android.content.DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(android.content.DialogInterface dialog, int which) {
                                choose(CloudSync.Choice.USE_CLOUD);
                            }
                        })
                        .setNegativeButton("Keep this device's copy", new android.content.DialogInterface.OnClickListener() {
                            @Override
                            public void onClick(android.content.DialogInterface dialog, int which) {
                                choose(CloudSync.Choice.KEEP_LOCAL);
                            }
                        })
                        .show();
                return;
            default:
                say(outcome.message != null && !outcome.message.isEmpty() ? outcome.message : "Could not sync (" + outcome.result + ").");
        }
    }

    private void choose(final CloudSync.Choice choice) {
        final CloudSync sync = CloudBridge.sync(this);
        inBackground(choice == CloudSync.Choice.USE_CLOUD ? "Loading the cloud copy…" : "Saving this device's copy…",
                "Could not sync: ", new Task() {
                    @Override
                    public Runnable run() {
                        CloudSync.StartGate gate = null;
                        if (choice == CloudSync.Choice.USE_CLOUD) {
                            stopGame(); // a running game would write its own copy back over the cloud's
                            gate = new CloudSync.StartGate();
                        }
                        final CloudSync.Outcome outcome = sync.resolve(choice, gate);
                        Log.i(CloudBridge.TAG, "sync now, the player chose " + choice + ": " + outcome.result
                                + CloudBridge.revisions(outcome));
                        return new Runnable() {
                            @Override
                            public void run() {
                                showCloud();
                                if (CloudSync.DOWNLOADED.equals(outcome.result)) {
                                    say("Loaded from the cloud. Start the game to continue with these saves.");
                                } else {
                                    synced(outcome);
                                }
                            }
                        };
                    }
                });
    }

    private void confirmUnlink() {
        new AlertDialog.Builder(this)
                .setTitle("Unlink this device?")
                .setMessage("This device forgets its link and stops saving to the cloud. The saves on this device stay, "
                        + "and so do the cloud saves. To end the link on the server too, remove the device under Linked "
                        + "games and Play pages on the site's account page.")
                .setNegativeButton("Cancel", null)
                .setPositiveButton("Unlink", new android.content.DialogInterface.OnClickListener() {
                    @Override
                    public void onClick(android.content.DialogInterface dialog, int which) {
                        CloudBridge.tokens(SavesActivity.this).clear();
                        CloudBridge.sync(SavesActivity.this).forget();
                        Log.i(CloudBridge.TAG, "unlinked on this device (saves screen)");
                        showCloud();
                        say("This device is no longer linked.");
                    }
                })
                .show();
    }

    private interface Task {
        Runnable run() throws IOException;
    }

    private Runnable message(final String text) {
        return new Runnable() {
            @Override
            public void run() {
                say(text);
            }
        };
    }

    private void inBackground(String busy, final String failure, final Task task) {
        say(busy);
        setButtonsEnabled(false);
        new Thread(new Runnable() {
            @Override
            public void run() {
                Runnable after;
                try {
                    after = task.run();
                } catch (OutOfMemoryError tooLarge) {
                    after = message(failure + "the file is too large for this device");
                } catch (IOException | RuntimeException failed) {
                    after = message(failure + failed.getMessage());
                }
                final Runnable done = after;
                runOnUiThread(new Runnable() {
                    @Override
                    public void run() {
                        setButtonsEnabled(true);
                        done.run();
                    }
                });
            }
        }, "k2c-saves").start();
    }

    private void setButtonsEnabled(boolean enabled) {
        if (exportButton != null) exportButton.setEnabled(enabled);
        if (importButton != null) importButton.setEnabled(enabled);
        if (linkButton != null) linkButton.setEnabled(enabled);
        if (syncButton != null) syncButton.setEnabled(enabled);
        if (unlinkButton != null) unlinkButton.setEnabled(enabled);
    }

    // -- the work ----------------------------------------------------------------------------

    /** Where the game keeps its data: Unity's persistent data path. */
    private File dataRoot() {
        return SaveFolders.dataRoot(this);
    }

    private File releaseDir() {
        return new File(dataRoot(), SaveArchive.FOLDER);
    }

    private boolean hasSaves() {
        try {
            return !SaveArchive.collect(releaseDir()).isEmpty();
        } catch (IOException none) {
            return false;
        }
    }

    private List<String> exportTo(OutputStream out) throws IOException {
        // The manifest value is "v" + version so that the resource compiler keeps it a string.
        String game = metaData("org.k2c.game-version");
        if (game.startsWith("v")) game = game.substring(1);
        return SaveArchive.write(SaveArchive.collect(releaseDir()), out, "android", game, versionName());
    }

    private File installSaves(Map<String, byte[]> files) throws IOException {
        stopGame();
        return SaveArchive.install(files, releaseDir());
    }

    /** Ends the game's process and task; this screen lives in a process and task of its own. */
    private void stopGame() {
        ActivityManager manager = (ActivityManager) getSystemService(Context.ACTIVITY_SERVICE);
        if (manager == null) return;
        for (ActivityManager.AppTask task : manager.getAppTasks()) {
            try {
                ActivityManager.RecentTaskInfo info = task.getTaskInfo();
                int id = Build.VERSION.SDK_INT >= 29 ? info.taskId : info.id;
                if (id != getTaskId()) task.finishAndRemoveTask();
            } catch (RuntimeException gone) {
                // The task ended by itself in the meantime.
            }
        }
        List<ActivityManager.RunningAppProcessInfo> processes = manager.getRunningAppProcesses();
        if (processes == null) return;
        for (ActivityManager.RunningAppProcessInfo process : processes) {
            if (process.uid == Process.myUid() && process.pid != Process.myPid()) Process.killProcess(process.pid);
        }
    }

    private String versionName() {
        try {
            String name = getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
            return name != null ? name : "";
        } catch (PackageManager.NameNotFoundException impossible) {
            return "";
        }
    }

    private String metaData(String key) {
        try {
            Bundle data = getPackageManager()
                    .getApplicationInfo(getPackageName(), PackageManager.GET_META_DATA).metaData;
            Object value = data != null ? data.get(key) : null;
            return value != null ? value.toString() : "";
        } catch (PackageManager.NameNotFoundException impossible) {
            return "";
        }
    }

    // -- automated tests ---------------------------------------------------------------------

    private static String systemProperty(String name) {
        try {
            Class<?> properties = Class.forName("android.os.SystemProperties");
            Object value = properties.getMethod("get", String.class).invoke(null, name);
            return value != null ? value.toString() : "";
        } catch (Throwable unavailable) {
            return "";
        }
    }

    private void runAutomation(Intent intent) {
        boolean exporting = ACTION_EXPORT.equals(intent.getAction());
        String marker = intent.getStringExtra("marker");
        StringBuilder result = new StringBuilder("{\"marker\": ").append(MiniJson.quote(marker != null ? marker : ""))
                .append(", \"action\": ").append(MiniJson.quote(exporting ? "export" : "import"));
        try {
            if (!AutomationGate.accepts(systemProperty(AUTOMATION_PROPERTY), intent.getStringExtra("token"))) {
                throw new IOException("automation is not enabled on this device, or the token is not the one it was enabled with");
            }
            String name = intent.getStringExtra("file");
            if (name == null || !name.matches("[A-Za-z0-9._-]{1,100}") || !name.endsWith(SaveArchive.EXTENSION)) {
                throw new IOException("bad file name");
            }
            File folder = new File(dataRoot(), TRANSFER_FOLDER);
            if (!folder.isDirectory() && !folder.mkdirs()) throw new IOException("cannot create " + folder);
            File file = new File(folder, name);
            List<String> names;
            if (exporting) {
                try (OutputStream out = new FileOutputStream(file)) {
                    names = exportTo(out);
                }
            } else {
                Map<String, byte[]> files;
                try (InputStream in = new FileInputStream(file)) {
                    files = SaveArchive.read(in, getCacheDir());
                }
                File backup = installSaves(files);
                names = new java.util.ArrayList<>(files.keySet());
                result.append(", \"backup\": ").append(backup != null ? MiniJson.quote(backup.getPath()) : "null");
            }
            result.append(", \"ok\": true, \"release\": ").append(MiniJson.quote(releaseDir().getPath()));
            result.append(", \"").append(exporting ? "files" : "installed").append("\": [");
            for (int i = 0; i < names.size(); i++) {
                result.append(i == 0 ? "" : ", ").append(MiniJson.quote(names.get(i)));
            }
            result.append("]");
        } catch (IOException | RuntimeException failed) {
            result.append(", \"ok\": false, \"error\": ").append(MiniJson.quote(String.valueOf(failed.getMessage())));
        }
        Log.i(TAG, result.append("}").toString());
    }
}
