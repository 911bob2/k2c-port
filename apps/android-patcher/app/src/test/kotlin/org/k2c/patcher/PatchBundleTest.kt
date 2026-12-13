// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.ByteArrayInputStream
import java.io.ByteArrayOutputStream
import java.io.File
import java.io.InputStream
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.MessageDigest
import java.security.Signature
import java.security.spec.ECGenParameterSpec
import java.util.Base64
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/**
 * A patch bundle is used only when its signature verifies, its files are the ones it lists, and it
 * is for this app: its game version, a newer patch than the one the app carries, no newer patcher,
 * the same co-op protocol (PatchOverlay). Made-up bundles and throwaway keys; no device, no network.
 */
class PatchBundleTest {
    @get:Rule
    val folder = TemporaryFolder()

    private fun keyPair(): KeyPair = KeyPairGenerator.getInstance("EC").apply { initialize(ECGenParameterSpec("secp256r1")) }.generateKeyPair()

    private fun public(pair: KeyPair): String = Base64.getEncoder().encodeToString(pair.public.encoded)

    private fun sign(pair: KeyPair, data: ByteArray): String {
        val signer = Signature.getInstance("SHA256withECDSA")
        signer.initSign(pair.private)
        signer.update(data)
        return Base64.getEncoder().encodeToString(signer.sign())
    }

    private fun sha256(data: ByteArray) = MessageDigest.getInstance("SHA-256").digest(data).joinToString("") { "%02x".format(it) }

    /** An app for game 2.5.0 that carries patch 0.1.0. */
    private fun app(key: String, patcher: String = "0.1.0", game: String = "2.5.0", patch: String = "0.1.0", protocol: Int = 1) =
        PatchOverlay.Accepts(game, patch, patcher, protocol, key)

    private val files = mapOf(
        "parts/mod/plan.json" to "{}".toByteArray(),
        "k2c/phonebuild.py" to "print('new')\n".toByteArray(),
        "k2c/__init__.py" to ByteArray(0),
    )

    private fun bundle(content: Map<String, ByteArray> = files, listed: Map<String, ByteArray> = content, version: String = "0.1.1",
                       minPatcher: String = "0.1.0", extra: List<Pair<String, ByteArray>> = emptyList(), manifest: Boolean = true,
                       games: List<String> = listOf("2.5.0"), protocol: Int? = 1): ByteArray {
        val sums = JSONObject()
        for ((name, data) in listed) sums.put(name, sha256(data))
        val json = JSONObject().put("version", 1).put("patch_version", version).put("game_versions", games)
            .put("min_patcher", minPatcher).put("notes", "Fixes.").put("files", sums)
        if (protocol != null) json.put("protocol", protocol)
        val out = ByteArrayOutputStream()
        ZipOutputStream(out).use { zip ->
            if (manifest) {
                zip.putNextEntry(ZipEntry("patch.json"))
                zip.write(json.toString().toByteArray())
            }
            for ((name, data) in content.toList() + extra) {
                zip.putNextEntry(ZipEntry(name))
                zip.write(data)
            }
        }
        return out.toByteArray()
    }

    private fun write(data: ByteArray): File = folder.newFile().apply { writeBytes(data) }

    private fun refused(root: File, data: ByteArray, signature: String, accepts: PatchOverlay.Accepts): String {
        try {
            PatchBundle.installInto(root, write(data), signature, accepts)
        } catch (no: PatchBundle.Refused) {
            return no.message ?: ""
        }
        fail("the bundle was accepted")
        return ""
    }

    private fun refused(root: File, data: ByteArray, signature: String, key: String, patcher: String = "0.1.0"): String =
        refused(root, data, signature, app(key, patcher))

    /** A good bundle installed into a fresh folder by an app that takes it; returns the folder ("patch"). */
    private fun installed(pair: KeyPair, data: ByteArray = bundle(), name: String = "patch"): File {
        val root = folder.newFolder(name)
        PatchBundle.installInto(root, write(data), sign(pair, data), app(public(pair)))
        return root
    }

    @Test
    fun aSignedBundleIsUnpackedAndItsManifestWrittenLast() {
        val pair = keyPair()
        val data = bundle()
        val root = folder.newFolder("patch")
        val manifest = PatchBundle.installInto(root, write(data), sign(pair, data), app(public(pair)))
        assertEquals("0.1.1", manifest.version)
        assertEquals(listOf("2.5.0"), manifest.games)
        assertEquals("print('new')\n", File(root, "current/k2c/phonebuild.py").readText())
        assertTrue(File(root, "current/parts/mod/plan.json").isFile)
        assertEquals("0.1.1", PatchBundle.parseManifest(File(root, "current/patch.json").readText()).version)
        assertTrue("the bundle is kept with its signature", File(root, "current/bundle.zip").readBytes().contentEquals(data))
        assertEquals(sign(pair, data).length, File(root, "current/bundle.sig").readText().trim().length)
        assertFalse(File(root, "new").exists())
        assertFalse(File(root, "old").exists())
    }

    @Test
    fun aNewerBundleReplacesTheOneInPlace() {
        val pair = keyPair()
        val root = folder.newFolder("patch")
        val first = bundle(files + ("parts/old.txt" to "old".toByteArray()))
        PatchBundle.installInto(root, write(first), sign(pair, first), app(public(pair)))
        val second = bundle(version = "0.1.2")
        PatchBundle.installInto(root, write(second), sign(pair, second), app(public(pair)))
        assertFalse(File(root, "current/parts/old.txt").exists())
        assertEquals("0.1.2", PatchBundle.parseManifest(File(root, "current/patch.json").readText()).version)
        assertEquals("0.1.2", PatchOverlay.version(File(root, "current"), app(public(pair)), false))
    }

    @Test
    fun aChangedBundleAWrongKeyAndNoKeyAreRefusedAndNothingChanges() {
        val pair = keyPair()
        val data = bundle()
        val signature = sign(pair, data)
        val root = folder.newFolder("patch")
        val changed = data.clone().also { it[it.size / 2] = (it[it.size / 2] + 1).toByte() }
        assertEquals("The patch's signature does not verify.", refused(root, changed, signature, public(pair)))
        assertEquals("The patch's signature does not verify.", refused(root, data, signature, public(keyPair())))
        assertEquals("a patcher built without a key accepts nothing", "The patch's signature does not verify.", refused(root, data, signature, ""))
        assertEquals("The patch's signature does not verify.", refused(root, data, "", public(pair)))
        assertEquals("The patch's signature does not verify.", refused(root, data, "not base64 !!", public(pair)))
        assertFalse(File(root, "current").exists())
    }

    @Test
    fun aSignedBundleThatDoesNotMatchItsManifestIsRefused() {
        val pair = keyPair()
        val key = public(pair)
        val root = folder.newFolder("patch")
        val extra = bundle(extra = listOf("k2c/extra.py" to "x".toByteArray()))
        assertEquals("The patch's files are not the ones its manifest lists.", refused(root, extra, sign(pair, extra), key))
        val other = bundle(listed = files + ("k2c/phonebuild.py" to "print('other')\n".toByteArray()))
        assertEquals("A file of the patch is not what its manifest says.", refused(root, other, sign(pair, other), key))
        val bare = bundle(manifest = false)
        assertEquals("The patch has no manifest.", refused(root, bare, sign(pair, bare), key))
        val climbing = bundle(extra = listOf("../outside.txt" to "x".toByteArray()))
        assertEquals("The patch holds a bad file name.", refused(root, climbing, sign(pair, climbing), key))
        // The same name twice (zip writers refuse that, so once with a backslash, which counts as a slash).
        val twice = bundle(extra = listOf("k2c\\phonebuild.py" to "print('second')\n".toByteArray()))
        assertEquals("a name twice", "The patch's files are not the ones its manifest lists.", refused(root, twice, sign(pair, twice), key))
        assertFalse(File(root, "current").exists())
        assertFalse(File(root, "new").exists())
        assertFalse(File(root.parentFile, "outside.txt").exists())
    }

    @Test
    fun aBundleThatNeedsANewerPatcherSaysSo() {
        val pair = keyPair()
        val data = bundle(minPatcher = "0.2.0")
        val root = folder.newFolder("patch")
        assertEquals("This patch needs patcher 0.2.0 or newer.", refused(root, data, sign(pair, data), public(pair), patcher = "0.1.0"))
        assertEquals("a suffixed build is older", "This patch needs patcher 0.2.0 or newer.",
            refused(root, data, sign(pair, data), public(pair), patcher = "0.2.0-dev"))
        PatchBundle.installInto(root, write(data), sign(pair, data), app(public(pair), patcher = "0.2.0"))
        assertTrue(File(root, "current/patch.json").isFile)
    }

    @Test
    fun aBundleForAnotherGameAnOlderPatchOrAnotherProtocolIsRefused() {
        val pair = keyPair()
        val key = public(pair)
        val root = folder.newFolder("patch")
        val data = bundle()
        val signature = sign(pair, data)
        assertEquals("This patch is for game 2.5.0; this patcher builds 2.5.3.", refused(root, data, signature, app(key, game = "2.5.3")))
        val two = bundle(games = listOf("2.5.0", "2.5.1"))
        assertEquals("This patch is for game 2.5.0, 2.5.1; this patcher builds 2.5.3.", refused(root, two, sign(pair, two), app(key, game = "2.5.3")))
        val none = bundle(games = emptyList())
        assertEquals("This patch names no game version; this patcher builds 2.5.0.", refused(root, none, sign(pair, none), app(key)))
        assertEquals("the same patch", "This patch, 0.1.1, is not newer than the one in the app, 0.1.1.",
            refused(root, data, signature, app(key, patch = "0.1.1")))
        assertEquals("This patch, 0.1.1, is not newer than the one in the app, 0.2.1.", refused(root, data, signature, app(key, patch = "0.2.1")))
        assertEquals("missing parts are 0", "This patch, 0.1.1, is not newer than the one in the app, 0.1.1.0.",
            refused(root, data, signature, app(key, patch = "0.1.1.0")))
        val suffixed = bundle(version = "0.1.1-dev")
        assertEquals("a suffix does not make an equal version newer", "The patch's manifest cannot be read.",
            refused(root, suffixed, sign(pair, suffixed), app(key, patch = "0.1.1")))
        val protocol = bundle(protocol = 0)
        assertEquals("This patch is for co-op protocol 0; the patch in this patcher speaks protocol 1.",
            refused(root, protocol, sign(pair, protocol), app(key)))
        assertFalse(File(root, "current").exists())
        assertFalse(File(root, "new").exists())
        // A carried build with a suffix is older than the release of the same number; a manifest
        // without a protocol is not compared.
        PatchBundle.installInto(root, write(data), signature, app(key, patch = "0.1.1-dev"))
        val bare = bundle(version = "0.1.2", protocol = null)
        PatchBundle.installInto(root, write(bare), sign(pair, bare), app(key))
        assertEquals("0.1.2", PatchBundle.parseManifest(File(root, "current/patch.json").readText()).version)
        // A newer patch may raise the co-op protocol.
        val raised = bundle(version = "0.1.3", protocol = 2)
        PatchBundle.installInto(root, write(raised), sign(pair, raised), app(key))
        assertEquals("0.1.3", PatchBundle.parseManifest(File(root, "current/patch.json").readText()).version)
    }

    @Test
    fun aBundleThatIsNotTheReleaseFilesPatchIsRefused() {
        val pair = keyPair()
        val data = bundle(version = "0.1.2")
        val root = folder.newFolder("patch")
        try {
            PatchBundle.installInto(root, write(data), sign(pair, data), app(public(pair)), expected = "0.1.1")
            fail("the bundle was accepted")
        } catch (no: PatchBundle.Refused) {
            assertEquals("The downloaded patch is 0.1.2, not the patch 0.1.1 the release file names.", no.message)
        }
        assertFalse(File(root, "current").exists())
    }

    // -- the overlay in place: used only when it passes the rule, else removed ----------------------

    @Test
    fun aGoodOverlayIsUsed() {
        val pair = keyPair()
        val current = File(installed(pair), "current")
        assertTrue(PatchOverlay.usable(current, app(public(pair)), false))
        assertEquals("0.1.1", PatchOverlay.version(current, app(public(pair)), false))
        // Python's bytecode beside the files does not matter.
        File(current, "k2c/__pycache__").mkdirs()
        File(current, "k2c/__pycache__/phonebuild.cpython-312.pyc").writeBytes(byteArrayOf(1, 2))
        PatchOverlay.forget()
        assertTrue(PatchOverlay.usable(current, app(public(pair)), false))
        assertNull("nothing downloaded", PatchOverlay.version(File(folder.root, "none/current"), app(public(pair)), false))
    }

    @Test
    fun anOverlayForAnotherGameVersionIsRemovedAndNotUsed() {
        // The owner's case: a bundle for game 2.5.0 left from an older patcher, in an app for 2.5.3.
        val pair = keyPair()
        val current = File(installed(pair), "current")
        assertNull(PatchOverlay.version(current, app(public(pair), game = "2.5.3", patch = "0.1.0"), false))
        assertFalse(current.exists())
    }

    @Test
    fun anOverlayNotNewerThanTheCarriedPatchIsRemoved() {
        val pair = keyPair()
        val current = File(installed(pair), "current")
        assertFalse("the same patch", PatchOverlay.usable(current, app(public(pair), patch = "0.1.1"), false))
        assertFalse(current.exists())
        val older = File(installed(pair, name = "older"), "current")
        assertFalse(PatchOverlay.usable(older, app(public(pair), patch = "0.2.0", patcher = "0.2.0"), false))
        assertFalse(older.exists())
    }

    @Test
    fun anOverlayWithAChangedFileIsRemoved() {
        val pair = keyPair()
        val current = File(installed(pair), "current")
        File(current, "k2c/phonebuild.py").writeText("print('changed')\n")
        assertFalse(PatchOverlay.usable(current, app(public(pair)), false))
        assertFalse(current.exists())
        val gone = File(installed(pair, name = "gone"), "current")
        File(gone, "parts/mod/plan.json").delete()
        assertFalse("a missing file", PatchOverlay.usable(gone, app(public(pair)), false))
        assertFalse(gone.exists())
    }

    @Test
    fun anOverlayWhoseSignatureNoLongerVerifiesIsRemoved() {
        val pair = keyPair()
        val other = File(installed(pair), "current")
        assertFalse("an app built with another key", PatchOverlay.usable(other, app(public(keyPair())), false))
        assertFalse(other.exists())
        // A manifest that is not the signed one, rewritten with matching sums.
        val edited = File(installed(pair, name = "edited"), "current")
        val manifest = JSONObject(File(edited, "patch.json").readText()).put("notes", "Other.")
        File(edited, "patch.json").writeText(manifest.toString())
        assertFalse(PatchOverlay.usable(edited, app(public(pair)), false))
        assertFalse(edited.exists())
        // An overlay as patchers up to 0.2.0 left it: the files and the manifest, no bundle or signature.
        val old = File(installed(pair, name = "old"), "current")
        File(old, "bundle.zip").delete()
        File(old, "bundle.sig").delete()
        assertFalse(PatchOverlay.usable(old, app(public(pair)), false))
        assertFalse(old.exists())
    }

    @Test
    fun aFailingOverlayIsKeptButNotUsedWhileARunIsLive() {
        val pair = keyPair()
        val current = File(installed(pair), "current")
        val newApp = app(public(pair), game = "2.5.3")
        assertFalse(PatchOverlay.usable(current, newApp, true))
        assertTrue("a build might read it", File(current, "k2c/phonebuild.py").isFile)
        assertFalse("asked again", PatchOverlay.usable(current, newApp, true))
        assertFalse(PatchOverlay.usable(current, newApp, false))
        assertFalse(current.exists())
    }

    @Test
    fun aPatchIsNotSwappedInWhileARunIsLive() {
        val pair = keyPair()
        val root = folder.newFolder("live")
        val data = bundle()
        Runs.setLive(RunState())
        try {
            assertEquals("A build is running. Get the patch when it has finished.",
                refused(root, data, sign(pair, data), app(public(pair))))
        } finally {
            Runs.setLive(null)
        }
        assertFalse(File(root, "current").exists())
        assertFalse(File(root, "new").exists())
    }

    @Test
    fun theAnswerIsKeptWhileTheManifestStaysTheSame() {
        val pair = keyPair()
        val current = File(installed(pair), "current")
        assertTrue(PatchOverlay.usable(current, app(public(pair)), false))
        // A file changed later in the same process is seen at the next start, or after an install.
        File(current, "k2c/phonebuild.py").writeText("print('changed')\n")
        assertTrue(PatchOverlay.usable(current, app(public(pair)), false))
        PatchOverlay.forget()
        assertFalse(PatchOverlay.usable(current, app(public(pair)), false))
    }

    // -- the download: pinned to the release file before anything is unpacked ----------------------

    private class Server(val answers: Map<String, ByteArray>) {
        val asked = ArrayList<String>()
        fun open(address: String): InputStream {
            asked.add(address)
            return ByteArrayInputStream(answers[address] ?: throw PatchBundle.HttpFailed(404))
        }
    }

    private fun offer(data: ByteArray, size: Long = data.size.toLong(), sum: String = sha256(data), signature: String = "",
                      keyId: String = "", version: String = "0.1.1") =
        PatchOffer("2.5.0", version, "https://example.org/b.zip", size, sum, signature, "0.1.0", 1, "Fixes.", keyId)

    private fun fetched(root: File, server: Server, offer: PatchOffer, accepts: PatchOverlay.Accepts): String {
        val target = File(folder.root, "download.zip")
        try {
            PatchBundle.fetchInto(root, target, offer, accepts, server::open)
        } catch (no: PatchBundle.Refused) {
            assertFalse("the download is removed", target.exists())
            assertFalse("nothing was unpacked", File(root, "new").exists())
            assertFalse(File(root, "current").exists())
            return no.message ?: ""
        }
        fail("the download was accepted")
        return ""
    }

    @Test
    fun aDownloadIsPinnedToTheReleaseFile() {
        val pair = keyPair()
        val key = public(pair)
        val data = bundle()
        val signature = sign(pair, data)
        val root = folder.newFolder("patch")
        val good = Server(mapOf("https://example.org/b.zip" to data, "https://example.org/b.zip.sig" to signature.toByteArray()))
        val other = data.clone().also { it[it.size / 2] = (it[it.size / 2] + 1).toByte() }
        assertEquals("another file", "The downloaded patch is not the file the release file names.",
            fetched(root, Server(mapOf("https://example.org/b.zip" to other)), offer(data), app(key)))
        assertEquals("a shorter one", "The downloaded patch is not the file the release file names.",
            fetched(root, Server(mapOf("https://example.org/b.zip" to data.copyOf(data.size - 10))), offer(data), app(key)))
        assertEquals("The patch is larger than the release file says.", fetched(root, good, offer(data, size = data.size - 1L), app(key)))
        assertEquals("another sum", "The downloaded patch is not the file the release file names.",
            fetched(root, good, offer(data, sum = sha256(other)), app(key)))
        assertEquals("The patch could not be downloaded (HTTP 404).",
            fetched(root, Server(emptyMap()), offer(data), app(key)))
        // Refused before any request.
        val silent = Server(mapOf("https://example.org/b.zip" to data))
        assertEquals("The release file gives no size or SHA-256 for this patch, so it is not downloaded.",
            fetched(root, silent, offer(data, sum = ""), app(key)))
        assertEquals("The release file gives no size or SHA-256 for this patch, so it is not downloaded.",
            fetched(root, silent, offer(data, size = 0), app(key)))
        assertEquals("This patch is signed with another key than the one in this patcher.",
            fetched(root, silent, offer(data, keyId = PatchBundle.keyId(public(keyPair()))), app(key)))
        assertEquals("This patcher has no key to check patches with.", fetched(root, silent, offer(data), app("")))
        assertEquals(emptyList<String>(), silent.asked)
        // After the pin: the signature and the rule.
        assertEquals("The patch's signature does not verify.", fetched(root, good, offer(data, signature = sign(keyPair(), data)), app(key)))
        assertEquals("The downloaded patch is 0.1.1, not the patch 0.1.2 the release file names.",
            fetched(root, good, offer(data, version = "0.1.2"), app(key)))
        assertEquals("This patch is for game 2.5.0; this patcher builds 2.5.3.", fetched(root, good, offer(data), app(key, game = "2.5.3")))
    }

    @Test
    fun aPinnedDownloadIsInstalled() {
        val pair = keyPair()
        val key = public(pair)
        val data = bundle()
        val signature = sign(pair, data)
        val root = folder.newFolder("patch")
        val target = File(folder.root, "download.zip")
        // The signature from beside the bundle, the key id in either case.
        val server = Server(mapOf("https://example.org/b.zip" to data, "https://example.org/b.zip.sig" to "$signature\n".toByteArray()))
        val manifest = PatchBundle.fetchInto(root, target, offer(data, keyId = PatchBundle.keyId(key).uppercase()), app(key), server::open)
        assertEquals("0.1.1", manifest.version)
        assertEquals(listOf("https://example.org/b.zip", "https://example.org/b.zip.sig"), server.asked)
        assertFalse(target.exists())
        assertTrue(PatchOverlay.usable(File(root, "current"), app(key), false))
        // The signature from the release file: no second request.
        val newer = bundle(version = "0.1.2")
        val direct = Server(mapOf("https://example.org/b.zip" to newer))
        PatchBundle.fetchInto(root, target, offer(newer, signature = sign(pair, newer), version = "0.1.2"), app(key), direct::open)
        assertEquals(listOf("https://example.org/b.zip"), direct.asked)
        assertEquals("0.1.2", PatchOverlay.version(File(root, "current"), app(key), false))
    }

    @Test
    fun theReleaseFileGivesTheKeyId() {
        val info = ReleaseInfo.parse("""{"games":{"2.5.3":{"patch":"0.2.1","protocol":1,"min_patcher":"0.2.0",
            "bundle":{"url":"https://example.org/b.zip","bytes":5,"sha256":"${"b".repeat(64)}","signature":"c2ln","key_id":"${"a".repeat(64)}"}}}}""")
        val offer = info.patches.getValue("2.5.3")
        assertEquals("a".repeat(64), offer.keyId)
        assertEquals("c2ln", offer.signature)
        assertEquals(5L, offer.size)
        assertEquals("", ReleaseInfo.parse("""{"games":{"2.5.3":{"patch":"0.2.1","bundle":{"url":"u","bytes":5}}}}""")
            .patches.getValue("2.5.3").keyId)
    }
}
