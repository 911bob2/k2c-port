// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher.ui

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.RepeatMode
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.background
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.material3.LocalContentColor
import androidx.compose.material3.MaterialTheme
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.State
import androidx.compose.runtime.mutableFloatStateOf
import androidx.compose.runtime.remember
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.platform.testTag
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import org.k2c.patcher.Waves
import kotlin.math.PI

// The wavy progress indicators, drawn here rather than taken from Material 3: its own wavy
// indicators need Material 3 1.5, which needs Compose 1.12 throughout. One look for everything that
// shows progress: the filled part is a wave, what is still to do a flat line after a gap. Nothing
// moves while the screens hold still for the tests (LocalStill) or when [moving] is false.

/** Figures of equal width, so a counter or a percentage does not shift as its digits change. */
val Tabular = TextStyle(fontFeatureSettings = "tnum")

private const val TWO_PI = (2 * PI).toFloat()

/** The wave's phase, going round once a [periodMs] while [moving]; a fixed 0 otherwise (nothing is scheduled then). */
@Composable
private fun wavePhase(moving: Boolean, periodMs: Int = 1400): State<Float> {
    if (!moving || LocalStill.current) return remember { mutableFloatStateOf(0f) }
    val transition = rememberInfiniteTransition(label = "wave")
    return transition.animateFloat(0f, TWO_PI, infiniteRepeatable(tween(periodMs, easing = LinearEasing), RepeatMode.Restart),
        label = "phase")
}

private fun pathOf(points: FloatArray): Path = Path().apply {
    moveTo(points[0], points[1])
    var i = 2
    while (i < points.size) {
        lineTo(points[i], points[i + 1])
        i += 2
    }
}

private fun DrawScope.ringArc(colour: Color, startDeg: Float, sweepDeg: Float, radius: Float, width: Float) {
    if (sweepDeg <= 0f) return
    val centre = Offset(size.width / 2, size.height / 2)
    drawArc(colour, startDeg, sweepDeg, false, Offset(centre.x - radius, centre.y - radius), Size(radius * 2, radius * 2),
        style = Stroke(width, cap = StrokeCap.Round))
}

/**
 * A ring: the share [progress] done as a wave from the top, clockwise; the rest a thinner flat
 * track. [moving]: the wave travels (the build is reporting). [content] sits in the middle.
 */
@Composable
fun WavyRing(progress: Float, modifier: Modifier = Modifier, side: Dp = 220.dp, stroke: Dp = 8.dp,
             colour: Color = MaterialTheme.colorScheme.primary,
             track: Color = MaterialTheme.colorScheme.surfaceContainerHighest, moving: Boolean = false,
             content: @Composable () -> Unit = {}) {
    val phase = wavePhase(moving, 1800)
    Box(modifier.size(side), contentAlignment = Alignment.Center) {
        Canvas(Modifier.size(side)) {
            val width = stroke.toPx()
            val amplitude = width * 0.5f
            val radius = size.minDimension / 2 - width / 2 - amplitude
            val p = progress.coerceIn(0f, 1f)
            val sweep = 360f * p
            // The gap between the wave and the track, as an angle: the stroke's round caps plus a little air.
            val gap = ((width + 6.dp.toPx()) / radius) * 180f / PI.toFloat()
            val trackStart = -90f + sweep + (if (p > 0f) gap else 0f)
            val trackSweep = 360f - sweep - (if (p > 0f) 2 * gap else 0f)
            ringArc(track, trackStart, trackSweep, radius, width * 0.6f)
            if (p > 0.002f) {
                val waves = Waves.wavesRound(TWO_PI * radius, 34.dp.toPx())
                val shown = amplitude * Waves.amplitudeShare(p)
                val points = Waves.ring(size.width / 2, size.height / 2, radius, -90f, sweep, waves, shown, phase.value,
                    step = 1.5.dp.toPx(), taper = 10.dp.toPx())
                drawPath(pathOf(points), colour, style = Stroke(width, cap = StrokeCap.Round, join = StrokeJoin.Round))
            }
        }
        content()
    }
}

/**
 * A busy mark for work whose amount is not known: a wavy three-quarter ring turning steadily, one
 * motion only (plain below 18 dp). Still (an empty track) while the screens hold still.
 */
@Composable
fun WavySpinner(modifier: Modifier = Modifier, side: Dp = 20.dp, stroke: Dp = 2.dp, colour: Color = LocalContentColor.current) {
    val still = LocalStill.current
    val turn = if (still) remember { mutableFloatStateOf(0f) } else rememberInfiniteTransition(label = "spin")
        .animateFloat(0f, 360f, infiniteRepeatable(tween(1600, easing = LinearEasing), RepeatMode.Restart), label = "turn")
    Canvas(modifier.size(side)) {
        val width = stroke.toPx()
        // Below 18 dp a wave reads as a blur: the smallest marks turn as a plain arc.
        val amplitude = if (side < 18.dp) 0f else size.minDimension * 0.045f
        val radius = size.minDimension / 2 - width / 2 - amplitude
        if (still) {
            ringArc(colour.copy(alpha = 0.35f), 0f, 360f, radius, width)
            return@Canvas
        }
        val start = turn.value - 90f
        val points = Waves.ring(size.width / 2, size.height / 2, radius, start, 270f, 8, amplitude, turn.value / 360f * TWO_PI,
            step = 1.dp.toPx(), taper = radius * 0.6f)
        drawPath(pathOf(points), colour, style = Stroke(width, cap = StrokeCap.Round, join = StrokeJoin.Round))
    }
}

/**
 * A bar: the share [progress] done as a wave, then a gap, then the flat track. [progress] null:
 * the amount is not known, and a short wave glides along the track. [moving]: the wave travels.
 */
@Composable
fun WavyBar(progress: Float?, modifier: Modifier = Modifier, colour: Color = MaterialTheme.colorScheme.primary,
            track: Color = MaterialTheme.colorScheme.surfaceContainerHighest, moving: Boolean = true, stroke: Dp = 4.dp) {
    val still = LocalStill.current
    val phase = wavePhase(moving && !still)
    val glide = if (progress == null && !still) rememberInfiniteTransition(label = "glide")
        .animateFloat(0f, 1f, infiniteRepeatable(tween(1800, easing = LinearEasing), RepeatMode.Restart), label = "glide")
    else remember { mutableFloatStateOf(0f) }
    Canvas(modifier.fillMaxWidth().height(stroke * 3.5f)) {
        val width = stroke.toPx()
        val amplitude = width * 0.75f
        val cy = size.height / 2
        val left = width / 2
        val right = size.width - width / 2
        val gap = width + 4.dp.toPx()
        val wavelength = 22.dp.toPx()
        val taper = 8.dp.toPx()
        val flat = Stroke(width, cap = StrokeCap.Round)
        if (progress == null) {
            if (still) {
                drawLine(track, Offset(left, cy), Offset(right, cy), width, StrokeCap.Round)
                return@Canvas
            }
            // A third of the width glides from before the start to past the end.
            val length = (right - left) * 0.34f
            val head = left + (right - left + length) * glide.value
            val tail = head - length
            val a = tail.coerceAtLeast(left)
            val b = head.coerceAtMost(right)
            if (a - gap > left) drawLine(track, Offset(left, cy), Offset(a - gap, cy), width, StrokeCap.Round)
            if (b + gap < right) drawLine(track, Offset(b + gap, cy), Offset(right, cy), width, StrokeCap.Round)
            if (b - a > 1f) {
                val points = Waves.line(a, b, cy, wavelength, amplitude, phase.value, step = 1.5.dp.toPx(), taper = taper)
                drawPath(pathOf(points), colour, style = Stroke(width, cap = StrokeCap.Round, join = StrokeJoin.Round))
            }
            return@Canvas
        }
        val p = progress.coerceIn(0f, 1f)
        val end = left + (right - left) * p
        if (p < 1f) {
            val from = if (p > 0f) (end + gap).coerceAtMost(right) else left
            drawLine(track, Offset(from, cy), Offset(right, cy), width, StrokeCap.Round)
        }
        if (p > 0f) {
            val points = Waves.line(left, end, cy, wavelength, amplitude * Waves.amplitudeShare(p), phase.value,
                step = 1.5.dp.toPx(), taper = taper)
            drawPath(pathOf(points), colour, style = if (end - left < 1f) flat else
                Stroke(width, cap = StrokeCap.Round, join = StrokeJoin.Round))
        }
    }
}

/** A figure in a soft pill ("4 / 11", "43%"): fixed figures, so its width only changes with its digits' count. */
@Composable
fun FigurePill(text: String, tag: String = "", container: Color = MaterialTheme.colorScheme.secondaryContainer,
               content: Color = MaterialTheme.colorScheme.onSecondaryContainer) {
    Box(Modifier.background(container, CircleShape).padding(horizontal = 12.dp, vertical = 5.dp)) {
        Text(text, style = MaterialTheme.typography.labelLarge.merge(Tabular), color = content, maxLines = 1,
            textAlign = TextAlign.Center, modifier = if (tag.isEmpty()) Modifier else Modifier.testTag(tag))
    }
}
