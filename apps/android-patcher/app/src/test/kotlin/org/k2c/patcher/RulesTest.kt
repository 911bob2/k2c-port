// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test
import java.io.ByteArrayInputStream
import java.io.File
import java.io.IOException
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL

/** The rules of the screens that need no device: versions, the server's address, the game copy's names. */
class RulesTest {
    @Test
    fun versionsAreComparedByTheirNumbers() {
        assertEquals(listOf(0, 1, 2), Versions.parse("v0.1.2"))
        assertEquals(listOf(0, 1), Versions.parse("0.1"))
        assertNull(Versions.parse(""))
        assertNull(Versions.parse("1.x"))
        assertNull(Versions.parse("1..2"))
        assertTrue(Versions.isNewer("0.1.1", "0.1.0"))
        assertTrue(Versions.isNewer("0.10.0", "0.9.9"))
        assertFalse(Versions.isNewer("0.1.0", "0.1.0"))
        assertFalse("a missing part is 0", Versions.isNewer("0.1", "0.1.0"))
        assertFalse(Versions.isNewer("0.1.0", "0.1.1"))
    }

    @Test
    fun aBuildWithASuffixIsOlderThanItsRelease() {
        assertTrue(Versions.isNewer("0.1.1", "0.1.1-dev"))
        assertFalse(Versions.isNewer("0.1.0", "0.1.1-dev"))
    }

    @Test
    fun whatDoesNotParseIsNeverNewer() {
        assertFalse(Versions.isNewer("junk", "0.1.0"))
        assertFalse(Versions.isNewer("0.2.0", null))
        assertFalse(Versions.isNewer(null, "0.1.0"))
        assertFalse(Versions.isNewer("0.2.0-rc1", "0.1.0"))
    }

    @Test
    fun aBareHostIsASecureAddress() {
        assertEquals("wss://k2c.911bob.dev", ServerCheck.relayAddress(" k2c.911bob.dev/ "))
        assertEquals("https://k2c.911bob.dev", ServerCheck.httpAddress("k2c.911bob.dev"))
        assertEquals("ws://10.0.2.2:8080", ServerCheck.relayAddress("http://10.0.2.2:8080/"))
        assertEquals("http://10.0.2.2:8080", ServerCheck.httpAddress("ws://10.0.2.2:8080"))
        assertEquals("https://example.org", ServerCheck.httpAddress("wss://example.org/relay"))
        assertEquals("wss://example.org", ServerCheck.relayAddress("https://example.org"))
    }

    @Test
    fun whatCannotBeAnAddressIsNotAsked() {
        assertTrue(ServerCheck.plausible("example.org:8443"))
        assertFalse(ServerCheck.plausible(""))
        assertFalse(ServerCheck.plausible("exa mple.org"))
        assertFalse(ServerCheck.plausible(".example.org"))
        var asked = 0
        val answer = ServerCheck.check("not an address") { asked++; throw IOException() }
        assertFalse(answer.reachable)
        assertEquals(0, asked)
    }

    private class Canned(url: String, val status: Int, val body: String) : HttpURLConnection(URL(url)) {
        override fun connect() {}
        override fun disconnect() {}
        override fun usingProxy() = false
        override fun getResponseCode() = status
        override fun getInputStream(): InputStream = ByteArrayInputStream(body.toByteArray())
    }

    private val health = "{\"status\":\"ok\",\"service\":\"k2c-relay\",\"version\":\"1.4.0\",\"protocol\":1,\"open\":true," +
        "\"uptime_s\":5,\"rooms\":0,\"peers\":0}"
    private val key = "k".repeat(16)

    @Test
    fun theCheckAsksTheServersHealthAddress() {
        var asked = ""
        val good = ServerCheck.check("example.org") { asked = it; Canned(it, 200, health) }
        assertEquals("https://example.org/healthz", asked)
        assertTrue(good.reachable)
        assertEquals("Reachable, version 1.4.0.", good.message)
        val other = ServerCheck.check("example.org") { Canned(it, 200, "fine") }
        assertFalse(other.reachable)
        assertEquals("This address answers, but it is not a K2C Port server.", other.message)
        assertFalse(ServerCheck.check("example.org") { Canned(it, 404, "") }.reachable)
        val silent = ServerCheck.check("example.org") { throw IOException("no route") }
        assertFalse(silent.reachable)
        assertEquals("No answer from this address.", silent.message)
    }

    @Test
    fun aClosedServersKeyIsTakenOutOfTheAddress() {
        assertEquals(key, ServerCheck.key("$key@relay.example.org"))
        assertEquals("wss://relay.example.org", ServerCheck.relayAddress("$key@relay.example.org"))
        assertEquals("https://relay.example.org", ServerCheck.httpAddress("$key@relay.example.org"))
        assertEquals("wss://relay.example.org:8443/v1/ws", ServerCheck.relayAddress("wss://$key@relay.example.org:8443/v1/ws/"))
        assertEquals("http://10.0.2.2:8080", ServerCheck.httpAddress("ws://$key@10.0.2.2:8080"))
        assertNull(ServerCheck.key("relay.example.org"))
        assertTrue(ServerCheck.plausible("$key@relay.example.org"))
        assertFalse(ServerCheck.plausible("short@relay.example.org"))
        assertFalse(ServerCheck.plausible("@relay.example.org"))
        assertFalse(ServerCheck.plausible("kkkkkkkkkkkkkkk:k@relay.example.org"))
        assertFalse(ServerCheck.plausible("k".repeat(129) + "@relay.example.org"))
        assertFalse(ServerCheck.plausible("$key@"))
    }

    @Test
    fun theHealthAnswerSaysOpenClosedOrAnotherProtocol() {
        var asked = ""
        val closed = health.replace("\"open\":true", "\"open\":false")
        val noKey = ServerCheck.check("relay.example.org") { Canned(it, 200, closed) }
        assertTrue(noKey.reachable)
        assertTrue(noKey.needsKey)
        assertEquals("Reachable, version 1.4.0. This server needs a key: type it in front of the address, KEY@host.", noKey.message)
        val withKey = ServerCheck.check("$key@relay.example.org") { asked = it; Canned(it, 200, closed) }
        assertEquals("https://relay.example.org/healthz", asked)            // the key is never sent
        assertTrue(withKey.reachable)
        assertFalse(withKey.needsKey)
        assertTrue(withKey.message.startsWith("Reachable, version 1.4.0. A closed server: the key is not built into the game"))
        val newer = ServerCheck.check("relay.example.org") { Canned(it, 200, health.replace("\"protocol\":1", "\"protocol\":2")) }
        assertFalse(newer.reachable)
        assertEquals("This server speaks relay protocol 2; this patcher builds games for protocol 1.", newer.message)
        val older = ServerCheck.check("relay.example.org") { Canned(it, 200, "{\"status\":\"ok\",\"version\":\"0.9\"}") }
        assertFalse(older.reachable)
        assertEquals("This address answers as an older K2C Port server; its owner needs to update it.", older.message)
        assertEquals("No answer from this address (HTTP 503).",
            ServerCheck.check("relay.example.org") { Canned(it, 503, "{\"status\":\"shutting_down\"}") }.message)
    }

    @Test
    fun aGameCopyIsFoundWhereverItsFolderIs() {
        val inside = "KingdomTwoCrowns.app/Contents/Resources/Data/Managed/Assembly-CSharp.dll"
        assertEquals(inside, DepotImport.depotPath("depot_701162/$inside"))
        assertEquals(inside, DepotImport.depotPath("steamapps\\content\\app_701160\\depot_701162\\" + inside.replace('/', '\\')))
        assertEquals(inside, DepotImport.depotPath(inside))
        assertNull(DepotImport.depotPath("somewhere/else.txt"))
        assertNull(DepotImport.depotPath("KingdomTwoCrowns.app/Contents/"))
        assertNull(DepotImport.depotPath("KingdomTwoCrowns.app/../../etc/passwd"))
    }

    @Test
    fun theExpectedFilesAreNamesSizesAndSums() {
        val list = DepotImport.parse("""{"version":1,"manifest":"42","game_version":"2.5.0","bytes":7,
            "files":[{"path":"KingdomTwoCrowns.app/Contents/Info.plist","size":7,"sha256":"ab"}]}""")
        assertEquals("2.5.0", list.gameVersion)
        assertEquals("42", list.manifest)
        assertEquals(7L, list.bytes)
        assertEquals(7L to "ab", list.files["KingdomTwoCrowns.app/Contents/Info.plist"])
    }

    @Test
    fun theReleaseFileOffersAPatchPerGameVersion() {
        // The tree's one format (apps/site/release.json): "patcher" with "android", "games" by game version.
        val info = ReleaseInfo.parse("""{"about":"x","patcher":{"version":"1.0.3","page":"https://example.org/p",
            "android":{"version":"1.0.2","file":"k2c-patcher-1.0.2.apk","url":"https://example.org/a.apk","bytes":5,"sha256":"ef"},
            "pc":{"version":"1.0.3","file":"p.zip","url":"https://example.org/p.zip","bytes":6,"sha256":"aa"}},
            "games":{"2.5.0":{"patch":"0.1.1","protocol":3,"min_patcher":"1.0.0","note":"Fixes.","future":true,
            "bundle":{"url":"https://example.org/b.k2cpatch","bytes":12,"sha256":"cd"}},
            "2.5.1":{"patch":"0.2.0","protocol":3}}}""")
        assertEquals("the Android patcher's own version, not the PC one", "1.0.2", info.patcherVersion)
        assertEquals("https://example.org/p", info.patcherUrl)
        val offer = info.patches.getValue("2.5.0")
        assertEquals("0.1.1", offer.version)
        assertEquals("https://example.org/b.k2cpatch", offer.url)
        assertEquals(12L, offer.size)
        assertEquals("cd", offer.sha256)
        assertEquals("1.0.0", offer.minPatcher)
        assertEquals(3, offer.protocol)
        assertEquals("Fixes.", offer.notes)
        assertEquals("the signature lies beside the bundle", "", offer.signature)
        assertFalse("a game version without a bundle offers nothing", "2.5.1" in info.patches)
        assertTrue(ReleaseInfo.parse("{}").patches.isEmpty())
        assertEquals("", ReleaseInfo.parse("""{"patcher":{"version":"1.0.0","pc":{"version":"1.0.0"}}}""").patcherVersion)
    }

    @Test
    fun theSampleReleaseFileOfTheSiteIsRead() {
        val info = ReleaseInfo.parse(File("../../site/release.json").readText())
        assertEquals("0.2.0", info.patcherVersion)
        assertEquals("0.2.0", info.patches.getValue("2.5.3").version)
        assertEquals(4194304L, info.patches.getValue("2.5.3").size)
        assertEquals("the sample stops every patcher before 0.2.0", "0.2.0", info.minVersion)
    }
}
