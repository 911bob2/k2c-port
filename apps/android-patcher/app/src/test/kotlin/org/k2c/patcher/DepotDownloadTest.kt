// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

/**
 * The download's bookkeeping when a copy of one game version is updated to another (made-up
 * files): the record of complete files does not carry a file across manifests, and what the new
 * manifests do not list is deleted, never the app's own files.
 */
class DepotDownloadTest {
    private val folders = ArrayList<File>()

    @After
    fun cleanUp() {
        for (folder in folders) folder.deleteRecursively()
    }

    private fun folder(): File = Files.createTempDirectory("k2c-depot").toFile().also { folders.add(it) }

    private val quiet = object : DepotDownload.Listener {
        override fun progress(doneBytes: Long, totalBytes: Long, doneFiles: Int, totalFiles: Int, name: String) {}
        override fun cancelled() = false
    }

    /** A manifest of whole-file chunks over [files], and a source that serves them and counts what it served. */
    private class Version(val files: Map<String, ByteArray>, dirs: List<String> = emptyList()) {
        val fetched = ArrayList<String>()
        val manifest: List<DepotDownload.Entry> = dirs.map {
            DepotDownload.Entry(it, DepotDownload.Entry.DIRECTORY, 0, null, false, null, ArrayList())
        } + files.map { (path, data) ->
            val chunks = if (data.isEmpty()) ArrayList() else arrayListOf(DepotDownload.Chunk(DepotDownload.sha1(data), 0, data.size, path))
            DepotDownload.Entry(path, DepotDownload.Entry.FILE, data.size.toLong(), DepotDownload.sha1(data), false, null, chunks)
        }
        val source = DepotDownload.ChunkSource { entry, _ -> fetched.add(entry.path); files.getValue(entry.path) }
    }

    private fun run(root: File, version: Version) = DepotDownload(root, version.source, quiet).run(version.manifest, -1)

    private val data = "KingdomTwoCrowns.app/Contents/Resources/Data"

    @Test
    fun aFileRecordedForOneManifestIsNotCompleteForAnotherOfTheSameSize() {
        val root = folder()
        val old = Version(mapOf("$data/level0" to "old level, version one".toByteArray(), "$data/same" to "unchanged".toByteArray()))
        run(root, old)
        val level = File(root, "$data/level0")
        val time = level.lastModified()
        // The new version's file has the same size; the record of the old run has the same size and time.
        val new = Version(mapOf("$data/level0" to "new level, version two".toByteArray(), "$data/same" to "unchanged".toByteArray()))
        assertEquals(level.length(), new.files.getValue("$data/level0").size.toLong())
        assertEquals(time, level.lastModified())
        val result = run(root, new)
        assertEquals(listOf("$data/level0"), new.fetched)
        assertEquals("new level, version two", level.readText())
        assertEquals(1, result.filesAlreadyComplete)
        // And the record now holds the new SHA-1: a third run of the new version fetches nothing.
        val again = Version(new.files)
        run(root, again)
        assertEquals(emptyList<String>(), again.fetched)
    }

    @Test
    fun aRecordOfTheOldFormHasNoSha1AndIsNotTrusted() {
        val root = folder()
        val wanted = "the right content".toByteArray()
        val file = File(root, "$data/level0")
        file.parentFile.mkdirs()
        file.writeText("the wrong content")          // same size as the right one
        assertEquals(wanted.size.toLong(), file.length())
        File(root, DepotDownload.RECORD).writeText("${file.length()} ${file.lastModified()} $data/level0\n")
        val version = Version(mapOf("$data/level0" to wanted))
        run(root, version)
        assertEquals(listOf("$data/level0"), version.fetched)
        assertEquals("the right content", file.readText())
        assertTrue(File(root, DepotDownload.RECORD).readText().startsWith(DepotDownload.RECORD_HEADER + "\n"))
    }

    @Test
    fun filesTheManifestsDoNotListAreDeletedAndTheAppsOwnFilesStay() {
        val root = folder()
        val old = Version(mapOf("$data/level0" to "a".toByteArray(), "$data/old-only.assets" to "gone in the new version".toByteArray(),
            "$data/OldFolder/inside" to "x".toByteArray()))
        run(root, old)
        File(root, "$data/old-only.assets.k2c-part").writeText("half")
        File(root, "stray.txt").writeText("beside the game")
        File(root, ".k2c-checked.json").writeText("{}")
        File(root, ".k2c-use-anyway.json").writeText("{}")
        val outside = folder()
        File(outside, "keep.txt").writeText("not the depot's")
        val main = Version(mapOf("$data/level0" to "b".toByteArray(), "$data/Managed/Assembly-CSharp.dll" to "code".toByteArray()),
            dirs = listOf("$data/EmptyButListed"))
        val dlc = Version(mapOf("$data/dlc1708680/part0.assets" to "dlc".toByteArray()))
        run(root, main)
        run(root, dlc)
        val pruned = DepotDownload.prune(root, listOf(main.manifest, dlc.manifest))
        assertEquals(4, pruned.files)
        for (gone in listOf("$data/old-only.assets", "$data/old-only.assets.k2c-part", "$data/OldFolder", "stray.txt")) {
            assertFalse(gone, File(root, gone).exists())
        }
        for (kept in listOf("$data/level0", "$data/Managed/Assembly-CSharp.dll", "$data/dlc1708680/part0.assets",
                "$data/EmptyButListed", DepotDownload.RECORD, ".k2c-checked.json", ".k2c-use-anyway.json")) {
            assertTrue(kept, File(root, kept).exists())
        }
        assertTrue(File(outside, "keep.txt").isFile)
    }

    @Test
    fun theSignInsDownloadPrunesOnlyWhenAsked() {
        val root = folder()
        File(root, "KingdomTwoCrowns.app/Contents/Resources/Data/from-an-old-version").apply { parentFile.mkdirs(); writeText("old") }
        val steam = FakeSteamBackend()
        steam.files = 3
        steam.fileBytes = 5000
        val vault = object : SteamSignIn.Vault {
            var kept: Array<String>? = null
            override fun store(account: String, token: String) { kept = arrayOf(account, token) }
            override fun load(): Array<String>? = kept
            override fun clear() { kept = null }
        }
        val signIn = SteamSignIn(steam, vault, Redactor { })
        signIn.signIn("plain_made_up_player", "made-up".toCharArray(), "")
        signIn.download(root, -1, quiet)
        assertTrue("without prune nothing is deleted", File(root, "$data/from-an-old-version").isFile)
        signIn.prune = true
        val done = signIn.download(root, -1, quiet)
        assertFalse(File(root, "$data/from-an-old-version").exists())
        assertEquals(1, done.pruned.files)
        assertTrue(File(root, SteamSignIn.MARKER).isFile)
        assertTrue("the owned DLC's files are listed by its own manifest", File(root, "$data/dlc1708680").isDirectory)
        assertTrue("the DLC's file itself stays", File(root, "$data/dlc1708680/part0.assets").isFile)
        assertTrue(File(root, "$data/dlc1708680/part1.assets").isFile)
    }

    @Test
    fun aNameWhoseCaseDiffersFromTheManifestsIsTheSameFileAndStays() {
        // The manifests come from a Mac depot, whose file system ignores case: a folder written as
        // "StreamingAssets" by one version and listed as "streamingassets" by another is the same.
        val root = folder()
        File(root, "$data/StreamingAssets/y.bundle").apply { parentFile.mkdirs(); writeText("kept") }
        File(root, "$data/StreamingAssets/old.bundle").writeText("gone")
        val listed = Version(mapOf("$data/streamingassets/Y.bundle" to "kept".toByteArray()))
        val pruned = DepotDownload.prune(root, listOf(listed.manifest))
        assertTrue(File(root, "$data/StreamingAssets/y.bundle").isFile)
        assertFalse(File(root, "$data/StreamingAssets/old.bundle").exists())
        assertEquals(1, pruned.files)
        assertEquals(listOf("$data/StreamingAssets/old.bundle"), pruned.names)
    }

    @Test
    fun aLinkInTheFolderIsDeletedAsALinkAndNeverFollowed() {
        val root = folder()
        val outside = folder()
        File(outside, "inside/keep.txt").apply { parentFile.mkdirs(); writeText("not the depot's") }
        File(root, data).mkdirs()
        val link = File(root, "$data/Linked").toPath()
        val listedLink = File(root, "$data/ListedLink").toPath()
        try {
            Files.createSymbolicLink(link, File(outside, "inside").toPath())
            Files.createSymbolicLink(listedLink, File(outside, "inside").toPath())
        } catch (refused: Exception) {
            // Windows lets only some accounts make links; the rule is then left to the device.
            org.junit.Assume.assumeNoException(refused)
        }
        // Even a link the manifest lists by name is not entered: what it points to is not the depot's.
        val listed = Version(mapOf("$data/level0" to "a".toByteArray(), "$data/ListedLink/keep.txt" to "x".toByteArray()))
        File(root, "$data/level0").writeText("a")
        val pruned = DepotDownload.prune(root, listOf(listed.manifest))
        assertFalse(Files.exists(link, java.nio.file.LinkOption.NOFOLLOW_LINKS))
        assertTrue(File(outside, "inside/keep.txt").isFile)
        assertEquals(0L, pruned.bytes)
        assertTrue(File(root, "$data/level0").isFile)
    }
}
