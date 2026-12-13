// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import android.annotation.SuppressLint
import android.content.Context
import android.content.Intent
import android.net.Uri
import android.os.Bundle
import android.os.SystemClock
import androidx.activity.ComponentActivity
import androidx.activity.SystemBarStyle
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateListOf
import androidx.compose.runtime.mutableStateMapOf
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import kotlinx.coroutines.SupervisorJob
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext
import org.k2c.patcher.ui.PatcherApp

/**
 * What the screens show and do, kept outside the activity so that it outlives it: the place in
 * the flow, the run as last read from the engine, the technical panel's readings, and the
 * actions of the buttons. Everything slow happens on background threads; the fields the screens
 * read are Compose state and are only written on the main thread.
 */
class PatcherModel private constructor(val context: Context) {
    val choices = Choices(context)
    private val scope = CoroutineScope(SupervisorJob() + Dispatchers.Main.immediate)
    /** Step 2's sign-in: it outlives the screen (see SteamLogin). */
    val steam = SteamLogin(EngineSteam(context), SignInService.Holder(context), scope, Dispatchers.IO)
    /** The "download it yourself" step's copy and check: they outlive the screen too. */
    val copy = CopyImport()
    private val sampler = Vitals(context)
    private val prefs = context.getSharedPreferences("choices", Context.MODE_PRIVATE)

    /** The screens the player came through; the last one is on show. */
    val stack = mutableStateListOf(HOME)
    val screen: String get() = stack.last()

    var run by mutableStateOf(RunView())
        private set
    var vitals by mutableStateOf(VitalsSample())
        private set
    var record by mutableStateOf(BuildRecord())
        private set
    var release by mutableStateOf(ReleaseInfo())
        private set
    var patchVersion by mutableStateOf(BuildConfig.PATCH_VERSION)
        private set
    var theme by mutableStateOf(choices.theme)
    var dynamicColour by mutableStateOf(choices.dynamicColour)

    /** Tests: while true the screens draw nothing that moves, so a UI dump finds them idle. */
    var still by mutableStateOf(false)
        private set
    /** Tests: a zip in the app's own storage that the "download it yourself" step takes as if it had been picked. */
    var testImport by mutableStateOf<String?>(null)
    private var stillUntil = 0L
    private var startingUntil = 0L
    /** The engine's record as it was when a run was started from the screen. */
    private var startedFrom = ""
    var resumed = false
    var test = TestSwitches()
    /** What Android's installer last said about the APK handed to it (the result screen shows it). */
    var installNote by mutableStateOf("")
        private set
    /** Step 4's field while it is being edited (kept when the player looks at another step). */
    var serverDraft by mutableStateOf<String?>(null)
    /** Until the first settle(): this process has not shown a screen yet. */
    private var coldStart = true

    /** What [checkDownloads] found, by "target|source": an answer for other choices is never shown. */
    private val readyFor = mutableStateMapOf<String, Boolean>()

    /**
     * Step 3 is finished for the chosen target and source (the engine's plan: no download stage
     * would run again), or null until [checkDownloads] has worked it out for these choices.
     */
    val downloadsReady: Boolean? get() = readyFor[readyKey(choices.target, choices.source)]

    private fun readyKey(target: String, source: String) = "$target|${source.ifEmpty { "local" }}"

    /**
     * The run says it is running, but for 2 s nothing has run it: the service is gone and Android
     * did not start it again (the app was force-stopped, it crashed, the phone restarted). After a
     * kill Android starts the service again by itself and the run goes on (START_STICKY); a run
     * that is stalled waits for the player's Resume.
     */
    var stalled by mutableStateOf(false)
        private set
    private var deadSince = 0L

    init {
        choices.ensureRelay()
        steam.load()
        scope.launch { watch() }
    }

    private suspend fun watch() {
        var tick = 0
        var wasRunning = false
        while (true) {
            val next = withContext(Dispatchers.Default) { Engine.run(context) }
            val now = SystemClock.elapsedRealtime()
            still = now < stillUntil
            if (!still) {
                // Just after a start the engine's record is still the old run's: it is not shown,
                // unless it changed already (a run that failed at once is shown at once).
                val starting = now < startingUntil && !next.live && signature(next) == startedFrom
                if (!starting) {
                    if (next.live) startingUntil = 0
                    val before = run
                    run = next
                    if (next.running && !wasRunning) sampler.reset()
                    if (before.running && !next.running) finished(next)
                    wasRunning = next.running
                }
                val dead = run.running && !run.live && now >= startingUntil
                if (!dead) deadSince = 0L else if (deadSince == 0L) deadSince = now
                stalled = dead && now - deadSince >= 2000
                if (tick % 2 == 0 && (run.running || screen == BUILD)) {
                    val current = run
                    vitals = withContext(Dispatchers.Default) { sampler.sample(current) }
                }
                if (tick % 4 == 0 && screen == RESULT) {
                    val said = withContext(Dispatchers.IO) { Engine.installMessage(context) }
                    if (said != installNote) {
                        installNote = said
                        refreshRecord()                 // "The game is installed." also changes the installed version
                    }
                }
            }
            tick++
            delay(500)
        }
    }

    private fun finished(now: RunView) {
        if (now.kind == "prepare") {
            checkDownloads()
            return
        }
        if (now.kind == "measure") return          // step 5 reads the new figure itself
        if (now.done) {
            refreshRecord()
            if (screen == BUILD || screen == DETAILS) reset(HOME, RESULT)
        }
    }

    // ---- where in the flow ----

    fun go(next: String) {
        if (screen != next) stack.add(next)
    }

    fun back(): Boolean {
        if (stack.size <= 1) return false
        stack.removeAt(stack.size - 1)
        return true
    }

    fun reset(vararg screens: String) {
        stack.clear()
        stack.addAll(screens)
    }

    /** The screens to put back after Android closed the process (saved with the activity's state). */
    fun saveStack(): ArrayList<String> = ArrayList(stack)

    /** After the process was closed: the player's place again, if this process has not shown another yet. */
    fun restoreStack(saved: List<String>?) {
        if (!coldStart || saved.isNullOrEmpty()) return
        val known = saved.filter { it in SCREENS }
        if (known.isEmpty()) return
        stack.clear()
        stack.addAll(if (known.first() == HOME) known else listOf(HOME) + known)
        coldStart = false
        settle(false)
    }

    /**
     * Read the run's state. Opening the app always shows the home screen: a run that stopped or
     * was killed waits there for Resume and is never taken up by itself (a measurement of step 5
     * excepted, a few seconds that the screen waits for). [show] "run" or "signin": the player
     * tapped that notification, so its screen is put in front; otherwise the screen the player is
     * on stays as it is: coming back from the Steam app, a picker or the settings never moves them.
     */
    fun settle(navigate: Boolean, show: String? = null) {
        coldStart = false
        scope.launch {
            val state = withContext(Dispatchers.Default) { Engine.run(context) }
            if (SystemClock.elapsedRealtime() < startingUntil && !state.live && signature(state) == startedFrom) return@launch
            run = state
            if (show == "signin") {
                if (screen != SIGNIN) reset(HOME, TARGET, SIGNIN)
                return@launch
            }
            if (!navigate && show != "run") return@launch
            when {
                state.kind == "measure" -> if (state.running && screen != BUILD) reset(HOME, BUILD)
                state.kind == "prepare" -> if ((state.running || state.failed) && screen != DOWNLOAD) reset(*downloadStack())
                state.running || state.failed -> if (screen != BUILD && screen != DETAILS) reset(HOME, BUILD)
                state.done && state.kind == "build" -> if (screen != RESULT) reset(HOME, RESULT)
            }
        }
    }

    /** Step 3 with the steps before it behind it, so Back leads through step 2. */
    private fun downloadStack(): Array<String> =
        arrayOf(HOME, TARGET, if (choices.source == "steam") SIGNIN else MANUAL, DOWNLOAD)

    /** Step 5's "Go to step 3": the downloads this build needs are not all there. */
    fun toDownloads() = reset(*downloadStack())

    /** Work out whether step 3 is finished for the chosen target and source ([downloadsReady]). */
    fun checkDownloads() {
        val target = choices.target
        val source = choices.source
        scope.launch {
            val ready = withContext(Dispatchers.Default) { Engine.downloadsReady(context, target, source) }
            readyFor[readyKey(target, source)] = ready
        }
    }

    /**
     * Home's Update: step 5 when step 3 is finished for the last build's choices, else step 3
     * (a download never runs inside the build).
     */
    fun update() {
        val target = choices.target
        val source = choices.source
        scope.launch {
            val ready = withContext(Dispatchers.Default) { Engine.downloadsReady(context, target, source) }
            readyFor[readyKey(target, source)] = ready
            if (ready) go(BUILD) else reset(*downloadStack())
        }
    }

    /**
     * Home's Resume: take up the run that stopped or was stalled, on its own screen, with the
     * answers it was started with. A download that stopped for the sign-in opens step 2 instead
     * (trying again would fail the same way).
     */
    fun resumeRun() {
        val kind = run.kind
        if (kind == "build" && tooOld) return
        if (run.target.isNotEmpty()) choices.target = run.target
        if (run.source.isNotEmpty()) choices.source = run.source
        if (kind == "prepare" && run.failed && Wording.needsStep2(run.error)) {
            reset(HOME, TARGET, SIGNIN)
            return
        }
        retry()
        if (kind == "prepare") reset(*downloadStack()) else reset(HOME, BUILD)
    }

    /** Home's Start over: end the unfinished run (its downloads stay) and begin at step 1. */
    fun startOver() {
        Engine.cancel(context)
        stalled = false
        scope.launch {
            delay(900)
            run = withContext(Dispatchers.Default) { Engine.run(context) }
            reset(HOME, TARGET)
        }
    }

    // ---- actions ----

    fun refreshRecord() {
        scope.launch {
            record = withContext(Dispatchers.IO) { BuildRecord.read(context) }
            patchVersion = withContext(Dispatchers.IO) { PatchBundle.current(context) }
        }
    }

    fun checkRelease(force: Boolean = false) {
        scope.launch {
            release = withContext(Dispatchers.IO) {
                try {
                    ReleaseCheck(context).check(force)
                } catch (failed: Exception) {
                    ReleaseInfo()
                }
            }
        }
    }

    /** The switch on the Advanced page went off: what the last answer said is no longer shown or acted on. */
    fun forgetRelease() {
        release = ReleaseInfo()
    }

    /**
     * The patch the release file offers for the game version this patcher builds, if it is newer
     * and this patcher can apply it (offered for download only then).
     */
    fun offeredPatch(): PatchOffer? =
        Compat.newerPatch(release, BuildConfig.GAME_VERSION, patchVersion)?.takeIf { Compat.canApply(it, BuildConfig.VERSION_NAME) }

    /** A newer patch that needs a newer patcher: announced, not downloaded. */
    fun patchNeedingPatcher(): PatchOffer? =
        Compat.newerPatch(release, BuildConfig.GAME_VERSION, patchVersion)?.takeIf { !Compat.canApply(it, BuildConfig.VERSION_NAME) }

    /** The release file says this patcher may no longer start a build (a running one goes on). */
    val tooOld: Boolean get() = Compat.tooOld(release, BuildConfig.VERSION_NAME)

    val tooOldLine: String get() = Compat.tooOldLine(release, BuildConfig.VERSION_NAME)

    private fun signature(view: RunView): String =
        "${view.status}|${view.kind}|${view.error}|${view.stages.size}|${view.stages.sumOf { it.runs }}|${view.elapsedMs}"

    private fun starting() {
        startedFrom = signature(run)
        startingUntil = SystemClock.elapsedRealtime() + 5000
        run = RunView(status = "running")
    }

    /** Step 3: fetch what a build needs (the game copy, Unity's parts) and unpack the tools. */
    fun startDownload() {
        if (!choices.unityConsent) return           // the "I agree" box of step 3 is the only place that sets it
        // A second tap. A stalled run is no obstacle: a new start replaces it.
        if (run.running && !stalled && (run.kind == "prepare" || SystemClock.elapsedRealtime() < startingUntil)) return
        val source = choices.source.ifEmpty { "local" }
        Engine.start(context, choices.target, source, Engine.DOWNLOAD_STAGES, test)
        starting()
        run = RunView(status = "running", kind = "prepare")
    }

    /** Step 5: time the sample compiles, so the estimate rests on this phone's speed. */
    fun startMeasure() {
        val source = choices.source.ifEmpty { "local" }
        Engine.start(context, choices.target, source, Engine.MEASURE_STAGES, test, kind = "measure")
        starting()
        run = RunView(status = "running", kind = "measure")
    }

    fun startBuild() {
        if (tooOld) return                                      // the buttons are off; this is the second guard
        if (run.running && !stalled && run.kind == "build") return   // a second tap (a stalled run is replaced)
        val source = choices.source.ifEmpty { "local" }
        Engine.start(context, choices.target, source, null, test)
        starting()
        reset(HOME, BUILD)
    }

    /** Try a failed run again, or take up one that was killed, from where it stopped. */
    fun retry() {
        if (run.running && !stalled) return                     // a second tap
        if (run.kind == "build" && tooOld) return               // a build again: not by a patcher too old to build
        Engine.resume(context)
        startedFrom = signature(run)
        startingUntil = SystemClock.elapsedRealtime() + 3000
        stalled = false
        run = run.copy(status = "running", error = "")
    }

    // ---- the "download it yourself" step: the copy is checked here, not in the screen ----

    /** Copy in and check a zip ([folder] false) or a folder the player picked. */
    fun bring(uri: Uri, folder: Boolean) {
        if (copy.working) return
        copy.start(if (folder) "folder" else "zip")
        scope.launch {
            val done = withContext(Dispatchers.IO) {
                val listener = DepotImport.Progress { files, total, _, _ -> copy.files = files; copy.total = total }
                if (folder) DepotImport.fromFolder(context, uri, listener) else DepotImport.fromZip(context, uri, listener)
            }
            if (done.matches) {
                withContext(Dispatchers.IO) { DepotImport.accept(context, checked = done) }
                checkDownloads()
            }
            copy.finish(done)
        }
    }

    /** "Use anyway": the copy that did not pass the check becomes the game copy, with the player's word kept for it. */
    fun useAnyway() {
        scope.launch {
            withContext(Dispatchers.IO) { DepotImport.accept(context, anyway = true) }
            checkDownloads()
            copy.accepted = true
        }
    }

    /**
     * Step 3's or the build screen's "Delete the old copy": every copy known to be of another
     * version (its check failed, the player chose it anyway, or its own files name another
     * version) is deleted, the run that stopped at it ends, and the player goes to step 2 to bring
     * or download the version this patcher builds. Copies that were never checked stay. Nothing is
     * deleted while a run is going: the run may be reading the copy.
     */
    fun deleteOldCopy(toStep2: Boolean = true, done: () -> Unit = {}) {
        if (Engine.runLive()) return
        scope.launch {
            val deleted = withContext(Dispatchers.IO) { Engine.deleteWrongCopies(context) }
            if (!deleted) {
                done()
                return@launch
            }
            run = withContext(Dispatchers.Default) { Engine.run(context) }
            copy.result = null
            copy.accepted = false
            checkDownloads()
            if (toStep2) reset(HOME, TARGET, if (choices.source == "steam") SIGNIN else MANUAL)
            done()
        }
    }

    /** "Build with it anyway", after its warning: the player's word for this copy, then the run goes on from the source stage. */
    fun buildAnyway() {
        scope.launch {
            val kept = withContext(Dispatchers.IO) { Engine.useCopyAnyway(context) }
            if (kept) retry()
        }
    }

    fun discardCopy() {
        copy.result = null
        copy.accepted = false
        scope.launch { withContext(Dispatchers.IO) { DepotImport.discard(context) } }
    }

    /** Stop the build, delete what it built, and go back to step 1 with the answers kept. */
    fun stopAndStartOver() {
        Engine.cancel(context)
        scope.launch {
            delay(900)
            run = withContext(Dispatchers.Default) { Engine.run(context) }
            reset(HOME, TARGET)
        }
    }

    /** The build screen's menu: stop the build, delete what it built and the downloads too, back to step 1. */
    fun stopAndDeleteDownloads() {
        Engine.cancel(context)
        scope.launch {
            // The tool must be gone before the files it reads are deleted.
            withContext(Dispatchers.IO) {
                val until = SystemClock.elapsedRealtime() + 15_000
                while (SystemClock.elapsedRealtime() < until && (Engine.run(context).live || Engine.run(context).running)) delay(300)
                Engine.deleteDownloads(context)
            }
            checkDownloads()
            run = withContext(Dispatchers.Default) { Engine.run(context) }
            reset(HOME, TARGET)
        }
    }

    fun deleteDownloads(then: () -> Unit = {}) {
        scope.launch {
            withContext(Dispatchers.IO) { Engine.deleteDownloads(context) }
            checkDownloads()
            then()
        }
    }

    fun deleteResults(then: () -> Unit = {}) {
        scope.launch {
            withContext(Dispatchers.IO) { Engine.deleteResults(context) }
            refreshRecord()
            then()
        }
    }

    // ---- storage: Download/K2C_Patcher and what may be deleted ----

    /** What the storage section lists, as last read. */
    var storage by mutableStateOf(Storage.Found())
        private set
    /** The game folder holds files of an earlier install that this one cannot read. */
    var storageHidden by mutableStateOf(false)
        private set

    fun refreshStorage() {
        scope.launch {
            val source = choices.source
            storage = withContext(Dispatchers.IO) { Engine.storage(context, source) }
            storageHidden = withContext(Dispatchers.IO) { Engine.sharedHidden(context) }
        }
    }

    /** Delete one item of the storage section. Not while a run works. */
    fun deleteItem(id: String, then: () -> Unit = {}) {
        if (run.running) return
        scope.launch {
            withContext(Dispatchers.IO) { Engine.deleteItem(context, id) }
            if (id == "game" || id == "unity" || id == "tools") checkDownloads()
            if (id == "work") run = withContext(Dispatchers.Default) { Engine.run(context) }
            refreshRecord()
            refreshStorage()
            then()
        }
    }

    /** The unreadable game folder stays; the next download goes into a new one. */
    fun downloadAgain() {
        scope.launch {
            withContext(Dispatchers.IO) { Engine.useNewGameFolder(context) }
            checkDownloads()
            refreshStorage()
        }
    }

    /** Tests: keep the screens still for [seconds]. */
    fun holdStill(seconds: Double) {
        stillUntil = SystemClock.elapsedRealtime() + (seconds.coerceIn(0.0, 30.0) * 1000).toLong()
        still = seconds > 0
    }

    companion object {
        const val HOME = "home"
        const val TARGET = "target"
        const val SIGNIN = "signin"
        const val MANUAL = "manual"
        const val DOWNLOAD = "download"
        const val SERVER = "server"
        const val BUILD = "build"
        const val DETAILS = "details"
        const val RESULT = "result"
        const val ADVANCED = "advanced"
        const val STORAGE = "storage"
        const val ABOUT = "about"
        val SCREENS = setOf(HOME, TARGET, SIGNIN, MANUAL, DOWNLOAD, SERVER, BUILD, DETAILS, RESULT, ADVANCED, ABOUT)

        @SuppressLint("StaticFieldLeak")       // holds the application context only
        private var instance: PatcherModel? = null

        fun get(context: Context): PatcherModel =
            instance ?: PatcherModel(context.applicationContext).also { instance = it }
    }
}

class MainActivity : ComponentActivity() {
    private lateinit var model: PatcherModel

    override fun onCreate(savedInstanceState: Bundle?) {
        enableEdgeToEdge()
        super.onCreate(savedInstanceState)
        model = PatcherModel.get(this)
        // Android closed the process while the app was away: back to the same screen.
        model.restoreStack(savedInstanceState?.getStringArrayList(STACK))
        readExtras(intent, savedInstanceState == null)
        model.settle(navigate = false, show = if (savedInstanceState == null) extra(intent, PatchService.EXTRA_SHOW) else null)
        setContent {
            PatcherApp(model, leave = { moveTaskToBack(true) }, bars = { dark ->
                val clear = android.graphics.Color.TRANSPARENT
                val style = if (dark) SystemBarStyle.dark(clear) else SystemBarStyle.light(clear, clear)
                enableEdgeToEdge(statusBarStyle = style, navigationBarStyle = style)
            })
        }
    }

    override fun onSaveInstanceState(outState: Bundle) {
        super.onSaveInstanceState(outState)
        outState.putStringArrayList(STACK, model.saveStack())
    }

    override fun onNewIntent(intent: Intent) {
        super.onNewIntent(intent)
        setIntent(intent)
        readExtras(intent, true)
        // From a notification: the run's (or the sign-in's) screen. From the launcher: stay.
        val show = extra(intent, PatchService.EXTRA_SHOW)
        if (show != null) model.settle(navigate = show == "run", show = show)
    }

    override fun onResume() {
        super.onResume()
        model.resumed = true
        model.settle(navigate = false)
        model.refreshRecord()
        model.refreshStorage()
        model.checkRelease()
        // A game copy changed while the app was away (a file manager, a copy put there by hand)
        // is seen when it comes back: step 3 is not Done for a copy that has not been checked.
        if (!model.run.running) model.checkDownloads()
    }

    override fun onPause() {
        model.resumed = false
        super.onPause()
    }

    private fun extra(intent: Intent?, name: String): String? = intent?.extras?.get(name)?.toString()

    private companion object {
        const val STACK = "k2c.stack"
    }

    /** Take the switches a test passed with the intent; [act]: also follow "screen" and "auto". */
    private fun readExtras(intent: Intent?, act: Boolean) {
        val test = model.test
        model.test = TestSwitches(
            fakeSpeed = extra(intent, "fake_speed")?.toDoubleOrNull() ?: test.fakeSpeed,
            failStage = extra(intent, "fail_stage") ?: test.failStage,
            failAt = extra(intent, "fail_at")?.toDoubleOrNull()?.toInt() ?: test.failAt,
            fakeRamGib = extra(intent, "fake_ram_gib")?.toDoubleOrNull() ?: test.fakeRamGib,
        )
        extra(intent, "hold_still")?.toDoubleOrNull()?.let { if (it > 0) model.holdStill(it) }
        extra(intent, "steam_fake")?.let {
            if (Engine.debuggable(this) && Engine.steamUseFake(this, it == "1")) model.steam.forget()  // the debuggable test build only
        }
        if (extra(intent, "steam_probe") == "1") {
            intent?.removeExtra("steam_probe")
            Thread({ Engine.steamProbe(applicationContext) }, "k2c-steam-probe").start()
        }
        // Switches of the build: kept in the "switches" preferences, read by the service at a run's start.
        for (name in listOf(Engine.PIPELINE_SWITCH, "relay", "generics", "abi", "unity_mirror", "depot_list", "browser", "storage_private")) {
            Engine.setSwitch(this, name, extra(intent, name))
        }
        extra(intent, "phonebuild_fake")?.let { Engine.setFlag(this, "phonebuild_fake", it == "1") }
        extra(intent, "unity_consent")?.let { Engine.setFlag(this, "unity_consent", it == "1") }
        extra(intent, "import_zip")?.let { if (Engine.debuggable(this)) model.testImport = it }
        // Tests keep the version check off, or point it and the server at a stand-in: a test never asks a real server.
        extra(intent, "update_check")?.let { if (Engine.debuggable(this)) model.choices.updateCheck = it == "1" }
        extra(intent, "server")?.let { if (Engine.debuggable(this)) model.choices.server = it }
        extra(intent, "release_url")?.let { if (Engine.debuggable(this)) model.choices.releaseUrl = if (it == "-") "" else it }
        extra(intent, "target")?.let { if (it == "android" || it == "web" || it == "both") model.choices.target = it }
        extra(intent, "source")?.let { if (it == "local" || it == "steam") model.choices.source = it }
        if (!act) return
        extra(intent, "screen")?.let { wanted ->
            if (wanted == PatcherModel.HOME) model.reset(PatcherModel.HOME) else model.reset(PatcherModel.HOME, wanted)
        }
        val auto = extra(intent, "auto")
        if (auto == "1" || auto == "true") {
            if (!Engine.run(this).running) {
                model.choices.source = "local"
                model.startBuild()
            }
            intent?.removeExtra("auto")
        }
    }
}

/** The "download it yourself" step's state: the copy being checked, and what the check found. */
class CopyImport {
    var working by mutableStateOf(false)
    var files by mutableStateOf(0)
    var total by mutableStateOf(0)
    var result by mutableStateOf<DepotImport.Result?>(null)
    /** A copy that did not pass was taken anyway. */
    var accepted by mutableStateOf(false)
    /** "zip" or "folder": Choose again opens the same picker. */
    var lastPick by mutableStateOf("zip")
    var showFiles by mutableStateOf(false)

    fun start(pick: String) {
        working = true
        result = null
        accepted = false
        showFiles = false
        files = 0
        total = 0
        lastPick = pick
    }

    fun finish(done: DepotImport.Result) {
        working = false
        result = done
    }
}

/** The sign-in's calls to the engine. */
private class EngineSteam(private val context: Context) : SteamLogin.Backend {
    override fun signIn(account: String, password: CharArray, code: String) = Engine.steamSignIn(context, account, password, code)
    override fun waitForApproval(millis: Long) = Engine.steamWaitForApproval(context, millis)
    override fun cancel() = Engine.steamCancel(context)
    override fun signedIn() = Engine.steamSignedIn(context)
    override fun summary() = Engine.steamSummary(context)
    override fun recheck() = Engine.steamRecheck(context)
    override fun busy() = Engine.runLive()
    override fun signOut() = Engine.steamSignOut(context)
}
