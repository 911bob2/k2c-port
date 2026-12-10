// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import org.junit.Assert.assertEquals
import org.junit.Test

/** Every size, speed and counter on the screens is written one way. */
class SizesTest {
    private val kb = 1L shl 10
    private val mb = 1L shl 20
    private val gb = 1L shl 30

    @Test
    fun aSizeHasOneUnitAndOneForm() {
        assertEquals("0 MB", Sizes.bytes(0))
        assertEquals("1 KB", Sizes.bytes(10))
        assertEquals("640 KB", Sizes.bytes(640 * kb))
        assertEquals("148 MB", Sizes.bytes(148 * mb + 900 * kb))   // counted down: never more than there is
        assertEquals("1,020 MB", Sizes.bytes(1020 * mb))
        assertEquals("1.0 GB", Sizes.bytes(gb))
        assertEquals("2.9 GB", Sizes.bytes((2.9 * gb).toLong()))
        assertEquals("1,234.5 GB", Sizes.bytes((1234.5 * gb).toLong()))
        // The /proc figures (kB) and the download counters (MB) come out the same way.
        assertEquals("412 MB", Sizes.kb(412 * 1024))
        assertEquals("1.9 GB", Sizes.kb(1_995_000))
        assertEquals("2.7 GB", Sizes.mb(2800))
    }

    @Test
    fun aPairTakesTheUnitOfItsLargerFigure() {
        assertEquals("0.4 / 3.0 GB", Sizes.pair((0.4 * gb).toLong(), 3 * gb))
        assertEquals("24 / 48 MB", Sizes.pair(24 * mb, 48 * mb))
        assertEquals("0.0 / 2.7 GB", Sizes.pair(0, 2800 * mb))
    }

    @Test
    fun aSpeedHasOneDecimalAboveAMegabyte() {
        assertEquals("640 KB/s", Sizes.rate(640.0 * kb))
        assertEquals("35.3 MB/s", Sizes.rate(35.3 * mb))
        assertEquals("1.2 GB/s", Sizes.rate(1.2 * gb))
        assertEquals("0 KB/s", Sizes.rate(-5.0))
    }

    @Test
    fun aCounterAndItsSlot() {
        assertEquals("235 / 1,366", Sizes.counter(235, 1366))
        assertEquals("8,888 / 8,888", Sizes.counterSlot(1366))
        assertEquals(Sizes.counter(1366, 1366).length, Sizes.counterSlot(1366).length)
        assertEquals("88 / 88", Sizes.counterSlot(60))
    }

    @Test
    fun storageSpeaksTheSameSizes() {
        assertEquals(Sizes.bytes(5_900_000_000), Storage.size(5_900_000_000))
    }
}
