// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import android.content.Context
import android.os.Build
import android.os.PowerManager
import android.os.Process
import android.os.StatFs
import android.os.SystemClock
import java.io.File

/** One reading of the device and of the build's tools, for the technical panel. */
data class VitalsSample(
    /** Resident memory of the build's tools now and the most seen in this run, in kB. */
    val toolsKb: Long = 0,
    val toolsPeakKb: Long = 0,
    val memTotalKb: Long = 0,
    val memAvailableKb: Long = 0,
    val swapTotalKb: Long = 0,
    val swapUsedKb: Long = 0,
    /** Processor use of the tools, 0 to 100 across all cores. */
    val cpuPercent: Float = 0f,
    val cores: Int = 1,
    /** Tool processes that are compiling or linking right now. */
    val jobsRunning: Int = 0,
    /** PowerManager's thermal status (0 none ... 6 shutdown), or -1 where the device does not say. */
    val thermal: Int = -1,
    val freeBytes: Long = 0,
    val writtenBytes: Long = 0,
    /** Items a second of the running stage, over the last seconds. */
    val rate: Float = 0f,
    /** The last minute, oldest first, each 0 to 1. */
    val cpuHistory: List<Float> = emptyList(),
    val memHistory: List<Float> = emptyList(),
) {
    val thermalText: String
        get() = when (thermal) {
            -1 -> "not reported"
            0 -> "normal"
            1 -> "warm"
            2 -> "warm, slowing down"
            3 -> "hot, slowing down"
            else -> "very hot"
        }
}

/**
 * Reads the numbers of the technical panel. All of it is file reads under /proc and two system
 * calls; [sample] is called once a second from a background thread, never from the main one.
 *
 * An app sees only its own processes under /proc, which is exactly the set wanted here: the
 * build's tools are this app's children.
 */
class Vitals(private val context: Context) {
    private val cores = Runtime.getRuntime().availableProcessors().coerceAtLeast(1)
    private val ticksPerSecond = 100f           // USER_HZ, the same on every Android kernel
    private val pageKb = 4L.coerceAtLeast(pageSizeKb())
    private var lastAt = 0L
    private var lastTicks = HashMap<Int, Long>()
    private var peakKb = 0L
    private val cpu = ArrayDeque<Float>()
    private val mem = ArrayDeque<Float>()
    private val items = ArrayDeque<Pair<Long, Long>>()
    private var itemsStage = ""

    private fun pageSizeKb(): Long = try {
        android.system.Os.sysconf(android.system.OsConstants._SC_PAGESIZE) / 1024
    } catch (unknown: Exception) {
        4L
    }

    /** Forget the peak and the history: a new run starts. */
    fun reset() {
        peakKb = 0
        cpu.clear()
        mem.clear()
        items.clear()
        lastTicks = HashMap()
        lastAt = 0
    }

    fun sample(run: RunView): VitalsSample {
        val now = SystemClock.elapsedRealtime()
        val info = meminfo()
        val own = Process.myPid()
        var toolsKb = 0L
        var jobs = 0
        var delta = 0L
        val ticks = HashMap<Int, Long>()
        for (entry in File("/proc").list() ?: emptyArray()) {
            val pid = entry.toIntOrNull() ?: continue
            if (pid == own) continue
            val stat = try {
                File("/proc/$pid/stat").readText()
            } catch (gone: Exception) {
                continue
            }
            // "pid (comm) state ppid ... utime stime ... rss": comm may hold spaces, so split after the last ')'.
            val close = stat.lastIndexOf(')')
            val open = stat.indexOf('(')
            if (close < 0 || open < 0) continue
            val name = stat.substring(open + 1, close)
            val fields = stat.substring(close + 2).split(' ')
            if (fields.size < 22) continue
            val used = (fields[11].toLongOrNull() ?: 0) + (fields[12].toLongOrNull() ?: 0)
            ticks[pid] = used
            lastTicks[pid]?.let { before -> if (used > before) delta += used - before }
            toolsKb += (fields[21].toLongOrNull() ?: 0) * pageKb
            if (name.contains("clang") || name.contains("lld") || name.contains("wasm") || name.contains("cc1")) jobs++
        }
        val seconds = if (lastAt == 0L) 0f else (now - lastAt) / 1000f
        val percent = if (seconds > 0.2f) (delta / ticksPerSecond / seconds / cores * 100f).coerceIn(0f, 100f) else 0f
        lastTicks = ticks
        lastAt = now
        if (toolsKb > peakKb) peakKb = toolsKb
        val total = info["MemTotal"] ?: 0
        push(cpu, percent / 100f)
        push(mem, if (total > 0) (toolsKb.toFloat() / total).coerceIn(0f, 1f) else 0f)

        val stage = run.currentStage
        if (stage == null || stage.id != itemsStage) {
            items.clear()
            itemsStage = stage?.id ?: ""
        }
        var rate = 0f
        if (stage != null && stage.total > 0) {
            items.addLast(now to stage.done)
            while (items.size > 12) items.removeFirst()
            val (firstAt, firstDone) = items.first()
            if (now - firstAt >= 2000) rate = (stage.done - firstDone) * 1000f / (now - firstAt)
        }

        val free = try {
            StatFs(context.filesDir.path).availableBytes
        } catch (unknown: Exception) {
            0L
        }
        val swapTotal = info["SwapTotal"] ?: 0
        return VitalsSample(
            toolsKb = toolsKb,
            toolsPeakKb = peakKb,
            memTotalKb = total,
            memAvailableKb = info["MemAvailable"] ?: 0,
            swapTotalKb = swapTotal,
            swapUsedKb = (swapTotal - (info["SwapFree"] ?: 0)).coerceAtLeast(0),
            cpuPercent = percent,
            cores = cores,
            jobsRunning = jobs,
            thermal = thermal(),
            freeBytes = free,
            writtenBytes = if (run.freeAtStart > 0) (run.freeAtStart - free).coerceAtLeast(0) else 0,
            rate = rate.coerceAtLeast(0f),
            cpuHistory = cpu.toList(),
            memHistory = mem.toList(),
        )
    }

    private fun push(history: ArrayDeque<Float>, value: Float) {
        history.addLast(value)
        while (history.size > 60) history.removeFirst()
    }

    private fun meminfo(): Map<String, Long> {
        val values = HashMap<String, Long>()
        try {
            File("/proc/meminfo").forEachLine { line ->
                val colon = line.indexOf(':')
                if (colon > 0) {
                    val number = line.substring(colon + 1).trim().substringBefore(' ').toLongOrNull()
                    if (number != null) values[line.substring(0, colon)] = number
                }
            }
        } catch (unreadable: Exception) {
            // the panel shows zeros
        }
        return values
    }

    private fun thermal(): Int {
        if (Build.VERSION.SDK_INT < 29) return -1
        return try {
            (context.getSystemService(Context.POWER_SERVICE) as PowerManager).currentThermalStatus
        } catch (unknown: Exception) {
            -1
        }
    }
}
