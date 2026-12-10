// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test
import kotlin.math.abs
import kotlin.math.hypot

/** The wavy progress indicators' geometry: calm ends, whole waves, never outside their box. */
class WavesTest {
    @Test
    fun theWaveIsFlatAtTheStartAndTheEndAndFullInBetween() {
        assertEquals(0f, Waves.amplitudeShare(0f), 0f)
        assertEquals(0f, Waves.amplitudeShare(1f), 0f)
        assertEquals(1f, Waves.amplitudeShare(0.5f), 0f)
        assertEquals(0.5f, Waves.amplitudeShare(0.03f), 1e-5f)
        assertEquals(0f, Waves.amplitudeShare(-1f), 0f)
        assertEquals(0f, Waves.amplitudeShare(2f), 0f)
    }

    @Test
    fun aRingHasWholeWaves() {
        assertEquals(24, Waves.wavesRound(624f, 26f))
        assertEquals(3, Waves.wavesRound(10f, 26f))      // a tiny ring still waves
    }

    @Test
    fun theRingStaysWithinItsRadiusAndAmplitude() {
        val radius = 100f
        val amplitude = 6f
        val points = Waves.ring(120f, 120f, radius, -90f, 270f, 24, amplitude, 1.3f, step = 2f, taper = 10f)
        assertTrue(points.size >= 2 * 200)
        var furthest = 0f
        for (i in points.indices step 2) {
            val off = hypot(points[i] - 120f, points[i + 1] - 120f) - radius
            assertTrue("point $i is ${off} from the middle line", abs(off) <= amplitude + 1e-3f)
            furthest = maxOf(furthest, abs(off))
        }
        assertTrue("the ring has a wave", furthest > amplitude * 0.9f)
        // It starts at the top, on the track's line (the taper), and ends three quarters round.
        assertEquals(120f, points[0], 1e-3f)
        assertEquals(20f, points[1], 1e-3f)
        assertEquals(20f, points[points.size - 2], 1e-2f)
        assertEquals(120f, points[points.size - 1], 1e-2f)
    }

    @Test
    fun aBarRunsFromStartToEndRoundItsMiddleLine() {
        val points = Waves.line(2f, 202f, 10f, 22f, 3f, 0.7f, step = 2f, taper = 8f)
        assertEquals(2f, points[0], 0f)
        assertEquals(202f, points[points.size - 2], 1e-3f)
        assertEquals(10f, points[1], 1e-4f)                        // the ends sit on the line
        assertEquals(10f, points[points.size - 1], 1e-4f)
        for (i in 1 until points.size step 2) assertTrue(abs(points[i] - 10f) <= 3f + 1e-4f)
        var x = points[0]
        for (i in 2 until points.size step 2) {
            assertTrue("x goes forward", points[i] > x)
            x = points[i]
        }
    }
}
