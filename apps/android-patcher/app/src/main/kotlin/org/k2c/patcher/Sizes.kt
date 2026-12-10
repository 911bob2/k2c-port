// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import java.util.Locale

/**
 * Every size and speed the screens show, in one form: binary units (1 KB = 1024 bytes, as the
 * phone's memory figures are), whole KB and MB, GB with one decimal. "640 KB", "148 MB",
 * "1,020 MB", "2.9 GB". A pair takes the unit of its larger figure ("0.8 / 2.7 GB"), so the two
 * numbers can be compared at a glance. Counters are "235 / 1,366". Pure: the tests run it on the PC.
 */
object Sizes {
    private const val KB = 1L shl 10
    private const val MB = 1L shl 20
    private const val GB = 1L shl 30

    private class Unit(val bytes: Long, val word: String)

    private val units = listOf(Unit(GB, "GB"), Unit(MB, "MB"), Unit(KB, "KB"))

    private fun unitOf(bytes: Long): Unit = units.firstOrNull { bytes >= it.bytes } ?: units.last()

    /** The figure alone, in [unit]: GB rounded to a tenth, MB and KB counted down to whole units. */
    private fun figure(bytes: Long, unit: Unit): String = when (unit.bytes) {
        GB -> String.format(Locale.ROOT, "%,.1f", bytes.coerceAtLeast(0) / GB.toDouble())
        else -> String.format(Locale.ROOT, "%,d", bytes.coerceAtLeast(0) / unit.bytes)
    }

    /** "640 KB", "148 MB", "2.9 GB"; nothing is "0 MB", anything above it at least "1 KB". */
    fun bytes(n: Long): String {
        if (n <= 0) return "0 MB"
        val unit = unitOf(n)
        return "${figure(n.coerceAtLeast(KB), unit)} ${unit.word}"
    }

    /** A size given in kB (the /proc figures). */
    fun kb(kb: Long): String = bytes(kb * KB)

    /** A size given in MB (the download counters). */
    fun mb(mb: Long): String = bytes(mb * MB)

    /** "24 / 48 MB", "0.8 / 2.7 GB": both figures in the unit of the larger. */
    fun pair(done: Long, total: Long): String {
        val unit = unitOf(maxOf(done, total, KB))
        return "${figure(done, unit)} / ${figure(total, unit)} ${unit.word}"
    }

    /** Bytes a second: "640 KB/s", "35.3 MB/s", "1.2 GB/s" (one decimal above a MB, so a speed reads steady). */
    fun rate(bytesPerSecond: Double): String {
        val value = bytesPerSecond.coerceAtLeast(0.0)
        return when {
            value >= GB -> String.format(Locale.ROOT, "%,.1f GB/s", value / GB)
            value >= MB -> String.format(Locale.ROOT, "%,.1f MB/s", value / MB)
            else -> String.format(Locale.ROOT, "%,d KB/s", (value / KB).toLong())
        }
    }

    /** "235 / 1,366": how far a stage is through its items. */
    fun counter(done: Long, total: Long): String = String.format(Locale.ROOT, "%,d / %,d", done, total)

    /** The widest a counter of [total] items can be ("8,888 / 8,888"): a slot of this width never moves. */
    fun counterSlot(total: Long): String = counter(total, total).map { if (it.isDigit()) '8' else it }.joinToString("")
}
