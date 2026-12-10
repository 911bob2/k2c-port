// SPDX-License-Identifier: AGPL-3.0-or-later
package org.k2c.patcher

import org.json.JSONException
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Assert.fail
import org.junit.Test
import java.io.File

/**
 * The rule that decides which stages an Update or a new build leaves out (StagePlan), on the real
 * stage list, the stand-in list of the tests and small made-up lists; and that the estimate
 * counts only the stages that run.
 */
class StagePlanTest {
    private val assets = File("src/main/assets")
    private val real = StageDef.parse(File(assets, "pipeline.json").readText())
    private val standin = StageDef.parse(File(assets, "pipeline-standin.json").readText())

    private val inputs = mapOf(
        "game" to "local | 2.5.0 123 | copy 1", "patch" to "inside the app 0.1.0", "tools" to "tools abc | app 0.1.0 (1)",
        "abi" to "x86_64", "options" to "target android | relay wss://k2c.911bob.dev", "device" to "emulator",
    )

    private fun android(all: Map<String, StageDef>) = StageDef.forTarget(all, "android")

    /** The stages a run leaves out, after an earlier run that ended well with [before] and with every output there unless named in [gone]. */
    private fun skipped(all: Map<String, StageDef>, before: Map<String, String>, now: Map<String, String>,
                        gone: Set<String> = emptySet()): List<String> {
        val stages = android(all)
        val recorded = StagePlan.fingerprints(stages, before)
        val prints = StagePlan.fingerprints(stages, now)
        return StagePlan.skippable(stages, prints, recorded) { def -> def.id !in gone }.toList()
    }

    private val durable = listOf("source", "tools", "unity", "calibrate")

    @Test
    fun aFirstRunRunsEverything() {
        val stages = android(real)
        val prints = StagePlan.fingerprints(stages, inputs)
        assertEquals(emptySet<String>(), StagePlan.skippable(stages, prints, emptyMap()) { true })
    }

    @Test
    fun nothingChangedLeavesOutWhatOutlivesARun() {
        // The build's own stages keep their results in the work folder, which goes after a run: they always run.
        assertEquals(durable, skipped(real, inputs, inputs))
        assertEquals(durable, skipped(standin, inputs, inputs))
    }

    @Test
    fun aNewPatchLeavesTheGameUnitysPartsTheToolsAndTheMeasurementAlone() {
        val newer = inputs + ("patch" to "bundle 0.1.1 5f3a")
        assertEquals(durable, skipped(real, inputs, newer))
        assertEquals(durable, skipped(standin, inputs, newer))
        // and every stage that reads the patch reads it: all the build's own stages
        for (def in android(real)) {
            if (def.phonebuild()) assertTrue(def.id, "patch" in def.inputs)
            if (def.id in durable) assertTrue(def.id, "patch" !in def.inputs)
        }
    }

    @Test
    fun aStageSaysWhyItFailedWhereItsToolSaidSo() {
        assertEquals("The data half needs the converted code's metadata: run 'convert'.",
            Pipeline.reasonIn("error: the data half needs the converted code's metadata: run 'convert'"))
        assertEquals("Libicu 79.1: the download is 12 bytes, the list says 10409436.",
            Pipeline.reasonIn("webtools: libicu 79.1: the download is 12 bytes, the list says 10409436."))
        assertEquals(Pipeline.NO_SPACE, Pipeline.reasonIn("OSError: [Errno 28] No space left on device: '/data/x'"))
        assertEquals(null, Pipeline.reasonIn("convert: 648 files of C++ in 74 s"))
        assertEquals(null, Pipeline.reasonIn("error: "))
    }

    @Test
    fun theBrowserBuildIsTheStagesOfTheBrowserModule() {
        val web = StageDef.forTarget(real, "web")
        val python = Regex("""Stage\("([a-z-]+)"""").findAll(File("../../../k2c/phoneweb.py").readText()).map { it.groupValues[1] }.toList()
        assertEquals(listOf("source", "tools", "unity", "webtools", "calibrate") + python.map { "web-$it" }, web.map { it.id })
        for (def in web.filter { it.id.startsWith("web-") }) {
            assertTrue(def.id, def.phoneweb() && def.python() && !def.phonebuild())
            assertEquals("k2c.phoneweb", def.pythonModule())
            assertEquals(def.id.removePrefix("web-"), def.pythonStage())
            assertEquals("web/stages/${def.id}.json", def.markerPath())
            assertTrue(def.id, "patch" in def.inputs)
        }
        // the Android run is what it was; both runs every stage, the Android game first
        val android = android(real)
        assertTrue(android.none { it.id == "webtools" || it.id.startsWith("web-") })
        for (def in android.filter { it.python() }) {
            assertTrue(def.id, def.phonebuild())
            assertEquals("stages/${def.id}.json", def.markerPath())
        }
        assertEquals(real.keys.toList(), StageDef.forTarget(real, "both").map { it.id })
        // the browser tools are fetched only for a browser build, and kept like Unity's parts
        assertEquals(listOf("web"), real["webtools"]!!.targets)
        assertEquals(listOf("\${files}/webtools/k2c-webtools.json"), real["webtools"]!!.outputs)
        assertEquals(listOf("\${unity}/.k2c-checked-\${target}-\${abi}"), real["unity"]!!.outputs)
        assertTrue(real["web-compile"]!!.resumable)
    }

    @Test
    fun anotherServerOrDlcListIsAnOptionOfTheBuildOnly() {
        assertEquals(durable, skipped(real, inputs, inputs + ("options" to "target android | relay wss://example.org")))
    }

    @Test
    fun anotherGameCopyRunsTheSourceAndWhatIsBuiltOnIt() {
        assertEquals(listOf("tools", "unity", "calibrate"), skipped(real, inputs, inputs + ("game" to "local | 2.5.0 123 | copy 2")))
    }

    @Test
    fun newToolsRunEverything() {
        assertEquals(listOf("source"), skipped(real, inputs, inputs + ("tools" to "tools def | app 0.1.0 (1)")))
    }

    @Test
    fun anotherAbiRunsUnityTheMeasurementAndTheBuild() {
        assertEquals(listOf("source", "tools"), skipped(real, inputs, inputs + ("abi" to "arm64-v8a")))
    }

    @Test
    fun aStageWhoseResultsAreGoneRunsAgainWithWhatNeedsIt() {
        assertEquals(listOf("source", "tools", "calibrate"), skipped(real, inputs, inputs, gone = setOf("unity")))
        assertEquals(listOf("tools", "unity", "calibrate"), skipped(real, inputs, inputs, gone = setOf("source")))
    }

    /** A list in which every stage keeps its results: the rule itself, without the work folder in the way. */
    private val chain = StageDef.parse("""{"stages": [
        {"id": "a", "title": "A", "weight": 1, "resumable": false, "targets": ["android"], "needs": [], "inputs": ["game"], "outputs": [], "command": ["@builtin:x"]},
        {"id": "b", "title": "B", "weight": 1, "resumable": false, "targets": ["android"], "needs": [], "inputs": ["tools"], "outputs": [], "command": ["@builtin:x"]},
        {"id": "c", "title": "C", "weight": 1, "resumable": false, "targets": ["android"], "needs": ["a", "b"], "inputs": ["patch"], "outputs": [], "command": ["@builtin:x"]},
        {"id": "d", "title": "D", "weight": 1, "resumable": false, "targets": ["android"], "needs": ["b"], "inputs": [], "outputs": [], "command": ["@builtin:x"]},
        {"id": "e", "title": "E", "weight": 1, "resumable": false, "targets": ["android"], "needs": ["c", "d"], "inputs": ["options"], "outputs": [], "command": ["@builtin:x"]},
        {"id": "f", "title": "F", "weight": 1, "resumable": false, "targets": ["android"], "needs": ["e"], "inputs": [], "command": ["@builtin:x"]}
    ]}""")

    @Test
    fun aChangeRunsTheStageAndEverythingAfterItThatNeedsIt() {
        assertEquals(listOf("a", "b", "c", "d", "e"), skipped(chain, inputs, inputs))          // f keeps nothing: it always runs
        assertEquals(listOf("a", "b", "d"), skipped(chain, inputs, inputs + ("patch" to "new")))
        assertEquals(listOf("b", "d"), skipped(chain, inputs, inputs + ("game" to "new")))
        assertEquals(listOf("a"), skipped(chain, inputs, inputs + ("tools" to "new")))
        assertEquals(listOf("a", "b", "c", "d"), skipped(chain, inputs, inputs + ("options" to "new")))
        // results gone: the stage and what needs it run, even with an unchanged fingerprint
        assertEquals(listOf("a", "b", "c"), skipped(chain, inputs, inputs, gone = setOf("d")))
    }

    @Test
    fun aFingerprintCarriesTheFingerprintsOfWhatTheStageNeeds() {
        val before = StagePlan.fingerprints(android(chain), inputs)
        val after = StagePlan.fingerprints(android(chain), inputs + ("game" to "new"))
        assertEquals(listOf("b", "d"), before.keys.filter { before[it] == after[it] })
    }

    @Test
    fun aStageThatStartsForgetsWhatIsBuiltOnIt() {
        assertEquals(setOf("c", "e", "f"), StagePlan.dependents(chain.values, "a"))
        assertEquals(setOf("c", "d", "e", "f"), StagePlan.dependents(chain.values, "b"))
        assertEquals(emptySet<String>(), StagePlan.dependents(chain.values, "f"))
        val built = StagePlan.dependents(real.values, "source")
        assertTrue(built.containsAll(listOf("patch", "link-managed", "convert", "compile", "finish")))
        assertTrue("tools" !in built && "unity" !in built && "calibrate" !in built)
    }

    @Test
    fun anUnknownInputIsRefused() {
        try {
            StageDef.parse("""{"stages": [{"id": "a", "title": "A", "weight": 1, "resumable": false, "targets": ["android"],
                "needs": [], "inputs": ["weather"], "command": ["@builtin:x"]}]}""")
            fail("an unknown input was taken")
        } catch (refused: JSONException) {
            assertTrue(refused.message!!.contains("weather"))
        }
    }

    @Test
    fun theEstimateCountsOnlyTheStagesThatRun() {
        val estimate = Estimate.parse(File(assets, "estimate.json").readText())
        val all = RunState().apply {
            for (def in android(real)) stages[def.id] = RunState.Stage()
            deviceClass = "low"
            jobs = 3
            speedFactor = 1.0
        }
        val whole = estimate.leftMs(all, 0)
        val update = all.copy()
        for (id in durable) update.stages[id]!!.apply { status = RunState.STAGE_DONE; skipped = true }
        val left = estimate.leftMs(update, 0)
        val single = RunState().apply {
            for (id in durable) stages[id] = RunState.Stage()
            deviceClass = "low"
            jobs = 3
            speedFactor = 1.0
        }
        assertEquals(whole - estimate.leftMs(single, 0), left)
        assertTrue(left < whole)
        // and the bar: a left-out stage counts for nothing, so an Update starts at 0 %
        assertEquals(0.0, update.overall(real), 1e-9)
    }

    @Test
    fun theStandInListHasItsOwnFigures() {
        val estimate = Estimate.parse(File(assets, "estimate-standin.json").readText())
        val state = RunState().apply {
            for (def in android(standin)) stages[def.id] = RunState.Stage()
            speedFactor = 2.0
        }
        // the stand-in's seconds at speed 1, twice as long at factor 2 (source and sign take a fixed second)
        assertEquals(((3 + 5 + 3 + 2 + 8 + 25 + 3 + 8 + 4) * 2 + 2) * 1000L, estimate.leftMs(state, 0))
    }

    @Test
    fun aBuildTimeIsToldWithItsUncertainty() {
        assertEquals("about 10 to 15 minutes", Wording.buildTime(12 * 60_000L, "sample"))
        assertEquals("about 9 to 15 minutes", Wording.buildTime(667_000L, "stages"))
        assertEquals("about 2 to 4 minutes", Wording.buildTime(180_000L, "sample"))
        assertEquals("under a minute", Wording.buildTime(30_000L, "sample"))
        assertEquals("about 1 to 2 minutes", Wording.buildTime(55_000L, "sample"))
        assertEquals("about 2.5 to 4 hours", Wording.buildTime(3 * 3600_000L, "sample"))
        // the device class's guess before anything is measured is far rougher
        assertEquals("about 20 to 80 minutes", Wording.buildTime(48 * 60_000L, "class"))
        assertEquals("1,240", Wording.count(1240))
        assertEquals("2 files differ from version 2.5.0 and 205 are missing. The build may fail, or the game may not work.",
            Wording.checkFailed(2, 205, "2.5.0"))
        assertEquals("1 file differs from version 2.5.0 and 1 is missing. The build may fail, or the game may not work.",
            Wording.checkFailed(1, 1, "2.5.0"))
    }
}
