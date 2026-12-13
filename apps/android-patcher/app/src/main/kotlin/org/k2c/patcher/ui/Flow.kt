// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher.ui

import android.Manifest
import android.content.Context
import android.content.Intent
import android.content.pm.PackageManager
import android.net.ConnectivityManager
import android.net.Uri
import android.os.Build
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.AnimatedVisibility
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.selection.selectable
import androidx.compose.foundation.text.KeyboardActions
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.Checkbox
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedTextField
import androidx.compose.material3.RadioButton
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalFocusManager
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.Role
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.input.ImeAction
import androidx.compose.ui.text.input.KeyboardCapitalization
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.k2c.patcher.BuildConfig
import org.k2c.patcher.Compat
import org.k2c.patcher.CopyView
import org.k2c.patcher.DepotImport
import org.k2c.patcher.DeviceView
import org.k2c.patcher.Downloads
import org.k2c.patcher.Engine
import org.k2c.patcher.PatcherModel
import org.k2c.patcher.RunView
import org.k2c.patcher.ServerCheck
import org.k2c.patcher.Sizes
import org.k2c.patcher.StageView
import org.k2c.patcher.SteamLogin
import org.k2c.patcher.Versions
import org.k2c.patcher.Storage
import org.k2c.patcher.Wording
import java.io.File
import java.text.DateFormat
import java.util.Date
import java.util.Locale

private const val UNITY_TERMS = "https://unity.com/legal/terms-of-service"

fun openLink(context: Context, address: String) {
    try {
        context.startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(address)).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    } catch (noBrowser: Exception) {
        copyText(context, "link", address)
    }
}

/** Android 13 and later ask before an app may show notifications: asked once, when the first long run starts. */
@Composable
fun rememberNotificationAsk(model: PatcherModel, then: () -> Unit): () -> Unit {
    val context = LocalContext.current
    val ask = rememberLauncherForActivityResult(ActivityResultContracts.RequestPermission()) { then() }
    return {
        if (Build.VERSION.SDK_INT >= 33 && !model.choices.notificationsAsked &&
            context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            model.choices.notificationsAsked = true
            ask.launch(Manifest.permission.POST_NOTIFICATIONS)
        } else {
            then()
        }
    }
}

fun notificationsOff(context: Context): Boolean =
    Build.VERSION.SDK_INT >= 33 && context.checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED

// ---- home: one card for the game this patcher builds ----

@Composable
fun HomeScreen(model: PatcherModel) {
    val context = LocalContext.current
    val record = model.record
    val run = model.run
    val offer = model.offeredPatch()
    // The release file says this patcher may no longer build: no new build starts from here.
    val tooOld = model.tooOld
    val needsPatcher = model.patchNeedingPatcher()
    var menu by remember { mutableStateOf(false) }
    var startOver by remember { mutableStateOf(false) }
    // A run that failed, or that the app was closed in, waits here for Resume: the app never
    // takes it up by itself, and Start over (after a warning) begins again at step 1.
    val stopped = run.failed || (run.running && model.stalled)
    val building = run.running && !model.stalled && run.kind == "build"
    val buildStopped = stopped && run.kind == "build"
    val downloading = run.running && !model.stalled && run.kind == "prepare"
    val downloadStopped = stopped && run.kind == "prepare"
    // A run of both targets that stopped with one half finished: that half is ready all the same.
    val halfReady = when {
        !buildStopped || run.target != "both" -> ""
        run.half("android") == "done" && record.hasApk -> "android"
        run.half("web") == "done" && record.hasBundle -> "web"
        else -> ""
    }
    // What the player has (installed, else built), against the newest patch known: the offered
    // one, else the one this patcher builds with.
    val have = record.built.isNotEmpty() || record.installed.isNotEmpty() || record.hasApk || record.hasBundle
    val mine = record.installedPatch.ifEmpty { record.builtPatch }
    val newest = offer?.version ?: model.patchVersion
    val behind = have && (offer != null || (mine.isNotEmpty() && Versions.isNewer(newest, mine)))
    // The account's DLC changed since the last build from Steam (bought or refunded): one line, and Build again.
    val builtDlc = record.builtDlc
    val dlcChange = if (record.built.isEmpty() || builtDlc == null || record.ownedDlc == null || model.choices.source != "steam") null
        else Wording.dlcChange(Wording.dlcNames(record.ownedDlc), Wording.dlcNames(builtDlc))
    // Each visit reads the record again: a look at the licences in step 2 may have changed what is owned.
    LaunchedEffect(Unit) { model.refreshRecord(); model.refreshStorage() }
    val percent = (run.overall * 100).toInt()
    val (state, pill) = when {
        building -> "Building, $percent%" to Pill.ACTIVE
        halfReady == "android" -> "Ready to install" to Pill.DONE
        halfReady == "web" -> "Browser file ready" to Pill.DONE
        buildStopped -> (if (run.failed) "The build stopped" else "The build is paused") to Pill.FAILED
        downloading -> "Downloading, $percent%" to Pill.ACTIVE
        downloadStopped -> (if (run.failed) "The download stopped" else "The download is paused") to Pill.FAILED
        tooOld -> "Patcher too old" to Pill.FAILED
        !have -> "Not built yet" to Pill.WAITING
        behind -> "Patch $newest available" to Pill.NEWS
        needsPatcher != null && have -> "Patch ${needsPatcher.version} needs a newer patcher" to Pill.NEWS
        dlcChange != null && !downloading -> "DLC changed" to Pill.NEWS
        else -> "Up to date" to Pill.DONE
    }
    Screen(
        title = "K2C Port Patcher",
        actions = {
            IconButton(onClick = { menu = true }, modifier = Modifier.testTag("button_menu")) { Icon(IconMore, contentDescription = "Menu") }
            DropdownMenu(modifier = DialogTags, expanded = menu, onDismissRequest = { menu = false }) {
                DropdownMenuItem(text = { Text("Advanced") }, leadingIcon = { Icon(IconSettings, null) },
                    modifier = Modifier.testTag("menu_advanced"), onClick = { menu = false; model.go(PatcherModel.ADVANCED) })
                DropdownMenuItem(text = { Text("Storage") }, leadingIcon = { Icon(IconFolder, null) },
                    modifier = Modifier.testTag("menu_storage"), onClick = { menu = false; model.go(PatcherModel.STORAGE) })
                DropdownMenuItem(text = { Text("Details and log") }, leadingIcon = { Icon(IconLog, null) },
                    modifier = Modifier.testTag("menu_log"), onClick = { menu = false; model.go(PatcherModel.DETAILS) })
                DropdownMenuItem(text = { Text("About") }, leadingIcon = { Icon(IconInfo, null) },
                    modifier = Modifier.testTag("menu_about"), onClick = { menu = false; model.go(PatcherModel.ABOUT) })
            }
        },
    ) {
        Card(
            Modifier.fillMaxWidth().testTag("home_card")
                .clickable(enabled = building || buildStopped) { model.go(PatcherModel.BUILD) },
            shape = MaterialTheme.shapes.extraLarge,
            colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceContainer),
        ) {
            Column(Modifier.padding(20.dp), verticalArrangement = Arrangement.spacedBy(14.dp)) {
                Row(verticalAlignment = Alignment.CenterVertically) {
                    IconTile(IconCrown, 56.dp, MaterialTheme.colorScheme.primaryContainer, MaterialTheme.colorScheme.onPrimaryContainer)
                    Spacer(Modifier.width(16.dp))
                    Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                        Text("Kingdom Two Crowns", style = MaterialTheme.typography.titleLarge)
                        Text("Online co-op, built from your own copy", style = MaterialTheme.typography.bodyMedium,
                            color = MaterialTheme.colorScheme.onSurfaceVariant)
                    }
                }
                StatePill(pill, state, tag = "home_state")
                if (building || downloading) Bar(run.overall)
                if (record.built.isNotEmpty() || record.installed.isNotEmpty()) {
                    Column(verticalArrangement = Arrangement.spacedBy(4.dp)) {
                        if (record.built.isNotEmpty()) {
                            val date = DateFormat.getDateInstance(DateFormat.MEDIUM, Locale.getDefault()).format(Date(record.builtAtMs))
                            Body("Built ${record.built} on $date", tag = "home_built", dim = true, small = true)
                        }
                        if (record.installed.isNotEmpty()) Body("Installed ${record.installed}", tag = "home_installed", dim = true, small = true)
                        if (builtDlc != null) Body(Wording.builtDlc(Wording.dlcNames(builtDlc)), tag = "home_dlc", dim = true, small = true)
                    }
                }
                if (dlcChange != null && !building && !downloading) Body(dlcChange, tag = "home_dlc_change", small = true)
                if (behind && !building && !downloading) {
                    Body("Patch $newest is available." + (if (mine.isNotEmpty()) " You have $mine." else ""), tag = "home_patch", small = true)
                    if (offer != null && offer.notes.isNotEmpty()) Body(offer.notes, tag = "home_notes", dim = true, small = true)
                }
                if (halfReady.isNotEmpty()) {
                    Body(if (halfReady == "android") "The browser build stopped." else "The Android build stopped.",
                        tag = "home_half", small = true)
                }
                when {
                    halfReady.isNotEmpty() -> ButtonPair({ m ->
                        Tonal("Show the build", tag = "button_show_build", icon = IconChevron, modifier = m) { model.go(PatcherModel.BUILD) }
                    }) { m ->
                        Tonal(if (halfReady == "android") (if (record.installed.isEmpty()) "Install" else "Install again") else "Browser file",
                            tag = "button_result", icon = if (halfReady == "android") IconDownload else IconSave, modifier = m) {
                            model.go(PatcherModel.RESULT)
                        }
                    }
                    building -> Primary("Show the build", icon = IconChevron) { model.go(PatcherModel.BUILD) }
                    downloading -> Primary("Show the download", icon = IconChevron) { model.go(PatcherModel.DOWNLOAD) }
                    buildStopped || downloadStopped -> {
                        Primary("Resume", tag = "button_resume", enabled = !(buildStopped && tooOld), icon = IconRetry) { model.resumeRun() }
                        Outlined("Start over", "button_start_over", icon = IconStop) { startOver = true }
                    }
                    !have -> Primary("Start", enabled = !tooOld, icon = IconPlay) { model.go(PatcherModel.TARGET) }
                    else -> {
                        if (behind) Primary("Update", tag = "button_update", enabled = !tooOld, icon = IconUpdate) { model.update() }
                        val again: @Composable (Modifier) -> Unit = { m ->
                            Tonal("Build again", tag = "button_build_again", enabled = !tooOld, icon = IconRetry, modifier = m) {
                                model.go(PatcherModel.TARGET)
                            }
                        }
                        if (record.hasApk || record.hasBundle) {
                            val label = if (!record.hasApk) "Browser file" else if (record.installed.isEmpty()) "Install" else "Install again"
                            ButtonPair(again) { m ->
                                Tonal(label, tag = "button_result", icon = if (record.hasApk) IconDownload else IconSave, modifier = m) {
                                    model.go(PatcherModel.RESULT)
                                }
                            }
                        } else {
                            again(Modifier.fillMaxWidth())
                        }
                    }
                }
            }
        }
        if (model.storageHidden && !building && !downloading) HiddenNotice(model) { model.refreshStorage() }
        // Android closed the app while Steam waited for the player: said here, and step 2 is one tap away.
        if (model.steam.message == SteamLogin.LOST) {
            Notice(SteamLogin.LOST, Tone.WARN, tag = "home_signin_lost", title = "The sign-in was interrupted",
                actions = {
                    Link("Sign in again", "button_signin_again", icon = IconChevron) {
                        model.reset(PatcherModel.HOME, PatcherModel.TARGET, PatcherModel.SIGNIN)
                    }
                })
        }
        PatcherNotice(model)
        Lead("Builds the game on this phone from your own copy. Nothing of the game is in this app, and nothing of yours is uploaded.")
    }

    if (startOver) {
        AlertDialog(
            modifier = DialogTags,
            onDismissRequest = { startOver = false },
            icon = { Icon(IconWarning, null) },
            title = { Text("Start over?", modifier = Modifier.testTag("dialog_title")) },
            text = {
                Text(if (buildStopped) "This deletes the unfinished build and what it made so far. Your downloads stay."
                    else "This ends the unfinished download. What was downloaded so far stays on the phone.")
            },
            confirmButton = {
                TextButton(modifier = Modifier.testTag("dialog_confirm"), onClick = { startOver = false; model.startOver() }) {
                    Text("Start over")
                }
            },
            dismissButton = { TextButton(modifier = Modifier.testTag("dialog_dismiss"), onClick = { startOver = false }) { Text("Cancel") } },
        )
    }
}

/**
 * The patcher's own news, one line at most, with the link to its release page: too old to build
 * (the release's least patcher), a newer patch that needs a newer patcher, or ([newer]) a newer
 * patcher. Only from an answer the version check received.
 */
@Composable
fun PatcherNotice(model: PatcherModel, newer: Boolean = true) {
    val context = LocalContext.current
    val page = model.release.patcherUrl
    val link: (@Composable androidx.compose.foundation.layout.FlowRowScope.() -> Unit)? = if (page.isNotEmpty()) {
        { Link("Open the release page", "button_patcher_page") { openLink(context, page) } }
    } else null
    val needs = model.patchNeedingPatcher()
    val patcher = model.release.patcherVersion
    when {
        model.tooOld -> Notice(model.tooOldLine, Tone.ERROR, tag = "patcher_too_old", title = "Update the patcher", actions = link)
        needs != null -> Notice(Compat.needsPatcherLine(needs, BuildConfig.VERSION_NAME), Tone.INFO, tag = "patch_needs_patcher",
            icon = IconUpdate, actions = link)
        newer && patcher.isNotEmpty() && Versions.isNewer(patcher, BuildConfig.VERSION_NAME) ->
            Notice("Patcher $patcher is available. You have ${BuildConfig.VERSION_NAME}.", Tone.INFO, tag = "home_patcher_update",
                icon = IconUpdate, actions = link)
    }
}

// ---- step 1 ----

private data class TargetChoice(val id: String, val name: String, val line: String, val icon: ImageVector)

@Composable
fun TargetScreen(model: PatcherModel) {
    val context = LocalContext.current
    var target by remember { mutableStateOf(model.choices.target) }
    val browser = remember { Engine.browserOffered(context) }
    val device by produceState<DeviceView?>(null, target) {
        value = withContext(Dispatchers.IO) { Engine.device(context, target, model.test.fakeRamGib) }
    }
    Screen(
        title = "What do you want to build?", step = 1, onBack = { model.back() },
        bottom = {
            Primary("Next", enabled = device?.enoughStorage == true) {
                model.choices.target = target
                model.go(PatcherModel.SIGNIN)
            }
        },
    ) {
        Lead("Pick what to make from your copy of the game.")
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            for (choice in listOf(
                TargetChoice("android", "Android game", "An APK for this phone.", IconPhone),
                TargetChoice("web", "Browser build", "One file you open on the K2C Port website from any computer.", IconGlobe),
                TargetChoice("both", "Both", "The Android game and the browser file.", IconLayers),
            )) {
                val selected = target == choice.id
                // Not in this version: shown, so the player knows it is coming, but not selectable.
                val offered = choice.id == "android" || browser
                Card(
                    Modifier.fillMaxWidth().testTag("radio_${choice.id}")
                        .selectable(selected = selected, enabled = offered, role = Role.RadioButton) { target = choice.id },
                    shape = MaterialTheme.shapes.large,
                    colors = CardDefaults.cardColors(containerColor = if (selected) MaterialTheme.colorScheme.secondaryContainer
                    else MaterialTheme.colorScheme.surfaceContainerLow),
                    border = if (selected) BorderStroke(2.dp, MaterialTheme.colorScheme.primary) else null,
                ) {
                    Row(Modifier.padding(16.dp), verticalAlignment = Alignment.CenterVertically) {
                        IconTile(choice.icon, 44.dp,
                            if (selected) MaterialTheme.colorScheme.primary else MaterialTheme.colorScheme.surfaceContainerHighest,
                            if (selected) MaterialTheme.colorScheme.onPrimary else MaterialTheme.colorScheme.onSurfaceVariant)
                        Spacer(Modifier.width(16.dp))
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            Text(choice.name, style = MaterialTheme.typography.titleMedium,
                                color = if (offered) Color.Unspecified else MaterialTheme.colorScheme.onSurfaceVariant)
                            Text(if (offered) choice.line else "Not in this version yet.", style = MaterialTheme.typography.bodyMedium,
                                color = MaterialTheme.colorScheme.onSurfaceVariant,
                                modifier = if (offered) Modifier else Modifier.testTag("radio_${choice.id}_off"))
                        }
                        RadioButton(selected = selected, onClick = null, enabled = offered)
                    }
                }
            }
        }
        val known = device
        if (known == null) {
            Notice("Checking the free storage…", Tone.NEUTRAL, busy = true)
        } else {
            val line = String.format(Locale.ROOT, "Needs about %.0f GB free. You have %.1f GB.", known.requiredGib, known.freeGib)
            if (known.enoughStorage) Notice(line, Tone.NEUTRAL, tag = "storage_line", icon = IconArchive)
            else Notice(line + String.format(Locale.ROOT, " Free up %.1f GB more.", Wording.moreGib(known.requiredGib, known.freeGib)),
                Tone.ERROR, tag = "storage_line", title = "Not enough space")
        }
    }
}

// ---- step 2: sign in to Steam ----

@Composable
fun SignInScreen(model: PatcherModel) {
    val login = model.steam
    val focus = LocalFocusManager.current
    // The password lives only in this screen while it is typed, and goes to the engine as a char
    // array, which the engine wipes. Nothing typed is saved.
    var password by remember { mutableStateOf("") }
    var shown by remember { mutableStateOf(false) }
    var leaving by remember { mutableStateOf(false) }
    // Each visit reads the kept sign-in again: a download may have found it expired meanwhile.
    // ... and asks Steam what the account owns now: a DLC bought since the sign-in shows here.
    LaunchedEffect(Unit) { login.refresh(online = true) }
    val phase = login.phase
    val waiting = login.waiting || (phase == SteamLogin.Phase.WORKING && login.waitingFor != SteamLogin.Phase.FORM)

    fun send() {
        if (!login.canSend(password)) return
        val secret = password.toCharArray()
        password = ""
        focus.clearFocus()
        login.send(secret)
    }

    Screen(
        title = "Sign in to Steam", step = 2, onBack = { model.back() },
        bottom = {
            if (phase == SteamLogin.Phase.SIGNED_IN) {
                Primary("Next") {
                    model.choices.source = "steam"
                    model.go(PatcherModel.DOWNLOAD)
                }
            } else if (login.checking) {
                Primary("Sign in", enabled = false) {}
            } else if (waiting) {
                // While Steam waits there is one way on (the code; or the approval, which needs no
                // tap) and one way out (Cancel sign-in, above).
                Primary("Send code", enabled = login.canSend(password), busy = login.busy) { send() }
            } else {
                Primary("Sign in", enabled = login.canSend(password), busy = login.busy) { send() }
                Tonal("I want to download it myself", tag = "button_manual", icon = IconFolder) { model.go(PatcherModel.MANUAL) }
            }
        },
    ) {
        Lead("The game is downloaded from Steam with the account that owns Kingdom Two Crowns.")
        when {
            phase == SteamLogin.Phase.SIGNED_IN -> {
                // Signing out deletes the kept sign-in, and a new one needs Steam Guard again: it is
                // asked first, and the button sits below the message, not where the fields were.
                Notice(login.summary ?: SteamLogin.SIGNED_IN_ON_DEVICE, Tone.GOOD, tag = "steam_summary", busy = login.rechecking,
                    actions = {
                        TextButton(onClick = { login.recheck() }, enabled = !login.rechecking,
                            modifier = Modifier.testTag("button_recheck")) { Text(if (login.rechecking) "Checking with Steam…" else "Check again") }
                        TextButton(onClick = { leaving = true }, modifier = Modifier.testTag("button_sign_out")) { Text("Sign out") }
                    })
                if (login.note.isNotEmpty()) Body(login.note, tag = "steam_note", dim = true, small = true)
            }
            login.checking -> Notice("Checking the kept sign-in…", Tone.NEUTRAL, busy = true)
            waiting -> {
                // Steam waits for the player. The sign-in stays open in the app's model, also when
                // the player switches to the Steam app or the mail app to read the code.
                val approve = login.phase == SteamLogin.Phase.APPROVE || login.waitingFor == SteamLogin.Phase.APPROVE
                if (approve) {
                    Notice("Approve the sign-in in your Steam app, or type the code it shows.", Tone.INFO, tag = "guard_line",
                        title = "Waiting for Steam", icon = IconPhone, busy = true)
                    if (login.problem) Notice(login.message, Tone.ERROR, tag = "status_line")
                } else {
                    Notice(login.message, if (login.problem) Tone.ERROR else Tone.INFO, tag = "status_line", title = "Steam Guard",
                        icon = if (login.message.contains("e-mail")) IconMail else IconKey, busy = login.busy)
                }
                OutlinedTextField(login.code, { login.code = it.trim() }, label = { Text("Steam Guard code") }, singleLine = true,
                    enabled = !login.busy, leadingIcon = { Icon(IconKey, null) },
                    keyboardOptions = KeyboardOptions(autoCorrectEnabled = false, capitalization = KeyboardCapitalization.Characters,
                        imeAction = ImeAction.Go),
                    keyboardActions = KeyboardActions(onGo = { send() }),
                    modifier = Modifier.fillMaxWidth().testTag("field_guard"))
                val where = if (!approve && login.message.contains("e-mail")) "your e-mail" else "the Steam app"
                Body("You can switch to $where and come back: this sign-in stays open meanwhile.",
                    dim = true, small = true, tag = if (approve) "" else "guard_line")
                Link("Cancel sign-in", "button_cancel_signin", icon = IconClose) { login.cancel() }
            }
            else -> {
                OutlinedTextField(login.account, { login.account = it }, label = { Text("Steam account name") }, singleLine = true,
                    enabled = !login.busy, leadingIcon = { Icon(IconPerson, null) },
                    keyboardOptions = KeyboardOptions(autoCorrectEnabled = false, capitalization = KeyboardCapitalization.None,
                        imeAction = ImeAction.Next),
                    modifier = Modifier.fillMaxWidth().testTag("field_account"))
                OutlinedTextField(password, { password = it }, label = { Text("Password") }, singleLine = true,
                    enabled = !login.busy, leadingIcon = { Icon(IconLock, null) },
                    visualTransformation = if (shown) VisualTransformation.None else PasswordVisualTransformation(),
                    trailingIcon = {
                        IconButton(onClick = { shown = !shown }, modifier = Modifier.testTag("button_show_password")) {
                            Icon(if (shown) IconEyeOff else IconEye, contentDescription = if (shown) "Hide password" else "Show password")
                        }
                    },
                    keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Password, autoCorrectEnabled = false, imeAction = ImeAction.Go),
                    keyboardActions = KeyboardActions(onGo = { send() }),
                    modifier = Modifier.fillMaxWidth().testTag("field_password"))
                Body("Your password goes to Steam only and is not saved.", tag = "password_line", dim = true, small = true)
                if (login.message.isNotEmpty()) {
                    val interrupted = login.message == SteamLogin.LOST || login.message == SteamLogin.TIMED_OUT
                    when {
                        login.busy -> Notice(login.message, Tone.NEUTRAL, tag = "status_line", busy = true)
                        interrupted -> Notice(login.message, Tone.WARN, tag = "status_line", title = "The sign-in was interrupted")
                        else -> Notice(login.message, if (login.problem) Tone.ERROR else Tone.INFO, tag = "status_line")
                    }
                }
            }
        }
    }
    if (leaving) {
        AlertDialog(
            modifier = DialogTags,
            onDismissRequest = { leaving = false },
            icon = { Icon(IconPerson, null) },
            title = { Text("Sign out of Steam?", modifier = Modifier.testTag("dialog_title")) },
            text = { Text("The sign-in kept on this phone is deleted. To download again, you sign in again and confirm it with Steam Guard.") },
            confirmButton = {
                TextButton(modifier = Modifier.testTag("dialog_confirm"), onClick = {
                    leaving = false
                    password = ""
                    login.signOut { model.checkDownloads() }
                }) { Text("Sign out") }
            },
            dismissButton = { TextButton(modifier = Modifier.testTag("dialog_dismiss"), onClick = { leaving = false }) { Text("Stay signed in") } },
        )
    }
}

// ---- step 2, the other way: bring the game copy yourself ----

@Composable
fun ManualScreen(model: PatcherModel) {
    val context = LocalContext.current
    val copy = model.copy
    val expected by produceState<DepotImport.Expected?>(null) { value = withContext(Dispatchers.IO) { DepotImport.expected(context) } }
    // The copy already on the device and the state of its check (its version read from its files, never hashed here).
    var refresh by remember { mutableStateOf(0) }
    val here by produceState<CopyView?>(null, copy.result, copy.accepted, refresh) {
        value = withContext(Dispatchers.IO) { Engine.copyView(context, "local", readVersion = true) }
    }
    val alreadyHere = here?.found == true
    val done = copy.result
    val onDevice = !copy.working && (alreadyHere || done?.matches == true || copy.accepted)
    var confirm by remember { mutableStateOf(false) }
    var deleting by remember { mutableStateOf(false) }

    // The system's own pickers. The zip is read from the picked document as a stream (never
    // copied whole first); a folder is walked and copied file by file. Both report every file.
    val zip = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocument()) { uri -> if (uri != null) model.bring(uri, false) }
    val folder = rememberLauncherForActivityResult(ActivityResultContracts.OpenDocumentTree()) { uri -> if (uri != null) model.bring(uri, true) }
    val zipTypes = arrayOf("application/zip", "application/x-zip-compressed", "application/octet-stream")
    fun chooseZip() = zip.launch(zipTypes)
    fun chooseFolder() = folder.launch(null)
    fun chooseAgain() {
        val last = copy.lastPick
        model.discardCopy()
        if (last == "folder") chooseFolder() else chooseZip()
    }
    LaunchedEffect(model.testImport) {
        val path = model.testImport
        if (path != null) {
            model.testImport = null
            model.bring(Uri.fromFile(File(path)), false)
        }
    }
    val manifest = expected?.manifest ?: ""
    val command = "download_depot 701160 701162 $manifest".trim()

    val scroll = rememberScrollState()
    LaunchedEffect(copy.working, done) { if (copy.working || done != null) scroll.animateScrollTo(0) }
    Screen(
        title = "Download it yourself", step = 2, onBack = { model.back() }, scroll = scroll,
        bottom = {
            if (onDevice) {
                Primary("Next") {
                    model.choices.source = "local"
                    model.go(PatcherModel.DOWNLOAD)
                }
            }
            ButtonPair({ m -> Tonal("Choose zip", tag = "button_zip", enabled = !copy.working, icon = IconArchive, modifier = m) { chooseZip() } },
                { m -> Tonal("Choose folder", tag = "button_folder", enabled = !copy.working, icon = IconFolder, modifier = m) { chooseFolder() } })
        },
    ) {
        // What happened to a copy that was picked comes first: the page is long, and the player
        // returns from the file picker to its top.
        if (copy.working) {
            Panel(tag = "import_panel") {
                val text = if (copy.total > 0) "Checking files, ${Sizes.counter(copy.files.toLong(), copy.total.toLong())}"
                else "Checking files, ${Wording.count(copy.files)}"
                Row(verticalAlignment = Alignment.CenterVertically) {
                    if (!LocalStill.current) WavySpinner(side = 22.dp, colour = MaterialTheme.colorScheme.primary)
                    Spacer(Modifier.width(12.dp))
                    Text(text, style = MaterialTheme.typography.bodyLarge, modifier = Modifier.testTag("import_progress"))
                }
                if (copy.total > 0) Bar(copy.files.toFloat() / copy.total) else BusyBar()
                Body("You can leave this screen; the check goes on.", dim = true, small = true)
            }
        }
        if (done != null && !copy.working) {
            when {
                done.error.isNotEmpty() && done.files == 0 -> Notice(done.error, Tone.ERROR, tag = "import_result", actions = {
                    TextButton(onClick = { chooseAgain() }, modifier = Modifier.testTag("button_choose_again")) { Text("Choose again") }
                })
                // Not the game at all: no way past this but another copy.
                !done.isGame -> Notice("This is not the Mac version of Kingdom Two Crowns.", Tone.ERROR, tag = "import_result", actions = {
                    TextButton(onClick = { chooseAgain() }, modifier = Modifier.testTag("button_choose_again")) { Text("Choose again") }
                })
                done.matches -> Notice("This is Kingdom Two Crowns ${done.gameVersion}. All files match.", Tone.GOOD, tag = "import_result")
                else -> {
                    Notice(Wording.checkFailed(done.differ.size, done.missing.size, done.gameVersion), Tone.WARN, tag = "import_result",
                        actions = {
                            TextButton(onClick = { copy.showFiles = !copy.showFiles }, modifier = Modifier.testTag("button_show_files")) {
                                Text(if (copy.showFiles) "Hide files" else "Show files")
                            }
                            if (!copy.accepted) {
                                TextButton(onClick = { chooseAgain() }, modifier = Modifier.testTag("button_choose_again")) { Text("Choose again") }
                                TextButton(onClick = { confirm = true }, modifier = Modifier.testTag("button_use_anyway")) { Text("Use anyway") }
                            }
                        })
                    AnimatedVisibility(copy.showFiles) {
                        Panel(spacing = 4.dp) {
                            val inside = { path: String -> path.substringAfter("KingdomTwoCrowns.app/") }
                            for (name in (done.differ.map { "differs: " + inside(it) } + done.missing.map { "missing: " + inside(it) }).take(60)) {
                                Text(name, style = MaterialTheme.typography.bodySmall, fontFamily = FontFamily.Monospace)
                            }
                        }
                    }
                    if (copy.accepted) Body("The check was bypassed.", tag = "import_bypassed", dim = true, small = true)
                }
            }
        } else if (alreadyHere && !copy.working) {
            val seen = here!!
            // Delete is offered only for copies known to be of another version (seen.bytes counts
            // just those); a copy that was never checked may be the right one and is not offered.
            val delete: (@Composable androidx.compose.foundation.layout.FlowRowScope.() -> Unit)? = if (seen.bytes <= 0) null else {
                {
                    TextButton(onClick = { deleting = true }, modifier = Modifier.testTag("button_delete_old_copy")) {
                        Text("Delete it (${Sizes.bytes(seen.bytes)})")
                    }
                }
            }
            when {
                seen.checked -> Notice("Kingdom Two Crowns ${seen.version} is already on this device. All files match.", Tone.GOOD,
                    tag = "import_result")
                seen.state == "anyway" -> Notice("The game copy on this device did not pass the check" +
                    (if (seen.version.isNotEmpty()) " (it is version ${seen.version})" else "") +
                    ". It is used because you chose to use it anyway.", Tone.WARN, tag = "import_result", actions = delete)
                seen.wrong && seen.version.isNotEmpty() && seen.version != seen.pinned -> Notice("The game copy on this device is " +
                    "version ${seen.version}; this patcher builds ${seen.pinned}. Delete it, then bring version ${seen.pinned}.",
                    Tone.WARN, tag = "import_result", actions = delete)
                seen.wrong -> Notice("The game copy on this device did not pass the check for version ${seen.pinned}. Delete it, " +
                    "then bring version ${seen.pinned}.", Tone.WARN, tag = "import_result", actions = delete)
                else -> Notice("A game copy is on this device. It has not been checked yet: the check runs in step 3.",
                    Tone.NEUTRAL, tag = "import_result")
            }
        }
        if (onDevice) {
            Notice("DLC ownership can't be verified this way. You won't be able to access DLC content. " +
                "To play with your DLC, go back and sign in with Steam.", Tone.NEUTRAL, tag = "dlc_line")
        }
        Lead("Download the Mac version of the game with Steam on a computer, then bring it to this phone.")
        Panel(spacing = 20.dp) {
            Numbered(1) {
                Body("Open the Steam console on a computer where Steam is signed in.")
                Body("Windows: press Win+R, type this, press Enter.", dim = true, small = true)
                Command("steam://open/console", "cmd_console")
                Body("Mac, in Terminal:", dim = true, small = true)
                Command("open steam://open/console", "cmd_console_mac")
                Body("Linux, in a terminal:", dim = true, small = true)
                Command("steam steam://open/console", "cmd_console_linux")
            }
            Numbered(2) {
                Body("In the console, type this and wait for \"Depot download complete\":")
                Command(command, "cmd_depot")
                expected?.let { Body("It is about ${gigabytes(it.bytes)}.", dim = true, small = true) }
            }
            Numbered(3) {
                Body("Steam prints the folder it saved to. It is called depot_701162.")
                Body("Windows: C:\\Program Files (x86)\\Steam\\steamapps\\content\\app_701160\\depot_701162", dim = true, small = true)
                Body("Mac: ~/Library/Application Support/Steam/steamapps/content/app_701160/depot_701162", dim = true, small = true)
                Body("Linux: ~/.steam/steam/steamapps/content/app_701160/depot_701162", dim = true, small = true)
            }
            Numbered(4) { Body("Zip that folder: right-click it and choose \"Compress to ZIP file\" (Windows) or \"Compress\" (Mac).") }
            Numbered(5) { Body("Copy the zip to this phone, by cable or a cloud drive, then pick it here.") }
        }
    }

    if (deleting) {
        DeleteOldCopyDialog(here?.bytes ?: 0, here?.pinned ?: BuildConfig.GAME_VERSION, onDismiss = { deleting = false }) {
            deleting = false
            model.deleteOldCopy(toStep2 = false) { refresh++ }
        }
    }
    if (confirm) {
        AlertDialog(
            modifier = DialogTags,
            onDismissRequest = { confirm = false },
            icon = { Icon(IconWarning, null) },
            title = { Text("Build with files that did not pass the check?") },
            text = { Text("The build may fail, or the game may not work. Co-op players with version " +
                "${expected?.gameVersion ?: BuildConfig.GAME_VERSION} will refuse to play with it.") },
            confirmButton = {
                TextButton(modifier = Modifier.testTag("dialog_confirm"), onClick = { confirm = false; model.useAnyway() }) { Text("Use anyway") }
            },
            dismissButton = { TextButton(modifier = Modifier.testTag("dialog_dismiss"), onClick = { confirm = false }) { Text("Cancel") } },
        )
    }
}

// ---- step 3 ----

/** A row's state as a word and a kind: what the state pill says. */
private fun rowState(stage: StageView?, done: Boolean): Pair<String, Pill> = when {
    done || stage?.status == "done" -> "Done" to Pill.DONE
    stage == null || stage.status == "pending" -> "Waiting" to Pill.WAITING
    stage.status == "failed" -> "Failed" to Pill.FAILED
    stage.text.startsWith("downloading") -> "Downloading" to Pill.ACTIVE
    stage.text.startsWith("checking") -> "Checking" to Pill.ACTIVE
    stage.text.startsWith("unpacking") -> "Unpacking" to Pill.ACTIVE
    else -> "Working" to Pill.ACTIVE
}

@Composable
private fun DownloadRow(title: String, detail: String, icon: ImageVector, stage: StageView?, done: Boolean, tag: String,
                        extra: @Composable () -> Unit = {}) {
    val (word, kind) = rowState(stage, done)
    Panel(tag = tag) {
        Row(verticalAlignment = Alignment.Top) {
            IconTile(icon, 40.dp,
                if (kind == Pill.DONE) MaterialTheme.colorScheme.primaryContainer else MaterialTheme.colorScheme.surfaceContainerHighest,
                if (kind == Pill.DONE) MaterialTheme.colorScheme.onPrimaryContainer else MaterialTheme.colorScheme.onSurfaceVariant)
            Spacer(Modifier.width(14.dp))
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                Text(title, style = MaterialTheme.typography.titleMedium)
                if (detail.isNotEmpty()) Text(detail, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant)
            }
            Spacer(Modifier.width(8.dp))
            StatePill(kind, word, tag = "${tag}_state")
        }
        if (stage != null && stage.status == "running") {
            if (stage.total > 0) Bar(stage.share) else BusyBar()
            val line = Wording.rowProgress(stage.text, stage.done, stage.total)
            if (line.isNotEmpty()) {
                Text(line, style = MaterialTheme.typography.labelMedium.merge(Tabular), color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1, overflow = TextOverflow.MiddleEllipsis, modifier = Modifier.testTag("${tag}_progress"))
            }
        }
        // After a stop: what is already on the phone, which Retry does not fetch again.
        if (stage != null && stage.status == "failed" && stage.done > 0 && stage.total > 0 && stage.text.endsWith("MB")) {
            Bar(stage.share, colour = MaterialTheme.colorScheme.error)
            Text("${Sizes.pair(stage.done shl 20, stage.total shl 20)} already here", style = MaterialTheme.typography.labelMedium.merge(Tabular),
                color = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.testTag("${tag}_progress"))
        }
        extra()
    }
}

@Composable
fun DownloadScreen(model: PatcherModel) {
    val context = LocalContext.current
    val run = model.run
    // The last download is this step's only if it was for the target chosen now (or still runs):
    // a download for another target says nothing about this one.
    val mine = run.kind == "prepare" && (run.target.isEmpty() || run.target == model.choices.target || (run.running && !model.stalled))
    // A download the app was closed in: it waits for Resume, as a failed one waits for Retry.
    val paused = mine && run.running && model.stalled
    val running = mine && run.running && !paused
    val failed = mine && run.failed
    // Done only when nothing of this target's downloads would run again (the engine's plan): a
    // download made for another target, or files deleted since, are fetched here, not in step 5.
    LaunchedEffect(model.choices.target, model.choices.source, run.status) { if (!running) model.checkDownloads() }
    val finished = model.downloadsReady == true && !running && !paused && !failed
    var agreed by remember { mutableStateOf(model.choices.unityConsent) }
    var logNote by remember { mutableStateOf("") }
    var quiet by remember { mutableStateOf(notificationsOff(context)) }
    val steam = model.choices.source == "steam"
    val metered = remember {
        try {
            (context.getSystemService(Context.CONNECTIVITY_SERVICE) as ConnectivityManager).isActiveNetworkMetered
        } catch (unknown: Exception) {
            false
        }
    }
    val start = rememberNotificationAsk(model) {
        quiet = notificationsOff(context)
        model.startDownload()
    }
    fun stage(id: String): StageView? = if (mine) run.stages.firstOrNull { it.id == id } else null
    val toStep2 = failed && Wording.needsStep2(run.error)
    // The copy on the device is not the version this patcher builds: Retry would stop the same way.
    val oldCopy = failed && copyMismatch(run)
    Screen(
        title = "Download", step = 3, onBack = { model.back() },
        bottom = {
            when {
                finished -> Primary("Next") { model.go(PatcherModel.SERVER) }
                toStep2 || oldCopy -> Primary("Back to step 2", tag = "button_primary", icon = IconBack) { model.back() }
                failed -> Primary("Retry", tag = "button_primary", icon = IconRetry) { model.retry() }
                paused -> Primary("Resume", tag = "button_primary", icon = IconRetry) { model.retry() }
                else -> Primary(if (running) "Downloading…" else "Download", enabled = agreed && model.downloadsReady != null,
                    busy = running, icon = IconDownload) { start() }
            }
        },
    ) {
        val sizes = Downloads.forTarget(model.choices.target)
        Lead("Two downloads. You can leave the app; they continue and resume if interrupted.")
        DownloadRow(
            title = if (steam) "Your game from Steam" else "Your game",
            detail = if (steam) "Mac version, 2.9 GB." else "The copy you brought to this phone.",
            icon = if (steam) IconDownload else IconFolder, stage = stage("source"), done = finished, tag = "row_game",
        )
        DownloadRow(
            title = "Engine parts from Unity", detail = "${sizes.unityMb} MB.", icon = IconCube, stage = stage("unity"), done = finished,
            tag = "row_unity",
        ) {
            Text("${sizes.unityWhat}: ${sizes.unityMb} MB from Unity's server. These files come from Unity under Unity's terms.",
                style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant,
                modifier = Modifier.testTag("unity_what"))
            Row(verticalAlignment = Alignment.CenterVertically) {
                Checkbox(checked = agreed, enabled = !finished && !running,
                    onCheckedChange = { agreed = it; model.choices.unityConsent = it }, modifier = Modifier.testTag("unity_consent"))
                Text("I agree", style = MaterialTheme.typography.bodyLarge, modifier = Modifier.weight(1f))
                Link("Unity's terms", "link_unity_terms") { openLink(context, UNITY_TERMS) }
            }
        }
        val webtools = stage("webtools")
        if (webtools != null && (webtools.status == "running" || webtools.status == "failed")) {
            DownloadRow("Browser tools", "They are inside this app and are checked once.", IconTools, webtools, false, "row_webtools")
        }
        val tools = stage("tools")
        if (tools != null && (tools.status == "running" || tools.status == "failed")) {
            DownloadRow("Build tools", "They are inside this app and are unpacked once.", IconTools, tools, false, "row_tools")
        }
        if (failed) {
            val (what, why) = Wording.failure(run.error)
            Notice(why, Tone.ERROR, tag = "error_text", title = if (what.isEmpty()) "The download stopped" else "Stopped at: $what",
                actions = { LogLinks(model) { logNote = it } })
            if (logNote.isNotEmpty()) Body(logNote, tag = "status_line", dim = true, small = true)
            if (oldCopy) OldCopyActions(model)
        }
        if (paused) {
            Notice("The app was closed while it downloaded. Resume goes on from where it stopped.", Tone.NEUTRAL,
                tag = "paused_text", title = "The download is paused")
        }
        if (metered && !finished) Notice("This connection is metered. Wi-Fi recommended.", Tone.NEUTRAL, tag = "metered_line")
        if (quiet && !finished) {
            Body("Notifications are off, so Android shows no progress while you are away.", tag = "notify_line", dim = true, small = true)
        }
    }
}

// ---- a game copy of another version (step 3 and the build screen) ----

/** The run stopped at the source stage because the copy on the device is not the version this patcher builds. */
fun copyMismatch(run: RunView): Boolean =
    run.failed && run.stages.any { it.id == "source" && it.status == "failed" && it.exit == Engine.COPY_MISMATCH }

/**
 * The two ways on from a copy of another version: delete it (its size on the button) and go to
 * step 2 for the right one, or build with it anyway after a warning.
 */
@Composable
fun OldCopyActions(model: PatcherModel) {
    val context = LocalContext.current
    val view by produceState<CopyView?>(null, model.run.status) {
        value = withContext(Dispatchers.IO) { Engine.copyView(context, model.choices.source, readVersion = true) }
    }
    var deleting by remember { mutableStateOf(false) }
    var anyway by remember { mutableStateOf(false) }
    val pinned = view?.pinned ?: BuildConfig.GAME_VERSION
    val bytes = view?.bytes ?: 0L
    Panel(tag = "old_copy") {
        Body(if (bytes > 0) "Delete it and bring or download version $pinned, or build with it anyway."
            else "Bring or download version $pinned in step 2, or build with it anyway.", tag = "old_copy_line", small = true)
        // Only a copy known to be of another version is offered for deleting (bytes counts just those).
        if (bytes > 0) {
            Outlined("Delete the old copy (${Sizes.bytes(bytes)})", "button_delete_old_copy", icon = IconTrash, danger = true) {
                deleting = true
            }
        }
        Outlined("Build with it anyway", "button_build_anyway", icon = IconWarning) { anyway = true }
    }
    if (deleting) {
        DeleteOldCopyDialog(bytes, pinned, onDismiss = { deleting = false }) {
            deleting = false
            model.deleteOldCopy()
        }
    }
    if (anyway) {
        val version = view?.version ?: ""
        AlertDialog(
            modifier = DialogTags,
            onDismissRequest = { anyway = false },
            icon = { Icon(IconWarning, null) },
            title = { Text("Build with a copy that did not pass the check?", modifier = Modifier.testTag("dialog_title")) },
            text = {
                Text((if (version.isNotEmpty() && version != pinned) "This copy is version $version. " else "") +
                    "The build may fail, or the game may not work. Co-op players with version $pinned will refuse to play with it.",
                    modifier = Modifier.testTag("dialog_text"))
            },
            confirmButton = {
                TextButton(modifier = Modifier.testTag("dialog_confirm"), onClick = { anyway = false; model.buildAnyway() }) {
                    Text("Build anyway")
                }
            },
            dismissButton = { TextButton(modifier = Modifier.testTag("dialog_dismiss"), onClick = { anyway = false }) { Text("Cancel") } },
        )
    }
}

@Composable
fun DeleteOldCopyDialog(bytes: Long, pinned: String, onDismiss: () -> Unit, onConfirm: () -> Unit) {
    AlertDialog(
        modifier = DialogTags,
        onDismissRequest = onDismiss,
        icon = { Icon(IconTrash, null) },
        title = { Text("Delete the old copy?", modifier = Modifier.testTag("dialog_title")) },
        text = {
            Text("The game files that are not version $pinned are deleted" + (if (bytes > 0) " (${Sizes.bytes(bytes)})" else "") +
                ". Then bring or download version $pinned in step 2.", modifier = Modifier.testTag("dialog_text"))
        },
        confirmButton = { TextButton(modifier = Modifier.testTag("dialog_confirm"), onClick = onConfirm) { Text("Delete") } },
        dismissButton = { TextButton(modifier = Modifier.testTag("dialog_dismiss"), onClick = onDismiss) { Text("Keep it") } },
    )
}

// ---- step 4 ----

@Composable
fun ServerScreen(model: PatcherModel) {
    val scope = rememberCoroutineScope()
    val focus = LocalFocusManager.current
    var server by remember { mutableStateOf(model.serverDraft ?: model.choices.server) }
    var checking by remember { mutableStateOf(false) }
    var answer by remember { mutableStateOf<ServerCheck.Answer?>(null) }
    fun check() {
        if (checking || !ServerCheck.plausible(server)) return
        focus.clearFocus()
        checking = true
        answer = null
        val asked = server
        scope.launch {
            val got = withContext(Dispatchers.IO) { ServerCheck.check(asked) }
            checking = false
            if (asked == server) answer = got
        }
    }
    Screen(
        title = "Server", step = 4, onBack = { model.back() },
        bottom = {
            Primary("Next", enabled = ServerCheck.plausible(server)) {
                model.choices.server = server
                model.serverDraft = null
                model.go(PatcherModel.BUILD)
            }
        },
    ) {
        Lead("Online play goes through a relay server. Leave this unless you host your own.")
        OutlinedTextField(server, { server = it; model.serverDraft = it; answer = null }, label = { Text("Server address") }, singleLine = true,
            leadingIcon = { Icon(IconServer, null) },
            isError = server.isNotBlank() && !ServerCheck.plausible(server),
            keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Uri, autoCorrectEnabled = false, imeAction = ImeAction.Done),
            keyboardActions = KeyboardActions(onDone = { check() }),
            modifier = Modifier.fillMaxWidth().testTag("field_server"))
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(8.dp)) {
            Tonal("Check", tag = "button_check", enabled = ServerCheck.plausible(server), busy = checking, icon = IconCheck,
                modifier = Modifier) { check() }
            if (server.trim() != BuildConfig.DEFAULT_SERVER) {
                Link("Use ${BuildConfig.DEFAULT_SERVER}", "button_default_server") {
                    server = BuildConfig.DEFAULT_SERVER
                    model.serverDraft = null
                    answer = null
                }
            }
        }
        val got = answer
        if (got != null) {
            val tone = when {
                !got.reachable -> Tone.ERROR
                got.needsKey -> Tone.WARN
                else -> Tone.GOOD
            }
            Notice(got.message, tone, tag = "server_answer")
            if (!got.reachable) {
                Body("The game will not be able to play online with this address until it answers.", tag = "server_warning", dim = true, small = true)
            }
        }
    }
}
