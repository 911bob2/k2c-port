// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * Which patch works with which patcher, and when this patcher may no longer build
 * (docs/patchers/patcher-versions.md): the release file's fields as the app reads them and the
 * decisions the screens show. No device, no network.
 */
class CompatTest {
    private fun release(
        patcher: String = "0.3.0",
        least: String? = null,
        androidLeast: String? = null,
        android: Boolean = true,
        patch: String = "0.2.0",
        minPatcher: String = "0.2.0",
    ): ReleaseInfo {
        val general = if (least != null) ""","min_version":"$least"""" else ""
        val own = if (androidLeast != null) ""","min_version":"$androidLeast"""" else ""
        val apk = if (android) ""","android":{"version":"$patcher","file":"p.apk","url":"https://example.org/p.apk","bytes":1,"sha256":"${"0".repeat(64)}"$own}""" else ""
        return ReleaseInfo.parse("""{"patcher":{"version":"$patcher","page":"https://example.org/r"$general$apk},
            "games":{"2.5.0":{"patch":"$patch","protocol":1,"min_patcher":"$minPatcher","note":"Fixes.",
            "bundle":{"url":"https://example.org/b.zip","bytes":5,"sha256":"${"b".repeat(64)}"}}}}""")
    }

    @Test
    fun theLeastPatcherIsReadWithTheAndroidOverride() {
        assertEquals("", release().minVersion)
        assertEquals("0.2.0", release(least = "0.2.0").minVersion)
        assertEquals("0.3.0", release(least = "0.2.0", androidLeast = "0.3.0").minVersion)
        assertEquals("0.1.0", release(least = "0.2.0", androidLeast = "0.1.0").minVersion)
        assertEquals("the general one without an Android download", "0.2.0", release(least = "0.2.0", android = false).minVersion)
        assertEquals("0.2.0", release(least = "0.2.0").patches.getValue("2.5.0").minPatcher)
    }

    @Test
    fun aPatcherOlderThanTheLeastOneMayNotBuild() {
        assertTrue(Compat.tooOld(release(least = "0.3.0"), "0.2.0"))
        assertTrue("a suffixed build is older than its release", Compat.tooOld(release(least = "0.3.0"), "0.3.0-dev"))
        assertFalse(Compat.tooOld(release(least = "0.3.0"), "0.3.0"))
        assertFalse(Compat.tooOld(release(least = "0.2.0"), "0.3.1"))
        assertFalse("the Android override wins", Compat.tooOld(release(least = "0.3.0", androidLeast = "0.1.0"), "0.2.0"))
        assertTrue(Compat.tooOld(release(least = "0.1.0", androidLeast = "0.3.0"), "0.2.0"))
    }

    @Test
    fun noAnswerOrAnUnreadableOneNeverRefuses() {
        // What the check gives when it is off, offline or the body was not a release file.
        assertFalse(Compat.tooOld(ReleaseInfo(), "0.0.1"))
        for (odd in listOf("soon", "0.3.0-rc", "", "1..2")) {
            assertFalse(odd, Compat.tooOld(release(least = odd), "0.0.1"))
        }
        assertFalse(Compat.tooOld(ReleaseInfo.parse("""{"patcher":{"min_version":9},"games":{}}"""), "0.0.1"))
    }

    @Test
    fun theRefusalNamesThePatcherToGet() {
        assertEquals("This patcher is too old. Get patcher 0.3.0 to build; you have 0.2.0.",
            Compat.tooOldLine(release(least = "0.3.0"), "0.2.0"))
        assertEquals("the newest is older than the least one", "This patcher is too old. Get patcher 0.4.0 or newer to build; you have 0.2.0.",
            Compat.tooOldLine(release(least = "0.4.0"), "0.2.0"))
        assertEquals("This patcher is too old. Get patcher 0.3.0 or newer to build; you have 0.2.0.",
            Compat.tooOldLine(release(least = "0.3.0", android = false), "0.2.0"))
    }

    @Test
    fun aPatchThatNeedsANewerPatcherIsAnnouncedNotOffered() {
        val info = release(patch = "0.2.0", minPatcher = "0.3.0")
        val newer = Compat.newerPatch(info, "2.5.0", "0.1.0")
        assertNotNull(newer)
        assertFalse(Compat.canApply(newer!!, "0.2.0"))
        assertEquals("Patch 0.2.0 needs patcher 0.3.0 or newer. You have 0.2.0.", Compat.needsPatcherLine(newer, "0.2.0"))
        assertTrue(Compat.canApply(newer, "0.3.0"))
        assertTrue(Compat.canApply(newer, "1.0.0"))
        assertFalse("a suffixed build is older", Compat.canApply(newer, "0.3.0-dev"))
        // No newer patch: nothing either way.
        assertNull(Compat.newerPatch(info, "2.5.0", "0.2.0"))
        assertNull(Compat.newerPatch(info, "2.6.0", "0.1.0"))
        // A patch without a least patcher (or one that does not read as a version) is applied as before;
        // the bundle's manifest is checked again after the download (PatchBundleTest).
        assertTrue(Compat.canApply(newer.copy(minPatcher = ""), "0.0.1"))
        assertTrue(Compat.canApply(newer.copy(minPatcher = "later"), "0.0.1"))
    }
}
