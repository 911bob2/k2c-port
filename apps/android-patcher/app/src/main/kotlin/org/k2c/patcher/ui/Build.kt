// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher.ui

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.PowerManager
import android.provider.Settings
import androidx.activity.compose.rememberLauncherForActivityResult
import androidx.activity.result.contract.ActivityResultContracts
import androidx.compose.animation.core.animateFloatAsState
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.IntrinsicSize
import androidx.compose.foundation.layout.fillMaxHeight
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.semantics.clearAndSetSemantics
import androidx.compose.ui.text.style.TextOverflow
import org.k2c.patcher.Sizes
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.widthIn
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.material3.AlertDialog
import androidx.compose.material3.DropdownMenu
import androidx.compose.material3.DropdownMenuItem
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.runtime.Composable
import androidx.compose.runtime.DisposableEffect
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.produceState
import androidx.compose.runtime.remember
import androidx.compose.runtime.rememberCoroutineScope
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.LocalDensity
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.contentDescription
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import androidx.lifecycle.Lifecycle
import androidx.lifecycle.LifecycleEventObserver
import androidx.lifecycle.compose.LocalLifecycleOwner
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.k2c.patcher.DeviceView
import org.k2c.patcher.Engine
import org.k2c.patcher.PatchBundle
import org.k2c.patcher.PatcherModel
import org.k2c.patcher.Prediction
import org.k2c.patcher.RunView
import org.k2c.patcher.StageView
import org.k2c.patcher.VitalsSample
import org.k2c.patcher.Wording
import java.util.Locale

private fun targetNoun(target: String): String = when (target) {
    "web" -> "a browser build"
    "both" -> "an app for this phone and a browser build"
    else -> "an app for this phone"
}

private fun ignoresBatteryLimits(context: Context): Boolean = try {
    (context.getSystemService(Context.POWER_SERVICE) as PowerManager).isIgnoringBatteryOptimizations(context.packageName)
} catch (unknown: Exception) {
    true
}

/** Runs [then] each time the screen comes back to the front (after a settings page, say). */
@Composable
fun OnReturn(then: () -> Unit) {
    val owner = LocalLifecycleOwner.current
    DisposableEffect(owner) {
        val watcher = LifecycleEventObserver { _, event -> if (event == Lifecycle.Event.ON_RESUME) then() }
        owner.lifecycle.addObserver(watcher)
        onDispose { owner.lifecycle.removeObserver(watcher) }
    }
}

// ---- step 5 ----

@Composable
fun BuildScreen(model: PatcherModel) {
    val run = model.run
    val active = run.kind == "build" && (run.running || run.failed)
    if (active) Building(model, run) else BeforeBuild(model)
}

@SuppressLint("BatteryLife")
@Composable
private fun BeforeBuild(model: PatcherModel) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val target = model.choices.target
    val device by produceState<DeviceView?>(null, target) {
        value = withContext(Dispatchers.IO) { Engine.device(context, target, model.test.fakeRamGib) }
    }
    var prediction by remember { mutableStateOf<Prediction?>(null) }
    var measured by remember { mutableStateOf(false) }
    var warn by remember { mutableStateOf(false) }
    var battery by remember { mutableStateOf(!ignoresBatteryLimits(context)) }
    var status by remember { mutableStateOf("") }
    var busy by remember { mutableStateOf(false) }
    val offer = model.offeredPatch()
    val run = model.run
    val measuring = run.kind == "measure" && run.running
    // The answer on the battery page is seen when the player comes back from it.
    OnReturn { battery = !ignoresBatteryLimits(context) }
    // Downloads happen in step 3 only: with any of this build's downloads missing, step 5 sends
    // the player there instead of building (the build would fetch them itself).
    LaunchedEffect(target, model.choices.source) { model.checkDownloads() }
    val missing = model.downloadsReady == false
    // The figure is told only once this phone's speed is known: the sample compiles run first
    // (a few seconds), unless they ran already for these tools on this device.
    LaunchedEffect(target, run.kind, run.status, model.downloadsReady, model.stalled) {
        if (model.downloadsReady != true) return@LaunchedEffect
        // A measurement the app was closed in goes on here, where the figure is waited for.
        if (measuring && model.stalled) {
            model.retry()
            return@LaunchedEffect
        }
        if (measuring || (run.running && !model.stalled && run.kind != "measure")) return@LaunchedEffect
        val next = withContext(Dispatchers.Default) {
            Engine.prediction(context, target, model.choices.source, model.test.fakeRamGib)
        }
        if (next.measure && !measured) {
            measured = true
            model.startMeasure()
        } else {
            prediction = next
        }
    }

    fun begin() {
        if (offer == null) {
            model.startBuild()
            return
        }
        busy = true
        status = "Getting patch ${offer.version}…"
        scope.launch {
            val failure = withContext(Dispatchers.IO) {
                try {
                    PatchBundle.fetchAndInstall(context, offer)
                    null
                } catch (refused: PatchBundle.Refused) {
                    refused.message
                } catch (failed: Exception) {
                    "The patch could not be downloaded."
                }
            }
            busy = false
            if (failure != null) {
                status = failure
            } else {
                status = ""
                model.refreshRecord()
                model.startBuild()
            }
        }
    }
    val start = rememberNotificationAsk(model) { if (device?.warn == true) warn = true else begin() }

    Screen(
        title = "Build", step = 5, onBack = { model.back() },
        bottom = {
            if (missing) {
                Primary("Go to step 3", tag = "button_primary", icon = IconDownload) { model.toDownloads() }
            } else {
                Primary(if (offer != null) "Update and build" else "Start building", busy = busy,
                    enabled = device?.enoughStorage == true && !measuring && !(run.running && !model.stalled) && !model.tooOld &&
                        model.downloadsReady == true, icon = IconPlay) { start() }
            }
        },
    ) {
        if (missing) {
            Notice("Some downloads for this build are missing. Step 3 fetches them.", Tone.WARN,
                tag = "downloads_missing", title = "Downloads first", icon = IconDownload)
        }
        val known = prediction
        val waitingForFigure = !missing && (measuring || (known == null && !run.running))
        val time = when {
            waitingForFigure -> " Measuring this phone…"
            known != null && known.ms > 0 -> " It takes ${Wording.buildTime(known.ms, known.from)} on this device."
            else -> ""
        }
        Panel(colour = MaterialTheme.colorScheme.surfaceContainer) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                IconTile(IconClock, 48.dp, MaterialTheme.colorScheme.primaryContainer, MaterialTheme.colorScheme.onPrimaryContainer)
                Spacer(Modifier.width(16.dp))
                Text("This turns the game's code into ${targetNoun(target)}.$time", style = MaterialTheme.typography.bodyLarge,
                    modifier = Modifier.weight(1f).testTag("estimate_line"))
            }
            if (waitingForFigure) BusyBar()
        }
        if (offer != null) {
            Notice("Patch ${offer.version} is available. You have ${model.patchVersion}.", Tone.INFO, tag = "patch_offer",
                title = "New patch", icon = IconUpdate)
            if (offer.notes.isNotEmpty()) Body(offer.notes, dim = true, small = true)
        }
        // Too old to build, or a newer patch that this patcher cannot apply (the current one is built).
        PatcherNotice(model, newer = false)
        Notice("Keep the phone on its charger. You can lock the screen or use other apps. " +
            "If the phone stops the build, it carries on from where it was.", Tone.NEUTRAL, icon = IconBattery)
        if (battery) {
            Panel(tag = "battery_card") {
                Body("Some phones stop long tasks to save battery. Allow this app to run without that limit while it builds.", small = true)
                Tonal("Allow", tag = "button_battery", icon = IconBolt) {
                    try {
                        context.startActivity(Intent(Settings.ACTION_REQUEST_IGNORE_BATTERY_OPTIMIZATIONS,
                            Uri.parse("package:${context.packageName}")).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                    } catch (absent: Exception) {
                        try {
                            context.startActivity(Intent(Settings.ACTION_IGNORE_BATTERY_OPTIMIZATION_SETTINGS).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
                        } catch (none: Exception) {
                            battery = false // this phone has no such setting
                        }
                    }
                }
            }
        }
        val known2 = device
        if (known2 != null) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(IconChip, null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(20.dp))
                Spacer(Modifier.width(10.dp))
                Body(String.format(Locale.ROOT, "%s device: %.1f GB of memory, %d cores, %s at a time.",
                    known2.classTitle.replaceFirstChar { it.uppercase() }, known2.ramGib, known2.cores,
                    if (known2.jobs == 1) "one compiler" else "${known2.jobs} compilers"), tag = "device_line", dim = true, small = true)
            }
            if (!known2.enoughStorage) {
                Notice(String.format(Locale.ROOT, "Not enough space: %.1f GB more needed.", Wording.moreGib(known2.requiredGib, known2.freeGib)),
                    Tone.ERROR, tag = "storage_line")
            }
        }
        if (status.isNotEmpty()) Notice(status, if (busy) Tone.NEUTRAL else Tone.ERROR, tag = "status_line", busy = busy)
    }

    if (warn) {
        AlertDialog(
            modifier = DialogTags,
            onDismissRequest = { warn = false },
            icon = { Icon(IconWarning, null) },
            title = { Text("This phone has little memory", modifier = Modifier.testTag("dialog_title")) },
            text = { Text("The build runs one piece at a time. It can take several hours.") },
            confirmButton = {
                TextButton(modifier = Modifier.testTag("dialog_confirm"), onClick = { warn = false; begin() }) { Text("Continue") }
            },
            dismissButton = { TextButton(modifier = Modifier.testTag("dialog_dismiss"), onClick = { warn = false }) { Text("Cancel") } },
        )
    }
}

@Composable
private fun Building(model: PatcherModel, run: RunView) {
    var stop by remember { mutableStateOf(false) }
    var menu by remember { mutableStateOf(false) }
    var wipe by remember { mutableStateOf(false) }
    var logNote by remember { mutableStateOf("") }
    // The app was closed while it built: the build waits for Resume (it never goes on by itself).
    val paused = run.running && model.stalled
    // A run of both targets whose one half is finished: that half is offered, and Try again redoes only the other.
    val ready = when {
        !run.failed || run.target != "both" -> ""
        run.half("android") == "done" && run.hasApk -> "android"
        run.half("web") == "done" && run.hasBundle -> "web"
        else -> ""
    }
    Screen(
        // The arrow and Back lead home, where the card shows the build going on and leads back
        // here; the build itself goes on in the service either way.
        title = "Build", step = 5, onBack = { model.back() },
        actions = {
            IconButton(onClick = { menu = true }, modifier = Modifier.testTag("button_menu")) { Icon(IconMore, contentDescription = "Menu") }
            DropdownMenu(modifier = DialogTags, expanded = menu, onDismissRequest = { menu = false }) {
                DropdownMenuItem(text = { Text("Stop and delete downloads") }, leadingIcon = { Icon(IconTrash, null) },
                    modifier = Modifier.testTag("menu_delete_downloads"), onClick = { menu = false; wipe = true })
            }
        },
        bottom = {
            if (paused) {
                Primary("Resume", tag = "button_primary", enabled = !model.tooOld, icon = IconRetry) { model.retry() }
                Outlined("Stop and start over", "button_stop", icon = IconStop) { stop = true }
            } else if (run.failed) {
                // Details is in the red box above; here the two ways on.
                Primary(when (ready) {
                    "android" -> "Try the browser build again"
                    "web" -> "Try the Android build again"
                    else -> "Try again"
                }, enabled = !model.tooOld, icon = IconRetry) { model.retry() }
                Outlined("Stop and start over", "button_stop", icon = IconStop) { stop = true }
            } else {
                ButtonPair({ m -> Tonal("Details", tag = "button_details", icon = IconLog, modifier = m) { model.go(PatcherModel.DETAILS) } },
                    { m -> Outlined("Stop and start over", "button_stop", icon = IconStop, modifier = m) { stop = true } })
            }
        },
    ) {
        Box(Modifier.fillMaxWidth().padding(top = 4.dp, bottom = 4.dp), contentAlignment = Alignment.Center) {
            Ring(run)
        }
        StageNow(run)
        if (run.failed && model.tooOld) PatcherNotice(model, newer = false)
        Text("Elapsed ${clock(run.elapsedMs)}" + (if (run.resumes > 0) " · resumed ${run.resumes}×" else "") +
            (if (run.running && run.live) " · last report ${run.quietSeconds} s ago" else ""),
            style = MaterialTheme.typography.bodyMedium.merge(Tabular), color = MaterialTheme.colorScheme.onSurfaceVariant,
            maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.fillMaxWidth().testTag("time_text"))
        if (ready == "android") {
            Notice("The Android game is finished and can be installed. Only the browser build stopped.", Tone.GOOD,
                tag = "half_ready", title = "Android game ready", icon = IconCheck,
                actions = { Link("Install", "button_half_result", icon = IconDownload) { model.go(PatcherModel.RESULT) } })
        } else if (ready == "web") {
            Notice("The browser file is finished. Only the Android build stopped.", Tone.GOOD,
                tag = "half_ready", title = "Browser file ready", icon = IconCheck,
                actions = { Link("Show the file", "button_half_result", icon = IconSave) { model.go(PatcherModel.RESULT) } })
        }
        if (run.failed) {
            val (what, why) = Wording.failure(run.error)
            Notice(why, Tone.ERROR, tag = "error_text", title = if (what.isEmpty()) "The build stopped" else "Stopped at: $what",
                actions = { LogLinks(model) { logNote = it } })
            if (logNote.isNotEmpty()) Body(logNote, tag = "status_line", dim = true, small = true)
            // The copy on the device is not the version this patcher builds: delete it, or build with it anyway.
            if (copyMismatch(run)) OldCopyActions(model)
        }
        if (paused) {
            Notice("The app was closed while it built. Resume goes on from where it stopped.", Tone.NEUTRAL,
                tag = "paused_text", title = "The build is paused")
        }
        Stats(model.vitals, run)
        LogCard(model, run)
        TechPanel(model.vitals, run)
    }
    if (stop) {
        AlertDialog(
            modifier = DialogTags,
            onDismissRequest = { stop = false },
            icon = { Icon(IconStop, null) },
            title = { Text("Stop the build?", modifier = Modifier.testTag("dialog_title")) },
            text = { Text("What was built so far is deleted. Downloads are kept.") },
            confirmButton = {
                TextButton(modifier = Modifier.testTag("dialog_confirm"), onClick = { stop = false; model.stopAndStartOver() }) { Text("Stop") }
            },
            dismissButton = { TextButton(modifier = Modifier.testTag("dialog_dismiss"), onClick = { stop = false }) { Text("Keep building") } },
        )
    }
    if (wipe) {
        AlertDialog(
            modifier = DialogTags,
            onDismissRequest = { wipe = false },
            icon = { Icon(IconTrash, null) },
            title = { Text("Stop the build and delete downloads?", modifier = Modifier.testTag("dialog_title")) },
            text = { Text("What was built so far, the game copy and Unity's parts are deleted. The next build downloads them again.") },
            confirmButton = {
                TextButton(modifier = Modifier.testTag("dialog_confirm"), onClick = { wipe = false; model.stopAndDeleteDownloads() }) { Text("Delete") }
            },
            dismissButton = { TextButton(modifier = Modifier.testTag("dialog_dismiss"), onClick = { wipe = false }) { Text("Keep building") } },
        )
    }
}

/**
 * The one thing to look at: how far the whole build is and how long it still takes. The done part
 * is a wave that travels while the build reports, so a slow stage still looks alive; it lies still
 * when the run stops reporting.
 */
@Composable
private fun Ring(run: RunView) {
    val still = LocalStill.current
    val shown by animateFloatAsState(run.overall, tween(if (still) 0 else 600), label = "overall")
    val colour = if (run.failed) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary
    val percent = (run.overall * 100).toInt()
    // The ring stays readable at a large font size.
    val large = LocalDensity.current.fontScale > 1.25f
    val side = if (large) 252.dp else 228.dp
    WavyRing(shown, Modifier.testTag("overall_ring").semantics { contentDescription = "overall $percent%" }, side = side,
        stroke = 10.dp, colour = colour, moving = run.running && run.live) {
        Column(Modifier.widthIn(max = side - 64.dp), horizontalAlignment = Alignment.CenterHorizontally) {
            Text("$percent%", fontSize = 48.sp, fontWeight = FontWeight.SemiBold, style = Tabular, maxLines = 1,
                modifier = Modifier.testTag("overall_text"))
            val left = when {
                run.failed -> "stopped"
                run.leftMs < 0 -> "estimating"
                else -> about(run.leftMs) + " left"
            }
            Text(left, style = MaterialTheme.typography.bodyMedium.merge(Tabular), color = MaterialTheme.colorScheme.onSurfaceVariant,
                textAlign = TextAlign.Center, maxLines = 1, modifier = Modifier.testTag("left_text"))
        }
    }
}

/**
 * The stage at work: its name with the step and its share in pills, a wavy bar, and the item it is
 * on (a file name, say) with the counter. Every line is one line high whatever it says: a long name
 * is shortened in the middle, the counter has a slot as wide as its widest figure, so nothing
 * below moves while the names and numbers change.
 */
@Composable
private fun StageNow(run: RunView) {
    val stage = run.currentStage
    val alive = run.running && run.live
    val index = run.stages.indexOfFirst { it.id == run.current }
    val title = when {
        run.failed -> stage?.title ?: "Stopped"
        !run.live -> "Resuming…"
        stage == null -> "Starting"
        else -> stage.title
    }
    val accent = if (run.failed) MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary
    Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(title, style = MaterialTheme.typography.titleMedium, color = accent, maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f).testTag("stage_line"))
            if (index >= 0) {
                Spacer(Modifier.width(8.dp))
                FigurePill("${index + 1} / ${run.stages.size}", tag = "stage_count")
            }
            if (stage != null && stage.total > 1) {
                Spacer(Modifier.width(6.dp))
                FigurePill("${(stage.share * 100).toInt()}%", tag = "stage_percent")
            }
        }
        val share: Float? = when {
            stage == null -> if (alive) null else 0f
            stage.total > 0 -> stage.share
            alive -> null
            else -> 0f
        }
        WavyBar(share, Modifier.testTag("stage_bar"), colour = accent, moving = alive)
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(stage?.text ?: "", fontFamily = FontFamily.Monospace, fontSize = 13.sp, color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1, overflow = TextOverflow.MiddleEllipsis, modifier = Modifier.weight(1f).testTag("item_text"))
            if (stage != null && stage.total > 1) {
                Spacer(Modifier.width(12.dp))
                Box(contentAlignment = Alignment.CenterEnd) {
                    val style = MaterialTheme.typography.labelLarge.merge(Tabular)
                    // The widest figure this counter can show, unseen: the slot never changes width.
                    Text(Sizes.counterSlot(stage.total), style = style, maxLines = 1, color = Color.Transparent,
                        modifier = Modifier.clearAndSetSemantics { })
                    Text(Sizes.counter(stage.done, stage.total), style = style, maxLines = 1,
                        modifier = Modifier.testTag("item_count"))
                }
            }
        }
    }
}

// ---- the technical panel ----

@Composable
private fun Meter(share: Float, colour: Color, modifier: Modifier = Modifier) {
    val track = MaterialTheme.colorScheme.surfaceContainerHighest
    Canvas(modifier.fillMaxWidth().height(6.dp)) {
        val radius = size.height / 2
        drawLine(track, Offset(radius, radius), Offset(size.width - radius, radius), size.height, StrokeCap.Round)
        val end = radius + (size.width - 2 * radius) * share.coerceIn(0f, 1f)
        if (share > 0.004f) drawLine(colour, Offset(radius, radius), Offset(end, radius), size.height, StrokeCap.Round)
    }
}

/** The last minute as a line. */
@Composable
private fun Spark(history: List<Float>, colour: Color, modifier: Modifier = Modifier) {
    Canvas(modifier.fillMaxWidth().height(26.dp)) {
        if (history.size < 2) return@Canvas
        val step = size.width / 59f
        val path = Path()
        val start = size.width - step * (history.size - 1)
        history.forEachIndexed { index, value ->
            val x = start + step * index
            val y = size.height - 2f - (size.height - 4f) * value.coerceIn(0f, 1f)
            if (index == 0) path.moveTo(x, y) else path.lineTo(x, y)
        }
        drawPath(path, colour, style = Stroke(2.dp.toPx(), cap = StrokeCap.Round))
    }
}

/** The last seconds as small round-topped columns, newest on the right. */
@Composable
private fun Columns(history: List<Float>, colour: Color, modifier: Modifier = Modifier) {
    val track = MaterialTheme.colorScheme.surfaceContainerHighest
    Canvas(modifier.fillMaxWidth().height(26.dp)) {
        val count = 8
        val gap = 3.dp.toPx()
        val width = (size.width - gap * (count - 1)) / count
        val recent = history.takeLast(count)
        for (i in 0 until count) {
            val value = recent.getOrNull(i - (count - recent.size))
            val x = i * (width + gap)
            drawRoundRect(track, Offset(x, 0f), Size(width, size.height), CornerRadius(width / 2))
            if (value != null) {
                val height = (size.height * value.coerceIn(0f, 1f)).coerceAtLeast(width)
                drawRoundRect(colour, Offset(x, size.height - height), Size(width, height), CornerRadius(width / 2))
            }
        }
    }
}

/** A small card: a label with a dot, one figure, a line under it, a graph at the bottom. */
@Composable
private fun Stat(label: String, value: String, line: String, tag: String, lineTag: String, dot: Color,
                 modifier: Modifier = Modifier, graph: @Composable () -> Unit) {
    Card(modifier, shape = MaterialTheme.shapes.large,
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceContainer)) {
        Column(Modifier.fillMaxSize().padding(14.dp), verticalArrangement = Arrangement.spacedBy(2.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Box(Modifier.size(7.dp).background(dot, CircleShape))
                Spacer(Modifier.width(7.dp))
                Text(label, style = MaterialTheme.typography.labelMedium, color = MaterialTheme.colorScheme.onSurfaceVariant,
                    maxLines = 1, overflow = TextOverflow.Ellipsis)
            }
            Spacer(Modifier.height(6.dp))
            Text(value, style = MaterialTheme.typography.titleLarge.merge(Tabular), maxLines = 1, overflow = TextOverflow.Ellipsis,
                modifier = Modifier.testTag(tag))
            Text(line, style = MaterialTheme.typography.labelSmall.merge(Tabular), color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1, overflow = TextOverflow.Ellipsis, modifier = Modifier.testTag(lineTag))
            Spacer(Modifier.weight(1f).heightIn(min = 8.dp))
            graph()
        }
    }
}

/** Memory, processor and storage at a glance, side by side; one above the other at a large font size. */
@Composable
private fun Stats(vitals: VitalsSample, run: RunView) {
    val scheme = MaterialTheme.colorScheme
    val memory: @Composable (Modifier) -> Unit = { m ->
        Stat("Memory", megabytes(vitals.toolsKb), "peak " + megabytes(vitals.toolsPeakKb), "panel_memory", "panel_peak",
            scheme.primary, m) { Spark(vitals.memHistory, scheme.primary) }
    }
    val cpu: @Composable (Modifier) -> Unit = { m ->
        Stat("Processor", String.format(Locale.ROOT, "%.0f%%", vitals.cpuPercent), "of ${vitals.cores} cores", "panel_cpu",
            "panel_cores", scheme.tertiary, m) { Columns(vitals.cpuHistory, scheme.tertiary) }
    }
    val storage: @Composable (Modifier) -> Unit = { m ->
        val all = (vitals.writtenBytes + vitals.freeBytes).coerceAtLeast(1)
        Stat("Storage", gigabytes(vitals.writtenBytes), "written", "panel_storage", "panel_written", scheme.secondary, m) {
            Box(Modifier.height(26.dp), contentAlignment = Alignment.BottomCenter) {
                Meter(vitals.writtenBytes.toFloat() / all, scheme.secondary)
            }
        }
    }
    if (LocalDensity.current.fontScale > 1.3f) {
        Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
            for (card in listOf(memory, cpu, storage)) card(Modifier.fillMaxWidth().height(120.dp))
        }
    } else {
        Row(Modifier.fillMaxWidth().height(IntrinsicSize.Min), horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            for (card in listOf(memory, cpu, storage)) card(Modifier.weight(1f).fillMaxHeight().heightIn(min = 120.dp))
        }
    }
}

/** The running stage's last log lines, in a card of fixed height (it does not grow as lines come). */
@Composable
private fun LogCard(model: PatcherModel, run: RunView) {
    val context = LocalContext.current
    val still = LocalStill.current
    val shown = 6
    var lines by remember { mutableStateOf<List<String>>(emptyList()) }
    LaunchedEffect(run.current, still) {
        while (true) {
            lines = withContext(Dispatchers.IO) { Engine.stageLog(context, run.current, shown) }
            if (still) break
            delay(2000)
        }
    }
    val lineHeight = 17.sp
    Card(Modifier.fillMaxWidth().testTag("log_card").clickable { model.go(PatcherModel.DETAILS) },
        shape = MaterialTheme.shapes.large,
        colors = CardDefaults.cardColors(containerColor = MaterialTheme.colorScheme.surfaceContainerLow),
        border = BorderStroke(1.dp, MaterialTheme.colorScheme.outlineVariant)) {
        Column(Modifier.padding(horizontal = 16.dp, vertical = 14.dp), verticalArrangement = Arrangement.spacedBy(8.dp)) {
            Row(verticalAlignment = Alignment.CenterVertically) {
                Icon(IconLog, null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(16.dp))
                Spacer(Modifier.width(8.dp))
                Text("Log", style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.onSurfaceVariant,
                    modifier = Modifier.weight(1f))
                Icon(IconChevron, null, tint = MaterialTheme.colorScheme.onSurfaceVariant, modifier = Modifier.size(18.dp))
            }
            val height = with(LocalDensity.current) { (lineHeight * shown).toDp() }
            Column(Modifier.fillMaxWidth().height(height).testTag("log_tail"), verticalArrangement = Arrangement.Bottom) {
                if (lines.isEmpty()) {
                    Text("Nothing yet.", style = MaterialTheme.typography.bodySmall, color = MaterialTheme.colorScheme.onSurfaceVariant)
                }
                for (line in lines) {
                    Text(line, fontFamily = FontFamily.Monospace, fontSize = 11.5.sp, lineHeight = lineHeight, maxLines = 1,
                        overflow = TextOverflow.Ellipsis, color = MaterialTheme.colorScheme.onSurface.copy(alpha = 0.82f))
                }
            }
        }
    }
}

/** One label and its value, in the details card. */
@Composable
private fun Fact(label: String, value: String, tag: String, modifier: Modifier = Modifier) {
    Column(modifier, verticalArrangement = Arrangement.spacedBy(3.dp)) {
        Text(label.uppercase(Locale.ROOT), style = MaterialTheme.typography.labelSmall.copy(letterSpacing = 1.2.sp),
            color = MaterialTheme.colorScheme.onSurfaceVariant, maxLines = 1, overflow = TextOverflow.Ellipsis)
        Text(value, style = MaterialTheme.typography.bodyLarge.merge(Tabular), maxLines = 1, overflow = TextOverflow.Ellipsis,
            modifier = Modifier.testTag(tag))
    }
}

/** The rest of the readings, two to a row: label above value. The heat line stays. */
@Composable
private fun TechPanel(vitals: VitalsSample, run: RunView) {
    val facts = ArrayList<Triple<String, String, String>>()
    facts.add(Triple("Memory free", megabytes(vitals.memAvailableKb), "panel_free_memory"))
    if (vitals.swapTotalKb > 0) facts.add(Triple("Swap", Sizes.pair(vitals.swapUsedKb shl 10, vitals.swapTotalKb shl 10), "panel_swap"))
    facts.add(Triple("Compilers", "${vitals.jobsRunning.coerceAtMost(run.jobs)} of ${run.jobs} running", "panel_jobs"))
    facts.add(Triple("Heat", vitals.thermalText, "panel_heat"))
    facts.add(Triple("Free storage", gigabytes(vitals.freeBytes), "panel_free_storage"))
    val stage = run.currentStage
    if (stage != null && stage.total > 1) facts.add(Triple("Items a second", String.format(Locale.ROOT, "%.1f", vitals.rate), "panel_item"))
    Panel(tag = "panel", colour = MaterialTheme.colorScheme.surfaceContainer, padding = 20.dp, spacing = 16.dp) {
        Text("This phone", style = MaterialTheme.typography.titleSmall, color = MaterialTheme.colorScheme.primary)
        Rule()
        for (pair in facts.chunked(2)) {
            Row(horizontalArrangement = Arrangement.spacedBy(16.dp)) {
                for ((label, value, tag) in pair) Fact(label, value, tag, Modifier.weight(1f))
                if (pair.size == 1) Spacer(Modifier.weight(1f))
            }
        }
    }
}

// ---- details: every stage, and the log ----

const val LOG_FILE = "k2c-patcher-log.txt"

/** Android's "save as" for the whole log (every stage's log and the run's record); [said] gets the outcome. */
@Composable
fun rememberLogExport(said: (String) -> Unit) = run {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    rememberLauncherForActivityResult(ActivityResultContracts.CreateDocument("text/plain")) { uri ->
        if (uri != null) {
            scope.launch {
                said(withContext(Dispatchers.IO) {
                    try {
                        context.contentResolver.openOutputStream(uri)?.use { it.write(Engine.wholeLog(context).toByteArray()) }
                        "The log is saved."
                    } catch (failed: Exception) {
                        "The log could not be saved: ${failed.message}"
                    }
                })
            }
        }
    }
}

/** Hand the log's end to another app (mail, a chat); [none] is told when no app takes text. */
fun shareLog(context: Context, text: String, none: () -> Unit) {
    try {
        context.startActivity(Intent.createChooser(Intent(Intent.ACTION_SEND).setType("text/plain")
            .putExtra(Intent.EXTRA_SUBJECT, "K2C Port patcher log").putExtra(Intent.EXTRA_TEXT, text.takeLast(90_000)), "Share log")
            .addFlags(Intent.FLAG_ACTIVITY_NEW_TASK))
    } catch (noApp: Exception) {
        none()
    }
}

/**
 * The two ways to the log from a message that says something failed: read it (Details, which can
 * copy and save it too) or hand its end to another app. Text buttons inside the message.
 */
@Composable
fun LogLinks(model: PatcherModel, said: (String) -> Unit) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    TextButton(onClick = { model.go(PatcherModel.DETAILS) }, modifier = Modifier.testTag("button_view_log")) {
        Icon(IconLog, null, Modifier.size(18.dp))
        Spacer(Modifier.width(8.dp))
        Text("Details")
    }
    TextButton(onClick = {
        scope.launch {
            val text = withContext(Dispatchers.IO) { Engine.log(context, 200) }
            shareLog(context, text) { said("No app can take the log.") }
        }
    }, modifier = Modifier.testTag("button_share_log")) {
        Icon(IconShare, null, Modifier.size(18.dp))
        Spacer(Modifier.width(8.dp))
        Text("Share log")
    }
}

@Composable
private fun StageRow(stage: StageView) {
    val (word, kind) = when {
        stage.skipped -> "Unchanged" to Pill.SKIPPED
        stage.status == "done" -> "Done" to Pill.DONE
        stage.status == "running" -> "Working" to Pill.ACTIVE
        stage.status == "failed" -> "Failed" to Pill.FAILED
        else -> "Waiting" to Pill.WAITING
    }
    val detail = when {
        stage.skipped -> "Not run: unchanged since the last build."
        else -> when (stage.status) {
            "done" -> "Took ${clock(stage.ms)}" + (if (stage.peakKb > 0) " · peak ${megabytes(stage.peakKb)}" else "") +
                (if (stage.runs > 1) " · started ${stage.runs} times" else "")
            "running" -> if (stage.total > 1) "${stage.text} ${Sizes.counter(stage.done, stage.total)}".trim() else stage.text
            "failed" -> (if (stage.total > 0) "At ${Sizes.counter(stage.done, stage.total)} · " else "") + "exit code ${stage.exit}"
            else -> if (stage.done > 0 && stage.total > 0) "${Sizes.counter(stage.done, stage.total)} kept" else ""
        }
    }
    Column(Modifier.fillMaxWidth().semantics { contentDescription = "stage ${stage.id} ${if (stage.skipped) "skipped" else stage.status}" },
        verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(stage.title, style = MaterialTheme.typography.bodyLarge, modifier = Modifier.weight(1f))
            Spacer(Modifier.width(8.dp))
            StatePill(kind, word)
        }
        if (stage.status == "running" || stage.status == "failed" || (stage.done > 0 && stage.total > 0 && stage.status != "done")) {
            val share = if (stage.status == "running" && stage.total <= 0) null else stage.share
            WavyBar(share, colour = if (stage.status == "failed") MaterialTheme.colorScheme.error else MaterialTheme.colorScheme.primary,
                moving = stage.status == "running")
        }
        if (detail.isNotEmpty()) {
            Text(detail, style = MaterialTheme.typography.bodySmall.merge(Tabular), color = MaterialTheme.colorScheme.onSurfaceVariant,
                maxLines = 1, overflow = TextOverflow.MiddleEllipsis)
        }
    }
}

@Composable
fun DetailsScreen(model: PatcherModel) {
    val context = LocalContext.current
    val scope = rememberCoroutineScope()
    val run = model.run
    val still = LocalStill.current
    var log by remember { mutableStateOf<String?>(null) }
    var note by remember { mutableStateOf("") }
    LaunchedEffect(still) {
        while (true) {
            log = withContext(Dispatchers.IO) { Engine.log(context, 120) }
            if (still) break
            delay(2000)
        }
    }
    LaunchedEffect(note) {
        if (note.isNotEmpty() && !still) {
            delay(4000)
            note = ""
        }
    }
    val export = rememberLogExport { note = it }
    val text = log ?: ""
    Screen(
        title = "Details", onBack = { model.back() },
        bottom = {
            ButtonPair({ m ->
                Tonal("Copy log", tag = "button_copy_log", enabled = text.isNotBlank(), icon = IconCopy, modifier = m) {
                    copyText(context, "log", text)
                    note = "Copied."
                }
            }, { m -> Tonal("Export log", tag = "button_export_log", icon = IconSave, modifier = m) { export.launch(LOG_FILE) } })
            Outlined("Share log", "button_share_log", enabled = text.isNotBlank(), icon = IconShare) {
                scope.launch {
                    val tail = withContext(Dispatchers.IO) { Engine.log(context, 200) }
                    shareLog(context, tail) { note = "No app can take the log." }
                }
            }
        },
    ) {
        if (note.isNotEmpty()) Notice(note, Tone.NEUTRAL, tag = "status_line")
        Heading(when (run.kind) {
            "prepare" -> "Downloads"
            "measure" -> "Measuring this phone"
            else -> "Build steps"
        })
        if (run.stages.isEmpty()) {
            Body("Nothing has run yet.", tag = "stage_list", dim = true)
        } else {
            Panel(tag = "stage_list", spacing = 16.dp) {
                for (stage in run.stages) StageRow(stage)
            }
        }
        Heading("Log")
        Panel(colour = MaterialTheme.colorScheme.surfaceContainerHighest, padding = 12.dp) {
            when {
                log == null -> BusyBar()
                text.isBlank() -> Body("The log is empty.", tag = "log_text", dim = true, small = true)
                else -> SelectionContainer {
                    Text(text, fontFamily = FontFamily.Monospace, fontSize = 11.sp, lineHeight = 15.sp,
                        modifier = Modifier.horizontalScroll(rememberScrollState()).testTag("log_text"))
                }
            }
        }
    }
}
