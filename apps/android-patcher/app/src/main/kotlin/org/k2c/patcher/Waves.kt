// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.max
import kotlin.math.min
import kotlin.math.roundToInt
import kotlin.math.sin

/**
 * The geometry of the wavy progress indicators (the ring and the bar of the build screen): where
 * the wavy line runs, as plain numbers, so the PC tests can check it. The screens turn the points
 * into a path and draw it; nothing here knows about Compose.
 *
 * The filled part of an indicator is a sine wave along the track; the part still to do is a flat
 * line after a small gap. The wave flattens out near 0 and 100 %, as Material's expressive
 * indicators do, so the line starts and ends calm. [phase] (radians) moves the wave along while
 * the build is reporting.
 */
object Waves {
    /** How much of its full height the wave has at this share done: none at the ends, all in between. */
    fun amplitudeShare(progress: Float): Float {
        val p = progress.coerceIn(0f, 1f)
        val rise = (p / 0.06f).coerceIn(0f, 1f)
        val fall = ((1f - p) / 0.04f).coerceIn(0f, 1f)
        return min(rise, fall)
    }

    /** 0 at both ends of a line of [length], 1 from [taper] in: how much wave a point [along] it has. */
    fun ends(along: Float, length: Float, taper: Float): Float {
        if (taper <= 0f) return 1f
        val near = min(along, length - along).coerceAtLeast(0f)
        val t = (near / taper).coerceIn(0f, 1f)
        return t * t * (3f - 2f * t)
    }

    /** Whole waves round a circle of this length, about one per [wavelength]: the wave meets itself at the top. */
    fun wavesRound(circumference: Float, wavelength: Float): Int =
        max(3, (circumference / wavelength.coerceAtLeast(1f)).roundToInt())

    /**
     * The wavy arc of a ring as x, y pairs: centre ([cx], [cy]), mid radius [radius], from [startDeg]
     * (0 = 3 o'clock, clockwise as the screen's y grows) over [sweepDeg], [waves] whole waves round
     * the full circle, [amplitude] at its height. About one point every [step] of length. Over the
     * first and the last [taper] of length the wave grows from and sinks to the track's line, so the
     * line's round ends sit on the track.
     */
    fun ring(cx: Float, cy: Float, radius: Float, startDeg: Float, sweepDeg: Float, waves: Int, amplitude: Float,
             phase: Float, step: Float = 2f, taper: Float = 0f): FloatArray {
        val sweep = sweepDeg.coerceIn(0f, 360f) * (PI.toFloat() / 180f)
        val start = startDeg * (PI.toFloat() / 180f)
        val count = max(2, (sweep * radius / step.coerceAtLeast(0.5f)).toInt() + 1)
        val out = FloatArray(count * 2)
        for (i in 0 until count) {
            val angle = start + sweep * i / (count - 1)
            val along = sweep * radius * i / (count - 1)
            val r = radius + amplitude * ends(along, sweep * radius, taper) * sin(waves * angle - phase)
            out[2 * i] = cx + r * cos(angle)
            out[2 * i + 1] = cy + r * sin(angle)
        }
        return out
    }

    /** The wavy line of a bar as x, y pairs, from [x0] to [x1] round the middle line [cy]. */
    fun line(x0: Float, x1: Float, cy: Float, wavelength: Float, amplitude: Float, phase: Float, step: Float = 2f,
             taper: Float = 0f): FloatArray {
        val length = max(0f, x1 - x0)
        val count = max(2, (length / step.coerceAtLeast(0.5f)).toInt() + 1)
        val k = 2f * PI.toFloat() / wavelength.coerceAtLeast(1f)
        val out = FloatArray(count * 2)
        for (i in 0 until count) {
            val x = x0 + length * i / (count - 1)
            out[2 * i] = x
            out[2 * i + 1] = cy + amplitude * ends(x - x0, length, taper) * sin(k * x - phase)
        }
        return out
    }
}
