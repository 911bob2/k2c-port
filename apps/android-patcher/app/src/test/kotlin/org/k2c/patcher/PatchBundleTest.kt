// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import java.io.ByteArrayOutputStream
import java.io.File
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.MessageDigest
import java.security.Signature
import java.security.spec.ECGenParameterSpec
import java.util.Base64
import java.util.zip.ZipEntry
import java.util.zip.ZipOutputStream

/** A patch bundle is used only when its signature verifies and its files are the ones it lists. */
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

    private val files = mapOf(
        "parts/mod/plan.json" to "{}".toByteArray(),
        "k2c/phonebuild.py" to "print('new')\n".toByteArray(),
        "k2c/__init__.py" to ByteArray(0),
    )

    private fun bundle(content: Map<String, ByteArray> = files, listed: Map<String, ByteArray> = content, version: String = "0.1.1",
                       minPatcher: String = "0.1.0", extra: Map<String, ByteArray> = emptyMap(), manifest: Boolean = true): ByteArray {
        val sums = JSONObject()
        for ((name, data) in listed) sums.put(name, sha256(data))
        val json = JSONObject().put("version", 1).put("patch_version", version).put("game_versions", listOf("2.5.0"))
            .put("min_patcher", minPatcher).put("protocol", 1).put("notes", "Fixes.").put("files", sums)
        val out = ByteArrayOutputStream()
        ZipOutputStream(out).use { zip ->
            if (manifest) {
                zip.putNextEntry(ZipEntry("patch.json"))
                zip.write(json.toString().toByteArray())
            }
            for ((name, data) in content + extra) {
                zip.putNextEntry(ZipEntry(name))
                zip.write(data)
            }
        }
        return out.toByteArray()
    }

    private fun write(data: ByteArray): File = folder.newFile().apply { writeBytes(data) }

    private fun refused(root: File, data: ByteArray, signature: String, key: String, patcher: String = "0.1.0"): String {
        try {
            PatchBundle.installInto(root, write(data), signature, patcher, key)
        } catch (no: PatchBundle.Refused) {
            return no.message ?: ""
        }
        fail("the bundle was accepted")
        return ""
    }

    @Test
    fun aSignedBundleIsUnpackedAndItsManifestWrittenLast() {
        val pair = keyPair()
        val data = bundle()
        val root = folder.newFolder("patch")
        val manifest = PatchBundle.installInto(root, write(data), sign(pair, data), "0.1.0", public(pair))
        assertEquals("0.1.1", manifest.version)
        assertEquals(listOf("2.5.0"), manifest.games)
        assertEquals("print('new')\n", File(root, "current/k2c/phonebuild.py").readText())
        assertTrue(File(root, "current/parts/mod/plan.json").isFile)
        assertEquals("0.1.1", PatchBundle.parseManifest(File(root, "current/patch.json").readText()).version)
        assertFalse(File(root, "new").exists())
    }

    @Test
    fun aNewerBundleReplacesTheOneInPlace() {
        val pair = keyPair()
        val root = folder.newFolder("patch")
        val first = bundle(files + ("parts/old.txt" to "old".toByteArray()))
        PatchBundle.installInto(root, write(first), sign(pair, first), "0.1.0", public(pair))
        val second = bundle(version = "0.1.2")
        PatchBundle.installInto(root, write(second), sign(pair, second), "0.1.0", public(pair))
        assertFalse(File(root, "current/parts/old.txt").exists())
        assertEquals("0.1.2", PatchBundle.parseManifest(File(root, "current/patch.json").readText()).version)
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
        val extra = bundle(extra = mapOf("k2c/extra.py" to "x".toByteArray()))
        assertEquals("The patch's files are not the ones its manifest lists.", refused(root, extra, sign(pair, extra), key))
        val other = bundle(listed = files + ("k2c/phonebuild.py" to "print('other')\n".toByteArray()))
        assertEquals("A file of the patch is not what its manifest says.", refused(root, other, sign(pair, other), key))
        val bare = bundle(manifest = false)
        assertEquals("The patch has no manifest.", refused(root, bare, sign(pair, bare), key))
        val climbing = bundle(extra = mapOf("../outside.txt" to "x".toByteArray()))
        assertEquals("The patch holds a bad file name.", refused(root, climbing, sign(pair, climbing), key))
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
        PatchBundle.installInto(root, write(data), sign(pair, data), "0.2.0", public(pair))
        assertTrue(File(root, "current/patch.json").isFile)
    }
}
