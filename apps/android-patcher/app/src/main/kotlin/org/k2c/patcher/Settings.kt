// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import android.content.Context
import android.content.SharedPreferences
import android.content.pm.PackageManager
import org.json.JSONObject
import java.io.File

/**
 * What the player chose, kept between starts. The engine reads three of these itself when a run
 * starts: "unity_consent" and "jobs_override" from the "choices" preferences, "relay" and
 * "generics" from the "switches" preferences.
 */
class Choices(private val context: Context) {
    private val prefs: SharedPreferences = context.getSharedPreferences("choices", Context.MODE_PRIVATE)
    private val switches: SharedPreferences = context.getSharedPreferences("switches", Context.MODE_PRIVATE)

    /** "android", "web" or "both"; always "android" while the build does not offer the browser build. */
    var target: String
        get() = (prefs.getString("target", "android") ?: "android").let { if (it != "android" && !Engine.browserOffered(context)) "android" else it }
        set(value) = prefs.edit().putString("target", value).apply()

    /** "steam" (the sign-in route) or "local" (a copy the player brought). */
    var source: String
        get() = prefs.getString("source", "") ?: ""
        set(value) = prefs.edit().putString("source", value).apply()

    var unityConsent: Boolean
        get() = prefs.getBoolean("unity_consent", false)
        set(value) {
            prefs.edit().putBoolean("unity_consent", value).commit()
        }

    /** What the player typed in step 4: a host, a host with port, or a full ws(s) address. */
    var server: String
        get() = prefs.getString("server", BuildConfig.DEFAULT_SERVER) ?: BuildConfig.DEFAULT_SERVER
        set(value) {
            val text = value.trim().ifEmpty { BuildConfig.DEFAULT_SERVER }
            prefs.edit().putString("server", text).apply()
            switches.edit().putString("relay", ServerCheck.relayAddress(text)).commit()
        }

    /** "system", "light", "dark" or "black". */
    var theme: String
        get() = prefs.getString("theme", "system") ?: "system"
        set(value) = prefs.edit().putString("theme", value).apply()

    var dynamicColour: Boolean
        get() = prefs.getBoolean("dynamic_colour", true)
        set(value) = prefs.edit().putBoolean("dynamic_colour", value).apply()

    /** "" (the device class decides: full sharing), "full" or "default". */
    var generics: String
        get() = switches.getString("generics", "") ?: ""
        set(value) {
            if (value.isEmpty()) switches.edit().remove("generics").commit() else switches.edit().putString("generics", value).commit()
        }

    /** 0: the device check decides. */
    var jobsOverride: Int
        get() = prefs.getInt("jobs_override", 0)
        set(value) = prefs.edit().putInt("jobs_override", value.coerceIn(0, 16)).apply()

    var updateCheck: Boolean
        // On in a player's build; a test build is made with it off (`--no-update-check`), so it
        // asks nobody from its first start until a test points it at a stand-in.
        get() = prefs.getBoolean("update_check", BuildConfig.UPDATE_CHECK)
        set(value) = prefs.edit().putBoolean("update_check", value).apply()

    /** A release.json address asked before the server's; "" in the project's builds (only the server's is asked). */
    var releaseUrl: String
        get() = prefs.getString("release_url", BuildConfig.RELEASE_URL) ?: BuildConfig.RELEASE_URL
        set(value) = prefs.edit().putString("release_url", value.trim()).apply()

    /** Android 13 and later: the notification permission was asked for once (step 3 or 5). */
    var notificationsAsked: Boolean
        get() = prefs.getBoolean("notifications_asked", false)
        set(value) = prefs.edit().putBoolean("notifications_asked", value).apply()

    var batteryAsked: Boolean
        get() = prefs.getBoolean("battery_asked", false)
        set(value) = prefs.edit().putBoolean("battery_asked", value).apply()

    /** Make sure the engine has a relay address even when step 4 was never opened. */
    fun ensureRelay() {
        if (!switches.contains("relay")) switches.edit().putString("relay", ServerCheck.relayAddress(server)).commit()
    }
}

/** What is known about the game this patcher built last and about the one installed. */
data class BuildRecord(
    /** "2.5.3-0.2.0" of the last finished build, or "". */
    val built: String = "",
    val builtAtMs: Long = 0,
    val builtGame: String = "",
    val builtPatch: String = "",
    /** Version name of the installed game ("org.k2c.port"), or "" when it is not installed. */
    val installed: String = "",
    val hasApk: Boolean = false,
    val hasBundle: Boolean = false,
    /** The DLC app ids the last build was made with (its report), or null without a report. */
    val builtDlc: List<Int>? = null,
    /** The DLC app ids the signed-in account owns as last read from Steam, or null when not signed in. */
    val ownedDlc: List<Int>? = null,
    /** The last build was made from a game copy that did not pass the check (the player chose to use it anyway). */
    val builtAnyway: Boolean = false,
    /** That copy's version as the check read it, or "". */
    val builtAnywayFrom: String = "",
) {
    /** The patch of the installed game: its version name is "GAME-PATCH", or the patch version alone. */
    val installedPatch: String get() = installed.substringAfter('-', installed)

    companion object {
        const val GAME_PACKAGE = "org.k2c.port"

        fun read(context: Context): BuildRecord {
            var built = ""
            var game = ""
            var patch = ""
            var at = 0L
            var builtDlc: List<Int>? = null
            val report = File(context.filesDir, "out/k2c-port.json")
            if (report.isFile) {
                try {
                    val json = JSONObject(report.readText())
                    game = json.optString("game_version")
                    patch = json.optString("port_version")
                    if (game.isNotEmpty() && patch.isNotEmpty()) built = "$game-$patch"
                    at = report.lastModified()
                    json.optJSONArray("owned_dlc")?.let { list -> builtDlc = (0 until list.length()).map { list.getInt(it) } }
                } catch (broken: Exception) {
                    // an unreadable report is no report
                }
            }
            val installed = try {
                context.packageManager.getPackageInfo(GAME_PACKAGE, 0).versionName ?: ""
            } catch (absent: PackageManager.NameNotFoundException) {
                ""
            }
            val ownedDlc = try {
                val owned = File(context.filesDir, "steam/owned.json")
                if (!owned.isFile || !Engine.steamSignedIn(context)) null
                else JSONObject(owned.readText()).getJSONArray("dlc").let { list -> (0 until list.length()).map { list.getInt(it) } }
            } catch (broken: Exception) {
                null
            }
            var anyway = false
            var anywayFrom = ""
            try {
                val note = File(context.filesDir, "out/" + Pipeline.COPY_NOTE)
                if (note.isFile) {
                    val json = JSONObject(note.readText())
                    anyway = json.optBoolean("use_anyway")
                    anywayFrom = json.optString("copy_version")
                }
            } catch (broken: Exception) {
                // an unreadable note says nothing
            }
            return BuildRecord(built, at, game, patch, installed, Engine.apk(context).isFile, Engine.bundle(context).isFile,
                builtDlc, ownedDlc, anyway, anywayFrom)
        }
    }
}

/** Version numbers as tags and version names write them: numeric parts, "v" optional, a missing part is 0. */
object Versions {
    /** The numeric parts of "v0.1.2" or "0.1", or null for anything else. */
    fun parse(text: String?): List<Int>? {
        val s = text?.trim()?.removePrefix("v")?.removePrefix("V") ?: return null
        if (s.isEmpty()) return null
        val parts = ArrayList<Int>()
        for (part in s.split('.')) {
            if (part.isEmpty() || part.length > 9 || part.any { it !in '0'..'9' }) return null
            parts.add(part.toInt())
        }
        return parts
    }

    /** A version that may carry a suffix after "-" or "+" ("0.1.1-dev"): its numbers, and whether it had one. */
    fun parseCurrent(text: String?): Pair<List<Int>, Boolean>? {
        val s = text?.trim() ?: return null
        val cut = s.indexOfFirst { it == '-' || it == '+' }
        if (cut == 0) return null
        val parts = parse(if (cut > 0) s.substring(0, cut) else s) ?: return null
        return parts to (cut > 0)
    }

    fun compare(a: List<Int>, b: List<Int>): Int {
        for (i in 0 until maxOf(a.size, b.size)) {
            val x = a.getOrElse(i) { 0 }
            val y = b.getOrElse(i) { 0 }
            if (x != y) return x.compareTo(y)
        }
        return 0
    }

    /** Whether [offered] is a later release than [current]; never when either does not parse. */
    fun isNewer(offered: String?, current: String?): Boolean {
        val wanted = parse(offered) ?: return false
        val (have, suffixed) = parseCurrent(current) ?: return false
        val order = compare(wanted, have)
        return order > 0 || (order == 0 && suffixed)
    }
}
