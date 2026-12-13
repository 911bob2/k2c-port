// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import android.content.Context
import android.net.Uri
import androidx.documentfile.provider.DocumentFile
import org.json.JSONObject
import java.io.File
import java.io.InputStream
import java.security.MessageDigest
import java.util.zip.ZipInputStream

/**
 * The "download it yourself" route: a game copy the player brought as a zip or a folder is copied
 * into `Download/K2C_Patcher/game` (or the app's storage where that folder cannot be used), and every file the build reads is checked against the list of expected
 * checksums the patcher carries (`depot.json`: names, sizes and SHA-256 sums, no content).
 * The list is the same pin the build's source stage checks a copy against (LocalDepot.pin): a copy
 * that matched here gets the record of the check at once ([accept]), so it is not hashed again; a
 * copy taken with "Use anyway" gets the player's word for that copy ([CopyCheck.allowAnyway]).
 */
object DepotImport {
    private const val APP = "KingdomTwoCrowns.app/"

    data class Expected(val gameVersion: String, val manifest: String, val bytes: Long, val files: Map<String, Pair<Long, String>>,
                        /** SHA-256 of the list's text (CopyCheck.Pin.hash). */
                        val hash: String = "")

    data class Result(
        /** The marker file of the game's macOS build is there. */
        val isGame: Boolean,
        val gameVersion: String,
        val differ: List<String>,
        val missing: List<String>,
        val files: Int,
        val error: String = "",
        /** The pin the files were checked against (its hash), "" without one. */
        val pinHash: String = "",
    ) {
        val matches: Boolean get() = isGame && differ.isEmpty() && missing.isEmpty() && error.isEmpty()
    }

    fun interface Progress {
        fun at(files: Int, totalFiles: Int, bytes: Long, totalBytes: Long)
    }

    /**
     * The expected files: `depot.json` of the app. The test build can be given another list
     * (switch `depot_list`, a file the app can read) that matches a small made-up copy, so the
     * pickers can be tested without the game.
     */
    fun expected(context: Context): Expected? = LocalDepot.pin(context)?.let { pin ->
        Expected(pin.gameVersion, pin.manifest, pin.bytes, pin.files.mapValues { it.value.size to it.value.sha256 }, pin.hash)
    }

    fun parse(text: String): Expected {
        val json = JSONObject(text)
        val files = LinkedHashMap<String, Pair<Long, String>>()
        val list = json.getJSONArray("files")
        for (i in 0 until list.length()) {
            val item = list.getJSONObject(i)
            files[item.getString("path")] = item.getLong("size") to item.getString("sha256")
        }
        return Expected(json.optString("game_version"), json.optString("manifest"), json.optLong("bytes"), files)
    }

    /** Where an import is put until the player accepts it: next to the game folder, so that taking it is a rename. */
    fun staging(context: Context): File = Engine.importFolder(context)

    /** The path inside the depot of a name from a zip or a folder walk: from "KingdomTwoCrowns.app/" on, or null. */
    fun depotPath(name: String): String? {
        val clean = name.replace('\\', '/')
        val at = clean.indexOf(APP)
        if (at < 0) return null
        val path = clean.substring(at)
        if (path.endsWith("/") || path.split('/').any { it == ".." }) return null
        return path
    }

    private fun wanted(path: String, expected: Expected?): Boolean =
        if (expected != null) path in expected.files
        else path.startsWith(APP + "Contents/Resources/Data/") || path == APP + "Contents/Info.plist"

    /** Copy [input] to [target] and return its SHA-256 sum in hex. */
    private fun copyHashed(input: InputStream, target: File, counted: (Int) -> Unit): String {
        target.parentFile?.mkdirs()
        val digest = MessageDigest.getInstance("SHA-256")
        val buffer = ByteArray(1 shl 20)
        target.outputStream().use { out ->
            while (true) {
                val count = input.read(buffer)
                if (count < 0) break
                digest.update(buffer, 0, count)
                out.write(buffer, 0, count)
                counted(count)
            }
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }

    private class Tally(val expected: Expected?, val progress: Progress) {
        val sums = HashMap<String, String>()
        var bytes = 0L
        fun report() = progress.at(sums.size, expected?.files?.size ?: 0, bytes, expected?.bytes ?: 0)
    }

    private fun finish(context: Context, tally: Tally): Result {
        val staged = staging(context)
        val isGame = File(staged, Engine.DEPOT_MARKER).isFile
        val differ = ArrayList<String>()
        val missing = ArrayList<String>()
        val expected = tally.expected
        if (expected != null) {
            for ((path, want) in expected.files) {
                val sum = tally.sums[path]
                if (sum == null) missing.add(path) else if (sum != want.second) differ.add(path)
            }
        }
        return Result(isGame, expected?.gameVersion ?: "", differ, missing, tally.sums.size, pinHash = expected?.hash ?: "")
    }

    /** Unpack a zip the player picked. Blocks: call it off the main thread. */
    fun fromZip(context: Context, uri: Uri, progress: Progress): Result {
        val staged = staging(context)
        staged.deleteRecursively()
        Engine.prepareShared(context)
        val tally = Tally(expected(context), progress)
        try {
            val stream = context.contentResolver.openInputStream(uri) ?: return Result(false, "", emptyList(), emptyList(), 0, "The file cannot be opened.")
            ZipInputStream(stream.buffered(1 shl 16)).use { zip ->
                while (true) {
                    val entry = zip.nextEntry ?: break
                    val path = if (entry.isDirectory) null else depotPath(entry.name)
                    if (path != null && wanted(path, tally.expected)) {
                        tally.sums[path] = copyHashed(zip, File(staged, path)) { count ->
                            tally.bytes += count
                            if (tally.bytes % (8 shl 20) < count) tally.report()
                        }
                        tally.report()
                    }
                }
            }
        } catch (failed: Exception) {
            return finish(context, tally).copy(error = "The zip could not be read: ${failed.message}")
        }
        return finish(context, tally)
    }

    /** Copy from a folder the player picked (the depot folder, or one above or below it). Blocks. */
    fun fromFolder(context: Context, tree: Uri, progress: Progress): Result {
        val staged = staging(context)
        staged.deleteRecursively()
        Engine.prepareShared(context)
        val tally = Tally(expected(context), progress)
        try {
            val root = DocumentFile.fromTreeUri(context, tree) ?: return Result(false, "", emptyList(), emptyList(), 0, "The folder cannot be opened.")
            walk(context, root, root.name ?: "", tally, 0)
        } catch (failed: Exception) {
            return finish(context, tally).copy(error = "The folder could not be read: ${failed.message}")
        }
        return finish(context, tally)
    }

    private fun walk(context: Context, folder: DocumentFile, path: String, tally: Tally, depth: Int) {
        if (depth > 24) return
        for (child in folder.listFiles()) {
            val name = child.name ?: continue
            val full = if (path.isEmpty()) name else "$path/$name"
            if (child.isDirectory) {
                // Outside the app bundle only its ancestors are worth walking.
                if (full.contains("KingdomTwoCrowns.app") || depth < 3) walk(context, child, full, tally, depth + 1)
            } else {
                val inside = depotPath(full) ?: continue
                if (!wanted(inside, tally.expected)) continue
                context.contentResolver.openInputStream(child.uri)?.use { input ->
                    tally.sums[inside] = copyHashed(input, File(staging(context), inside)) { count ->
                        tally.bytes += count
                        if (tally.bytes % (8 shl 20) < count) tally.report()
                    }
                }
                tally.report()
            }
        }
    }

    /**
     * Take the staged copy as the game copy of this device (it replaces an earlier one, wherever it
     * was). [checked]: the check of this import passed (every listed file was hashed as it was
     * copied and matched), so the record of the check is written. [anyway]: the player chose to
     * build with a copy that did not pass; that word is kept for this copy.
     */
    fun accept(context: Context, checked: Result? = null, anyway: Boolean = false): Boolean {
        val staged = staging(context)
        Engine.deleteGameCopies(context)
        var target = Engine.depotFolder(context)
        if (target.exists()) {
            // What is left is not this install's (an earlier one made it): the copy goes beside it.
            Engine.useNewGameFolder(context)
            target = Engine.depotFolder(context)
        }
        val taken = staged.renameTo(target)
        if (taken) Engine.markGameOwn(context)
        val pin = LocalDepot.pin(context)
        if (taken && pin != null) {
            try {
                if (checked != null && checked.matches && checked.pinHash == pin.hash) CopyCheck.writeRecord(target, pin)
                else if (anyway) CopyCheck.allowAnyway(target, pin, GameVersion.of(target))
            } catch (failed: java.io.IOException) {
                // Without the record the source stage checks the copy itself; without the word it asks again.
            }
        }
        return taken
    }

    fun discard(context: Context) {
        staging(context).deleteRecursively()
    }
}
