// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import org.json.JSONArray
import org.json.JSONObject
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.io.RandomAccessFile
import java.nio.ByteBuffer
import java.nio.ByteOrder
import java.nio.file.Files
import java.security.MessageDigest

/**
 * The check of a game copy against the pin (CopyCheck), with made-up files only: the full check,
 * the record that spares the next one, the player's word for one copy, which copy a build uses,
 * the words of the message, the version read from a copy, and that the record does not make the
 * next run's stage plan run anything again.
 */
class CopyCheckTest {
    private val folders = ArrayList<File>()

    @After
    fun cleanUp() {
        CopyCheck.spareRecords = null
        for (folder in folders) folder.deleteRecursively()
    }

    private fun folder(): File = Files.createTempDirectory("k2c-copy").toFile().also { folders.add(it) }

    private val app = "KingdomTwoCrowns.app/Contents"
    private val made = linkedMapOf(
        "$app/Info.plist" to "<plist><dict><key>CFBundleShortVersionString</key><string>9.9.1</string></dict></plist>\n".toByteArray(),
        "$app/Resources/Data/Managed/Assembly-CSharp.dll" to "made-up code, not the game's\n".toByteArray(),
        "$app/Resources/Data/globalgamemanagers" to ByteArray(3 shl 20) { (it * 7).toByte() },
        "$app/Resources/Data/level0" to ByteArray(0),
    )

    private fun hex(data: ByteArray) = MessageDigest.getInstance("SHA-256").digest(data).joinToString("") { "%02x".format(it) }

    private fun listText(files: Map<String, ByteArray>, version: String = "9.9.9", manifest: String = "424242"): String =
        JSONObject().put("version", 1).put("manifest", manifest).put("game_version", version)
            .put("bytes", files.values.sumOf { it.size.toLong() })
            .put("files", JSONArray(files.map { (path, data) -> JSONObject().put("path", path).put("size", data.size).put("sha256", hex(data)) }))
            .toString()

    private fun pin(files: Map<String, ByteArray> = made, version: String = "9.9.9", manifest: String = "424242") =
        CopyCheck.Pin.parse(listText(files, version, manifest))

    private fun copyOf(files: Map<String, ByteArray> = made, into: File = folder()): File {
        // Times a second apart from now, so that a change of a file's time is seen on every file system.
        var time = 1_700_000_000_000L
        for ((path, data) in files) {
            val file = File(into, path)
            file.parentFile.mkdirs()
            file.writeBytes(data)
            file.setLastModified(time)
            time += 1000
        }
        return into
    }

    private fun check(copy: File, pin: CopyCheck.Pin) = CopyCheck.check(copy, pin, null)

    // ---- the full check and its record ----

    @Test
    fun aMatchingCopyPassesAndGetsTheRecord() {
        val copy = copyOf()
        val pin = pin()
        assertFalse(CopyCheck.recorded(copy, pin))
        val result = check(copy, pin)
        assertTrue(result.matches)
        assertEquals(made.size, result.hashed)
        assertTrue(File(copy, CopyCheck.RECORD).isFile)
        assertTrue(CopyCheck.recorded(copy, pin))
        // The next look takes the record: nothing is hashed.
        val again = CopyCheck.verify(copy, pin, null)
        assertTrue(again.matches && again.fromRecord)
        assertEquals(0, again.hashed)
    }

    @Test
    fun aFileChangedInContentButNotInSizeOrTimeFailsTheFullCheck() {
        val copy = copyOf()
        val pin = pin()
        assertTrue(check(copy, pin).matches)
        val victim = File(copy, "$app/Resources/Data/globalgamemanagers")
        val time = victim.lastModified()
        RandomAccessFile(victim, "rw").use { it.seek(1000); it.write(0x55) }
        victim.setLastModified(time)
        // The record cannot see it (by design: it is the cheap look) ...
        assertTrue(CopyCheck.recorded(copy, pin))
        // ... the full check does, and the record goes.
        val result = check(copy, pin)
        assertFalse(result.matches)
        assertEquals(listOf("$app/Resources/Data/globalgamemanagers"), result.differ)
        assertFalse(File(copy, CopyCheck.RECORD).exists())
        assertFalse(CopyCheck.recorded(copy, pin))
    }

    @Test
    fun theRecordIsNotTakenAfterASizeOrTimeChangeOrForAnotherPin() {
        val pin = pin()
        val sized = copyOf()
        assertTrue(check(sized, pin).matches)
        File(sized, "$app/Resources/Data/level0").let { file -> val time = file.lastModified(); file.writeBytes(byteArrayOf(1)); file.setLastModified(time) }
        assertFalse(CopyCheck.recorded(sized, pin))

        val timed = copyOf()
        assertTrue(check(timed, pin).matches)
        File(timed, "$app/Info.plist").setLastModified(1_600_000_000_000L)
        assertFalse(CopyCheck.recorded(timed, pin))

        val removed = copyOf()
        assertTrue(check(removed, pin).matches)
        File(removed, "$app/Resources/Data/level0").delete()
        assertFalse(CopyCheck.recorded(removed, pin))

        val other = copyOf()
        assertTrue(check(other, pin).matches)
        assertFalse(CopyCheck.recorded(other, pin(manifest = "515151")))
        assertFalse(CopyCheck.recorded(other, pin(version = "9.9.8")))
        assertFalse(CopyCheck.recorded(other, pin(made + ("$app/Resources/Data/level1" to ByteArray(4)))))

        val broken = copyOf()
        assertTrue(check(broken, pin).matches)
        File(broken, CopyCheck.RECORD).writeText("{ not json")
        assertFalse(CopyCheck.recorded(broken, pin))
    }

    @Test
    fun aCopyOfAnotherVersionSaysWhatDiffersAndWhichVersionItIs() {
        val old = LinkedHashMap(made)
        old["$app/Resources/Data/globalgamemanagers"] = ByteArray(3 shl 20) { (it * 11).toByte() }
        old.remove("$app/Resources/Data/level0")
        old["$app/Resources/Data/Managed/Assembly-CSharp.dll"] = assembly("2.5.0")
        val result = check(copyOf(old), pin(version = "2.5.3"))
        assertFalse(result.matches)
        assertEquals(listOf("$app/Resources/Data/Managed/Assembly-CSharp.dll", "$app/Resources/Data/globalgamemanagers"), result.differ)
        assertEquals(listOf("$app/Resources/Data/level0"), result.missing)
        assertEquals("2.5.0", result.version)
        assertEquals("The game copy on this phone is version 2.5.0; this patcher builds 2.5.3. 2 files differ and 1 is missing.",
            CopyCheck.mismatch(result, pin(version = "2.5.3")))
    }

    @Test
    fun theMessageHasTheRightNumberFormsAndSaysWhenTheVersionIsUnknown() {
        assertEquals("412 files differ and 3 are missing.", CopyCheck.counts(412, 3))
        assertEquals("1 file differs and 1 is missing.", CopyCheck.counts(1, 1))
        assertEquals("1,240 files differ.", CopyCheck.counts(1240, 0))
        assertEquals("1 file is missing.", CopyCheck.counts(0, 1))
        val pin = pin(version = "2.5.3")
        val unknown = CopyCheck.Result(false, listOf("a"), listOf("b", "c"), 3, "", false)
        assertEquals("The game copy on this phone is another version; this patcher builds 2.5.3. 1 file differs and 2 are missing.",
            CopyCheck.mismatch(unknown, pin))
        val damaged = CopyCheck.Result(false, listOf("a"), emptyList(), 3, "2.5.3", false)
        assertEquals("The game copy on this phone does not pass the check for version 2.5.3. 1 file differs.", CopyCheck.mismatch(damaged, pin))
    }

    @Test
    fun aRecordIsWrittenOnlyWhenEveryListedFileWasHashedAndRight() {
        val copy = copyOf(made.filterKeys { !it.endsWith("level0") })
        assertFalse(check(copy, pin()).matches)
        assertFalse(File(copy, CopyCheck.RECORD).exists())
        // The import's own record (it hashed every file it wrote) needs every file at its size.
        try {
            CopyCheck.writeRecord(copy, pin())
            throw AssertionError("a record was written for a copy without every file")
        } catch (expected: java.io.IOException) {
            assertFalse(File(copy, CopyCheck.RECORD).exists())
        }
    }

    @Test
    fun aStoppedCheckWritesNothing() {
        val copy = copyOf()
        try {
            CopyCheck.check(copy, pin()) { files, _, _, _ -> if (files >= 2) throw DepotDownload.Cancelled() }
            throw AssertionError("the check was not stopped")
        } catch (expected: DepotDownload.Cancelled) {
            assertFalse(File(copy, CopyCheck.RECORD).exists())
        }
    }

    // ---- the player's word ----

    @Test
    fun theBypassHoldsForOneCopyAndOnePinOnly() {
        val pin = pin(version = "2.5.3")
        val old = copyOf(made.filterKeys { !it.endsWith("level0") })
        val another = copyOf(made.filterKeys { !it.endsWith("level0") })
        assertFalse(CopyCheck.anyway(old, pin))
        CopyCheck.allowAnyway(old, pin, "2.5.0")
        assertTrue(CopyCheck.anyway(old, pin))
        assertEquals("2.5.0", CopyCheck.anywayVersion(old))
        assertFalse("another copy needs its own yes", CopyCheck.anyway(another, pin))
        assertFalse("another pin needs a new yes", CopyCheck.anyway(old, pin(version = "2.5.4")))
        // The word never counts as the check: the copy is still unchecked, and used anyway only off the Steam route.
        assertFalse(CopyCheck.recorded(old, pin))
        assertEquals(CopyCheck.USED_ANYWAY, CopyCheck.status(old, pin, true))
        assertEquals(CopyCheck.UNCHECKED, CopyCheck.status(old, pin, false))
        // The same folder with a new copy in it (its marker file is new): the word is gone.
        File(old, CopyCheck.MARKER).let { it.writeBytes(it.readBytes() + byteArrayOf(1)); it.setLastModified(1_650_000_000_000L) }
        assertFalse(CopyCheck.anyway(old, pin))
        // Deleting the copy deletes the word with it.
        CopyCheck.allowAnyway(another, pin, "")
        another.deleteRecursively()
        assertFalse(CopyCheck.anyway(another, pin))
    }

    // ---- which copy, and whether step 3 is done ----

    @Test
    fun anOldCopyInOnePlaceDoesNotHideAGoodOneInAnother() {
        val pin = pin()
        val old = copyOf(made.filterKeys { !it.endsWith("level0") })
        val good = copyOf()
        assertEquals("before any check the first copy is looked at", old, CopyCheck.choose(listOf(old, good), pin))
        assertTrue(check(good, pin).matches)
        assertEquals(good, CopyCheck.choose(listOf(old, good), pin))
        assertNull(CopyCheck.choose(emptyList(), pin))
        // A copy used by the player's word comes after one that passed, before one that is unchecked.
        val other = copyOf(made.filterKeys { !it.endsWith("level0") })
        CopyCheck.allowAnyway(other, pin, "")
        assertEquals(good, CopyCheck.choose(listOf(old, other, good), pin))
        assertEquals(other, CopyCheck.choose(listOf(old, other), pin))
    }

    @Test
    fun aCopyThatIsUncheckedOrDoesNotMatchIsNeverReady() {
        // Engine.downloadsReady's decision, as it calls it: StageInputs.downloadsReady with the
        // stages the plan would run (Engine asks for the plan only for an accepted copy).
        val pin = pin()
        val downloads = Engine.DOWNLOAD_STAGES.split(",").toSet()
        val ready = { copy: File?, steam: Boolean, willRun: List<String> -> StageInputs.downloadsReady(copy, pin, steam, willRun, downloads) }
        assertFalse(ready(null, false, emptyList()))
        assertEquals(CopyCheck.NO_COPY, CopyCheck.status(folder(), pin, true))
        assertFalse(ready(folder(), false, emptyList()))
        val unchecked = copyOf()
        assertEquals(CopyCheck.UNCHECKED, CopyCheck.status(unchecked, pin, true))
        // Unchecked: not ready even when the plan (made from an earlier run's fingerprints) would run nothing.
        assertFalse(ready(unchecked, false, emptyList()))
        assertFalse(ready(unchecked, true, emptyList()))
        val wrong = copyOf(made.filterKeys { !it.endsWith("level0") })
        assertFalse(check(wrong, pin).matches)
        assertFalse(ready(wrong, false, emptyList()))
        assertFalse(ready(wrong, true, emptyList()))
        // The player's word counts off the Steam route only (that route downloads the pinned version over it).
        CopyCheck.allowAnyway(wrong, pin, "")
        assertTrue(CopyCheck.accepted(wrong, pin, false))
        assertFalse(CopyCheck.accepted(wrong, pin, true))
        assertTrue(ready(wrong, false, emptyList()))
        assertFalse(ready(wrong, true, emptyList()))
        // A copy that passed is ready once no download stage is left to run.
        assertTrue(check(unchecked, pin).matches)
        assertTrue(CopyCheck.accepted(unchecked, pin, true))
        assertTrue(ready(unchecked, false, emptyList()))
        assertTrue(ready(unchecked, true, listOf("bundle", "install")))
        assertFalse(ready(unchecked, true, listOf("unity", "bundle")))
        assertFalse(ready(unchecked, false, listOf("source")))
    }

    // ---- which copies may be deleted ----

    @Test
    fun otherCopiesAreOfferedOnlyOnceTheCopyInUseIsKnown() {
        // Storage's "Other game copies": nothing while the copies are unchecked, even when the
        // first copy found (the one a build would look at) is an old one and the good one is second.
        val pin = pin()
        val old = copyOf(made.filterKeys { !it.endsWith("level0") })
        val good = copyOf()
        val places = listOf(old, good)
        assertFalse(CopyCheck.knownInUse(CopyCheck.choose(places, pin), pin))
        assertEquals(emptyList<File>(), CopyCheck.otherPlaces(places, CopyCheck.choose(places, pin), pin))
        // The good copy passes: it is the one in use, and only the old one is offered.
        assertTrue(check(good, pin).matches)
        assertEquals(good, CopyCheck.choose(places, pin))
        assertEquals(listOf(old), CopyCheck.otherPlaces(places, CopyCheck.choose(places, pin), pin))
        // A copy the player chose anyway is known to be in use too.
        val chosen = copyOf(made.filterKeys { !it.endsWith("level0") })
        val unchecked = copyOf()
        val two = listOf(chosen, unchecked)
        assertEquals(emptyList<File>(), CopyCheck.otherPlaces(two, CopyCheck.choose(two, pin), pin))
        CopyCheck.allowAnyway(chosen, pin, "")
        assertEquals(listOf(unchecked), CopyCheck.otherPlaces(two, CopyCheck.choose(two, pin), pin))
        assertEquals(emptyList<File>(), CopyCheck.otherPlaces(places, null, pin))
    }

    @Test
    fun onlyACopyKnownToBeOfAnotherVersionIsOfferedForDeleting() {
        val pin = pin()
        val assemblyPath = "$app/Resources/Data/Managed/Assembly-CSharp.dll"
        // Never checked and nothing says it is another version: may well be the right one.
        val unchecked = copyOf()
        assertFalse(CopyCheck.knownWrong(unchecked, pin))
        // Its assembly names the pinned version: still not known to be wrong.
        val same = copyOf(made + (assemblyPath to assembly("9.9.9")))
        assertFalse(CopyCheck.knownWrong(same, pin))
        // Its assembly names another version: known before any check.
        val older = copyOf(made + (assemblyPath to assembly("2.5.0")))
        assertTrue(CopyCheck.knownWrong(older, pin))
        // A check that failed leaves its note (with the version it read) for this copy and this pin.
        val failed = copyOf(made.filterKeys { !it.endsWith("level0") })
        assertFalse(CopyCheck.knownWrong(failed, pin))
        assertFalse(check(failed, pin).matches)
        assertTrue(File(failed, CopyCheck.FAILED).isFile)
        assertTrue(CopyCheck.failed(failed, pin))
        assertFalse(CopyCheck.failed(failed, pin(version = "9.9.8")))
        assertEquals("9.9.1", CopyCheck.failedVersion(failed))
        assertTrue(CopyCheck.knownWrong(failed, pin))
        // Chosen anyway (offered only after a failed check): known to be wrong.
        val chosen = copyOf(made.filterKeys { !it.endsWith("level0") })
        CopyCheck.allowAnyway(chosen, pin, "")
        assertTrue(CopyCheck.knownWrong(chosen, pin))
        // A copy that passed never is, and a pass removes an earlier failed note.
        val fixed = copyOf(made.filterKeys { !it.endsWith("level0") })
        assertFalse(check(fixed, pin).matches)
        copyOf(made, into = fixed)
        assertTrue(check(fixed, pin).matches)
        assertFalse(File(fixed, CopyCheck.FAILED).exists())
        assertFalse(CopyCheck.knownWrong(fixed, pin))
        // A folder without the game's marker is not a copy at all.
        assertFalse(CopyCheck.knownWrong(folder(), pin))
        assertEquals(listOf(older, failed, chosen),
            CopyCheck.wrongCopies(listOf(unchecked, same, older, failed, chosen, fixed), pin))
    }

    // ---- a record that cannot be written ----

    @Test
    fun aCopyThatPassesStaysPassedWhenItsRecordCannotBeWritten() {
        val pin = pin()
        val copy = copyOf()
        // A folder in the way of the record's temporary file: the copy's folder does not take the record.
        assertTrue(File(copy, CopyCheck.RECORD + ".new").mkdirs())
        val result = check(copy, pin)
        assertTrue(result.matches)
        assertTrue(result.recordError.isNotEmpty())
        assertFalse(CopyCheck.recorded(copy, pin))
        // With the app's own spare place, the record goes there and is taken.
        CopyCheck.spareRecords = File(folder(), "copy-checks")
        val again = check(copy, pin)
        assertTrue(again.matches)
        assertEquals("", again.recordError)
        assertFalse(File(copy, CopyCheck.RECORD).exists())
        assertTrue(CopyCheck.recorded(copy, pin))
        assertTrue(CopyCheck.verify(copy, pin, null).fromRecord)
        // A check that fails deletes the spare record as well.
        File(copy, "$app/Resources/Data/level0").writeBytes(byteArrayOf(1))
        assertFalse(check(copy, pin).matches)
        assertFalse(CopyCheck.recorded(copy, pin))
        assertTrue(CopyCheck.spareRecords!!.listFiles().orEmpty().isEmpty())
    }

    // ---- after a download that does not match ----

    @Test
    fun aDownloadThatDoesNotMatchDeletesWhatDiffersSoRetryFetchesIt() {
        val pin = pin()
        val ggm = "$app/Resources/Data/globalgamemanagers"
        val copy = copyOf(made + (ggm to ByteArray(3 shl 20) { 1.toByte() }))
        val result = check(copy, pin)
        assertEquals(listOf(ggm), result.differ)
        assertEquals(1, CopyCheck.deleteDiffering(copy, result))
        assertFalse(File(copy, ggm).exists())
        val text = CopyCheck.afterDownload(result, pin, 1)
        assertTrue(text, text.startsWith("The download finished, but its files do not match version 9.9.9: "))
        assertTrue(text, text.endsWith(" The files that differ were deleted; Retry downloads them again."))
        // Files that could not be deleted are not promised again.
        val kept = CopyCheck.afterDownload(result, pin, 0)
        assertFalse(kept, kept.contains("Retry downloads"))
        assertTrue(kept, kept.endsWith(" Some files that differ could not be deleted, so Retry keeps them. Share the log."))
        // Missing files: Steam's list for the pinned version did not have them, so Retry cannot either.
        val missing = check(copyOf(made.filterKeys { !it.endsWith("level0") }), pin)
        val told = CopyCheck.afterDownload(missing, pin, 0)
        assertFalse(told, told.contains("Retry downloads"))
        assertTrue(told, told.endsWith(" Steam's list for this version does not have the missing files, so Retry cannot fetch them. Share the log."))
    }

    // ---- the stage plan ----

    @Test
    fun writingTheRecordDoesNotMakeTheNextRunRunAStageAgain() {
        val stages = StageDef.forTarget(StageDef.parse(File("src/main/assets/pipeline.json").readText()), "android")
        val pin = pin()
        val copy = copyOf()
        val identity = CopyCheck.identity(copy)
        fun inputs(status: String) = mapOf(
            "game" to StageInputs.game("local", pin, copy, status, null), "patch" to "inside the app 0.2.1",
            "tools" to "tools abc | app 0.2.1 (21)", "abi" to "arm64-v8a", "options" to "target android", "device" to "phone")
        // The plan of a run: the copy is not checked yet, so the source stage runs (an earlier
        // run's record of it was made for an unchecked copy of another version, or not at all).
        val planned = StagePlan.fingerprints(stages, inputs(CopyCheck.status(copy, pin, true)))
        assertEquals(CopyCheck.UNCHECKED, CopyCheck.status(copy, pin, true))
        // The source stage checks the copy and writes the record; the files of the check do not
        // change which copy this is.
        assertTrue(check(copy, pin).matches)
        assertEquals(identity, CopyCheck.identity(copy))
        CopyCheck.allowAnyway(copy, pin, "")
        assertEquals(identity, CopyCheck.identity(copy))
        File(copy, CopyCheck.ANYWAY).delete()
        // Each stage that ends well records the fingerprint of the inputs as they are then (Pipeline.runStage).
        val recorded = StagePlan.fingerprints(stages, inputs(CopyCheck.status(copy, pin, true)))
        assertNotEquals(planned["source"], recorded["source"])
        // The next run (an Update) finds every stage that outlives a run unchanged, and a second
        // check that writes the record again changes nothing either.
        val durable = listOf("source", "tools", "unity", "calibrate")
        val next = StagePlan.fingerprints(stages, inputs(CopyCheck.status(copy, pin, true)))
        assertEquals(durable, StagePlan.skippable(stages, next, recorded) { true }.toList())
        assertTrue(check(copy, pin).matches)
        assertEquals(next, StagePlan.fingerprints(stages, inputs(CopyCheck.status(copy, pin, true))))
        // Another copy on the device, or another pin, is a change.
        assertNotEquals(StageInputs.game("local", pin, copy, CopyCheck.CHECKED, null),
            StageInputs.game("local", pin(manifest = "515151"), copy, CopyCheck.CHECKED, null))
        val newer = copyOf()
        assertNotEquals(StageInputs.game("local", pin, copy, CopyCheck.CHECKED, null),
            StageInputs.game("local", pin, newer, CopyCheck.CHECKED, null))
        File(copy, CopyCheck.MARKER).setLastModified(1_650_000_000_000L)
        assertNotEquals(identity, CopyCheck.identity(copy))
    }

    // ---- the copy's version ----

    @Test
    fun theVersionIsTheAssemblysConstantElseThePlist() {
        val copy = copyOf()
        assertEquals("9.9.1", GameVersion.of(copy))                      // a made-up assembly: the plist
        File(copy, "$app/Resources/Data/Managed/Assembly-CSharp.dll").writeBytes(assembly("2.5.0"))
        assertEquals("2.5.0", GameVersion.of(copy))
        File(copy, "$app/Resources/Data/Managed/Assembly-CSharp.dll").writeBytes(assembly("2.5.0", field = "other"))
        assertEquals("9.9.1", GameVersion.of(copy))
        File(copy, "$app/Info.plist").writeBytes(byteArrayOf(0x62, 0x70, 0x6c, 0x69, 0x73, 0x74))   // a binary plist: unknown
        assertNull(GameVersion.of(copy))
        assertNull(GameVersion.of(folder()))
    }

    @Test
    fun otherFilesAreRefusedNotMisread() {
        for (data in listOf(ByteArray(0), "MZ".toByteArray(), "MZ".toByteArray() + ByteArray(300), "not an assembly at all".repeat(40).toByteArray(),
            assembly("2.5.0").copyOf(700))) {
            try {
                GameVersion.constantString(data, "BuildInfo", "version")
                throw AssertionError("read a constant from ${data.size} bytes that are no assembly")
            } catch (expected: GameVersion.NotAnAssembly) {
            }
        }
        assertEquals("2.5.0", GameVersion.constantString(assembly("2.5.0"), "BuildInfo", "version"))
        assertNull(GameVersion.constantString(assembly("2.5.0"), "BuildInfo", "nothing"))
        assertNull(GameVersion.constantString(assembly("2.5.0"), "Nothing", "version"))
    }

    /**
     * The smallest .NET assembly the reader accepts, made here: one section, the CLI header, and
     * the metadata with the tables Module, TypeDef (<Module>, [type]), Field ([field]) and one
     * string Constant. The same bytes read the same with k2c/gameversion.py.
     */
    private fun assembly(version: String, type: String = "BuildInfo", field: String = "version"): ByteArray {
        fun le(size: Int) = ByteBuffer.allocate(size).order(ByteOrder.LITTLE_ENDIAN)
        fun pad(data: ByteArray) = data + ByteArray((4 - data.size % 4) % 4)
        val zero = byteArrayOf(0)
        val strings = pad(zero + "<Module>".toByteArray() + zero + type.toByteArray() + zero + field.toByteArray() + zero)
        val sModule = 1
        val sType = 1 + 9
        val sField = sType + type.length + 1
        val value = version.toByteArray(Charsets.UTF_16LE)
        val blob = pad(byteArrayOf(0, value.size.toByte()) + value)
        val rows = sortedMapOf(0 to 1, 2 to 2, 4 to 1, 11 to 1)
        val valid = rows.keys.fold(0L) { bits, table -> bits or (1L shl table) }
        val head = le(24 + 4 * rows.size).putInt(0).put(2).put(0).put(0).put(1).putLong(valid).putLong(valid)
        for (count in rows.values) head.putInt(count)
        val body = le(10 + 14 * 2 + 6 + 6)
            .putShort(0).putShort(sModule.toShort()).putShort(0).putShort(0).putShort(0)                                // Module
            .putInt(0).putShort(sModule.toShort()).putShort(0).putShort(0).putShort(1).putShort(1)                      // TypeDef <Module>
            .putInt(0).putShort(sType.toShort()).putShort(0).putShort(0).putShort(1).putShort(1)                        // TypeDef [type]
            .putShort(0).putShort(sField.toShort()).putShort(0)                                                           // Field
            .putShort(0x0E).putShort((1 shl 2).toShort()).putShort(1)                                                     // Constant
        val tables = pad(head.array() + body.array())
        val names = listOf("#~", "#Strings", "#Blob").map { pad(it.toByteArray() + zero) }
        val ver = "v4.0.30319".toByteArray() + ByteArray(2)
        val rootHead = le(16 + ver.size + 4).putInt(0x424A5342).putShort(1).putShort(1).putInt(0).putInt(ver.size).put(ver)
            .putShort(0).putShort(3).array()
        var offset = rootHead.size + names.sumOf { 8 + it.size }
        var streams = ByteArray(0)
        for ((name, data) in names.zip(listOf(tables, strings, blob))) {
            streams += le(8).putInt(offset).putInt(data.size).array() + name
            offset += data.size
        }
        val meta = rootHead + streams + tables + strings + blob
        val cli = le(72).putInt(72).putShort(2).putShort(5).putInt(0x2000 + 72).putInt(meta.size).array()
        val section = cli + meta
        val pe = 0x80
        val dos = le(pe).put(0, 'M'.code.toByte()).put(1, 'Z'.code.toByte()).putInt(0x3C, pe).array()
        val coff = "PE".toByteArray() + ByteArray(2) + le(20).putShort(0x14C).putShort(1).putInt(0).putInt(0).putInt(0)
            .putShort(224).putShort(0x2102).array()
        val optional = le(224).putShort(0, 0x10B).putInt(96 + 8 * 14, 0x2000).putInt(96 + 8 * 14 + 4, 72).array()
        val table = ".text".toByteArray() + ByteArray(3) + le(32).putInt(section.size).putInt(0x2000).putInt(section.size)
            .putInt(0x200).array()
        val headers = dos + coff + optional + table
        return headers + ByteArray(0x200 - headers.size) + section
    }
}
