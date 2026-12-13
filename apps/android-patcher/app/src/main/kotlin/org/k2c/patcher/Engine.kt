// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import android.content.Context
import android.content.Intent
import android.os.SystemClock
import java.io.File
import java.io.InputStream
import java.io.OutputStream

/** One stage of a run, as the screens show it. */
data class StageView(
    val id: String,
    val title: String,
    val status: String,
    val done: Long,
    val total: Long,
    val text: String,
    val ms: Long,
    val peakKb: Long,
    val rssKb: Long,
    val exit: Int,
    val runs: Int,
    /** Not run: nothing it reads had changed since it last ran, and its results were there. */
    val skipped: Boolean = false,
    /** The targets this stage is part of: "android", "web", or both (the shared stages). */
    val targets: List<String> = listOf("android"),
) {
    val share: Float get() = if (status == "done") 1f else if (total > 0) (done.toFloat() / total).coerceIn(0f, 1f) else 0f
}

/** A run as the screens show it: an immutable copy of the engine's record, made off the main thread. */
data class RunView(
    val status: String = "idle",
    val kind: String = "build",
    val target: String = "android",
    val source: String = "local",
    val stages: List<StageView> = emptyList(),
    val overall: Float = 0f,
    val elapsedMs: Long = 0,
    /** Time left, or -1 while it cannot be said. */
    val leftMs: Long = -1,
    val current: String = "",
    val error: String = "",
    val jobs: Int = 1,
    val deviceClass: String = "low",
    val resumes: Int = 0,
    /** A pipeline works in this process right now. */
    val live: Boolean = false,
    val quietSeconds: Long = 0,
    val childPid: Int = 0,
    val generics: String = "",
    val freeAtStart: Long = 0,
    val hasApk: Boolean = false,
    val hasBundle: Boolean = false,
    val apkBytes: Long = 0,
) {
    /**
     * A run of both targets, half by half: "done", "failed" or "waiting" for the stages that only
     * that target has. A shared stage that failed counts for both halves.
     */
    fun half(target: String): String {
        val own = stages.filter { target in it.targets }
        return when {
            own.any { it.status == "failed" } -> "failed"
            own.isNotEmpty() && own.all { it.status == "done" } -> "done"
            else -> "waiting"
        }
    }

    val running: Boolean get() = status == "running"
    val failed: Boolean get() = status == "failed"
    val done: Boolean get() = status == "done"
    val currentStage: StageView? get() = stages.firstOrNull { it.id == current }
}

/**
 * The game copy on the device as step 2, step 3 and the build screen show it. [state]: "checked"
 * (it passed the check against the pin), "anyway" (it did not, and the player chose to use it),
 * "unchecked" (not checked yet, or it did not pass) or "no copy". [wrong]: the copy a build would
 * use is known not to be the pinned one (a check of it failed, or its assembly says another
 * version); an unchecked copy that may well be right is not. [version]: what the copy is known to
 * be ("" when that cannot be told). [pinned]: the version this patcher builds. [bytes]: the size of
 * every copy known not to match: what "Delete the old copy" deletes (0: nothing to offer).
 */
data class CopyView(val state: String, val version: String, val pinned: String, val bytes: Long, val wrong: Boolean = false) {
    val found: Boolean get() = state != "no copy"
    val checked: Boolean get() = state == "checked"
}

/** How long a build will take before it starts: [ms] (-1: no figures), what the figure rests on, and whether step 5 should measure first. */
data class Prediction(val ms: Long, val from: String, val measure: Boolean)

/** What the device check found. */
data class DeviceView(
    val ramGib: Double,
    val cores: Int,
    val chip: String,
    val freeGib: Double,
    val requiredGib: Double,
    val classId: String,
    val classTitle: String,
    val jobs: Int,
    val diskBackedHeap: Boolean,
    val warn: Boolean,
) {
    val enoughStorage: Boolean get() = freeGib >= requiredGib
}

/** A step of the Steam sign-in, for the screen. */
data class SteamStep(val outcome: Int, val message: String) {
    val signedIn: Boolean get() = outcome == SIGNED_IN
    val waiting: Boolean get() = outcome == WAITING
    val wantsCode: Boolean get() = outcome == NEEDS_CODE

    companion object {
        const val SIGNED_IN = 0
        const val NEEDS_CODE = 1
        const val REFUSED = 2
        const val NOT_AVAILABLE = 3
        const val WAITING = 4
    }
}

/**
 * A fresh look at the account's licences: the new [summary], or why there is none: Steam was
 * out of reach ([offline]; what was known before still holds), the kept sign-in is no longer
 * accepted ([gone]), or another refusal in [message].
 */
data class SteamCheck(val summary: String?, val offline: Boolean = false, val gone: Boolean = false, val message: String = "")

/** Switches a test passes with the start of a run (the stand-in tool's behaviour, another memory size). */
data class TestSwitches(
    val fakeSpeed: Double = 1.0,
    val failStage: String = "",
    val failAt: Int = -1,
    val fakeRamGib: Double = 0.0,
)

/**
 * What step 3 fetches for a target besides the game: Unity's files (named, with the bytes read
 * from Unity's server: only the wanted pieces of its installers, as `python -m k2c.unityfetch fetch
 * --target <target> --report` counted them in `bytes_downloaded`, 2026-12-08; `plan` gives a few MB
 * less, before the fetcher groups the ranges). The browser build's programs and their libraries
 * are inside the app.
 */
data class Downloads(val unityWhat: String, val unityMb: Int) {
    companion object {
        fun forTarget(target: String): Downloads = when (target) {
            "web" -> Downloads("Unity's IL2CPP tools, its WebGL player with Emscripten, and the sound library of its Android player",
                148)
            "both" -> Downloads("Unity's IL2CPP tools, its Android player, and its WebGL player with Emscripten", 152)
            else -> Downloads("Unity's IL2CPP tools and its Android player", 51)
        }
    }
}

/**
 * The engine as the screens see it. The engine itself is the Java beside this file (pipeline,
 * service, tools, Steam, signing key); its classes are package-private, and this is the one door.
 */
object Engine {
    const val DOWNLOAD_STAGES = "source,tools,unity,webtools"
    /** The stages step 5 runs before it tells the time: the tools (usually left out, they are there) and the calibration. */
    const val MEASURE_STAGES = "tools,calibrate"

    fun debuggable(context: Context): Boolean = Tools.debuggable(context)

    private var defsCache: Pair<String, LinkedHashMap<String, StageDef>>? = null

    /** The stage list in use, read once per list (the screens ask for it twice a second). */
    @Synchronized
    private fun defs(context: Context): LinkedHashMap<String, StageDef> {
        val name = StageDef.asset(context)
        defsCache?.let { if (it.first == name) return it.second }
        return StageDef.loadAll(context).also { defsCache = name to it }
    }

    /** Whether the stage list in use is the real build (the stand-in list of the tests fetches nothing). */
    fun realPipeline(context: Context): Boolean {
        val unity = defs(context)["unity"] ?: return false
        return unity.builtin() && unity.command[0].endsWith(":unity")
    }

    fun run(context: Context): RunView {
        val state = Runs.current(context)
        val live = Runs.live() != null
        val all = defs(context)
        val failed = state.status == RunState.FAILED
        val elapsed = if (live && !failed) state.activeBase + (SystemClock.elapsedRealtime() - state.segmentStart) else state.activeMs
        val overall = state.overall(all)
        val estimate = Estimate.get(context)
        val left: Long = when {
            failed || state.status != RunState.RUNNING -> -1
            state.kind != "build" -> -1
            estimate != null -> estimate.leftMs(state)
            overall >= 0.03 -> (elapsed * (1 - overall) / overall).toLong()
            else -> -1
        }
        val apk = Runs.apk(context)
        return RunView(
            status = state.status,
            kind = state.kind,
            target = state.target,
            source = state.source,
            stages = state.stages.map { (id, stage) ->
                StageView(id, all[id]?.title ?: id, stage.status, stage.done, stage.total, stage.text, stage.ms,
                    stage.peakKb, stage.rssKb, stage.exit, stage.runs, stage.skipped, all[id]?.targets?.toList() ?: listOf("android"))
            },
            overall = overall.toFloat().coerceIn(0f, 1f),
            elapsedMs = elapsed,
            leftMs = left,
            current = state.current,
            error = state.error,
            jobs = state.jobs,
            deviceClass = state.deviceClass,
            resumes = state.resumes,
            live = live,
            quietSeconds = ((System.currentTimeMillis() - state.lastOutputAtMs) / 1000).coerceAtLeast(0),
            childPid = state.childPid,
            generics = state.generics,
            freeAtStart = state.freeAtStart,
            hasApk = apk.isFile,
            hasBundle = Runs.bundle(context).isFile,
            apkBytes = if (apk.isFile) apk.length() else 0,
        )
    }

    /** Start a whole build, or with [only] just the stages named (the download step; with [kind] "measure", step 5's calibration). */
    fun start(context: Context, target: String, source: String, only: String? = null, test: TestSwitches = TestSwitches(),
              kind: String? = null) {
        val intent = PatchService.start(context, target, source)
            .putExtra(PatchService.EXTRA_FAKE_SPEED, test.fakeSpeed)
            .putExtra(PatchService.EXTRA_FAIL_STAGE, test.failStage)
            .putExtra(PatchService.EXTRA_FAIL_AT, test.failAt)
            .putExtra(PatchService.EXTRA_FAKE_RAM, test.fakeRamGib)
        if (only != null) intent.putExtra(PatchService.EXTRA_ONLY, only)
        if (kind != null) intent.putExtra(PatchService.EXTRA_KIND, kind)
        InstallReceiver.setMessage(context, "")
        context.startService(intent)
    }

    /** Take up a run the process was killed in, or try a failed one again from where it stopped. */
    fun resume(context: Context) {
        context.startService(Intent(context, PatchService::class.java).setAction(PatchService.ACTION_RESUME))
    }

    /** Stop the run and remove what it built. Downloads (game copy, Unity's parts, tools) stay. */
    fun cancel(context: Context) {
        context.startService(Intent(context, PatchService::class.java).setAction(PatchService.ACTION_CANCEL))
    }

    fun device(context: Context, target: String, fakeRamGib: Double = 0.0): DeviceView {
        val check = DeviceCheck.read(context, target, fakeRamGib)
        return DeviceView(check.ramGib, check.cores, check.chip, check.freeGib, check.requiredFreeGib, check.classId,
            check.classTitle, check.jobs, check.diskBackedHeap, check.warn)
    }

    /**
     * The predicted length of a build on this device before it starts: only the stages that will
     * run count (a stage whose inputs have not changed since it last ran, and whose results are
     * there, is left out). [Prediction.measure]: the calibration has not run for this device and
     * these tools yet, so step 5 runs it first.
     */
    fun prediction(context: Context, target: String, source: String, fakeRamGib: Double = 0.0): Prediction {
        val estimate = Estimate.get(context) ?: return Prediction(-1, "", false)
        val all = defs(context)
        val state = PatchService.newState(context, all, target, source.ifEmpty { "local" }, null, "build", fakeRamGib)
        StageInputs.plan(context, all, state)
        val calibrate = state.stages["calibrate"]
        val measure = calibrate != null && !calibrate.skipped
        val from = if (state.speedFactor > 0) StageRecord.speedFrom(context).ifEmpty { "sample" } else "class"
        return Prediction(estimate.leftMs(state), from, measure)
    }

    /** Which stages a build would leave out now, and which it would run (tests and the log). */
    fun plan(context: Context, target: String, source: String): Pair<List<String>, List<String>> {
        val all = defs(context)
        val state = PatchService.newState(context, all, target, source.ifEmpty { "local" }, null, "build", 0.0)
        val skipped = StageInputs.plan(context, all, state)
        return skipped.toList() to state.stages.keys.filter { it !in skipped }
    }

    /**
     * Whether step 3 is finished for [target]: no download stage of that target (the game copy,
     * the tools, Unity's parts, the browser tools) would run again. Step 3 says Done only then,
     * and Update and step 5 send the player to step 3 otherwise, so a build never downloads.
     */
    fun downloadsReady(context: Context, target: String, source: String): Boolean {
        // A copy that neither passed the check nor has the player's word is never ready: step 3's
        // source stage checks it (cheap here: the check's record only, never hashing). The
        // decision itself is StageInputs.downloadsReady, which the PC tests call.
        val pin = LocalDepot.pin(context)
        val copy = LocalDepot.find(context)
        val steam = LocalDepot.steamRoute(context, source.ifEmpty { "local" })
        val wanted = DOWNLOAD_STAGES.split(",").toSet()
        val willRun = if (CopyCheck.accepted(copy, pin, steam)) plan(context, target, source).second else listOf("source")
        return StageInputs.downloadsReady(copy, pin, steam, willRun, wanted)
    }

    // ---- the game copy ----

    fun localDepot(context: Context): File? = LocalDepot.find(context)

    /** The source stage's exit code for a copy that is not the pinned version. */
    const val COPY_MISMATCH = Pipeline.EXIT_COPY

    /** The copy a build would use and the state of its check. [readVersion] reads the copy's version (a few MB): off the main thread. */
    fun copyView(context: Context, source: String, readVersion: Boolean): CopyView {
        val pin = LocalDepot.pin(context)
        val copy = LocalDepot.find(context)
        val state = CopyCheck.status(copy, pin, !LocalDepot.steamRoute(context, source.ifEmpty { "local" }))
        val wrongCopies = if (readVersion) CopyCheck.wrongCopies(LocalDepot.copies(context), pin) else emptyList()
        val version = when {
            copy == null -> ""
            state == CopyCheck.CHECKED -> pin?.gameVersion ?: ""
            CopyCheck.failed(copy, pin) -> CopyCheck.failedVersion(copy)
            state == CopyCheck.USED_ANYWAY -> CopyCheck.anywayVersion(copy)
            // Only the assembly's constant: Info.plist is not kept up to date by the game's builds.
            readVersion -> GameVersion.fromAssembly(File(copy, GameVersion.MANAGED + GameVersion.ASSEMBLY)) ?: ""
            else -> ""
        }
        return CopyView(state, version, pin?.gameVersion ?: BuildConfig.GAME_VERSION, wrongCopies.sumOf { Shared.size(it) },
            copy != null && copy in wrongCopies)
    }

    /**
     * "Delete the old copy": every copy known not to match goes (a check of it failed, the player
     * chose to use it anyway, or its assembly says another version), with its files of the check.
     * A copy that passed or was never checked stays. Refused (false) while a run works, and false
     * with nothing changed when no copy is known not to match. The run
     * that stopped at the copy is ended (it cannot go on without one), and the source stage counts
     * as not done.
     */
    fun deleteWrongCopies(context: Context): Boolean {
        if (Runs.live() != null) return false
        val pin = LocalDepot.pin(context)
        val wrong = CopyCheck.wrongCopies(LocalDepot.copies(context), pin)
        if (wrong.isEmpty()) return false
        val state = Runs.current(context)
        if (state.status == RunState.FAILED || state.status == RunState.RUNNING) {
            // Its logs stay; the work of a stopped build cannot go on with another copy.
            Runs.delete(File(Runs.runDir(context), "work"))
            Runs.stateFile(context).delete()
        }
        forgetFrom(context, "source")
        for (copy in wrong) Runs.delete(copy)
        return true
    }

    /** "Build with it anyway": the player's word for the copy a build would use, as it is now. False when there is no copy. */
    fun useCopyAnyway(context: Context): Boolean {
        val pin = LocalDepot.pin(context) ?: return false
        val copy = LocalDepot.find(context) ?: return false
        return try {
            CopyCheck.allowAnyway(copy, pin, GameVersion.of(copy))
            true
        } catch (failed: java.io.IOException) {
            false
        }
    }

    /** The browser build may be chosen (PatchService.browserOffered). */
    fun browserOffered(context: Context): Boolean = PatchService.browserOffered(context)

    fun depotFolder(context: Context): File = RealSteamSource.depotFolder(context)

    const val DEPOT_MARKER = "KingdomTwoCrowns.app/Contents/Resources/Data/Managed/Assembly-CSharp.dll"

    // ---- Steam ----

    private fun steam(context: Context) = RealSteamSource.get(context)

    fun steamSignedIn(context: Context): Boolean = steam(context).signedIn()

    fun steamSummary(context: Context): String? = steam(context).ownedSummary()

    /** Read the account's licences again with the kept sign-in. Blocks for a moment. */
    fun steamRecheck(context: Context): SteamCheck = try {
        SteamCheck(steam(context).recheck())
    } catch (refused: SteamBackend.Refused) {
        if (refused.reason == SteamBackend.Refused.EXPIRED) SteamCheck(null, gone = true)
        else SteamCheck(null, message = refused.message ?: "")
    } catch (failed: java.io.IOException) {
        SteamCheck(null, offline = true)
    } catch (failed: RuntimeException) {
        SteamCheck(null, offline = true)
    }

    /** A run works in this process now (its download may be using the Steam sign-in). */
    fun runLive(): Boolean = Runs.live() != null

    /** [password] is wiped here after the call. */
    fun steamSignIn(context: Context, account: String, password: CharArray, code: String): SteamStep {
        try {
            val answer = steam(context).signIn(account, password, code)
            return SteamStep(answer.outcome, answer.message)
        } finally {
            password.fill('\u0000')
        }
    }

    fun steamWaitForApproval(context: Context, millis: Long): SteamStep {
        val answer = steam(context).waitForApproval(millis)
        return SteamStep(answer.outcome, answer.message)
    }

    fun steamSignOut(context: Context) = steam(context).signOut()

    /** Give up the sign-in that waits for the approval or a code. */
    fun steamCancel(context: Context) = steam(context).cancel()

    /** Test build: the made-up Steam on or off. True when that changed (a kept sign-in is then deleted). */
    fun steamUseFake(context: Context, on: Boolean): Boolean = steam(context).useFake(on)

    fun steamProbe(context: Context) {
        steam(context).probeAnonymous()
    }

    // ---- results ----

    fun apk(context: Context): File = Runs.apk(context)

    fun bundle(context: Context): File = Runs.bundle(context)

    const val BUNDLE_NAME = "game.k2cweb"     // Runs.BUNDLE_NAME: the file the Play page opens

    /** Hand the built APK to Android's installer; blocks while it copies. [progress]: 0 to 1. */
    fun install(context: Context, progress: (Double) -> Unit) {
        InstallReceiver.install(context.applicationContext, Runs.apk(context)) { share -> progress(share) }
    }

    fun installMessage(context: Context): String = InstallReceiver.lastMessage(context)

    /** Remove the built files (the APK is as big as the game), in private storage and in the public folder. */
    fun deleteResults(context: Context) {
        Runs.deleteResults(context)
    }

    /** Remove what the download step fetched: the game copy and Unity's parts. The tools stay. */
    fun deleteDownloads(context: Context) {
        deleteGameCopies(context)
        forgetFrom(context, "unity")
        Runs.delete(PhoneBuildConfig.unityRoot(context))
    }

    // ---- storage: what is kept where (Shared), and deleting it ----

    /** Stages from [id] on are not current any more: the next run runs them. */
    private fun forgetFrom(context: Context, id: String) {
        val all = defs(context)
        StageRecord.forget(context, StagePlan.dependents(all.values, id) + id)
    }

    /** The public folder is used (Android 11 and later, or 9 and 10 with the storage permission). */
    fun sharedUsable(context: Context): Boolean = Shared.usable(context)

    /** Android 9 and 10 without the storage permission. */
    fun sharedNeedsPermission(context: Context): Boolean = Shared.needsPermission(context)

    /** "Download/K2C_Patcher". */
    fun sharedFolder(): String = Shared.shownRoot()

    /** The game folder holds files an earlier install made, which this one cannot read. */
    fun sharedHidden(context: Context): Boolean = Shared.hidden(context)

    fun allFilesAccess(): Boolean = Shared.allFilesAccess()

    /** The folder the game copy is kept in now, as a file manager shows it ("Download/K2C_Patcher/game"), or "" when private. */
    fun gameShown(context: Context): String = if (Shared.usable(context)) Shared.shownRoot() + "/" + Shared.gameName(context) else ""

    /** The next download goes into a new folder beside the unreadable one ("game-2"). Returns its name. */
    fun useNewGameFolder(context: Context): String {
        forgetFrom(context, "source")
        return Shared.useNewGameFolder(context)
    }

    fun markGameOwn(context: Context) = Shared.markGameOwn(context)

    fun importFolder(context: Context): File = Shared.importFolder(context)

    /** Make the public folder (with its .nomedia) before something is written into it. */
    fun prepareShared(context: Context) {
        if (Shared.usable(context)) {
            try {
                Shared.ensureRoot(context)
            } catch (failed: java.io.IOException) {
                // the write that follows says what is wrong
            }
        }
    }

    /** Every game copy this app keeps: in each place [LocalDepot.places] looks. */
    fun deleteGameCopies(context: Context) {
        forgetFrom(context, "source")
        for (place in LocalDepot.places(context)) Runs.delete(place)
    }

    /** What the storage section lists. Walks the folders: call it off the main thread. */
    fun storage(context: Context, source: String): Storage.Found {
        val state = Runs.current(context)
        val stopped = Runs.live() == null && state.kind == "build" &&
            (state.status == RunState.FAILED || state.status == RunState.CANCELLED || state.status == RunState.RUNNING)
        val apk = Runs.apk(context)
        val shared = Shared.usable(context)
        // The copy a build uses, and apart from it every other copy (old ones, that an earlier
        // version or a test left in another place). Which copy is used is known only once it
        // passed the check or the player chose it: before that, every copy counts as game files
        // and none is offered as "other" (it might be the good one).
        val pin = LocalDepot.pin(context)
        val used = LocalDepot.find(context)
        val places = LocalDepot.places(context).toList()
        val known = CopyCheck.knownInUse(used, pin)
        val filled = places.filter { Shared.size(it) > 0 }
        return Storage.Found(
            game = if (known) Shared.size(used) else filled.sumOf { Shared.size(it) },
            otherGame = CopyCheck.otherPlaces(places, used, pin).sumOf { Shared.size(it) },
            // The folder is named for the copy in use only when it is known, or when only one place holds files.
            gameWhere = when {
                known && used != null -> shownPlace(context, used)
                filled.size == 1 -> shownPlace(context, filled[0])
                filled.size > 1 -> Storage.SEVERAL
                else -> ""
            },
            gameFromSteam = source != "local",
            apk = if (apk.isFile) apk.length() else 0,
            apkName = if (apk.isFile && shared && apk.parentFile == Shared.root(context)) apk.name else "",
            bundle = Runs.bundle(context).let { if (it.isFile) it.length() else 0 },
            bundleShared = shared && Runs.bundle(context).parentFile == Shared.root(context),
            tools = Shared.size(Tools.dir(context)),
            unity = Shared.size(PhoneBuildConfig.unityRoot(context)),
            work = if (stopped) Shared.size(File(Runs.runDir(context), "work")) else 0,
            folder = if (shared) Shared.shownRoot() else "",
            gameFolder = if (shared) Shared.gameName(context) else "",
        )
    }

    /** Where a copy's folder is, as the Storage page says it. */
    private fun shownPlace(context: Context, place: File): String = when {
        Shared.usable(context) && place == Shared.game(context) -> Shared.shownRoot() + "/" + Shared.gameName(context)
        place == Shared.privateGame(context) -> Storage.PRIVATE
        else -> "Android/data/${context.packageName}/files/depot"
    }

    /** Delete one item of the storage section ([Storage.Item.id]). Never the signing key. */
    fun deleteItem(context: Context, id: String) {
        when (id) {
            "game" -> deleteGameCopies(context)
            "game_other" -> {
                // Asked again here: nothing goes unless the copy a build uses is known.
                val others = CopyCheck.otherPlaces(LocalDepot.places(context).toList(), LocalDepot.find(context), LocalDepot.pin(context))
                for (place in others) Runs.delete(place)
            }
            "apk" -> {
                Runs.delete(Runs.builtApk(context))
                for (file in Shared.builtApks(context)) file.delete()
            }
            "bundle" -> {
                Runs.delete(Runs.builtBundle(context))
                Shared.bundle(context)?.delete()
            }
            "tools" -> {
                forgetFrom(context, "tools")
                Runs.delete(Tools.dir(context))
            }
            "unity" -> {
                forgetFrom(context, "unity")
                Runs.delete(PhoneBuildConfig.unityRoot(context))
            }
            "work" -> {
                // The stopped build cannot go on without its work: it is forgotten, its logs stay.
                if (Runs.live() == null) {
                    Runs.delete(File(Runs.runDir(context), "work"))
                    Runs.stateFile(context).delete()
                }
            }
        }
    }

    // ---- the signing key ----

    fun keyFingerprint(context: Context): String = SigningKey.fingerprint(context)

    fun exportKey(context: Context, out: OutputStream, password: CharArray) {
        try {
            SigningKey.ensure(context)
            SigningKey.exportTo(context, out, password)
        } finally {
            password.fill('\u0000')
        }
    }

    fun importKey(context: Context, input: InputStream, password: CharArray) {
        try {
            SigningKey.importFrom(context, input, password)
        } finally {
            password.fill('\u0000')
        }
    }

    // ---- logs ----

    /** The stages' logs in the order of the run, the last [lines] lines of each. */
    /**
     * The last [lines] non-empty lines of one stage's log (the build screen's log card); none when
     * it has no log yet. Only the file's last 16 KB are read: a compile stage's log grows to
     * megabytes, and the card asks every two seconds.
     */
    fun stageLog(context: Context, id: String, lines: Int): List<String> {
        if (id.isEmpty()) return emptyList()
        val file = File(Runs.logDir(context), "$id.log")
        if (!file.isFile) return emptyList()
        val text = try {
            java.io.RandomAccessFile(file, "r").use { input ->
                val from = (input.length() - 16_384).coerceAtLeast(0)
                val bytes = ByteArray((input.length() - from).toInt())
                input.seek(from)
                input.readFully(bytes)
                val all = String(bytes, Charsets.UTF_8)
                if (from > 0) all.substringAfter('\n') else all      // the first line may be cut
            }
        } catch (unreadable: java.io.IOException) {
            return emptyList()
        }
        return text.lineSequence().filter { it.isNotBlank() }.toList().takeLast(lines)
    }

    fun log(context: Context, lines: Int): String {
        val all = StringBuilder()
        for (id in defs(context).keys) {
            val file = File(Runs.logDir(context), "$id.log")
            if (!file.isFile) continue
            val tail = ArrayDeque<String>()
            try {
                file.bufferedReader().useLines { rows ->
                    for (row in rows) {
                        tail.addLast(row)
                        if (tail.size > lines) tail.removeFirst()
                    }
                }
            } catch (unreadable: java.io.IOException) {
                tail.addLast("(this log cannot be read: ${unreadable.message})")
            }
            if (tail.isNotEmpty()) all.append("== ").append(id).append(" ==\n")
            for (row in tail) all.append(row).append('\n')
        }
        all.append(steamLog(context, lines))
        return if (all.isEmpty()) "No log yet." else all.toString()
    }

    /**
     * The last [lines] lines of the Steam sign-in's and download's own log (files/steam/steam.log),
     * which says why Steam refused something. The account name, the password, codes and tokens
     * never reach that file (Redactor).
     */
    private fun steamLog(context: Context, lines: Int): String {
        val file = File(File(context.filesDir, "steam"), "steam.log")
        if (!file.isFile) return ""
        val tail = ArrayDeque<String>()
        try {
            file.bufferedReader().useLines { rows ->
                for (row in rows) {
                    tail.addLast(row)
                    if (tail.size > lines) tail.removeFirst()
                }
            }
        } catch (unreadable: java.io.IOException) {
            tail.addLast("(this log cannot be read: ${unreadable.message})")
        }
        return if (tail.isEmpty()) "" else "== steam ==\n" + tail.joinToString("\n") + "\n"
    }

    /** Everything a bug report needs: every log in full and the run's record. */
    fun wholeLog(context: Context): String =
        log(context, Int.MAX_VALUE) + "\n== state ==\n" + Runs.current(context).toJson().toString() + "\n"

    // ---- test switches (the debuggable build honours the ones that change what is built) ----

    /** Keep a switch of the build for the service to read at a run's start; "" or "-" removes it. */
    fun setSwitch(context: Context, name: String, value: String?) {
        if (value == null) return
        val switches = context.getSharedPreferences("switches", Context.MODE_PRIVATE).edit()
        if (value.isEmpty() || value == "-") switches.remove(name) else switches.putString(name, value)
        switches.commit()
    }

    fun setFlag(context: Context, name: String, on: Boolean) {
        context.getSharedPreferences("switches", Context.MODE_PRIVATE).edit().putBoolean(name, on).commit()
    }

    fun switch(context: Context, name: String): String =
        context.getSharedPreferences("switches", Context.MODE_PRIVATE).getString(name, "") ?: ""

    val PIPELINE_SWITCH: String get() = StageDef.PIPELINE_SWITCH
}
