// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher


/**
 * What the app keeps that a player may delete to free space, and what deleting each one costs.
 * Pure: the sizes come in, the items and their words go out (the tests run it on the PC).
 */
object Storage {
    /** One thing on the phone: [id] ("game", "game_other", "apk", "bundle", "work", "tools", "unity"), its size, where it is, what deleting costs. */
    data class Item(val id: String, val title: String, val where: String, val bytes: Long, val warning: String)

    /** What is on the phone, as Engine.storage reads it. */
    data class Found(
        val game: Long = 0,
        /** Other game copies than the one a build uses (an earlier version in another place); 0 unless that copy is known. */
        val otherGame: Long = 0,
        /** Where the game files are: the copy a build uses when that is known (it passed the check, or the player chose it), the one folder that holds files, [SEVERAL], or "" (then [gameFolder]). */
        val gameWhere: String = "",
        /** The game copy came from Steam (else the player brought it). */
        val gameFromSteam: Boolean = true,
        val apk: Long = 0,
        /** The APK's name in the public folder, or "" when it is in the app's own storage. */
        val apkName: String = "",
        val bundle: Long = 0,
        val bundleShared: Boolean = false,
        val tools: Long = 0,
        val unity: Long = 0,
        /** The work folder of a build that stopped (kept so that Try again goes on), or 0. */
        val work: Long = 0,
        /** The public folder as a file manager shows it ("Download/K2C_Patcher"), or "" when it is not used. */
        val folder: String = "",
        /** The game folder's name in it ("game"). */
        val gameFolder: String = "",
    )

    const val PRIVATE = "In the app's own storage"
    /** Where the game files are while it is not known which copy a build uses and more than one folder holds files. */
    const val SEVERAL = "In more than one folder of this app"

    /** "2.9 GB", "148 MB", "640 KB": the screens' one size format ([Sizes.bytes]). */
    fun size(bytes: Long): String = Sizes.bytes(bytes)

    /** The items worth listing (there and not empty): the big public ones first. */
    fun items(found: Found): List<Item> {
        val inFolder = { name: String -> if (found.folder.isEmpty() || name.isEmpty()) PRIVATE else "${found.folder}/$name" }
        val out = ArrayList<Item>()
        if (found.game > 0) {
            out.add(Item("game", "Game files", found.gameWhere.ifEmpty { inFolder(found.gameFolder) }, found.game,
                "Delete to free ${size(found.game)}. To build again, for a new patch or a new DLC, you will have to " +
                    (if (found.gameFromSteam) "download them again." else "bring your copy again.")))
        }
        if (found.otherGame > 0) {
            out.add(Item("game_other", "Other game copies", "In other folders of this app", found.otherGame,
                "Delete to free ${size(found.otherGame)}. A build does not use them: it uses the game files above."))
        }
        if (found.apk > 0) {
            out.add(Item("apk", "Built game (APK)", inFolder(found.apkName), found.apk,
                "Delete to free ${size(found.apk)}. The installed game keeps working. To install it again or on " +
                    "another phone, you will have to build it again."))
        }
        if (found.bundle > 0) {
            out.add(Item("bundle", "Browser file", inFolder(if (found.bundleShared) "game.k2cweb" else ""), found.bundle,
                "Delete to free ${size(found.bundle)}. To play in a browser again, you will have to build it again."))
        }
        if (found.work > 0) {
            out.add(Item("work", "Stopped build", PRIVATE, found.work,
                "Delete to free ${size(found.work)}. The stopped build cannot go on then: the next build starts from the beginning."))
        }
        if (found.tools > 0) {
            out.add(Item("tools", "Build tools", PRIVATE, found.tools,
                "Delete to free ${size(found.tools)}. The next build unpacks them again from this app, which takes a few minutes."))
        }
        if (found.unity > 0) {
            out.add(Item("unity", "Unity's parts", PRIVATE, found.unity,
                "Delete to free ${size(found.unity)}. The next build downloads them again from Unity."))
        }
        return out
    }

    /** "These files take 5.9 GB." for the Result screen; null when there is little to free. */
    fun total(found: Found): String? {
        val bytes = items(found).sumOf { it.bytes }
        return if (bytes < 500L shl 20) null else "These files take ${size(bytes)}."
    }

    /** The line of the storage section that says where the big files are. */
    fun where(found: Found): String =
        if (found.folder.isEmpty()) "The files are in the app's own storage."
        else "The game files and the built game are in ${found.folder}, where a file manager shows them."
}
