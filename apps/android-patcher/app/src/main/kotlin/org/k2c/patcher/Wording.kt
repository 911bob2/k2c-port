// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import kotlin.math.ceil
import kotlin.math.floor
import kotlin.math.max

/** Texts made from figures, kept apart from the screens so the PC can test them. */
object Wording {
    /** The space still missing, rounded up to a tenth of a GB: never "0.0 GB more" while some is missing. */
    fun moreGib(required: Double, free: Double): Double = Math.max(0.1, Math.ceil((required - free) * 10 - 1e-9) / 10)

    /**
     * How sure an estimate is, as the share below and above it the real time may lie. From a
     * measurement (the sample, or a finished build on this device) the estimate was within about
     * 12 % either way in the runs measured so far (docs/patchers/phone-patcher-app.md); the device
     * class's guess is far rougher.
     */
    private fun spread(from: String): Pair<Double, Double> = when (from) {
        "sample", "stages" -> 0.85 to 1.25
        else -> 0.5 to 1.6
    }

    private fun step(minutes: Double): Int = when {
        minutes < 10 -> 1
        minutes < 30 -> 5
        else -> 10
    }

    /**
     * The length of a build with its uncertainty, for "It takes ... on this device.": "about 10
     * to 15 minutes", "about 2 to 3 hours", "under a minute". [from]: what the figure rests on
     * ("sample", "stages" or "class").
     */
    fun buildTime(ms: Long, from: String): String {
        val (low, high) = spread(from)
        val lowMin = ms * low / 60_000.0
        val highMin = ms * high / 60_000.0
        if (highMin < 1) return "under a minute"
        if (highMin <= 90) {
            val a = max(1, (floor(lowMin / step(lowMin)) * step(lowMin)).toInt())
            val b = max(a, (ceil(highMin / step(highMin)) * step(highMin)).toInt())
            return if (a == b) "about $a ${if (a == 1) "minute" else "minutes"}" else "about $a to $b minutes"
        }
        val a = max(1.0, floor(lowMin / 30) / 2)
        val b = max(a, ceil(highMin / 30) / 2)
        fun hours(value: Double) = if (value == floor(value)) value.toInt().toString() else value.toString()
        return if (a == b) "about ${hours(a)} hours" else "about ${hours(a)} to ${hours(b)} hours"
    }

    /** The line under a copy that did not pass the file check (the spec's words, with the right number forms). */
    fun checkFailed(differ: Int, missing: Int, version: String): String =
        "${count(differ)} ${if (differ == 1) "file differs" else "files differ"} from version $version and " +
            "${count(missing)} ${if (missing == 1) "is" else "are"} missing. The build may fail, or the game may not work."

    /** "1,240": a count as the screens write it. */
    fun count(n: Int): String = String.format(java.util.Locale.ROOT, "%,d", n)

    /**
     * A run's error as the engine writes it (`"Get your copy of the game" failed: why` or
     * `"Title" failed (exit code 3). The log has the details.`), split for the screen: the
     * stage's title and the reason, with no exit code and no quotes.
     */
    fun failure(error: String): Pair<String, String> {
        val text = error.trim()
        val quoted = Regex("^\"([^\"]+)\" failed(.*)$", RegexOption.DOT_MATCHES_ALL).find(text) ?: return "" to text
        val title = quoted.groupValues[1]
        var rest = quoted.groupValues[2].trim()
        rest = when {
            rest.startsWith(":") -> rest.substring(1).trim()
            rest.startsWith("(exit code") -> rest.substringAfter(")").trim().removePrefix(".").trim()
            else -> rest
        }
        return title to rest.ifEmpty { "The log has the details." }
    }

    /** The failure is that there is no game copy and no sign-in: trying again cannot help, step 2 can. */
    fun needsStep2(error: String): Boolean = error.contains("Go back to step 2")

    /** How far a download row is: "0.8 / 2.7 GB", "unpacking 120 / 4,060", or its text alone. */
    fun rowProgress(text: String, done: Long, total: Long): String = when {
        total <= 0 -> text
        text.endsWith(", MB") || text == "MB" -> Sizes.pair(done shl 20, total shl 20)
        else -> "$text ${Sizes.counter(done, total)}".trim()
    }

    fun count(n: Long): String = String.format(java.util.Locale.ROOT, "%,d", n)

    /** The names of the DLC app ids, in the game's order (ids that are not one of its DLC are left out). */
    fun dlcNames(ids: List<Int>): List<String> =
        SteamSignIn.DLC.indices.filter { SteamSignIn.DLC[it] in ids }.map { SteamSignIn.DLC_NAMES[it] }

    /** "A", "A and B", "A, B and C". */
    fun listing(names: List<String>): String = when (names.size) {
        0 -> ""
        1 -> names[0]
        else -> names.dropLast(1).joinToString(", ") + " and " + names.last()
    }

    /** What the built game has, for the home card and Result. */
    fun builtDlc(names: List<String>): String =
        if (names.isEmpty()) "No DLC in this build." else "DLC in this build: ${names.joinToString(", ")}."

    /**
     * One line when what the account owns now differs from what the last build was made with,
     * or null when it does not.
     */
    fun dlcChange(owned: List<String>, built: List<String>): String? {
        val added = owned.filter { it !in built }
        val gone = built.filter { it !in owned }
        return when {
            added.isEmpty() && gone.isEmpty() -> null
            gone.isEmpty() -> "Your account now owns ${listing(added)}. Build again to add ${if (added.size == 1) "it" else "them"}."
            added.isEmpty() -> "Your account no longer owns ${listing(gone)}. Build again to match."
            else -> "Your account now owns ${listing(added)} and no longer owns ${listing(gone)}. Build again to match."
        }
    }
}
