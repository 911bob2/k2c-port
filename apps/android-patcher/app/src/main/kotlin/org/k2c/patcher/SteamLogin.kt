// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.setValue
import kotlinx.coroutines.CoroutineDispatcher
import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.launch
import kotlinx.coroutines.withContext

/**
 * The Steam sign-in of step 2, owned by the model and not by the screen: it goes on when the
 * player leaves the screen, goes back, switches to the Steam app or the mail app for the code,
 * locks the phone, or turns it. While it waits for the player, [Hold] keeps the process in the
 * foreground (a notification), so that Android does not close the app meanwhile. If Android
 * closes it anyway, the next start says so ([lost]) and the form is one tap from a new try.
 *
 * The password is never kept here: [signIn] takes it as a char array and the engine wipes it.
 * The account name stays in memory only, so a second try does not need it typed again.
 */
class SteamLogin(
    private val steam: Backend,
    private val hold: Hold,
    private val scope: CoroutineScope,
    private val io: CoroutineDispatcher,
    private val clock: () -> Long = System::currentTimeMillis,
) {
    /** What the sign-in needs from the engine (Engine's Steam calls; a fake in the tests). */
    interface Backend {
        fun signIn(account: String, password: CharArray, code: String): SteamStep
        fun waitForApproval(millis: Long): SteamStep
        fun cancel()
        fun signedIn(): Boolean
        fun summary(): String?
        /** Read the account's licences again (Steam is asked). */
        fun recheck(): SteamCheck
        /** A run uses the sign-in now: its download reads the licences itself. */
        fun busy(): Boolean
        fun signOut()
    }

    /** Keeps the process alive while a sign-in waits, and remembers that one was open. */
    interface Hold {
        fun start(phase: Phase)
        fun stop()
        /** When the last sign-in that was left open began (ms), or 0. Outlives the process. */
        var openSince: Long
    }

    enum class Phase {
        /** Name and password. */
        FORM,
        /** A call to Steam is under way. */
        WORKING,
        /** Steam waits for the approval in the Steam app; a code from the app also works. */
        APPROVE,
        /** Steam waits for a code (from the Steam app or the e-mail). */
        CODE,
        SIGNED_IN,
    }

    var phase by mutableStateOf(Phase.FORM)
        private set
    /** What Steam or the app last said, for the line under the form. */
    var message by mutableStateOf("")
        private set
    /** [message] is a refusal or a failure (shown as an error). */
    var problem by mutableStateOf(false)
        private set
    var summary by mutableStateOf<String?>(null)
        private set
    /** The phase before the current call: a code sent from [Phase.APPROVE] keeps the approval's wording. */
    var waitingFor by mutableStateOf(Phase.FORM)
        private set
    /** The account name of the sign-in in progress or of the last try; memory only. */
    var account by mutableStateOf("")
    /** The code field's text; memory only, emptied when it is sent. */
    var code by mutableStateOf("")

    private var attempt = 0
    private var checked = false

    /** Read once at the start: whether a sign-in is kept, and whether the last process died with one open. */
    fun load() {
        if (checked) return
        checked = true
        val since = hold.openSince
        if (since > 0) {
            hold.openSince = 0
            if (clock() - since < LOST_WINDOW_MS) {
                message = LOST
                problem = true
            }
        }
        checking = true
        refresh()
    }

    /** The kept sign-in is being read (the first moment after a start): no form to type into yet. */
    var checking by mutableStateOf(false)
        private set

    /**
     * Read again whether a sign-in is kept on this device: at the start and on every visit to
     * step 2. A download that found the kept sign-in expired has deleted it meanwhile; the screen
     * then says so instead of showing a sign-in that is no longer there.
     */
    fun refresh(online: Boolean = false) {
        if (phase != Phase.FORM && phase != Phase.SIGNED_IN) return
        val mine = attempt
        scope.launch {
            val kept = withContext(io) { if (steam.signedIn()) steam.summary() ?: SIGNED_IN_ON_DEVICE else null }
            checking = false
            if (mine != attempt) return@launch
            when {
                kept != null && phase == Phase.FORM -> {
                    summary = kept
                    phase = Phase.SIGNED_IN
                    message = ""
                    problem = false
                }
                kept != null -> summary = kept
                phase == Phase.SIGNED_IN -> {
                    summary = null
                    phase = Phase.FORM
                    message = GONE
                    problem = true
                }
            }
            // On the screen: what the account owns as of now, not as of the sign-in.
            if (online && phase == Phase.SIGNED_IN) recheck()
        }
    }

    /** Steam is being asked what the account owns now. */
    var rechecking by mutableStateOf(false)
        private set
    /** Said under the summary when the last look could not reach Steam. */
    var note by mutableStateOf("")
        private set

    /**
     * Ask Steam again what the account owns (a DLC bought or refunded since the sign-in). The
     * summary shows the answer; if Steam cannot be reached, it keeps what was known and [note]
     * says so. Not while a run's download uses the sign-in: that download reads the licences itself.
     */
    fun recheck() {
        if (phase != Phase.SIGNED_IN || rechecking || steam.busy()) return
        val mine = attempt
        rechecking = true
        note = ""
        scope.launch {
            val got = withContext(io) { steam.recheck() }
            rechecking = false
            if (mine != attempt || phase != Phase.SIGNED_IN) return@launch
            when {
                got.summary != null -> summary = got.summary
                got.gone -> {
                    summary = null
                    phase = Phase.FORM
                    message = GONE
                    problem = true
                }
                got.offline -> note = OFFLINE
                else -> note = got.message
            }
        }
    }

    val busy: Boolean get() = phase == Phase.WORKING
    /** Steam waits for the player: the approval or a code. */
    val waiting: Boolean get() = phase == Phase.APPROVE || phase == Phase.CODE

    fun canSend(password: String): Boolean = when (phase) {
        Phase.FORM -> account.isNotBlank() && password.isNotEmpty()
        Phase.APPROVE, Phase.CODE -> code.isNotBlank()
        else -> false
    }

    /** Start a sign-in with the name and [password] (wiped by the engine), or hand in the code. */
    fun send(password: CharArray) {
        when (phase) {
            Phase.FORM -> {
                val name = account.trim()
                if (name.isEmpty() || password.isEmpty()) {
                    password.fill('\u0000')
                    return
                }
                call(Phase.FORM) { steam.signIn(name, password, "") }
            }
            Phase.APPROVE, Phase.CODE -> {
                password.fill('\u0000')
                val typed = code.trim()
                if (typed.isEmpty()) return
                code = ""
                call(phase) { steam.signIn("", CharArray(0), typed) }
            }
            else -> password.fill('\u0000')         // a call is under way (a second tap) or already signed in
        }
    }

    private fun call(from: Phase, step: () -> SteamStep) {
        val mine = ++attempt
        waitingFor = from
        phase = Phase.WORKING
        problem = false
        message = if (from == Phase.FORM) "Contacting Steam…" else "Sending the code…"
        hold.openSince = clock()
        hold.start(Phase.WORKING)
        scope.launch {
            var answer = withContext(io) { step() }
            val started = clock()
            // Waiting for the approval in the Steam app: look again every few seconds, for as long
            // as Steam keeps the request open. A wrong code typed meanwhile does not end that wait.
            while (mine == attempt && (answer.waiting || (answer.wantsCode && waitingFor == Phase.APPROVE))) {
                show(answer)
                if (clock() - started > APPROVAL_LIMIT_MS) {
                    withContext(io) { steam.cancel() }
                    answer = SteamStep(SteamStep.REFUSED, TIMED_OUT)
                    break
                }
                answer = withContext(io) { steam.waitForApproval(3000) }
            }
            // A newer call (a code typed meanwhile, a cancel) owns the screen now; being signed in
            // is shown whoever asked.
            if (mine == attempt || answer.signedIn) show(answer)
        }
    }

    private fun show(answer: SteamStep) {
        when {
            answer.signedIn -> {
                attempt++
                summary = answer.message
                phase = Phase.SIGNED_IN
                message = ""
                problem = false
                code = ""
                end()
            }
            answer.waiting -> {
                if (phase != Phase.APPROVE) hold.start(Phase.APPROVE)
                phase = Phase.APPROVE
                waitingFor = Phase.APPROVE
                message = answer.message
                problem = false
            }
            answer.wantsCode -> {
                // A code by e-mail or from the app; or a wrong code during the wait for the
                // approval, which still works then.
                val next = if (waitingFor == Phase.APPROVE) Phase.APPROVE else Phase.CODE
                if (phase != next) hold.start(next)
                phase = next
                message = answer.message
                problem = answer.message.startsWith("Steam did not accept")
            }
            else -> {
                // Refused, or Steam could not be reached: Steam's session is over. The form again,
                // with the name kept and the reason on screen.
                phase = Phase.FORM
                waitingFor = Phase.FORM
                message = answer.message
                problem = true
                code = ""
                end()
            }
        }
    }

    private fun end() {
        hold.stop()
        hold.openSince = 0
    }

    /** The player gives up the sign-in that waits: Steam's session is let go, the form comes back. */
    fun cancel() {
        if (!waiting && phase != Phase.WORKING) return
        attempt++
        phase = Phase.FORM
        message = ""
        problem = false
        code = ""
        end()
        scope.launch { withContext(io) { steam.cancel() } }
    }

    fun signOut(then: () -> Unit = {}) {
        attempt++
        scope.launch {
            withContext(io) { steam.signOut() }
            summary = null
            note = ""
            phase = Phase.FORM
            message = ""
            problem = false
            end()
            then()
        }
    }

    /** The test switch to the other Steam: what was shown belongs to the old one. */
    fun forget() {
        attempt++
        phase = Phase.FORM
        summary = null
        note = ""
        message = ""
        problem = false
        code = ""
        end()
    }

    companion object {
        /** Past this, a sign-in left open is no longer reported as lost on the next start. */
        const val LOST_WINDOW_MS = 60L * 60 * 1000
        /** Steam's own request ends before this; the app stops waiting for an approval here at the latest. */
        const val APPROVAL_LIMIT_MS = 15L * 60 * 1000
        const val LOST = "Android closed the patcher while you were away, so the sign-in was lost. " +
            "Sign in again; Steam sends a new request."
        const val TIMED_OUT = "Steam's sign-in request ran out of time. Sign in again."
        const val SIGNED_IN_ON_DEVICE = "Signed in to Steam on this device."
        const val GONE = "Steam no longer accepts the kept sign-in. Sign in again."
        const val OFFLINE = "Steam could not be reached. This is what the account owned at the last check."
    }
}
