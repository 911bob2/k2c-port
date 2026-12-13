// SPDX-License-Identifier: AGPL-3.0-or-later
@file:OptIn(ExperimentalLayoutApi::class)

package org.k2c.patcher.ui

import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Build
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.FilterChip
import androidx.compose.material3.FilledTonalIconButton
import androidx.compose.material3.Icon
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.Switch
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.mutableIntStateOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.k2c.patcher.BuildConfig
import org.k2c.patcher.Engine
import org.k2c.patcher.PatchBundle
import org.k2c.patcher.Wording
import org.k2c.patcher.PatcherModel
import org.k2c.patcher.ReleaseCheck
import org.k2c.patcher.Storage
import java.util.Locale

private const val MORPHE = "https://morphe.software"

/** A dialog that asks for a password of at least 8 characters. */
@Composable
private fun PasswordDialog(title: String, note: String, onDone: (CharArray?) -> Unit) {
    var text by remember { mutableStateOf("") }
    fun done() {
        if (text.length < 8) return
        val secret = text.toCharArray()
        text = ""
        onDone(secret)
    }
    AlertDialog(
        modifier = DialogTags,
        onDismissRequest = { onDone(null) },
        icon = { Icon(IconKey, null) },
        title = { Text(title) },
        text = {
            Column(verticalArrangement = Arrangement.spacedBy(12.dp)) {
                Text(note)
                OutlinedTextField(text, { text = it }, label = { Text("Password") }, singleLine = true,
                    visualTransformation = PasswordVisualTransformation(),
                    supportingText = { Text(if (text.length < 8) "At least 8 characters" else "") },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, autoCorrectEnabled = false, imeAction = ImeAction.Done),
                    keyboardActions = KeyboardActions(onDone = { done() }),
                    modifier = Modifier.fillMaxWidth().testTag("field_key_password"))
            }
        },
        confirmButton = {
            TextButton(enabled = text.length >= 8, modifier = Modifier.testTag("dialog_confirm"), onClick = { done() }) { Text("OK") }
        },
        dismissButton = { TextButton(modifier = Modifier.testTag("dialog_dismiss"), onClick = { onDone(null) }) { Text("Cancel") } },
    )
}

// ---- the result ----

@Composable
fun ResultScreen(model: PatcherModel) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val run = model.run
    val record = model.record
    var status by remember { mutableStateOf("") }
    var share by remember { mutableFloatStateOf(-1f) }
    var allow by remember { mutableStateOf(false) }
    var allowing by remember { mutableStateOf(false) }
    var keyVersion by remember { mutableIntStateOf(0) }
    val keyPrint by produceState<String?>(null, keyVersion) { value = withContext(Dispatchers.IO) { Engine.keyFingerprint(context) } }
    var exporting by remember { mutableStateOf(false) }
    var importing by remember { mutableStateOf<Uri?>(null) }
    var secret by remember { mutableStateOf<CharArray?>(null) }
    // What Android's installer says (installed, refused, cancelled) shows as soon as it says it.
    LaunchedEffect(model.installNote) { if (model.installNote.isNotEmpty()) status = model.installNote }

    val saveBundle = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/octet-stream")) { uri ->
        if (uri != null) {
            status = "Saving the browser build…"
            share = 0f
            scope.launch {
                status = withContext(Dispatchers.IO) {
                    try {
                        val from = Engine.bundle(context)
                        val size = from.length().coerceAtLeast(1)
                        var written = 0L
                        from.inputStream().use { input ->
                            context.contentResolver.openOutputStream(uri)!!.use { out ->
                                val buffer = ByteArray(1 shl 20)
                                while (true) {
                                    val count = input.read(buffer)
                                    if (count < 0) break
                                    out.write(buffer, 0, count)
                                    written += count
                                    share = written.toFloat() / size
                                }
                            }
                        }
                        "The browser build is saved."
                    } catch (failed: Exception) {
                        "The browser build could not be saved: ${failed.message}"
                    }
                }
                share = -1f
            }
        }
    }
    val exportKey = rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("application/x-pkcs12")) { uri ->
        val password = secret
        secret = null
        if (uri != null && password != null) {
            scope.launch {
                status = withContext(Dispatchers.IO) {
                    try {
                        context.contentResolver.openOutputStream(uri)!!.use { Engine.exportKey(context, it, password) }
                        "The signing key is exported. Keep the file and its password."
                    } catch (failed: Exception) {
                        "The signing key could not be exported: ${failed.message}"
                    }
                }
                keyVersion++
            }
        } else {
            password?.fill('\u0000')
        }
    }
    val importKey = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri -> importing = uri }
    val exportLog = rememberLogExport { status = it }
    val mayInstall = Build.VERSION.SDK_INT < 26 || context.packageManager.canRequestPackageInstalls()

    fun install() {
        if (Build.VERSION.SDK_INT >= 26 && !context.packageManager.canRequestPackageInstalls()) {
            allow = true
            return
        }
        status = "Handing the APK to Android's installer…"
        share = 0f
        scope.launch {
            status = withContext(Dispatchers.IO) {
                try {
                    Engine.install(context) { done -> share = done.toFloat() }
                    "Handed over. Android asks you to confirm."
                } catch (failed: Exception) {
                    "The APK could not be handed to the installer: ${failed.message}"
                }
            }
            share = -1f
        }
    }
    // Back from the setting that allows installs: go on with the install without a second tap.
    OnReturn {
        if (allowing) {
            allowing = false
            if (Build.VERSION.SDK_INT < 26 || context.packageManager.canRequestPackageInstalls()) install()
            else status = "Installs from this app are still not allowed."
        }
    }

    LaunchedEffect(Unit) { model.refreshStorage() }
    val found = model.storage
    val bundleShared = found.bundleShared
    val again = record.installed.isNotEmpty() && record.installed == record.built
    val handing = share >= 0f && status.startsWith("Handing")
    Screen(
        title = "Result", onBack = { model.reset(PatcherModel.HOME) },
        bottom = {
            if (record.hasApk) {
                Primary(if (again) "Install again" else "Install", tag = "button_install", busy = handing, icon = IconDownload) { install() }
            }
            // In the public folder the browser file is where any file manager finds it; only a
            // private one (Android 9 or 10 without the permission) is saved elsewhere by hand.
            if (record.hasBundle && !bundleShared) {
                if (record.hasApk) {
                    Tonal("Save the browser build", tag = "button_save_bundle", icon = IconSave, enabled = share < 0f) {
                        saveBundle.launch(Engine.BUNDLE_NAME)
                    }
                } else {
                    Primary("Save file", tag = "button_save_bundle", icon = IconSave, busy = share >= 0f) { saveBundle.launch(Engine.BUNDLE_NAME) }
                }
            }
            Outlined("Home", "button_home") { model.reset(PatcherModel.HOME) }
        },
    ) {
        Panel(colour = MaterialTheme.colorScheme.surfaceContainer, padding = 20.dp) {
            val nothing = !record.hasApk && !record.hasBundle
            Row(verticalAlignment = Alignment.CenterVertically) {
                if (nothing) IconTile(IconInfo, 52.dp, MaterialTheme.colorScheme.surfaceContainerHighest, MaterialTheme.colorScheme.onSurfaceVariant)
                else IconTile(IconCheck, 52.dp, MaterialTheme.colorScheme.primaryContainer, MaterialTheme.colorScheme.onPrimaryContainer)
                Spacer(Modifier.width(16.dp))
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                    if (record.hasApk) Text("Your game is ready.", style = MaterialTheme.typography.titleLarge, modifier = Modifier.testTag("result_line"))
                    if (record.hasBundle) {
                        Text("Your browser build is ready.", style = if (record.hasApk) MaterialTheme.typography.titleMedium
                        else MaterialTheme.typography.titleLarge, modifier = Modifier.testTag("result_bundle_line"))
                    }
                    if (nothing) {
                        Text("Nothing is built on this device yet.", style = MaterialTheme.typography.titleMedium,
                            modifier = Modifier.testTag("result_line"))
                    }
                    if (record.built.isNotEmpty()) {
                        val kind = when (run.deviceClass) { "low" -> "low-end"; "mid" -> "mid-range"; else -> "high-end" }
                        val took = if (run.done && run.kind == "build") " in ${clock(run.elapsedMs)} on a $kind device with ${run.jobs} " +
                            (if (run.jobs == 1) "job" else "jobs") else ""
                        Body("Version ${record.built}$took.", tag = "result_version", dim = true, small = true)
                        record.builtDlc?.let { Body(Wording.builtDlc(Wording.dlcNames(it)), tag = "result_dlc", dim = true, small = true) }
                    }
                }
            }
            if (record.hasApk && !mayInstall) {
                Body("Android will ask you to allow installs from this app.", tag = "result_allow_line", dim = true, small = true)
            }
            if (record.hasApk && found.apkName.isNotEmpty()) {
                Body("Saved as ${found.folder}/${found.apkName}.", tag = "result_apk_where", dim = true, small = true)
            }
            if (record.hasBundle) {
                Body(if (bundleShared) "The browser file is ${found.folder}/${Engine.BUNDLE_NAME}. Open ${model.choices.server} " +
                    "on a computer and pick this file." else "Open ${model.choices.server} on a computer and pick this file.",
                    tag = "result_bundle_where", dim = true, small = true)
            }
        }
        Storage.total(found)?.let { total ->
            FlowRow(verticalArrangement = Arrangement.Center, itemVerticalAlignment = Alignment.CenterVertically) {
                Body(total, tag = "result_storage", dim = true, small = true)
                Link("Free space", "button_free_space", icon = IconFolder) { model.go(PatcherModel.STORAGE) }
            }
        }
        if (record.builtAnyway && (record.hasApk || record.hasBundle)) {
            val from = if (record.builtAnywayFrom.isNotEmpty()) " (version ${record.builtAnywayFrom})" else ""
            Notice("This game was built from a game copy$from that did not pass the check. It may not work, and co-op players " +
                "with version ${BuildConfig.GAME_VERSION} will refuse it.", Tone.WARN, tag = "result_bypassed")
        }
        if (status.isNotEmpty()) {
            val bad = status.contains("could not") || status.contains("not allowed") || status.contains("failed") ||
                status.contains("cancelled") || status.contains("refused") || status.contains("No app")
            Notice(status, if (bad) Tone.ERROR else Tone.NEUTRAL, tag = "status_line", busy = share >= 0f)
        }
        if (share >= 0f) Bar(share)

        Heading("Signing key")
        Panel {
            val print = keyPrint
            Body(if (print.isNullOrEmpty()) "No signing key has been made on this device yet."
            else "Updates must be signed with the same key, or Android makes you uninstall first and your saves are lost. Keep a copy.",
                small = true)
            if (!print.isNullOrEmpty()) {
                Text("SHA-256 $print", fontFamily = FontFamily.Monospace, fontSize = 11.sp, lineHeight = 16.sp,
                    color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.testTag("key_print"))
            }
            ButtonPair({ m -> Outlined("Export key", "button_export_key", icon = IconShare, modifier = m) { exporting = true } },
                { m -> Outlined("Import key", "button_import_key", icon = IconKey, modifier = m) { importKey.launch(arrayOf("*/*")) } })
        }
        Heading("Log")
        Panel {
            ButtonPair({ m -> Outlined("Details", "button_details", icon = IconLog, modifier = m) { model.go(PatcherModel.DETAILS) } },
                { m -> Outlined("Export log", "button_export_log", icon = IconSave, modifier = m) { exportLog.launch(LOG_FILE) } })
            Outlined("Share log", "button_share_log", icon = IconShare) {
                scope.launch {
                    val text = withContext(Dispatchers.IO) { Engine.log(context, 200) }
                    shareLog(context, text) { status = "No app can take the log." }
                }
            }
        }
        Tonal("Build again", tag = "button_build_again", icon = IconRetry) { model.reset(PatcherModel.HOME, PatcherModel.TARGET) }
    }

    if (allow) {
        AlertDialog(
            modifier = DialogTags,
            onDismissRequest = { allow = false },
            icon = { Icon(IconLock, null) },
            title = { Text("Allow this app to install apps") },
            text = { Text("Android only lets an app hand over an APK when you allow it. Switch on \"Allow from this source\" " +
                "on the next screen and come back: the install goes on by itself.") },
            confirmButton = {
                TextButton(modifier = Modifier.testTag("dialog_confirm"), onClick = {
                    allow = false
                    allowing = true
                    try {
                        context.startActivity(Intent(Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES, Uri.parse("package:${context.packageName}"))
                            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                    } catch (absent: Exception) {
                        allowing = false
                        status = "This phone has no such setting. Allow installs from this app in Android's settings."
                    }
                }) { Text("Open the setting") }
            },
            dismissButton = { TextButton(modifier = Modifier.testTag("dialog_dismiss"), onClick = { allow = false }) { Text("Cancel") } },
        )
    }
    if (exporting) {
        PasswordDialog("Password for the exported key", "You need it to import the key.") { password ->
            exporting = false
            if (password != null) {
                secret = password
                exportKey.launch("k2c-signing-key.p12")
            }
        }
    }
    val from = importing
    if (from != null) {
        PasswordDialog("Password of the key file", "Importing replaces the key on this device. A game signed with the old key can then no longer be updated by this patcher.") { password ->
            importing = null
            if (password != null) {
                scope.launch {
                    status = withContext(Dispatchers.IO) {
                        try {
                            context.contentResolver.openInputStream(from)!!.use { Engine.importKey(context, it, password) }
                            "The signing key is imported."
                        } catch (failed: Exception) {
                            "The key could not be imported. Check the password, and that the file is a key exported by this app."
                        }
                    }
                    keyVersion++
                }
            }
        }
    }
}

// ---- advanced ----

@Composable
private fun Choice(options: List<Pair<String, String>>, selected: String, tag: String, onPick: (String) -> Unit) {
    FlowRow(horizontalArrangement = Arrangement.spacedBy(8.dp)) {
        for ((id, label) in options) {
            FilterChip(selected = selected == id, onClick = { onPick(id) }, label = { Text(label) },
                leadingIcon = if (selected == id) { { Icon(IconCheck, null, Modifier.size(16.dp)) } } else null,
                modifier = Modifier.testTag("${tag}_${id.ifEmpty { "auto" }}"))
        }
    }
}

@Composable
private fun Toggle(label: String, checked: Boolean, tag: String, onChange: (Boolean) -> Unit) {
    Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
        Text(label, style = MaterialTheme.typography.bodyLarge, modifier = Modifier.weight(1f).padding(end = 12.dp))
        Switch(checked = checked, onCheckedChange = onChange, modifier = Modifier.testTag(tag))
    }
}

@Composable
fun AdvancedScreen(model: PatcherModel) {
    val context = LocalContext.current
    val focus = LocalFocusManager.current
    val choices = model.choices
    var generics by remember { mutableStateOf(choices.generics) }
    var jobs by remember { mutableIntStateOf(choices.jobsOverride) }
    var updates by remember { mutableStateOf(choices.updateCheck) }
    var address by remember { mutableStateOf(choices.releaseUrl) }
    var note by remember { mutableStateOf("") }
    Screen(title = "Advanced", onBack = { model.back() }) {
        Heading("Look")
        Panel {
            Choice(listOf("system" to "System", "light" to "Light", "dark" to "Dark", "black" to "Black"), model.theme, "theme") {
                model.theme = it
                choices.theme = it
            }
            if (Build.VERSION.SDK_INT >= 31) {
                Toggle("Use this phone's colours", model.dynamicColour, "switch_dynamic") {
                    model.dynamicColour = it
                    choices.dynamicColour = it
                }
            }
        }

        Heading("Build")
        Panel {
            Body("How generic code is compiled. Full sharing is faster to build and needs less memory; default can run a little faster.",
                dim = true, small = true)
            Choice(listOf("" to "Automatic", "full" to "Full sharing", "default" to "Default"), generics, "generics") {
                generics = it
                choices.generics = it
            }
            Rule()
            Body("Compilers at once. Automatic takes what this phone's memory allows.", dim = true, small = true)
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                FilledTonalIconButton(onClick = { jobs--; choices.jobsOverride = jobs }, enabled = jobs > 0,
                    modifier = Modifier.testTag("button_jobs_less")) { Text("−", style = MaterialTheme.typography.titleLarge) }
                Text(if (jobs == 0) "Automatic" else "$jobs", style = MaterialTheme.typography.titleMedium, textAlign = TextAlign.Center,
                    modifier = Modifier.widthIn(min = 96.dp).testTag("jobs_value"))
                FilledTonalIconButton(onClick = { jobs++; choices.jobsOverride = jobs }, enabled = jobs < 8,
                    modifier = Modifier.testTag("button_jobs_more")) { Text("+", style = MaterialTheme.typography.titleLarge) }
            }
        }

        Heading("Updates")
        Panel {
            Toggle("Check for new patches once a day", updates, "switch_updates") {
                updates = it
                choices.updateCheck = it
                if (!it) model.forgetRelease()          // off: nothing it said is shown or refuses anything
            }
            Body("The check asks one address for a small file and sends nothing about you or this phone.", dim = true, small = true)
            OutlinedTextField(address, { address = it; choices.releaseUrl = it }, label = { Text("Address of release.json") }, singleLine = true,
                keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, autoCorrectEnabled = false, imeAction = ImeAction.Done),
                keyboardActions = KeyboardActions(onDone = { focus.clearFocus() }),
                modifier = Modifier.fillMaxWidth().testTag("field_release_url"))
            Body("Asked: " + ReleaseCheck(context).addresses().joinToString(", then "), tag = "release_addresses", dim = true, small = true)
            Body("Patch in use: ${model.patchVersion} for game ${BuildConfig.GAME_VERSION}.", tag = "patch_line", dim = true, small = true)
            Outlined("Check now", "button_check_now", enabled = updates, icon = IconUpdate) {
                model.checkRelease(force = true)
                note = "Asked."
            }
            if (model.patchVersion != BuildConfig.PATCH_VERSION) {
                Outlined("Remove downloaded patch", "button_remove_patch", icon = IconTrash) {
                    if (Engine.runLive()) {
                        note = "A build is running. Remove the patch when it has finished."
                    } else {
                        PatchBundle.remove(context)
                        model.refreshRecord()
                    }
                }
            }
        }

        Heading("Storage")
        Panel {
            Body("What this app keeps on the phone, and what deleting each part costs.", dim = true, small = true)
            Outlined("Storage", "button_storage", icon = IconFolder) { model.go(PatcherModel.STORAGE) }
        }
        if (note.isNotEmpty()) Notice(note, Tone.NEUTRAL, tag = "status_line")
    }
}

// ---- storage ----

@Composable
fun StorageScreen(model: PatcherModel) {
    val context = LocalContext.current
    var confirm by remember { mutableStateOf<Storage.Item?>(null) }
    var note by remember { mutableStateOf("") }
    var asked by remember { mutableStateOf(false) }
    LaunchedEffect(Unit) { model.refreshStorage() }
    // Back from Android's settings (all files access) or its permission question: read again.
    OnReturn { if (asked) { asked = false; model.refreshStorage() } }
    val askWrite = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { model.refreshStorage() }
    val found = model.storage
    val items = Storage.items(found)
    val busy = model.run.running
    Screen(title = "Storage", onBack = { model.back() }) {
        Body(Storage.where(found), tag = "storage_where")
        if (model.storageHidden) HiddenNotice(model) { asked = true }
        if (found.folder.isEmpty() && Engine.sharedNeedsPermission(context)) {
            Notice("Allow access to files to keep the game files and the built game in ${Engine.sharedFolder()}, " +
                "where you can see and delete them.", Tone.INFO, tag = "storage_permission",
                actions = { TextButton(onClick = { askWrite.launch(android.Manifest.permission.WRITE_EXTERNAL_STORAGE) },
                    modifier = Modifier.testTag("button_storage_permission")) { Text("Allow") } })
        }
        if (busy) Body("Nothing can be deleted while a download, a build or a move runs.", tag = "storage_busy", dim = true, small = true)
        if (items.isEmpty()) {
            Panel { Body("Nothing is kept on this phone yet.", tag = "storage_empty", dim = true) }
        }
        for (item in items) {
            Panel(tag = "storage_${item.id}") {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        Text(item.title, style = MaterialTheme.typography.titleMedium, modifier = Modifier.testTag("storage_${item.id}_title"))
                        Body(item.where, tag = "storage_${item.id}_where", dim = true, small = true)
                    }
                    Text(Storage.size(item.bytes), style = MaterialTheme.typography.titleMedium,
                        modifier = Modifier.padding(start = 12.dp).testTag("storage_${item.id}_size"))
                }
                Outlined("Delete", "button_delete_${item.id}", enabled = !busy, icon = IconTrash, danger = true) { confirm = item }
            }
        }
        Body("The signing key is never deleted here: updates of the game need it.", dim = true, small = true)
        if (note.isNotEmpty()) Notice(note, Tone.NEUTRAL, tag = "status_line")
    }
    val item = confirm
    if (item != null) {
        AlertDialog(
            modifier = DialogTags,
            onDismissRequest = { confirm = null },
            icon = { Icon(IconTrash, null) },
            title = { Text("Delete ${item.title.replaceFirstChar { it.lowercase() }}?") },
            text = { Text(item.warning, modifier = Modifier.testTag("dialog_text")) },
            confirmButton = {
                TextButton(modifier = Modifier.testTag("dialog_confirm"), onClick = {
                    confirm = null
                    model.deleteItem(item.id) { note = "${item.title} deleted. ${Storage.size(item.bytes)} freed." }
                }) { Text("Delete") }
            },
            dismissButton = { TextButton(modifier = Modifier.testTag("dialog_dismiss"), onClick = { confirm = null }) { Text("Keep") } },
        )
    }
}

/** The game folder holds files an earlier install made: all files access, or a new download beside them. */
@Composable
fun HiddenNotice(model: PatcherModel, onAsk: () -> Unit) {
    val context = LocalContext.current
    Notice("This app cannot read the game files in ${Engine.sharedFolder()}: an earlier install of it made them. " +
        "Allow all files access to use them, or download them again into a new folder.",
        Tone.WARN, tag = "storage_hidden", title = "Game files from an earlier install",
        actions = {
            TextButton(onClick = {
                onAsk()
                val intent = Intent(Settings.ACTION_MANAGE_APP_ALL_FILES_ACCESS_PERMISSION, Uri.parse("package:${context.packageName}"))
                try {
                    context.startActivity(intent)
                } catch (none: Exception) {
                    context.startActivity(Intent(Settings.ACTION_MANAGE_ALL_FILES_ACCESS_PERMISSION))
                }
            }, modifier = Modifier.testTag("button_all_files")) { Text("Allow all files access") }
            TextButton(onClick = { model.downloadAgain() }, modifier = Modifier.testTag("button_download_again")) { Text("Download again") }
        })
}

// ---- about ----

private fun notices(context: Context): String {
    val all = StringBuilder()
    val names = context.assets.list("")?.filter { it.startsWith("NOTICES") }?.sorted() ?: emptyList()
    for (name in names) {
        try {
            all.append(context.assets.open(name).bufferedReader().use { it.readText() }).append("\n")
        } catch (unreadable: Exception) {
            // skip
        }
    }
    if (names.none { it.startsWith("NOTICES-tools") }) all.append("This build of the patcher carries no build tools.\n")
    return all.toString()
}

@Composable
fun AboutScreen(model: PatcherModel) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    var licences by remember { mutableStateOf<String?>(null) }
    var loading by remember { mutableStateOf(false) }
    Screen(title = "About", onBack = { model.back() }) {
        Panel(colour = MaterialTheme.colorScheme.surfaceContainer, padding = 20.dp) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                IconTile(IconCrown, 52.dp, MaterialTheme.colorScheme.primaryContainer, MaterialTheme.colorScheme.onPrimaryContainer)
                Spacer(Modifier.width(16.dp))
                Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                    Text("K2C Port Patcher ${BuildConfig.VERSION_NAME}", style = MaterialTheme.typography.titleLarge,
                        modifier = Modifier.testTag("about_version"))
                    Body("Builds Kingdom Two Crowns ${BuildConfig.GAME_VERSION} with patch ${model.patchVersion}.", tag = "about_patch",
                        dim = true, small = true)
                }
            }
            Body("An unofficial fan project. It is not made or endorsed by the game's developer or publisher. " +
                "It contains nothing of the game: you build from your own copy.", small = true)
            Body("Free software under the GNU Affero General Public License, version 3 or later.", dim = true, small = true)
        }
        Heading("Credits")
        Panel {
            Body("Inspired by the Morphe manager. No code of theirs is included.", tag = "credit_morphe")
            Body("The steps, the home card, the progress ring and the themes follow the way their app works, " +
                "rebuilt in this app's own code.", dim = true, small = true)
            Link("morphe.software", "link_morphe", icon = IconGlobe) { openLink(context, MORPHE) }
        }
        Heading("Licences")
        Panel {
            Body("The build tools inside this app are free software of other projects.", dim = true, small = true)
            Outlined(if (licences == null) "Show licences" else "Hide licences", "button_licences", enabled = !loading) {
                if (licences != null) {
                    licences = null
                } else {
                    loading = true
                    scope.launch {
                        licences = withContext(Dispatchers.IO) { notices(context) }
                        loading = false
                    }
                }
            }
            val text = licences
            if (text != null) {
                Text(text, fontFamily = FontFamily.Monospace, fontSize = 11.sp, lineHeight = 15.sp, modifier = Modifier.testTag("licences_text"))
            }
        }
        Text(String.format(Locale.ROOT, "Android %s · %s", Build.VERSION.RELEASE, Build.SUPPORTED_ABIS.firstOrNull() ?: ""),
            style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
    }
}
