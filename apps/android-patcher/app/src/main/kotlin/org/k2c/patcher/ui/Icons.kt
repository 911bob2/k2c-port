// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher.ui

import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.vector.ImageVector
import androidx.compose.ui.graphics.vector.PathBuilder
import androidx.compose.ui.graphics.vector.path
import androidx.compose.ui.unit.dp

// The app's icons, drawn here from lines and circles on a 24-unit grid (no icon library is
// shipped for a few dozen shapes, and no third-party artwork is used). Outlined, 2 units wide,
// round ends: one consistent family. Icon() tints them with the content colour.

private class Glyph(val builder: ImageVector.Builder) {
    fun line(block: PathBuilder.() -> Unit) {
        builder.path(fill = null, stroke = SolidColor(Color.Black), strokeLineWidth = 2f, strokeLineCap = StrokeCap.Round,
            strokeLineJoin = StrokeJoin.Round, pathBuilder = block)
    }

    fun fill(block: PathBuilder.() -> Unit) {
        builder.path(fill = SolidColor(Color.Black), pathBuilder = block)
    }

    fun circle(x: Float, y: Float, r: Float, filled: Boolean = false) {
        val draw: PathBuilder.() -> Unit = {
            moveTo(x - r, y)
            arcToRelative(r, r, 0f, true, true, 2 * r, 0f)
            arcToRelative(r, r, 0f, true, true, -2 * r, 0f)
            close()
        }
        if (filled) fill(draw) else line(draw)
    }

    fun rect(left: Float, top: Float, right: Float, bottom: Float, r: Float = 2f) = line {
        moveTo(left + r, top)
        lineTo(right - r, top)
        arcToRelative(r, r, 0f, false, true, r, r)
        lineTo(right, bottom - r)
        arcToRelative(r, r, 0f, false, true, -r, r)
        lineTo(left + r, bottom)
        arcToRelative(r, r, 0f, false, true, -r, -r)
        lineTo(left, top + r)
        arcToRelative(r, r, 0f, false, true, r, -r)
        close()
    }
}

private fun glyph(name: String, draw: Glyph.() -> Unit): ImageVector {
    val builder = ImageVector.Builder(name, 24.dp, 24.dp, 24f, 24f)
    Glyph(builder).draw()
    return builder.build()
}

val IconBack = glyph("back") { line { moveTo(19f, 12f); lineTo(5f, 12f); moveTo(11f, 6f); lineTo(5f, 12f); lineTo(11f, 18f) } }
val IconMore = glyph("more") { circle(12f, 5.5f, 1.6f, true); circle(12f, 12f, 1.6f, true); circle(12f, 18.5f, 1.6f, true) }
val IconCheck = glyph("check") { line { moveTo(5f, 12.5f); lineTo(10f, 17.5f); lineTo(19.5f, 7f) } }
val IconClose = glyph("close") { line { moveTo(6.5f, 6.5f); lineTo(17.5f, 17.5f); moveTo(17.5f, 6.5f); lineTo(6.5f, 17.5f) } }
val IconError = glyph("error") {
    circle(12f, 12f, 9f)
    line { moveTo(12f, 7.5f); lineTo(12f, 13f) }
    circle(12f, 16.4f, 1.2f, true)
}
val IconWarning = glyph("warning") {
    line { moveTo(12f, 3.5f); lineTo(21.5f, 20f); lineTo(2.5f, 20f); close() }
    line { moveTo(12f, 9.5f); lineTo(12f, 14f) }
    circle(12f, 17f, 1.1f, true)
}
val IconInfo = glyph("info") {
    circle(12f, 12f, 9f)
    line { moveTo(12f, 11f); lineTo(12f, 16.5f) }
    circle(12f, 7.7f, 1.2f, true)
}
val IconDownload = glyph("download") { line { moveTo(12f, 4f); lineTo(12f, 15f); moveTo(7f, 10f); lineTo(12f, 15f); lineTo(17f, 10f); moveTo(5f, 19.5f); lineTo(19f, 19.5f) } }
val IconRetry = glyph("retry") {
    line { moveTo(19.5f, 12f); arcTo(7.5f, 7.5f, 0f, true, true, 17.3f, 6.7f) }
    line { moveTo(19.5f, 3.8f); lineTo(19.5f, 8.5f); lineTo(14.8f, 8.5f) }
}
val IconPhone = glyph("phone") { rect(6.5f, 2.5f, 17.5f, 21.5f, 2.5f); line { moveTo(10.5f, 18f); lineTo(13.5f, 18f) } }
val IconGlobe = glyph("globe") {
    circle(12f, 12f, 9f)
    line { moveTo(3f, 12f); lineTo(21f, 12f) }
    line { moveTo(12f, 3f); arcTo(4.5f, 9f, 0f, false, true, 12f, 21f); arcTo(4.5f, 9f, 0f, false, true, 12f, 3f) }
}
val IconLayers = glyph("layers") {
    line { moveTo(12f, 3.5f); lineTo(21f, 8.5f); lineTo(12f, 13.5f); lineTo(3f, 8.5f); close() }
    line { moveTo(3f, 12.5f); lineTo(12f, 17.5f); lineTo(21f, 12.5f) }
    line { moveTo(3f, 16.5f); lineTo(12f, 21.5f); lineTo(21f, 16.5f) }
}
val IconKey = glyph("key") {
    circle(7.5f, 12f, 4f)
    line { moveTo(11.5f, 12f); lineTo(21f, 12f); moveTo(17.5f, 12f); lineTo(17.5f, 15.5f); moveTo(21f, 12f); lineTo(21f, 14.5f) }
}
val IconLog = glyph("log") {
    line { moveTo(6f, 3f); lineTo(14f, 3f); lineTo(19f, 8f); lineTo(19f, 21f); lineTo(6f, 21f); close() }
    line { moveTo(14f, 3f); lineTo(14f, 8f); lineTo(19f, 8f) }
    line { moveTo(9f, 12.5f); lineTo(16f, 12.5f); moveTo(9f, 16.5f); lineTo(14f, 16.5f) }
}
val IconShare = glyph("share") {
    circle(17.5f, 5.5f, 2.5f); circle(6.5f, 12f, 2.5f); circle(17.5f, 18.5f, 2.5f)
    line { moveTo(8.7f, 10.7f); lineTo(15.3f, 6.8f); moveTo(8.7f, 13.3f); lineTo(15.3f, 17.2f) }
}
val IconCopy = glyph("copy") {
    rect(8.5f, 8.5f, 20f, 20f, 2f)
    line { moveTo(15.5f, 8.5f); lineTo(15.5f, 5f); arcToRelative(1f, 1f, 0f, false, false, -1f, -1f); lineTo(5f, 4f)
        arcToRelative(1f, 1f, 0f, false, false, -1f, 1f); lineTo(4f, 14.5f); arcToRelative(1f, 1f, 0f, false, false, 1f, 1f); lineTo(8.5f, 15.5f) }
}
val IconSave = glyph("save") {
    line { moveTo(12f, 3.5f); lineTo(12f, 14f); moveTo(8f, 10f); lineTo(12f, 14f); lineTo(16f, 10f) }
    line { moveTo(4f, 14f); lineTo(4f, 19f); arcToRelative(1.5f, 1.5f, 0f, false, false, 1.5f, 1.5f); lineTo(18.5f, 20.5f)
        arcToRelative(1.5f, 1.5f, 0f, false, false, 1.5f, -1.5f); lineTo(20f, 14f) }
}
val IconPerson = glyph("person") {
    circle(12f, 8f, 4f)
    line { moveTo(4.5f, 20.5f); arcTo(7.5f, 6.5f, 0f, false, true, 19.5f, 20.5f) }
}
val IconLock = glyph("lock") {
    rect(5f, 10.5f, 19f, 21f, 2f)
    line { moveTo(8f, 10.5f); lineTo(8f, 7.5f); arcTo(4f, 4f, 0f, false, true, 16f, 7.5f); lineTo(16f, 10.5f) }
}
val IconServer = glyph("server") {
    rect(4f, 4f, 20f, 10.5f, 2f); rect(4f, 13.5f, 20f, 20f, 2f)
    circle(8f, 7.25f, 1.1f, true); circle(8f, 16.75f, 1.1f, true)
}
val IconFolder = glyph("folder") {
    line { moveTo(3f, 6.5f); arcToRelative(1.5f, 1.5f, 0f, false, true, 1.5f, -1.5f); lineTo(9f, 5f); lineTo(11f, 7.5f); lineTo(19.5f, 7.5f)
        arcToRelative(1.5f, 1.5f, 0f, false, true, 1.5f, 1.5f); lineTo(21f, 17.5f); arcToRelative(1.5f, 1.5f, 0f, false, true, -1.5f, 1.5f)
        lineTo(4.5f, 19f); arcToRelative(1.5f, 1.5f, 0f, false, true, -1.5f, -1.5f); close() }
}
val IconArchive = glyph("archive") {
    rect(3.5f, 4f, 20.5f, 8f, 1f)
    line { moveTo(5f, 8f); lineTo(5f, 19f); arcToRelative(1f, 1f, 0f, false, false, 1f, 1f); lineTo(18f, 20f)
        arcToRelative(1f, 1f, 0f, false, false, 1f, -1f); lineTo(19f, 8f) }
    line { moveTo(10f, 12f); lineTo(14f, 12f) }
}
val IconCube = glyph("cube") {
    line { moveTo(12f, 2.8f); lineTo(20f, 7.2f); lineTo(20f, 16.8f); lineTo(12f, 21.2f); lineTo(4f, 16.8f); lineTo(4f, 7.2f); close() }
    line { moveTo(4f, 7.2f); lineTo(12f, 11.6f); lineTo(20f, 7.2f); moveTo(12f, 11.6f); lineTo(12f, 21.2f) }
}
val IconTools = glyph("tools") {
    line { moveTo(14.5f, 5f); arcTo(4f, 4f, 0f, false, false, 19f, 9.5f); lineTo(9.5f, 19f); arcTo(2f, 2f, 0f, false, true, 5f, 14.5f)
        lineTo(14.5f, 5f) }
}
val IconChevron = glyph("chevron") { line { moveTo(9.5f, 6f); lineTo(15.5f, 12f); lineTo(9.5f, 18f) } }
val IconBolt = glyph("bolt") { line { moveTo(13.5f, 2.5f); lineTo(5.5f, 13.5f); lineTo(11.5f, 13.5f); lineTo(10.5f, 21.5f); lineTo(18.5f, 10.5f); lineTo(12.5f, 10.5f); close() } }
val IconBattery = glyph("battery") { rect(7f, 4f, 17f, 21f, 2f); line { moveTo(10f, 2.5f); lineTo(14f, 2.5f); moveTo(10f, 15.5f); lineTo(14f, 15.5f); moveTo(10f, 11.5f); lineTo(14f, 11.5f) } }
val IconClock = glyph("clock") { circle(12f, 12f, 9f); line { moveTo(12f, 7f); lineTo(12f, 12f); lineTo(15.5f, 14f) } }
val IconPlay = glyph("play") { line { moveTo(8f, 5f); lineTo(19f, 12f); lineTo(8f, 19f); close() } }
val IconStop = glyph("stop") { rect(6f, 6f, 18f, 18f, 2f) }
val IconTrash = glyph("trash") {
    line { moveTo(4.5f, 7f); lineTo(19.5f, 7f); moveTo(9.5f, 7f); lineTo(9.5f, 4f); lineTo(14.5f, 4f); lineTo(14.5f, 7f) }
    line { moveTo(6.5f, 7f); lineTo(7.5f, 20.5f); lineTo(16.5f, 20.5f); lineTo(17.5f, 7f) }
}
val IconChip = glyph("chip") {
    rect(6f, 6f, 18f, 18f, 2f)
    line { moveTo(9.5f, 2.5f); lineTo(9.5f, 6f); moveTo(14.5f, 2.5f); lineTo(14.5f, 6f); moveTo(9.5f, 18f); lineTo(9.5f, 21.5f)
        moveTo(14.5f, 18f); lineTo(14.5f, 21.5f); moveTo(2.5f, 9.5f); lineTo(6f, 9.5f); moveTo(2.5f, 14.5f); lineTo(6f, 14.5f)
        moveTo(18f, 9.5f); lineTo(21.5f, 9.5f); moveTo(18f, 14.5f); lineTo(21.5f, 14.5f) }
}
val IconCrown = glyph("crown") {
    line { moveTo(4f, 17.5f); lineTo(2.8f, 7.5f); lineTo(8f, 11.5f); lineTo(12f, 4.5f); lineTo(16f, 11.5f); lineTo(21.2f, 7.5f); lineTo(20f, 17.5f); close() }
    line { moveTo(5f, 21f); lineTo(19f, 21f) }
}
val IconEye = glyph("eye") {
    line { moveTo(2.5f, 12f); arcTo(10.5f, 8f, 0f, false, true, 21.5f, 12f); arcTo(10.5f, 8f, 0f, false, true, 2.5f, 12f) }
    circle(12f, 12f, 3f)
}
val IconEyeOff = glyph("eye_off") {
    line { moveTo(2.5f, 12f); arcTo(10.5f, 8f, 0f, false, true, 21.5f, 12f); arcTo(10.5f, 8f, 0f, false, true, 2.5f, 12f) }
    line { moveTo(4f, 4f); lineTo(20f, 20f) }
}
val IconMail = glyph("mail") { rect(3f, 5f, 21f, 19f, 2f); line { moveTo(3.5f, 6.5f); lineTo(12f, 13f); lineTo(20.5f, 6.5f) } }
val IconUpdate = glyph("update") {
    circle(12f, 12f, 9f)
    line { moveTo(12f, 16.5f); lineTo(12f, 7.5f); moveTo(8f, 11.5f); lineTo(12f, 7.5f); lineTo(16f, 11.5f) }
}
val IconSettings = glyph("tune") {
    line { moveTo(4f, 7f); lineTo(20f, 7f); moveTo(4f, 17f); lineTo(20f, 17f) }
    circle(9f, 7f, 2.3f); circle(15f, 17f, 2.3f)
}
