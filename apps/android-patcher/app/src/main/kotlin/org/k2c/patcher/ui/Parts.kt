// SPDX-License-Identifier: AGPL-3.0-or-later
@file:OptIn(ExperimentalMaterial3Api::class, ExperimentalLayoutApi::class)

package org.k2c.patcher.ui

import android.content.ClipData
import android.content.ClipboardManager
import android.content.Context
import androidx.compose.animation.animateColorAsState
import androidx.compose.animation.animateContentSize
import androidx.compose.animation.core.tween
import androidx.compose.foundation.ScrollState
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.ExperimentalLayoutApi
import androidx.compose.foundation.layout.FlowRow
import androidx.compose.foundation.layout.FlowRowScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.RowScope
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.WindowInsets
import androidx.compose.foundation.layout.WindowInsetsSides
import androidx.compose.foundation.layout.displayCutout
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.imePadding
import androidx.compose.foundation.layout.navigationBars
import androidx.compose.foundation.layout.navigationBarsPadding
import androidx.compose.foundation.layout.only
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.systemBars
import androidx.compose.foundation.layout.union
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.layout.windowInsetsBottomHeight
import androidx.compose.foundation.layout.windowInsetsPadding
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.selection.SelectionContainer
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Card
import androidx.compose.material3.CardDefaults
import androidx.compose.material3.ExperimentalMaterial3Api
import androidx.compose.material3.FilledTonalButton
import androidx.compose.material3.HorizontalDivider
import androidx.compose.material3.Icon
import androidx.compose.material3.IconButton
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.OutlinedButton
import androidx.compose.material3.Scaffold
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.material3.TextButton
import androidx.compose.material3.TopAppBar
import androidx.compose.material3.TopAppBarDefaults
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.getValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.ExperimentalComposeUiApi
import androidx.compose.ui.Modifier
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.platform.LocalContext
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.semantics.semantics
import androidx.compose.ui.semantics.testTagsAsResourceId
import androidx.compose.ui.layout.SubcomposeLayout
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import org.k2c.patcher.Sizes
import java.util.Locale

// ---- numbers as text ----

fun clock(ms: Long): String {
    val seconds = (ms / 1000).coerceAtLeast(0)
    return String.format(Locale.ROOT, "%d:%02d:%02d", seconds / 3600, (seconds / 60) % 60, seconds % 60)
}

/** "about 25 min", "about 2 h 10 min", "under a minute". */
fun about(ms: Long): String {
    val minutes = (ms + 30_000) / 60_000
    return when {
        ms < 0 -> ""
        minutes < 1 -> "under a minute"
        minutes < 60 -> "about $minutes min"
        else -> "about ${minutes / 60} h ${minutes % 60} min"
    }
}

/** A size in kB (the /proc figures), as every size is written ([Sizes]). */
fun megabytes(kb: Long): String = Sizes.kb(kb)

/** A size in bytes, as every size is written ([Sizes]). */
fun gigabytes(bytes: Long): String = Sizes.bytes(bytes)

fun copyText(context: Context, label: String, text: String) {
    (context.getSystemService(Context.CLIPBOARD_SERVICE) as ClipboardManager).setPrimaryClip(ClipData.newPlainText(label, text))
}

// ---- the frame of every screen ----

/**
 * For dialogs and menus: they are windows of their own, so the screen's "test tags are resource
 * ids" does not reach them and has to be said again.
 */
@OptIn(ExperimentalComposeUiApi::class)
val DialogTags: Modifier = Modifier.semantics { testTagsAsResourceId = true }

/** The page margin: the same on every screen. */
val Margin: Dp = 20.dp

/**
 * A screen: a top bar (with the step and a bar of the five steps on steps 1 to 5), scrolling
 * content, and its buttons at the bottom. It keeps clear of the status bar, the navigation bar or
 * gesture handle, a display cutout and the keyboard: the buttons ride above the keyboard, and the
 * field in use scrolls into view.
 */
@Composable
fun Screen(
    title: String,
    step: Int = 0,
    onBack: (() -> Unit)? = null,
    actions: @Composable RowScope.() -> Unit = {},
    bottom: (@Composable ColumnScope.() -> Unit)? = null,
    scroll: ScrollState = rememberScrollState(),
    content: @Composable ColumnScope.() -> Unit,
) {
    val sides = WindowInsets.displayCutout.union(WindowInsets.systemBars).only(WindowInsetsSides.Horizontal)
    Scaffold(
        modifier = Modifier.imePadding(),
        contentWindowInsets = WindowInsets(0, 0, 0, 0),
        topBar = {
            Column(Modifier.background(MaterialTheme.colorScheme.surface)) {
                TopAppBar(
                    title = {
                        Column {
                            if (step > 0) {
                                Text("Step $step of 5", style = MaterialTheme.typography.labelMedium,
                                    color = MaterialTheme.colorScheme.primary, modifier = Modifier.testTag("step_counter"))
                            }
                            Text(title, maxLines = 2, overflow = TextOverflow.Ellipsis, modifier = Modifier.testTag("screen_title"))
                        }
                    },
                    navigationIcon = {
                        if (onBack != null) {
                            IconButton(onClick = onBack, modifier = Modifier.testTag("button_back")) {
                                Icon(IconBack, contentDescription = "Back")
                            }
                        }
                    },
                    actions = actions,
                    windowInsets = TopAppBarDefaults.windowInsets.union(WindowInsets.displayCutout.only(WindowInsetsSides.Horizontal + WindowInsetsSides.Top)),
                    colors = TopAppBarDefaults.topAppBarColors(
                        containerColor = MaterialTheme.colorScheme.surface,
                        scrolledContainerColor = MaterialTheme.colorScheme.surface,
                    ),
                )
                if (step > 0) StepBar(step, Modifier.windowInsetsPadding(sides).padding(horizontal = Margin))
                // A hairline once the content has scrolled under the bar.
                val line by animateColorAsState(if (scroll.value > 0) MaterialTheme.colorScheme.outlineVariant else Color.Transparent,
                    tween(150), label = "top line")
                Spacer(Modifier.padding(top = if (step > 0) 8.dp else 0.dp).fillMaxWidth().height(1.dp).background(line))
            }
        },
        bottomBar = {
            if (bottom != null) {
                Surface(color = MaterialTheme.colorScheme.surface) {
                    Column {
                        val line by animateColorAsState(if (scroll.canScrollForward) MaterialTheme.colorScheme.outlineVariant else Color.Transparent,
                            tween(150), label = "bottom line")
                        Spacer(Modifier.fillMaxWidth().height(1.dp).background(line))
                        Column(
                            Modifier.fillMaxWidth().navigationBarsPadding().windowInsetsPadding(sides)
                                .padding(horizontal = Margin, vertical = 12.dp),
                            verticalArrangement = Arrangement.spacedBy(10.dp),
                        ) { bottom() }
                    }
                }
            }
        },
    ) { inner ->
        Column(
            Modifier.fillMaxSize().padding(inner).windowInsetsPadding(sides).verticalScroll(scroll)
                .padding(start = Margin, end = Margin, top = 8.dp, bottom = 24.dp),
            verticalArrangement = Arrangement.spacedBy(16.dp),
        ) {
            content()
            // Without buttons at the bottom the last line must still clear the navigation bar.
            if (bottom == null) Spacer(Modifier.windowInsetsBottomHeight(WindowInsets.navigationBars))
        }
    }
}

/** Five segments under the title: where in the five steps this screen is. */
@Composable
fun StepBar(step: Int, modifier: Modifier = Modifier) {
    Row(modifier.fillMaxWidth().testTag("step_bar"), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
        for (i in 1..5) {
            val colour by animateColorAsState(
                when {
                    i <= step -> MaterialTheme.colorScheme.primary
                    else -> MaterialTheme.colorScheme.surfaceContainerHighest
                }, tween(250), label = "step $i")
            Box(Modifier.weight(1f).height(4.dp).background(colour, CircleShape))
        }
    }
}

// ---- text ----

/** The step's explanation: one or two sentences, in the softer colour. */
@Composable
fun Lead(text: String, tag: String = "") {
    Text(text, style = MaterialTheme.typography.bodyLarge, color = MaterialTheme.colorScheme.onSurfaceVariant,
        modifier = if (tag.isEmpty()) Modifier else Modifier.testTag(tag))
}

@Composable
fun Body(text: String, tag: String = "", dim: Boolean = false, error: Boolean = false, small: Boolean = false) {
    Text(
        text,
        style = if (small) MaterialTheme.typography.bodyMedium else MaterialTheme.typography.bodyLarge,
        color = when {
            error -> MaterialTheme.colorScheme.error
            dim -> MaterialTheme.colorScheme.onSurfaceVariant
            else -> MaterialTheme.colorScheme.onSurface
        },
        modifier = if (tag.isEmpty()) Modifier else Modifier.testTag(tag),
    )
}

/** A section's name: small, in the accent colour. */
@Composable
fun Heading(text: String) {
    Text(text, style = MaterialTheme.typography.titleSmall, color = MaterialTheme.colorScheme.primary,
        modifier = Modifier.padding(top = 8.dp))
}

// ---- surfaces ----

/** A group of things that belong together, on the surface's tone. */
@Composable
fun Panel(modifier: Modifier = Modifier, tag: String = "", padding: Dp = 16.dp, spacing: Dp = 12.dp,
          colour: Color = MaterialTheme.colorScheme.surfaceContainerLow, content: @Composable ColumnScope.() -> Unit) {
    Card(
        modifier.fillMaxWidth().then(if (tag.isEmpty()) Modifier else Modifier.testTag(tag)),
        shape = MaterialTheme.shapes.large,
        colors = CardDefaults.cardColors(containerColor = colour),
    ) {
        Column(Modifier.padding(padding).animateContentSize(tween(200)), verticalArrangement = Arrangement.spacedBy(spacing), content = content)
    }
}

enum class Tone { INFO, GOOD, WARN, ERROR, NEUTRAL }

@Composable
fun toneColours(tone: Tone): Pair<Color, Color> {
    val scheme = MaterialTheme.colorScheme
    val signals = LocalSignals.current
    return when (tone) {
        Tone.INFO -> scheme.secondaryContainer to scheme.onSecondaryContainer
        Tone.GOOD -> scheme.primaryContainer to scheme.onPrimaryContainer
        Tone.WARN -> signals.warningContainer to signals.onWarningContainer
        Tone.ERROR -> scheme.errorContainer to scheme.onErrorContainer
        Tone.NEUTRAL -> scheme.surfaceContainerHigh to scheme.onSurface
    }
}

fun toneIcon(tone: Tone): ImageVector = when (tone) {
    Tone.GOOD -> IconCheck
    Tone.WARN -> IconWarning
    Tone.ERROR -> IconError
    else -> IconInfo
}

/**
 * A message that matters: what happened, in a container of its own colour with an icon, so that
 * an error or a warning is seen and not only read. [text] carries the tag (tests read it).
 */
@Composable
fun Notice(
    text: String,
    tone: Tone = Tone.INFO,
    tag: String = "",
    title: String = "",
    icon: ImageVector = toneIcon(tone),
    busy: Boolean = false,
    actions: (@Composable FlowRowScope.() -> Unit)? = null,
) {
    val (container, onContainer) = toneColours(tone)
    Surface(color = container, contentColor = onContainer, shape = MaterialTheme.shapes.large,
        modifier = Modifier.fillMaxWidth().animateContentSize(tween(200))) {
        Row(Modifier.padding(start = 14.dp, end = 16.dp, top = 14.dp, bottom = if (actions == null) 14.dp else 6.dp)) {
            Box(Modifier.size(24.dp), contentAlignment = Alignment.Center) {
                if (busy && !LocalStill.current) WavySpinner(side = 22.dp, colour = onContainer)
                else Icon(icon, contentDescription = null, modifier = Modifier.size(22.dp))
            }
            Spacer(Modifier.width(12.dp))
            Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(4.dp)) {
                if (title.isNotEmpty()) Text(title, style = MaterialTheme.typography.titleSmall)
                Text(text, style = MaterialTheme.typography.bodyMedium, modifier = if (tag.isEmpty()) Modifier else Modifier.testTag(tag))
                if (actions != null) {
                    // Text buttons take the box's own text colour: the theme's accent is hard to read on a red or green box.
                    MaterialTheme(colorScheme = MaterialTheme.colorScheme.copy(primary = onContainer)) {
                        FlowRow(Modifier.padding(top = 2.dp), horizontalArrangement = Arrangement.spacedBy(4.dp)) { actions() }
                    }
                }
            }
        }
    }
}

/** A state in a word, with its colour and icon: waiting, working, done, failed. */
enum class Pill { WAITING, ACTIVE, DONE, FAILED, SKIPPED, NEWS }

@Composable
fun StatePill(kind: Pill, label: String, tag: String = "") {
    val scheme = MaterialTheme.colorScheme
    val (container, content) = when (kind) {
        Pill.WAITING, Pill.SKIPPED -> scheme.surfaceContainerHighest to scheme.onSurfaceVariant
        Pill.ACTIVE, Pill.NEWS -> scheme.secondaryContainer to scheme.onSecondaryContainer
        Pill.DONE -> scheme.primaryContainer to scheme.onPrimaryContainer
        Pill.FAILED -> scheme.errorContainer to scheme.onErrorContainer
    }
    Row(
        Modifier.background(container, CircleShape).padding(start = 8.dp, end = 12.dp, top = 4.dp, bottom = 4.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        when (kind) {
            Pill.ACTIVE -> if (!LocalStill.current) WavySpinner(side = 14.dp, stroke = 1.5.dp, colour = content)
                else Icon(IconClock, null, Modifier.size(14.dp), tint = content)
            Pill.DONE -> Icon(IconCheck, null, Modifier.size(14.dp), tint = content)
            Pill.FAILED -> Icon(IconError, null, Modifier.size(14.dp), tint = content)
            Pill.WAITING -> Icon(IconClock, null, Modifier.size(14.dp), tint = content)
            Pill.SKIPPED -> Icon(IconCheck, null, Modifier.size(14.dp), tint = content)
            Pill.NEWS -> Icon(IconUpdate, null, Modifier.size(14.dp), tint = content)
        }
        Spacer(Modifier.width(6.dp))
        Text(label, style = MaterialTheme.typography.labelMedium, color = content, maxLines = 1,
            modifier = if (tag.isEmpty()) Modifier else Modifier.testTag(tag))
    }
}

/** An icon in a soft round tile: the face of a card or a row. */
@Composable
fun IconTile(icon: ImageVector, size: Dp = 40.dp, container: Color = MaterialTheme.colorScheme.secondaryContainer,
             content: Color = MaterialTheme.colorScheme.onSecondaryContainer) {
    Box(Modifier.size(size).background(container, RoundedCornerShape(size / 3.2f)), contentAlignment = Alignment.Center) {
        Icon(icon, contentDescription = null, tint = content, modifier = Modifier.size(size * 0.55f))
    }
}

/** A row of a list: icon, title, a line under it, something at the end; tappable when [onClick] is given. */
@Composable
fun ListRow(title: String, line: String = "", icon: ImageVector? = null, tag: String = "", enabled: Boolean = true,
            onClick: (() -> Unit)? = null, trailing: @Composable () -> Unit = {}) {
    val alpha = if (enabled) 1f else 0.45f
    Row(
        Modifier.fillMaxWidth().heightIn(min = 56.dp)
            .then(if (onClick != null) Modifier.clickable(enabled = enabled, onClick = onClick) else Modifier)
            .then(if (tag.isEmpty()) Modifier else Modifier.testTag(tag))
            .padding(horizontal = 16.dp, vertical = 10.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        if (icon != null) {
            Icon(icon, null, tint = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = alpha), modifier = Modifier.size(22.dp))
            Spacer(Modifier.width(16.dp))
        }
        Column(Modifier.weight(1f)) {
            Text(title, style = MaterialTheme.typography.bodyLarge, color = MaterialTheme.colorScheme.onSurface.copy(alpha = alpha))
            if (line.isNotEmpty()) {
                Text(line, style = MaterialTheme.typography.bodyMedium, color = MaterialTheme.colorScheme.onSurfaceVariant.copy(alpha = alpha))
            }
        }
        Spacer(Modifier.width(8.dp))
        trailing()
    }
}

/** Progress: done against all, as a wave ([WavyBar]). [moving]: the wave travels while the work reports. */
@Composable
fun Bar(share: Float, modifier: Modifier = Modifier, colour: Color = MaterialTheme.colorScheme.primary, moving: Boolean = true) {
    WavyBar(share, modifier, colour, moving = moving)
}

/** Progress whose amount is not known: a short wave gliding along the track; still in test pictures. */
@Composable
fun BusyBar(modifier: Modifier = Modifier) {
    WavyBar(null, modifier)
}

// ---- buttons ----

@Composable
private fun ButtonFace(label: String, icon: ImageVector?, busy: Boolean) {
    if (busy && !LocalStill.current) {
        WavySpinner(side = 20.dp)
        Spacer(Modifier.width(10.dp))
    } else if (icon != null) {
        Icon(icon, null, Modifier.size(18.dp))
        Spacer(Modifier.width(8.dp))
    }
    Text(label, maxLines = 2, overflow = TextOverflow.Ellipsis)
}

/** The screen's one main action. [busy]: a spinner in the button while its work runs. */
@Composable
fun Primary(label: String, tag: String = "button_primary", enabled: Boolean = true, busy: Boolean = false,
            icon: ImageVector? = null, modifier: Modifier = Modifier.fillMaxWidth(), onClick: () -> Unit) {
    Button(onClick = onClick, enabled = enabled && !busy, modifier = modifier.heightIn(min = 56.dp).testTag(tag),
        contentPadding = ButtonDefaults.ButtonWithIconContentPadding) {
        ButtonFace(label, icon, busy)
    }
}

@Composable
fun Tonal(label: String, tag: String = "button_secondary", enabled: Boolean = true, icon: ImageVector? = null, busy: Boolean = false,
          modifier: Modifier = Modifier.fillMaxWidth(), onClick: () -> Unit) {
    FilledTonalButton(onClick = onClick, enabled = enabled && !busy, modifier = modifier.heightIn(min = 56.dp).testTag(tag)) {
        ButtonFace(label, icon, busy)
    }
}

@Composable
fun Outlined(label: String, tag: String, enabled: Boolean = true, icon: ImageVector? = null, danger: Boolean = false,
             modifier: Modifier = Modifier.fillMaxWidth(), onClick: () -> Unit) {
    OutlinedButton(onClick = onClick, enabled = enabled, modifier = modifier.heightIn(min = 56.dp).testTag(tag),
        colors = if (danger) ButtonDefaults.outlinedButtonColors(contentColor = MaterialTheme.colorScheme.error) else ButtonDefaults.outlinedButtonColors()) {
        ButtonFace(label, icon, false)
    }
}

@Composable
fun Link(label: String, tag: String, icon: ImageVector? = null, enabled: Boolean = true, onClick: () -> Unit) {
    TextButton(onClick = onClick, enabled = enabled, modifier = Modifier.heightIn(min = 48.dp).testTag(tag)) { ButtonFace(label, icon, false) }
}

/**
 * Two buttons side by side when both labels fit on one line in half the width, else one above
 * the other: never a label broken over two lines, at any font size or screen width.
 */
@Composable
fun ButtonPair(first: @Composable (Modifier) -> Unit, second: @Composable (Modifier) -> Unit) {
    SubcomposeLayout { constraints ->
        val gap = 10.dp.roundToPx()
        val half = (constraints.maxWidth - gap) / 2
        val wanted = subcompose("probe") {
            first(Modifier)
            second(Modifier)
        }.map { it.maxIntrinsicWidth(constraints.maxHeight) }
        val side = wanted.all { it <= half }
        val placeables = subcompose("pair") {
            if (side) {
                Row(horizontalArrangement = Arrangement.spacedBy(10.dp)) {
                    first(Modifier.weight(1f))
                    second(Modifier.weight(1f))
                }
            } else {
                Column(verticalArrangement = Arrangement.spacedBy(10.dp)) {
                    first(Modifier.fillMaxWidth())
                    second(Modifier.fillMaxWidth())
                }
            }
        }.map { it.measure(constraints.copy(minHeight = 0)) }
        val height = placeables.maxOfOrNull { it.height } ?: 0
        layout(constraints.maxWidth, height) { placeables.forEach { it.placeRelative(0, 0) } }
    }
}

/** A command the player types elsewhere: monospaced, selectable, with a Copy button. */
@Composable
fun Command(text: String, tag: String) {
    val context = LocalContext.current
    Row(
        Modifier.fillMaxWidth().background(MaterialTheme.colorScheme.surfaceContainerHighest, MaterialTheme.shapes.small)
            .padding(start = 14.dp, end = 2.dp, top = 2.dp, bottom = 2.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        SelectionContainer(Modifier.weight(1f)) {
            Text(text, fontFamily = FontFamily.Monospace, style = MaterialTheme.typography.bodyMedium,
                modifier = Modifier.padding(vertical = 10.dp).testTag(tag))
        }
        IconButton(onClick = { copyText(context, "command", text) }, modifier = Modifier.testTag("copy_$tag")) {
            Icon(IconCopy, contentDescription = "Copy", modifier = Modifier.size(20.dp))
        }
    }
}

@Composable
fun Gap(height: Int = 4) {
    Spacer(Modifier.height(height.dp))
}

/** A numbered instruction. */
@Composable
fun Numbered(number: Int, content: @Composable ColumnScope.() -> Unit) {
    Row(Modifier.fillMaxWidth()) {
        Box(
            Modifier.size(28.dp).background(MaterialTheme.colorScheme.primaryContainer, CircleShape),
            contentAlignment = Alignment.Center,
        ) {
            Text("$number", style = MaterialTheme.typography.labelLarge, color = MaterialTheme.colorScheme.onPrimaryContainer)
        }
        Spacer(Modifier.width(14.dp))
        Column(Modifier.weight(1f).padding(top = 3.dp), verticalArrangement = Arrangement.spacedBy(8.dp), content = content)
    }
}

/** A divider inside a panel, from edge to edge of its content. */
@Composable
fun Rule() {
    HorizontalDivider(color = MaterialTheme.colorScheme.outlineVariant.copy(alpha = 0.6f))
}
