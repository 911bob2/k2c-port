// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import org.json.JSONObject
import java.net.HttpURLConnection
import java.net.URL

/**
 * The server step: what the player typed, as addresses, and the question "does it answer?".
 *
 * A closed server is written `KEY@host` (also `wss://KEY@host/...`, docs/services/relay.md "The
 * key"). The key is taken out of the address: the address goes into the build without it (the
 * mod's stamp refuses a user part, so a key is never baked into a game), and the player types
 * `KEY@host` once in the game's network panel, where the game keeps it. The health check never
 * sends the key.
 */
object ServerCheck {
    /** What a K2C relay's `/healthz` says it is. */
    const val SERVICE = "k2c-relay"

    /** The relay protocol the games this patcher builds speak (services/relay/PROTOCOL.md, k2c/version.py). */
    const val RELAY_PROTOCOL = 1

    /**
     * [reachable]: the server answers as a K2C relay this patcher's games can use. [needsKey]: it is
     * closed and the player typed no key.
     */
    data class Answer(val reachable: Boolean, val message: String, val needsKey: Boolean = false)

    /** The parts of what the player typed: the scheme of the relay, the key (or null), host and path. */
    private class Parts(val scheme: String, val key: String?, val hasAt: Boolean, val rest: String)

    private fun split(text: String): Parts {
        val s = text.trim().trimEnd('/')
        val (scheme, after) = when {
            s.startsWith("wss://") -> "wss" to s.removePrefix("wss://")
            s.startsWith("ws://") -> "ws" to s.removePrefix("ws://")
            s.startsWith("https://") -> "wss" to s.removePrefix("https://")
            s.startsWith("http://") -> "ws" to s.removePrefix("http://")
            else -> "wss" to s
        }
        val slash = after.indexOf('/').let { if (it < 0) after.length else it }
        val at = after.substring(0, slash).lastIndexOf('@')
        return if (at < 0) Parts(scheme, null, false, after)
        else Parts(scheme, after.substring(0, at).ifEmpty { null }, true, after.substring(at + 1))
    }

    /** A closed server's key: 16 to 128 printable ASCII characters without space, `@ / : ? # %` and backslash. */
    fun validKey(key: String): Boolean =
        key.length in 16..128 && key.all { it in '!'..'~' && it !in "@/:?#%\\" }

    /** The key the player typed in front of the host, or null. */
    fun key(text: String): String? = split(text).key

    /** The relay's address for the built game, without a key: `wss://host` unless the player wrote a scheme. */
    fun relayAddress(text: String): String {
        val parts = split(text)
        return "${parts.scheme}://${parts.rest}"
    }

    /** The same server over HTTP(S): where `/healthz` and `release.json` are. Never with the key. */
    fun httpAddress(text: String): String {
        val parts = split(text)
        val host = parts.rest.substringBefore('/')
        return (if (parts.scheme == "ws") "http://" else "https://") + host
    }

    /** Whether the text can be an address at all (a host, optionally a port and a path, optionally a key in front). */
    fun plausible(text: String): Boolean {
        val parts = split(text)
        if (parts.hasAt && (parts.key == null || !validKey(parts.key))) return false
        val host = parts.rest.substringBefore('/').substringBefore(':')
        return host.isNotEmpty() && host.all { it.isLetterOrDigit() || it == '.' || it == '-' } && !host.startsWith('.')
    }

    /**
     * What the relay's health answer means for the player. [health] is the parsed `/healthz` body
     * (`service`, `version`, `protocol`, `open`), null when it was not JSON.
     */
    fun describe(health: JSONObject?, keyGiven: Boolean): Answer {
        if (health == null) return Answer(false, "This address answers, but it is not a K2C Port server.")
        if (health.optString("service") != SERVICE) {
            return if (health.optString("status") == "ok" && health.has("version"))
                Answer(false, "This address answers as an older K2C Port server; its owner needs to update it.")
            else Answer(false, "This address answers, but it is not a K2C Port server.")
        }
        val version = health.optString("version").trim()
        val reachable = if (version.isEmpty()) "Reachable" else "Reachable, version $version"
        val protocol = health.opt("protocol")
        if (protocol == null) {
            return Answer(false, "This server does not name its relay protocol; this patcher builds games for protocol $RELAY_PROTOCOL.")
        }
        if (protocol !is Number || protocol.toDouble() != RELAY_PROTOCOL.toDouble()) {
            return Answer(false, "This server speaks relay protocol $protocol; this patcher builds games for protocol $RELAY_PROTOCOL.")
        }
        if (health.optBoolean("open", true)) return Answer(true, "$reachable.")
        return if (keyGiven)
            Answer(true, "$reachable. A closed server: the key is not built into the game; type the same KEY@host once in the game's network panel.")
        else Answer(true, "$reachable. This server needs a key: type it in front of the address, KEY@host.", needsKey = true)
    }

    /** Ask the server for its health. Blocks: call it off the main thread. */
    fun check(text: String, opener: (String) -> HttpURLConnection = { URL(it).openConnection() as HttpURLConnection }): Answer {
        if (!plausible(text)) return Answer(false, "This is not an address.")
        val address = httpAddress(text) + "/healthz"
        return try {
            val connection = opener(address)
            connection.connectTimeout = 8000
            connection.readTimeout = 8000
            connection.instanceFollowRedirects = false
            try {
                val code = connection.responseCode
                if (code != 200) return Answer(false, "No answer from this address (HTTP $code).")
                val body = connection.inputStream.bufferedReader().use { it.readText().take(4096) }
                val health = try {
                    JSONObject(body)
                } catch (notJson: Exception) {
                    null
                }
                describe(health, key(text) != null)
            } finally {
                connection.disconnect()
            }
        } catch (failed: Exception) {
            Answer(false, "No answer from this address.")
        }
    }
}
