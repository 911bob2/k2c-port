// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/** How the screens put the engine's errors and figures into words. */
class WordingTest {
    @Test
    fun aFailureLosesItsQuotesAndExitCode() {
        assertEquals("Get your copy of the game" to "A request to Steam failed. Check the connection and try again.",
            Wording.failure("\"Get your copy of the game\" failed: A request to Steam failed. Check the connection and try again."))
        assertEquals("Compile" to "The log has the details.", Wording.failure("\"Compile\" failed (exit code 1). The log has the details."))
        assertEquals("Compile" to "The log has the details.", Wording.failure("\"Compile\" failed (exit code 137)."))
        assertEquals("" to "Something else.", Wording.failure("Something else."))
    }

    @Test
    fun onlyAMissingCopyAndSignInSendsBackToStep2() {
        assertTrue(Wording.needsStep2("There is no game copy on this device and no Steam sign-in. Go back to step 2."))
        assertFalse(Wording.needsStep2("The download stopped on an error inside the app. Share the log."))
    }

    @Test
    fun missingSpaceIsRoundedUpNeverToNothing() {
        assertEquals(0.1, Wording.moreGib(14.0, 13.96), 1e-9)
        assertEquals(0.1, Wording.moreGib(14.0, 13.9), 1e-9)
        assertEquals(3.2, Wording.moreGib(14.0, 10.85), 1e-9)
    }

    @Test
    fun aDownloadRowCountsInTheSizesOfTheScreens() {
        assertEquals("0.8 / 2.7 GB", Wording.rowProgress("downloading, MB", 812, 2800))
        assertEquals("12 / 340 MB", Wording.rowProgress("downloading, MB", 12, 340))
        assertEquals("unpacking 120 / 4,060", Wording.rowProgress("unpacking", 120, 4060))
        assertEquals("asking Steam for the list of files", Wording.rowProgress("asking Steam for the list of files", 0, 0))
    }

    @Test
    fun theDlcOfABuildAndAChangeOfTheAccountAreOneLineEach() {
        assertEquals(listOf("Norse Lands", "Pharaoh Lands"), Wording.dlcNames(listOf(4742120, 1708680, 42)))
        assertEquals("No DLC in this build.", Wording.builtDlc(emptyList()))
        assertEquals("DLC in this build: Norse Lands, Pharaoh Lands.", Wording.builtDlc(listOf("Norse Lands", "Pharaoh Lands")))
        assertNull(Wording.dlcChange(listOf("Norse Lands"), listOf("Norse Lands")))
        assertEquals("Your account now owns Norse Lands. Build again to add it.", Wording.dlcChange(listOf("Norse Lands"), emptyList()))
        assertEquals("Your account now owns Norse Lands and Call of Olympus. Build again to add them.",
            Wording.dlcChange(listOf("Norse Lands", "Call of Olympus"), emptyList()))
        assertEquals("Your account no longer owns Norse Lands. Build again to match.", Wording.dlcChange(emptyList(), listOf("Norse Lands")))
        assertEquals("Your account now owns Call of Olympus and no longer owns Norse Lands. Build again to match.",
            Wording.dlcChange(listOf("Call of Olympus"), listOf("Norse Lands")))
        assertEquals("A, B and C", Wording.listing(listOf("A", "B", "C")))
    }
}
