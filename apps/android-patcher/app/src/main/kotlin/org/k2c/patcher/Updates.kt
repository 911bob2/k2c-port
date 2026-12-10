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
)

/**
 * What `release.json` says, in the one format the tree uses (the sample `apps/site/release.json`,
 * the game's `VersionRules.cs`, docs/patchers/patcher-versions.md):
 *
 * ```
 * {"patcher": {"version", "page", "min_version",
 *              "android": {"version", "file", "url", "bytes", "sha256", "min_version"}, "pc": {...}},
 *  "games": {"2.5.0": {"patch", "protocol", "min_patcher", "note", "bundle": {"url", "bytes", "sha256"}}}}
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
                        one.optInt("protocol"), one.optString("note"))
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
 */
object PatchBundle {
    data class Manifest(val version: String, val games: List<String>, val minPatcher: String, val protocol: Int,
                        val notes: String, val files: Map<String, String>)

    class Refused(message: String) : Exception(message)

    fun parseManifest(text: String): Manifest {
        val json = JSONObject(text)
        val games = ArrayList<String>()
        json.optJSONArray("game_versions")?.let { list -> for (i in 0 until list.length()) games.add(list.getString(i)) }
        val files = LinkedHashMap<String, String>()
        json.optJSONObject("files")?.let { map -> for (name in map.keys()) files[name] = map.getString(name) }
        return Manifest(json.getString("patch_version"), games, json.optString("min_patcher"), json.optInt("protocol"),
            json.optString("notes"), files)
    }

    /** The patch this app builds with right now: the unpacked newer bundle's, else the one it carries. */
    fun current(context: Context): String {
        if (PatchOverlay.active(context)) {
            try {
                return parseManifest(File(PatchOverlay.dir(context), "patch.json").readText()).version
            } catch (broken: Exception) {
                // fall through to the carried one
            }
        }
        return BuildConfig.PATCH_VERSION
    }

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
     * Check [bundle] (signature first, then every file against the manifest) and put it in place.
     * Throws [Refused] with the reason when anything is wrong; nothing is changed then.
     */
    fun install(context: Context, bundle: File, signatureBase64: String, patcherVersion: String = BuildConfig.VERSION_NAME,
                publicKeyBase64: String = BuildConfig.PATCH_KEY): Manifest =
        installInto(PatchOverlay.root(context), bundle, signatureBase64, patcherVersion, publicKeyBase64)

    /** The same with the folder named: [root] holds `current` (the patch in use) and `new` (one being checked). */
    fun installInto(root: File, bundle: File, signatureBase64: String, patcherVersion: String, publicKeyBase64: String): Manifest {
        if (!verify(bundle, signatureBase64, publicKeyBase64)) throw Refused("The patch's signature does not verify.")
        val fresh = File(root, "new")
        fresh.deleteRecursively()
        fresh.mkdirs()
        var manifestText: String? = null
        ZipInputStream(bundle.inputStream().buffered()).use { zip ->
            while (true) {
                val entry = zip.nextEntry ?: break
                val name = entry.name.replace('\\', '/')
                if (entry.isDirectory) continue
                if (name.startsWith("/") || name.split('/').any { it == ".." || it == "." || it.isEmpty() }) {
                    fresh.deleteRecursively()
                    throw Refused("The patch holds a bad file name.")
                }
                if (name == "patch.json") {
                    manifestText = zip.readBytes().toString(Charsets.UTF_8)
                } else {
                    val target = File(fresh, name)
                    target.parentFile?.mkdirs()
                    target.outputStream().use { out -> zip.copyTo(out) }
                }
            }
        }
        val manifest = try {
            parseManifest(manifestText ?: throw Refused("The patch has no manifest."))
        } catch (broken: org.json.JSONException) {
            fresh.deleteRecursively()
            throw Refused("The patch's manifest cannot be read.")
        } catch (none: Refused) {
            fresh.deleteRecursively()
            throw none
        }
        if (manifest.minPatcher.isNotEmpty() && Versions.isNewer(manifest.minPatcher, patcherVersion)) {
            fresh.deleteRecursively()
            throw Refused("This patch needs patcher ${manifest.minPatcher} or newer.")
        }
        val found = fresh.walkTopDown().filter { it.isFile }.map { it.relativeTo(fresh).invariantSeparatorsPath }.toSet()
        if (found != manifest.files.keys) {
            fresh.deleteRecursively()
            throw Refused("The patch's files are not the ones its manifest lists.")
        }
        for ((name, want) in manifest.files) {
            if (File(fresh, name).inputStream().use { sha256(it) } != want) {
                fresh.deleteRecursively()
                throw Refused("A file of the patch is not what its manifest says.")
            }
        }
        // The manifest is written last: PatchOverlay.active() looks for it.
        val current = File(root, "current")
        current.deleteRecursively()
        if (!fresh.renameTo(current)) throw Refused("The patch could not be put in place.")
        File(current, "patch.json").writeText(manifestText ?: "")
        return manifest
    }

    /** Download an offered bundle, check its size and sum, verify and install it. Blocks. */
    fun fetchAndInstall(context: Context, offer: PatchOffer, progress: (Long, Long) -> Unit = { _, _ -> }): Manifest {
        val target = File(context.cacheDir, "patch-download.zip")
        val connection = URL(offer.url).openConnection() as HttpURLConnection
        try {
            connection.connectTimeout = 15000
            connection.readTimeout = 30000
            if (connection.responseCode != 200) throw Refused("The patch could not be downloaded (HTTP ${connection.responseCode}).")
            var got = 0L
            connection.inputStream.use { input ->
                target.outputStream().use { out ->
                    val buffer = ByteArray(1 shl 16)
                    while (true) {
                        val count = input.read(buffer)
                        if (count < 0) break
                        out.write(buffer, 0, count)
                        got += count
                        if (got > offer.size.coerceAtLeast(1) + (1 shl 20)) throw Refused("The patch is larger than the release file says.")
                        progress(got, offer.size)
                    }
                }
            }
        } finally {
            connection.disconnect()
        }
        try {
            if (offer.sha256.isNotEmpty() && target.inputStream().use { sha256(it) } != offer.sha256) {
                throw Refused("The downloaded patch is not the file the release file names.")
            }
            return install(context, target, offer.signature.ifEmpty { fetchSignature(offer.url + ".sig") })
        } finally {
            target.delete()
        }
    }

    /** The detached signature that lies beside a bundle (a few hundred bytes of base64). */
    private fun fetchSignature(address: String): String {
        val connection = URL(address).openConnection() as HttpURLConnection
        try {
            connection.connectTimeout = 15000
            connection.readTimeout = 30000
            if (connection.responseCode != 200) throw Refused("The patch's signature could not be downloaded (HTTP ${connection.responseCode}).")
            val text = StringBuilder()
            connection.inputStream.use { input ->
                val buffer = ByteArray(1024)
                while (text.length < 8192) {
                    val count = input.read(buffer)
                    if (count < 0) break
                    text.append(String(buffer, 0, count, Charsets.US_ASCII))
                }
            }
            return text.toString().trim()
        } finally {
            connection.disconnect()
        }
    }

    /** Go back to the patch this app carries. */
    fun remove(context: Context) {
        PatchOverlay.dir(context).deleteRecursively()
    }
}
