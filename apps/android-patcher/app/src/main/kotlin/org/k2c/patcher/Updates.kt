// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import android.content.Context
import org.json.JSONObject
import java.io.File
import java.io.InputStream
import java.net.HttpURLConnection
import java.net.URL
import java.security.KeyFactory
import java.security.MessageDigest
import java.security.Signature
import java.security.spec.X509EncodedKeySpec
import java.util.Base64
import java.util.zip.ZipInputStream

/** One patch a release file offers for a game version (`games.<game version>`). */
data class PatchOffer(
    val gameVersion: String,
    val version: String,
    val url: String,
    val size: Long,
    val sha256: String,
    /**
     * The bundle's detached signature, DER, base64, when the release file carries it
     * (`bundle.signature`); else it is fetched from beside the bundle (`<url>.sig`).
     */
    val signature: String,
    val minPatcher: String,
    val protocol: Int,
    val notes: String,
    /** Which key signed the bundle (`bundle.key_id`: the SHA-256 of the public key's DER, hex), or "". */
    val keyId: String = "",
)

/**
 * What `release.json` says, in the one format the tree uses (the sample `apps/site/release.json`,
 * the game's `VersionRules.cs`, docs/patchers/patcher-versions.md):
 *
 * ```
 * {"patcher": {"version", "page", "min_version",
 *              "android": {"version", "file", "url", "bytes", "sha256", "min_version"}, "pc": {...}},
 *  "games": {"2.5.3": {"patch", "protocol", "min_patcher", "note",
 *                      "bundle": {"url", "bytes", "sha256", "signature", "key_id"}}}}
 * ```
 *
 * Unknown members are ignored. The patch offer comes from `games[<game version>]`, this app's
 * own update from `patcher.android`, the oldest patcher still allowed to build from
 * `patcher.android.min_version`, else `patcher.min_version`.
 */
data class ReleaseInfo(
    /** The newest patcher for Android, or "". */
    val patcherVersion: String = "",
    /** Where a player gets it: the release page, else the APK's own address. */
    val patcherUrl: String = "",
    val patches: Map<String, PatchOffer> = emptyMap(),
    /** The oldest patcher still allowed to build, or "" (none: every patcher may build). */
    val minVersion: String = "",
) {
    companion object {
        fun parse(text: String): ReleaseInfo {
            val json = JSONObject(text)
            val patcher = json.optJSONObject("patcher")
            val android = patcher?.optJSONObject("android")
            val offers = LinkedHashMap<String, PatchOffer>()
            val games = json.optJSONObject("games")
            if (games != null) {
                for (game in games.keys()) {
                    val one = games.optJSONObject(game) ?: continue
                    val bundle = one.optJSONObject("bundle") ?: continue
                    val version = one.optString("patch")
                    if (version.isEmpty() || bundle.optString("url").isEmpty()) continue
                    offers[game] = PatchOffer(game, version, bundle.optString("url"), bundle.optLong("bytes"),
                        bundle.optString("sha256"), bundle.optString("signature"), one.optString("min_patcher"),
                        one.optInt("protocol"), one.optString("note"), bundle.optString("key_id"))
                }
            }
            val version = android?.optString("version").orEmpty().ifEmpty { if (android != null) patcher?.optString("version").orEmpty() else "" }
            val page = patcher?.optString("page").orEmpty().ifEmpty { android?.optString("url").orEmpty() }
            // Text only: a number or anything else is no version and refuses nothing (as in the PC patcher).
            val least = (if (android != null && android.has("min_version")) android.opt("min_version")
                else patcher?.opt("min_version")) as? String ?: ""
            return ReleaseInfo(version, page, offers, least)
        }
    }
}

/**
 * Which patch works with which patcher, and when this patcher may no longer build
 * (docs/patchers/patcher-versions.md, "Which patch works with which patcher"). Pure: the screens
 * and the tests ask the same functions.
 *
 * - A patch names the oldest patcher that can apply it (`games.<V>.min_patcher`, and the same
 *   value in its bundle's manifest). One that needs a newer patcher is announced as such before
 *   any download, and not offered for download.
 * - The release names the oldest patcher still allowed to build (`patcher.android.min_version`,
 *   else `patcher.min_version`). An older patcher starts no new build; everything else works.
 *
 * Only an answer the version check received can say either; without one (offline, switched off,
 * unreadable) nothing is refused.
 */
object Compat {
    /** "v0.3.0" as shown: "0.3.0". */
    private fun shown(version: String): String = version.trim().removePrefix("v").removePrefix("V")

    /** The patch [release] offers for [game] when it is newer than [patchInUse], whether or not this patcher can apply it. */
    fun newerPatch(release: ReleaseInfo, game: String, patchInUse: String): PatchOffer? {
        val offer = release.patches[game] ?: return null
        return if (Versions.isNewer(offer.version, patchInUse)) offer else null
    }

    /** Whether a patcher of version [patcher] can apply [offer] (the bundle's manifest says the same after the download). */
    fun canApply(offer: PatchOffer, patcher: String): Boolean =
        offer.minPatcher.isEmpty() || !Versions.isNewer(offer.minPatcher, patcher)

    /** The line for a patch that needs a newer patcher. */
    fun needsPatcherLine(offer: PatchOffer, patcher: String): String =
        "Patch ${offer.version} needs patcher ${shown(offer.minPatcher)} or newer. You have $patcher."

    /** Whether a patcher of version [patcher] may no longer start a build. */
    fun tooOld(release: ReleaseInfo, patcher: String): Boolean =
        release.minVersion.isNotEmpty() && Versions.isNewer(release.minVersion, patcher)

    /** The refusal, in the PC patcher's words (`k2c/pcupdates.py`, `too_old_text`). */
    fun tooOldLine(release: ReleaseInfo, patcher: String): String {
        val need = shown(release.minVersion)
        val get = shown(release.patcherVersion)
        val wanted = if (Versions.parse(get) != null && !Versions.isNewer(need, get)) get else "$need or newer"
        return "This patcher is too old. Get patcher $wanted to build; you have $patcher."
    }
}

/** An HTTP answer: status, body (200 only) and ETag. */
data class HttpAnswer(val status: Int, val body: String, val etag: String?)

/**
 * The version check: one GET of `release.json`, at most once in 24 hours, with the stored ETag so
 * an unchanged file costs nothing. It sends nothing about the player or the device, is silent when
 * it fails, and only ever tells: nothing is downloaded or installed by it.
 */
class ReleaseCheck(
    private val context: Context,
    private val fetch: (String, String?) -> HttpAnswer = ::httpGet,
    private val now: () -> Long = System::currentTimeMillis,
) {
    private val prefs = context.getSharedPreferences("updates", Context.MODE_PRIVATE)
    private val choices = Choices(context)

    /** The addresses asked, in order: the configured one, then the server of step 4. */
    fun addresses(): List<String> {
        val list = ArrayList<String>()
        val configured = choices.releaseUrl
        if (configured.isNotEmpty()) list.add(configured)
        val server = ServerCheck.httpAddress(choices.server) + "/release.json"
        if (server !in list) list.add(server)
        return list
    }

    /**
     * What was last seen, without asking anybody; only an answer from an address still asked (a
     * changed server or release address shows nothing of the old one's, as in the PC patcher).
     */
    fun cached(): ReleaseInfo = try {
        if (!keptFromAsked()) ReleaseInfo() else ReleaseInfo.parse(prefs.getString("body", "") ?: "")
    } catch (none: Exception) {
        ReleaseInfo()
    }

    private fun keptFromAsked(): Boolean = (prefs.getString("etag_url", "") ?: "") in addresses()

    /** Ask if it is time (or [force]); returns what is known afterwards. Blocks: off the main thread. */
    fun check(force: Boolean = false): ReleaseInfo {
        if (!choices.updateCheck) return ReleaseInfo()
        val last = prefs.getLong("at", 0)
        // Within the day the kept answer, unless it came from an address no longer asked: then ask now.
        if (!force && now() - last < DAY_MS && last <= now() && keptFromAsked()) return cached()
        for (address in addresses()) {
            val etag = prefs.getString("etag", null)?.takeIf { prefs.getString("etag_url", "") == address && prefs.contains("body") }
            val answer = try {
                fetch(address, etag)
            } catch (failed: Exception) {
                continue
            }
            if (answer.status == 304) {
                prefs.edit().putLong("at", now()).apply()
                return cached()
            }
            if (answer.status == 200) {
                val info = try {
                    ReleaseInfo.parse(answer.body)
                } catch (unreadable: Exception) {
                    continue
                }
                prefs.edit().putString("body", answer.body).putString("etag", answer.etag).putString("etag_url", address)
                    .putLong("at", now()).apply()
                return info
            }
        }
        return cached()
    }

    companion object {
        const val DAY_MS = 24L * 60 * 60 * 1000

        fun httpGet(address: String, etag: String?): HttpAnswer {
            val connection = URL(address).openConnection() as HttpURLConnection
            try {
                connection.connectTimeout = 10000
                connection.readTimeout = 10000
                connection.setRequestProperty("Accept", "application/json")
                if (etag != null) connection.setRequestProperty("If-None-Match", etag)
                val status = connection.responseCode
                val body = if (status == 200) connection.inputStream.bufferedReader().use { it.readText().take(1 shl 20) } else ""
                return HttpAnswer(status, body, connection.getHeaderField("ETag"))
            } finally {
                connection.disconnect()
            }
        }
    }
}

/**
 * Patch bundles. A bundle is a zip: `patch.json` (its manifest: patch version, the game versions
 * it supports, the least patcher it needs, protocol version, notes, and the SHA-256 of every other
 * file in it), `parts/` and `k2c/`. It is signed as a whole (ECDSA P-256 with SHA-256, a detached
 * signature); this app holds the public key and uses no bundle whose signature does not verify.
 *
 * The download is pinned to the release file: its size and SHA-256 (`bundle.bytes`, `.sha256`,
 * both required) are compared before anything is unpacked, and a `bundle.key_id` other than this
 * app's key refuses it before any request. The bundle is then checked with the same rule that
 * decides whether an unpacked one is used ([PatchOverlay.manifestProblem], [PatchOverlay.problem]):
 * this app's game version, a newer patch than the one it carries, no newer patcher needed, the same
 * co-op protocol. It is kept with its signature beside the unpacked files, so every process checks
 * it again before its first build.
 */
object PatchBundle {
    data class Manifest(val version: String, val games: List<String>, val minPatcher: String, val protocol: Int,
                        val notes: String, val files: Map<String, String>)

    class Refused(message: String) : Exception(message)

    /** An HTTP answer other than 200 from [httpOpen]. */
    class HttpFailed(val status: Int) : java.io.IOException("HTTP $status")

    private val SHA256_HEX = Regex("[0-9a-fA-F]{64}")

    fun parseManifest(text: String): Manifest {
        val json = JSONObject(text)
        val games = ArrayList<String>()
        json.optJSONArray("game_versions")?.let { list -> for (i in 0 until list.length()) games.add(list.getString(i)) }
        val files = LinkedHashMap<String, String>()
        json.optJSONObject("files")?.let { map -> for (name in map.keys()) files[name] = map.getString(name) }
        return Manifest(json.getString("patch_version"), games, json.optString("min_patcher"), json.optInt("protocol"),
            json.optString("notes"), files)
    }

    /**
     * The patch this app builds with right now: the unpacked newer bundle's when it passes the rule
     * ([PatchOverlay.version], which removes one that does not), else the one it carries.
     */
    fun current(context: Context): String = PatchOverlay.version(context) ?: BuildConfig.PATCH_VERSION

    fun verify(file: File, signatureBase64: String, publicKeyBase64: String = BuildConfig.PATCH_KEY): Boolean {
        if (publicKeyBase64.isEmpty() || signatureBase64.isEmpty()) return false
        return try {
            val key = KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(Base64.getMimeDecoder().decode(publicKeyBase64)))
            val check = Signature.getInstance("SHA256withECDSA")
            check.initVerify(key)
            file.inputStream().use { input ->
                val buffer = ByteArray(1 shl 16)
                while (true) {
                    val count = input.read(buffer)
                    if (count < 0) break
                    check.update(buffer, 0, count)
                }
            }
            check.verify(Base64.getMimeDecoder().decode(signatureBase64.trim()))
        } catch (failed: Exception) {
            false
        }
    }

    /** A key's id as the release file names it (`bundle.key_id`): the SHA-256 of its DER, hex; "" for no key. */
    fun keyId(publicKeyBase64: String): String = try {
        if (publicKeyBase64.isEmpty()) "" else MessageDigest.getInstance("SHA-256")
            .digest(Base64.getMimeDecoder().decode(publicKeyBase64)).joinToString("") { "%02x".format(it) }
    } catch (unreadable: IllegalArgumentException) {
        ""
    }

    private fun sha256(input: InputStream): String {
        val digest = MessageDigest.getInstance("SHA-256")
        val buffer = ByteArray(1 shl 16)
        while (true) {
            val count = input.read(buffer)
            if (count < 0) break
            digest.update(buffer, 0, count)
        }
        return digest.digest().joinToString("") { "%02x".format(it) }
    }

    /**
     * Check [bundle] and put it in place. Throws [Refused] with the reason when anything is wrong;
     * nothing is changed then. Refused while a build runs: the build reads the patch in place.
     */
    fun install(context: Context, bundle: File, signatureBase64: String, expected: String? = null): Manifest {
        if (Runs.live() != null) throw Refused(BUILD_RUNNING)
        return installInto(PatchOverlay.root(context), bundle, signatureBase64, PatchOverlay.Accepts.app(), expected)
    }

    private const val BUILD_RUNNING = "A build is running. Get the patch when it has finished."

    /**
     * The same with the folder named: [root] holds `current` (the patch in use), `new` (one being
     * checked) and for a moment `old`. In order: the signature over the whole file with the key
     * [accepts] holds, then the manifest against the rule (game version, newer patch, least patcher,
     * protocol) and against the release file's patch version [expected], then every file against the
     * manifest. The bundle and its signature are kept beside the files, the manifest written last.
     */
    fun installInto(root: File, bundle: File, signatureBase64: String, accepts: PatchOverlay.Accepts,
                    expected: String? = null): Manifest {
        if (!verify(bundle, signatureBase64, accepts.key)) throw Refused("The patch's signature does not verify.")
        val fresh = File(root, "new")
        Runs.delete(fresh)
        fresh.mkdirs()
        fun refuse(line: String): Nothing {
            Runs.delete(fresh)
            throw Refused(line)
        }
        var manifestBytes: ByteArray? = null
        val seen = HashSet<String>()
        try {
            ZipInputStream(bundle.inputStream().buffered()).use { zip ->
                while (true) {
                    val entry = zip.nextEntry ?: break
                    val name = entry.name.replace('\\', '/')
                    if (entry.isDirectory) continue
                    if (!PatchOverlay.safeName(name)) refuse("The patch holds a bad file name.")
                    if (!seen.add(name)) refuse("The patch's files are not the ones its manifest lists.")
                    if (name == PatchOverlay.MANIFEST) {
                        manifestBytes = zip.readBytes()
                    } else if (name != PatchOverlay.BUNDLE && name != PatchOverlay.SIGNATURE) {
                        val target = File(fresh, name)
                        target.parentFile?.mkdirs()
                        target.outputStream().use { out -> zip.copyTo(out) }
                    } else {
                        refuse("The patch's files are not the ones its manifest lists.")
                    }
                }
            }
        } catch (broken: java.io.IOException) {
            refuse("The patch cannot be unpacked.")
        }
        val bytes = manifestBytes ?: refuse("The patch has no manifest.")
        val text = bytes.toString(Charsets.UTF_8)
        val manifest = try {
            parseManifest(text)
        } catch (broken: org.json.JSONException) {
            refuse("The patch's manifest cannot be read.")
        }
        PatchOverlay.manifestProblem(text, accepts)?.let { refuse(it) }
        if (expected != null && manifest.version != expected) {
            refuse("The downloaded patch is ${manifest.version}, not the patch $expected the release file names.")
        }
        val found = fresh.walkTopDown().filter { it.isFile }.map { it.relativeTo(fresh).invariantSeparatorsPath }.toSet()
        if (found != manifest.files.keys) refuse("The patch's files are not the ones its manifest lists.")
        for ((name, want) in manifest.files) {
            if (File(fresh, name).inputStream().use { sha256(it) } != want) refuse("A file of the patch is not what its manifest says.")
        }
        try {
            bundle.copyTo(File(fresh, PatchOverlay.BUNDLE), overwrite = true)
            File(fresh, PatchOverlay.SIGNATURE).writeText(signatureBase64.trim() + "\n", Charsets.US_ASCII)
        } catch (failed: java.io.IOException) {
            refuse("The patch could not be written.")
        }
        // A build may have started while the patch was downloaded and checked: it reads the patch
        // in place, so the swap waits for the next time.
        if (Runs.live() != null) refuse(BUILD_RUNNING)
        // The patch in use moves aside, the new one takes its place, the manifest is written last:
        // PatchOverlay looks for it.
        val current = File(root, "current")
        val old = File(root, "old")
        Runs.delete(old)
        val moved = current.exists() && current.renameTo(old)
        if (current.exists() && !moved || !fresh.renameTo(current)) {
            if (moved && !current.exists()) old.renameTo(current)
            refuse("The patch could not be put in place.")
        }
        Runs.delete(old)
        File(current, PatchOverlay.MANIFEST).writeBytes(bytes)
        PatchOverlay.forget()
        return manifest
    }

    /** Download an offered bundle, pin it to the release file, verify and install it. Blocks. */
    fun fetchAndInstall(context: Context, offer: PatchOffer, progress: (Long, Long) -> Unit = { _, _ -> }): Manifest {
        if (Runs.live() != null) throw Refused(BUILD_RUNNING)
        return fetchInto(PatchOverlay.root(context), File(context.cacheDir, "patch-download.zip"), offer,
            PatchOverlay.Accepts.app(), ::httpOpen, progress)
    }

    /**
     * The download, with the folder, the download's file and the network named. Before any request:
     * a key to check with, a size and SHA-256 in the release file and a `key_id` that is this app's
     * key (or none). Then at most [PatchOffer.size] bytes are read, the file must be that size with
     * that SHA-256, and only then is the signature fetched (when the release file has none) and the
     * bundle checked and unpacked ([installInto]). [target] is removed afterwards in every case.
     */
    fun fetchInto(root: File, target: File, offer: PatchOffer, accepts: PatchOverlay.Accepts,
                  open: (String) -> InputStream = ::httpOpen, progress: (Long, Long) -> Unit = { _, _ -> }): Manifest {
        if (accepts.key.isEmpty()) throw Refused("This patcher has no key to check patches with.")
        if (offer.size <= 0 || !SHA256_HEX.matches(offer.sha256)) {
            throw Refused("The release file gives no size or SHA-256 for this patch, so it is not downloaded.")
        }
        if (offer.keyId.isNotEmpty() && !offer.keyId.equals(keyId(accepts.key), ignoreCase = true)) {
            throw Refused("This patch is signed with another key than the one in this patcher.")
        }
        try {
            var got = 0L
            try {
                open(offer.url).use { input ->
                    target.outputStream().use { out ->
                        val buffer = ByteArray(1 shl 16)
                        while (true) {
                            val count = input.read(buffer)
                            if (count < 0) break
                            got += count
                            if (got > offer.size) throw Refused("The patch is larger than the release file says.")
                            out.write(buffer, 0, count)
                            progress(got, offer.size)
                        }
                    }
                }
            } catch (failed: HttpFailed) {
                throw Refused("The patch could not be downloaded (HTTP ${failed.status}).")
            }
            if (got != offer.size || target.length() != offer.size
                || target.inputStream().use { sha256(it) } != offer.sha256.lowercase()) {
                throw Refused("The downloaded patch is not the file the release file names.")
            }
            val signature = offer.signature.ifEmpty { fetchSignature(offer.url + ".sig", open) }
            return installInto(root, target, signature, accepts, offer.version)
        } finally {
            target.delete()
        }
    }

    /** One GET: the body of a 200 answer (closing it ends the connection), else [HttpFailed]. */
    fun httpOpen(address: String): InputStream {
        val connection = URL(address).openConnection() as HttpURLConnection
        try {
            connection.connectTimeout = 15000
            connection.readTimeout = 30000
            val status = connection.responseCode
            if (status != 200) throw HttpFailed(status)
            return object : java.io.FilterInputStream(connection.inputStream) {
                override fun close() {
                    try {
                        super.close()
                    } finally {
                        connection.disconnect()
                    }
                }
            }
        } catch (failed: Exception) {
            connection.disconnect()
            throw failed
        }
    }

    /** The detached signature that lies beside a bundle (a few hundred bytes of base64). */
    private fun fetchSignature(address: String, open: (String) -> InputStream): String {
        try {
            open(address).use { input ->
                val text = StringBuilder()
                val buffer = ByteArray(1024)
                while (text.length < 8192) {
                    val count = input.read(buffer)
                    if (count < 0) break
                    text.append(String(buffer, 0, count, Charsets.US_ASCII))
                }
                return text.toString().trim()
            }
        } catch (failed: HttpFailed) {
            throw Refused("The patch's signature could not be downloaded (HTTP ${failed.status}).")
        }
    }

    /** Go back to the patch this app carries. */
    fun remove(context: Context) {
        Runs.delete(PatchOverlay.dir(context))
        PatchOverlay.forget()
    }
}
