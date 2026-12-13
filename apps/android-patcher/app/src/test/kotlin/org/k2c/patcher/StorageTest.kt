// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.File
import java.nio.file.Files

/** The storage screen's items and words, the public folder's names, and moving files there. */
class StorageTest {
    private val gb = 1L shl 30
    private val mb = 1L shl 20

    @Test
    fun sizesReadAsAPlayerSaysThem() {
        assertEquals("2.9 GB", Storage.size((2.9 * gb).toLong()))
        assertEquals("148 MB", Storage.size(148 * mb))
        assertEquals("1 KB", Storage.size(10))
    }

    @Test
    fun eachItemSaysWhereItIsAndWhatDeletingCosts() {
        val found = Storage.Found(game = (2.9 * gb).toLong(), apk = 3 * gb, apkName = "k2c-port-2.4.7-0.1.0.apk", tools = 900 * mb,
            unity = 148 * mb, folder = "Download/K2C_Patcher", gameFolder = "game")
        val items = Storage.items(found)
        assertEquals(listOf("game", "apk", "tools", "unity"), items.map { it.id })
        assertEquals("Download/K2C_Patcher/game", items[0].where)
        assertEquals("Delete to free 2.9 GB. To build again, for a new patch or a new DLC, you will have to download them again.",
            items[0].warning)
        assertEquals("Download/K2C_Patcher/k2c-port-2.4.7-0.1.0.apk", items[1].where)
        assertEquals("Delete to free 3.0 GB. The installed game keeps working. To install it again or on another phone, " +
            "you will have to build it again.", items[1].warning)
        assertEquals(Storage.PRIVATE, items[2].where)
        assertEquals("Delete to free 148 MB. The next build downloads them again from Unity.", items[3].warning)
    }

    @Test
    fun otherCopiesAndTheCopysFolderShowOnlyWhenTheCopyInUseIsKnown() {
        // Engine.storage: before the check all copies count as the game files, none as other, and no single folder is named.
        val unknown = Storage.items(Storage.Found(game = 5 * gb, gameWhere = Storage.SEVERAL, folder = "Download/K2C_Patcher",
            gameFolder = "game"))
        assertEquals(listOf("game"), unknown.map { it.id })
        assertEquals(Storage.SEVERAL, unknown[0].where)
        // Once the copy in use passed the check: its own folder, and the old copy elsewhere as other copies.
        val known = Storage.items(Storage.Found(game = 3 * gb, otherGame = 2 * gb, gameWhere = Storage.PRIVATE,
            folder = "Download/K2C_Patcher", gameFolder = "game"))
        assertEquals(listOf("game", "game_other"), known.map { it.id })
        assertEquals(Storage.PRIVATE, known[0].where)
    }

    @Test
    fun aCopyThePlayerBroughtIsBroughtAgainAndPrivateFilesSaySo() {
        val items = Storage.items(Storage.Found(game = gb, gameFromSteam = false, bundle = 50 * mb, work = 2 * gb))
        assertEquals(listOf("game", "bundle", "work"), items.map { it.id })
        assertTrue(items[0].warning.endsWith("bring your copy again."))
        assertTrue(items.all { it.where == Storage.PRIVATE })
        assertEquals("Delete to free 2.0 GB. The stopped build cannot go on then: the next build starts from the beginning.",
            items[2].warning)
        assertEquals("The files are in the app's own storage.", Storage.where(Storage.Found()))
    }

    @Test
    fun theResultSaysTheTotalOnlyWhenItIsWorthFreeing() {
        assertEquals("These files take 5.9 GB.", Storage.total(Storage.Found(game = (2.9 * gb).toLong(), apk = 3 * gb)))
        assertNull(Storage.total(Storage.Found(unity = 148 * mb)))
        assertTrue(Storage.items(Storage.Found()).isEmpty())
    }

    @Test
    fun aBuiltApkIsNamedByItsVersion() {
        assertEquals("k2c-port-2.4.7-0.1.0.apk", Shared.apkName("2.4.7-0.1.0"))
        assertEquals("k2c-port-build.apk", Shared.apkName(""))
        assertEquals("k2c-port-2.4.7.apk", Shared.apkName("2.4.7/../"))
    }

    @Test
    fun aMoveCutShortGoesOnWhereItStopped() {
        val root = Files.createTempDirectory("k2c-move").toFile()
        try {
            val from = File(root, "private/depot")
            val to = File(root, "public/game")
            File(from, "KingdomTwoCrowns.app/Contents").mkdirs()
            File(from, "KingdomTwoCrowns.app/Contents/a.assets").writeBytes(ByteArray(3 * 1024 * 1024) { it.toByte() })
            File(from, "KingdomTwoCrowns.app/Contents/b.txt").writeText("b")
            // The first attempt got b.txt over and was cut off in a.assets.
            File(to, "KingdomTwoCrowns.app/Contents").mkdirs()
            File(to, "KingdomTwoCrowns.app/Contents/b.txt").writeText("b")
            File(from, "KingdomTwoCrowns.app/Contents/b.txt").delete()
            File(to, "KingdomTwoCrowns.app/Contents/a.assets" + Shared.PARTIAL).writeBytes(ByteArray(1000))
            val seen = ArrayList<Long>()
            Shared.move(from, to) { done, _ -> seen.add(done) }
            assertFalse(from.exists())
            assertEquals(3L * 1024 * 1024, File(to, "KingdomTwoCrowns.app/Contents/a.assets").length())
            assertEquals(5, File(to, "KingdomTwoCrowns.app/Contents/a.assets").readBytes()[5].toInt())
            assertEquals("b", File(to, "KingdomTwoCrowns.app/Contents/b.txt").readText())
            assertFalse(File(to, "KingdomTwoCrowns.app/Contents/a.assets" + Shared.PARTIAL).exists())
            assertEquals(3L * 1024 * 1024, seen.last())
            assertEquals(3L * 1024 * 1024 + 1, Shared.size(to))
        } finally {
            root.deleteRecursively()
        }
    }

    @Test
    fun aMoveToAFreeNameIsOneRename() {
        val root = Files.createTempDirectory("k2c-move").toFile()
        try {
            val from = File(root, "out/k2c-port.apk").apply { parentFile!!.mkdirs(); writeText("apk") }
            val to = File(root, "Download/K2C_Patcher/k2c-port-2.4.7-0.1.0.apk")
            Shared.move(from, to, null)
            assertFalse(from.exists())
            assertEquals("apk", to.readText())
        } finally {
            root.deleteRecursively()
        }
    }
}
