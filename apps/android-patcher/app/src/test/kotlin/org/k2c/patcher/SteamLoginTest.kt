// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import kotlinx.coroutines.CoroutineScope
import kotlinx.coroutines.Dispatchers
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Step 2's sign-in as the model keeps it, against a made-up Steam: everything runs at once on the
 * test's thread, and the clock is the test's.
 */
class SteamLoginTest {
    private class FakeSteam : SteamLogin.Backend {
        /** What each call answers, in turn; the last one repeats. */
        val answers = ArrayDeque<SteamStep>()
        var waits = 0
        var cancels = 0
        var kept = false
        var signOuts = 0
        val passwords = mutableListOf<String>()
        var onWait: (Int) -> Unit = {}

        private fun next(): SteamStep = if (answers.size > 1) answers.removeFirst() else answers.first()

        override fun signIn(account: String, password: CharArray, code: String): SteamStep {
            passwords.add(String(password))
            password.fill('\u0000')
            return next()
        }

        override fun waitForApproval(millis: Long): SteamStep {
            waits++
            onWait(waits)
            return next()
        }

        override fun cancel() {
            cancels++
        }

        override fun signedIn() = kept
        override fun summary(): String? = if (kept) "Signed in. The game is owned." else null
        /** What a look at the licences answers; null: no look expected. */
        var check: SteamCheck? = null
        var checks = 0
        var running = false
        override fun recheck(): SteamCheck {
            checks++
            return check ?: SteamCheck(null, offline = true)
        }
        override fun busy() = running
        override fun signOut() {
            signOuts++
            kept = false
        }
    }

    private class FakeHold : SteamLogin.Hold {
        val phases = mutableListOf<SteamLogin.Phase>()
        var stopped = 0
        override fun start(phase: SteamLogin.Phase) {
            phases.add(phase)
        }

        override fun stop() {
            stopped++
        }

        override var openSince: Long = 0
    }

    private var now = 1_000_000L
    private val steam = FakeSteam()
    private val hold = FakeHold()
    private val login = SteamLogin(steam, hold, CoroutineScope(Dispatchers.Unconfined), Dispatchers.Unconfined) { now }

    private fun step(outcome: Int, message: String = "") = SteamStep(outcome, message)

    @Test
    fun aRefusalBringsTheFormBackWithTheReasonAndTheName() {
        steam.answers.add(step(SteamStep.REFUSED, "Steam did not accept the account name or the password."))
        login.load()
        login.account = "player"
        val typed = "hunter22".toCharArray()
        login.send(typed)
        assertEquals(SteamLogin.Phase.FORM, login.phase)
        assertTrue(login.problem)
        assertEquals("Steam did not accept the account name or the password.", login.message)
        assertEquals("player", login.account)
        assertTrue("the password array is wiped", typed.all { it == '\u0000' })
        assertEquals(0L, hold.openSince)
        assertTrue(hold.stopped > 0)
    }

    @Test
    fun anApprovalInTheSteamAppIsWaitedForUntilItComes() {
        steam.answers.addAll(listOf(step(SteamStep.WAITING, "Approve it."), step(SteamStep.WAITING),
            step(SteamStep.WAITING), step(SteamStep.SIGNED_IN, "Signed in. The game is owned.")))
        steam.onWait = { now += 3000 }
        login.load()
        login.account = "player"
        login.send("pw".toCharArray())
        assertEquals(SteamLogin.Phase.SIGNED_IN, login.phase)
        assertEquals("Signed in. The game is owned.", login.summary)
        assertEquals(3, steam.waits)
        assertTrue("the process was held while Steam waited", SteamLogin.Phase.APPROVE in hold.phases)
        assertEquals(0L, hold.openSince)
    }

    @Test
    fun anApprovalThatNeverComesEndsWithItsOwnReason() {
        steam.answers.add(step(SteamStep.WAITING, "Approve it."))
        steam.onWait = { now += 60_000 }
        login.load()
        login.account = "player"
        login.send("pw".toCharArray())
        assertEquals(SteamLogin.Phase.FORM, login.phase)
        assertEquals(SteamLogin.TIMED_OUT, login.message)
        assertEquals(1, steam.cancels)
        assertTrue(steam.waits in 14..16)
    }

    @Test
    fun aWrongCodeAsksAgainAndTheRightOneSignsIn() {
        steam.answers.addAll(listOf(step(SteamStep.NEEDS_CODE, "Type the Steam Guard code from the e-mail."),
            step(SteamStep.NEEDS_CODE, "Steam did not accept that code. Type the new one."),
            step(SteamStep.SIGNED_IN, "Signed in.")))
        login.load()
        login.account = "player"
        login.send("pw".toCharArray())
        assertEquals(SteamLogin.Phase.CODE, login.phase)
        assertFalse(login.problem)
        assertFalse("no code yet", login.canSend(""))
        login.code = "AAAAA"
        assertTrue(login.canSend(""))
        login.send(CharArray(0))
        assertEquals(SteamLogin.Phase.CODE, login.phase)
        assertTrue(login.problem)
        assertEquals("", login.code)
        login.code = "BBBBB"
        login.send(CharArray(0))
        assertEquals(SteamLogin.Phase.SIGNED_IN, login.phase)
        assertEquals(listOf("pw", "", ""), steam.passwords)
    }

    @Test
    fun cancelLetsSteamGoAndShowsTheFormWithNoMessage() {
        steam.answers.add(step(SteamStep.NEEDS_CODE, "Type the code."))
        login.load()
        login.account = "player"
        login.send("pw".toCharArray())
        login.code = "AB"
        login.cancel()
        assertEquals(SteamLogin.Phase.FORM, login.phase)
        assertEquals("", login.message)
        assertEquals("", login.code)
        assertEquals(1, steam.cancels)
        assertEquals(0L, hold.openSince)
    }

    @Test
    fun aSecondTapWhileACallRunsSendsNothing() {
        steam.answers.add(step(SteamStep.SIGNED_IN, "Signed in."))
        login.load()
        login.send("pw".toCharArray())
        assertEquals("an empty name sends nothing", 0, steam.passwords.size)
        login.account = "player"
        login.send("pw".toCharArray())
        val again = "pw".toCharArray()
        login.send(again)
        assertEquals(1, steam.passwords.size)
        assertTrue(again.all { it == '\u0000' })
    }

    @Test
    fun aSignInLeftOpenWhenAndroidClosedTheAppIsReportedOnce() {
        hold.openSince = now - 60_000
        login.load()
        assertEquals(SteamLogin.LOST, login.message)
        assertTrue(login.problem)
        assertEquals(0L, hold.openSince)
        val later = SteamLogin(steam, hold, CoroutineScope(Dispatchers.Unconfined), Dispatchers.Unconfined) { now }
        later.load()
        assertEquals("", later.message)
    }

    @Test
    fun anOldOpenSignInIsNotReported() {
        hold.openSince = now - SteamLogin.LOST_WINDOW_MS - 1
        login.load()
        assertEquals("", login.message)
    }

    @Test
    fun aKeptSignInIsShownAndOneThatWentAwayIsSaid() {
        steam.kept = true
        login.load()
        assertFalse(login.checking)
        assertEquals(SteamLogin.Phase.SIGNED_IN, login.phase)
        assertEquals("Signed in. The game is owned.", login.summary)
        // A download found it expired and deleted it; the next visit to step 2 says so.
        steam.kept = false
        login.refresh()
        assertEquals(SteamLogin.Phase.FORM, login.phase)
        assertEquals(SteamLogin.GONE, login.message)
        assertNull(login.summary)
    }

    @Test
    fun openingStep2AsksSteamWhatTheAccountOwnsNow() {
        steam.kept = true
        login.load()
        assertEquals(0, steam.checks)                  // the start of the app asks nobody
        steam.check = SteamCheck("Signed in. This account owns Kingdom Two Crowns and 1 of 6 DLC: Norse Lands.")
        login.refresh(online = true)
        assertEquals(1, steam.checks)
        assertEquals("Signed in. This account owns Kingdom Two Crowns and 1 of 6 DLC: Norse Lands.", login.summary)
        assertEquals("", login.note)
        assertFalse(login.rechecking)
    }

    @Test
    fun steamOutOfReachKeepsWhatWasKnownAndSaysSo() {
        steam.kept = true
        login.load()
        steam.check = SteamCheck(null, offline = true)
        login.recheck()
        assertEquals("Signed in. The game is owned.", login.summary)
        assertEquals(SteamLogin.OFFLINE, login.note)
        assertEquals(SteamLogin.Phase.SIGNED_IN, login.phase)
        // Check again, Steam answers: the note goes.
        steam.check = SteamCheck("Signed in. This account owns Kingdom Two Crowns and none of its DLC. The build will have the base game.")
        login.recheck()
        assertEquals("", login.note)
        assertEquals(2, steam.checks)
    }

    @Test
    fun aRecheckThatFindsTheSignInGoneShowsTheForm() {
        steam.kept = true
        login.load()
        steam.check = SteamCheck(null, gone = true)
        login.recheck()
        assertEquals(SteamLogin.Phase.FORM, login.phase)
        assertEquals(SteamLogin.GONE, login.message)
        assertNull(login.summary)
    }

    @Test
    fun noRecheckWhileADownloadUsesTheSignIn() {
        steam.kept = true
        login.load()
        steam.running = true
        login.recheck()
        assertEquals(0, steam.checks)
    }

    @Test
    fun signOutEndsTheKeptSignIn() {
        steam.kept = true
        login.load()
        var told = false
        login.signOut { told = true }
        assertTrue(told)
        assertEquals(1, steam.signOuts)
        assertEquals(SteamLogin.Phase.FORM, login.phase)
        assertEquals("", login.message)
    }
}
