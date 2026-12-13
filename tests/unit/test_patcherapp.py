# SPDX-License-Identifier: AGPL-3.0-or-later
"""The phone patcher app's data rules and its build (k2c/patcherapp.py), without a device."""
import json
import re
import tempfile
import unittest
import unittest.mock
import zipfile
from pathlib import Path

from k2c import layout
from k2c import patcherapp
from k2c.androidsdk import AndroidSdk, ToolError

ROOT = Path(__file__).resolve().parents[2]
PATCHER = layout.ANDROID_PATCHER
MAIN = PATCHER / "app" / "src" / "main"
JAVA = MAIN / "java" / "org" / "k2c" / "patcher"
KOTLIN = MAIN / "kotlin" / "org" / "k2c" / "patcher"
ASSETS = MAIN / "assets"


def sources(*suffixes: str) -> list[Path]:
    """The project's own files: not what Gradle leaves beside them."""
    left = {"build", ".gradle", ".kotlin", ".idea"}
    return [path for path in sorted(PATCHER.rglob("*")) if path.is_file() and path.suffix in suffixes
            and not left & set(path.relative_to(PATCHER).parts)]


def kotlin() -> dict[str, str]:
    return {path.relative_to(KOTLIN).as_posix(): path.read_text(encoding="utf-8") for path in sorted(KOTLIN.rglob("*.kt"))}


class DeviceClasses(unittest.TestCase):
    def test_phones_by_their_reported_memory(self):
        # (what the device reports in GiB, cores) -> (class, jobs)
        cases = {
            (2.8, 8): ("low", 1),      # "3 GB"
            (3.8, 4): ("low", 3),      # "4 GB", the emulator's low-end profile: three compilers stayed under 1.2 GiB
            (3.8, 8): ("low", 3),
            (5.6, 8): ("mid", 6),      # "6 GB"
            (7.6, 6): ("mid", 5),      # "8 GB", the emulator's mid-range profile
            (7.6, 2): ("mid", 1),      # two cores leave one for the compilers
            (11.4, 8): ("high", 7),    # "12 GB": one core is left to the phone
            (15.2, 12): ("high", 8),
        }
        for (ram, cores), expected in cases.items():
            with self.subTest(ram=ram, cores=cores):
                found = patcherapp.device_class(ram, cores)
                self.assertEqual((found["id"], found["jobs"]), expected)

    def test_only_low_end_warns_and_keeps_big_steps_on_storage(self):
        low, mid, high = (patcherapp.device_class(ram, 8) for ram in (3.8, 7.6, 11.4))
        self.assertEqual([low["warn"], mid["warn"], high["warn"]], [True, False, False])
        self.assertEqual([low["disk_backed_heap"], mid["disk_backed_heap"], high["disk_backed_heap"]], [True, False, False])
        self.assertLess(low["convert_heap_mb"], mid["convert_heap_mb"])
        self.assertLess(mid["convert_heap_mb"], high["convert_heap_mb"])

    def test_jobs_never_ask_for_more_memory_than_the_device_has(self):
        spec = patcherapp.load_device_classes()
        for tenth in range(10, 240):
            ram = tenth / 10
            for cores in (1, 2, 4, 8, 16):
                found = patcherapp.device_class(ram, cores, spec)
                self.assertGreaterEqual(found["jobs"], 1)
                self.assertLessEqual(found["jobs"], max(1, cores - 1))
                if found["jobs"] > 1:
                    self.assertLessEqual(spec["reserve_gib"] + found["jobs"] * spec["job_memory_gib"], ram + 1e-9)

    def test_classes_are_ordered_and_the_last_has_no_limit(self):
        classes = patcherapp.load_device_classes()["classes"]
        limits = [one["max_ram_gib"] for one in classes]
        self.assertIsNone(limits[-1])
        self.assertEqual(limits[:-1], sorted(limits[:-1]))
        self.assertEqual([one["id"] for one in classes], ["low", "mid", "high"])

    def test_the_app_uses_the_same_rule(self):
        # DeviceCheck.classify is this rule in Java; the formula is checked by its text, the values on a device.
        java = (JAVA / "DeviceCheck.java").read_text(encoding="utf-8")
        self.assertIn('(ramGib - spec.getDouble("reserve_gib")) / spec.getDouble("job_memory_gib")', java)
        self.assertIn('Math.min(Math.min(chosen.getInt("max_jobs"), Math.max(1, cores - 1)), byMemory)', java)
        self.assertIn('one.isNull("max_ram_gib") || ramGib <= one.getDouble("max_ram_gib")', java)

    def test_required_storage_is_given_for_every_target(self):
        required = patcherapp.load_device_classes()["required_free_gib"]
        self.assertEqual(set(required), set(patcherapp.TARGETS))
        self.assertGreater(required["both"], max(required["android"], required["web"]))


class Pipeline(unittest.TestCase):
    def setUp(self):
        self.stages = patcherapp.load_pipeline()                 # the real build
        self.standin = patcherapp.load_pipeline(ASSETS / "pipeline-standin.json")      # the tests' stand-in

    def test_every_target_has_its_stages_in_order(self):
        ids = lambda target: [stage["id"] for stage in patcherapp.stages_for(self.stages, target)]
        from k2c import phonebuild
        build = [stage.id for stage in phonebuild.STAGES]
        from k2c import phoneweb
        self.assertEqual(ids("android"), ["source", "tools", "unity", "calibrate", *build, "finish"])
        self.assertEqual(ids("web"), ["source", "tools", "unity", "webtools", "calibrate",
                                      *[f"web-{stage.id}" for stage in phoneweb.STAGES]])
        self.assertEqual(ids("both"), [stage["id"] for stage in self.stages])
        with self.assertRaises(ValueError):
            patcherapp.stages_for(self.stages, "ios")
        ids = lambda target: [stage["id"] for stage in patcherapp.stages_for(self.standin, target)]
        self.assertEqual(ids("android"), ["source", "tools", "unity", "calibrate", "patch", "cpp", "compile", "link", "data",
                                          "package", "sign"])
        self.assertEqual(ids("web"), ["source", "tools", "unity", "calibrate", "patch", "web_cpp", "web_compile", "web_link",
                                      "web_data", "web_bundle"])

    def test_the_real_stages_run_the_builds_stages_in_its_order_and_with_its_needs(self):
        from k2c import phonebuild
        by_id = {stage["id"]: stage for stage in self.stages}
        for stage in phonebuild.STAGES:
            mine = by_id[stage.id]
            self.assertEqual(mine["command"], [f"@phonebuild:{stage.id}"])
            self.assertEqual(mine["resumable"], stage.resumable, stage.id)
            self.assertLessEqual(set(stage.needs), set(mine["needs"]), stage.id)
        # Unity's parts are fetched with the bundled Python, so the tools are unpacked first
        self.assertIn("tools", by_id["unity"]["needs"])
        self.assertEqual(by_id["finish"]["needs"], ["sign"])
        # the browser build: phoneweb's stages under its own ids, with its needs
        from k2c import phoneweb
        for stage in phoneweb.STAGES:
            mine = by_id[f"web-{stage.id}"]
            self.assertEqual(mine["command"], [f"@phoneweb:{stage.id}"])
            self.assertEqual(mine["targets"], ["web"])
            self.assertEqual(mine["resumable"], stage.resumable, stage.id)
            self.assertLessEqual({f"web-{need}" for need in stage.needs}, set(mine["needs"]), stage.id)
        self.assertIn("webtools", by_id["web-compile"]["needs"])
        self.assertIn("webtools", by_id["web-link"]["needs"])

    def test_long_stages_can_go_on_after_a_kill(self):
        resumable = {stage["id"] for stage in self.stages if stage["resumable"]}
        self.assertEqual(resumable, {"source", "unity", "compile", "web-compile"})
        resumable = {stage["id"] for stage in self.standin if stage["resumable"]}
        self.assertTrue({"source", "unity", "compile", "data", "web_compile", "web_data"} <= resumable)

    def test_commands_name_a_tool_of_the_apk_or_a_built_in(self):
        from k2c import phonebuild
        tools = {name[len("libk2c"):-len(".so")] for name in patcherapp.NATIVE_TOOLS.values()}
        engine = (JAVA / "Pipeline.java").read_text(encoding="utf-8") + (JAVA / "StageInputs.java").read_text(encoding="utf-8")
        for stage in self.stages + self.standin:
            kind, _, name = stage["command"][0].partition(":")
            if kind == "@tool":
                self.assertIn(name, tools, stage["id"])
            elif kind == "@phonebuild":
                self.assertIn(name, phonebuild.STAGE_BY_ID, stage["id"])
            elif kind == "@phoneweb":
                from k2c import phoneweb
                self.assertIn(name, phoneweb.STAGE_BY_ID, stage["id"])
            else:
                self.assertIn(f'"{name}".equals(name)', engine, f"no built-in '{name}' in Pipeline.java")
            for argument in stage["command"] + stage.get("outputs", []):
                for placeholder in re.findall(r"\$\{(\w+)\}", argument):
                    self.assertIn('"${' + placeholder + '}"', engine, f"{stage['id']}: unknown placeholder")

    def test_broken_definitions_are_refused(self):
        def broken(change) -> Path:
            stages = json.loads(json.dumps(self.stages))
            change(stages)
            path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pipeline.json"
            path.write_text(json.dumps({"stages": stages}), encoding="utf-8")
            return path

        cases = {
            "needs a later stage": lambda s: s[0].update(needs=["compile"]),
            "defined twice": lambda s: s.append(dict(s[0])),
            "no weight": lambda s: s[1].update(weight=0),
            "unknown target": lambda s: s[1].update(targets=["ios"]),
            "bare command": lambda s: s[1].update(command=["/system/bin/sh"]),
            "missing key": lambda s: s[2].pop("resumable"),
        }
        for name, change in cases.items():
            with self.subTest(name), self.assertRaises(ValueError):
                patcherapp.load_pipeline(broken(change))

    def test_overall_progress_follows_the_weights(self):
        stages = patcherapp.stages_for(self.standin, "android")
        total = sum(stage["weight"] for stage in stages)
        self.assertEqual(patcherapp.overall(stages, {}), 0)
        self.assertAlmostEqual(patcherapp.overall(stages, {"source": ("done", 28, 28)}), 8 / total)
        half = {"source": ("done", 28, 28), "unity": ("done", 12, 12), "patch": ("done", 3, 3), "cpp": ("done", 1, 1),
                "compile": ("running", 469, 938)}
        self.assertAlmostEqual(patcherapp.overall(stages, half), (8 + 8 + 2 + 10 + 22.5) / total)
        everything = {stage["id"]: ("done", 0, 0) for stage in stages}
        self.assertEqual(patcherapp.overall(stages, everything), 1)
        # a stage without counts adds nothing until it is done
        self.assertEqual(patcherapp.overall(stages, {"cpp": ("running", 0, 0)}), 0)


class EstimateData(unittest.TestCase):
    """``estimate.json``: the known work of every stage, read by ``Estimate.java``."""

    def setUp(self):
        self.data = json.loads((ASSETS / "estimate.json").read_text(encoding="utf-8"))
        self.java = (JAVA / "Estimate.java").read_text(encoding="utf-8")

    def test_every_stage_of_the_real_list_has_its_work_and_a_kind(self):
        ids = [stage["id"] for stage in patcherapp.load_pipeline()]
        self.assertEqual(sorted(self.data["stages"]), sorted(ids))
        for name, work in self.data["stages"].items():
            self.assertIn(work["kind"], ("cpu", "parallel", "io", "fixed"), name)
            self.assertEqual("cpu_s" in work, work["kind"] == "parallel", name)   # processor-seconds for what runs in parallel
            self.assertEqual("s" in work, work["kind"] != "parallel", name)
            for key, value in work.items():
                if key != "kind":
                    self.assertGreaterEqual(value, 0, f"{name}.{key}")
        self.assertEqual(self.data["stages"]["compile"]["kind"], "parallel")
        # full generic sharing is less work for the converter and the compilers
        self.assertLess(self.data["stages"]["compile"]["cpu_s_full"], self.data["stages"]["compile"]["cpu_s"])
        self.assertLess(self.data["stages"]["convert"]["s_full"], self.data["stages"]["convert"]["s"])

    def test_every_device_class_has_a_guess_for_before_the_measurement(self):
        classes = json.loads((ASSETS / "device_classes.json").read_text(encoding="utf-8"))["classes"]
        guesses = self.data["class_factor"]
        self.assertEqual(set(guesses), {entry["id"] for entry in classes})
        self.assertGreater(guesses["low"], guesses["mid"])
        self.assertGreater(guesses["mid"], guesses["high"])
        self.assertGreater(guesses["high"], 0)

    def test_the_stand_in_list_has_figures_for_every_stage(self):
        standin = json.loads((ASSETS / "estimate-standin.json").read_text(encoding="utf-8"))
        ids = [stage["id"] for stage in patcherapp.load_pipeline(ASSETS / "pipeline-standin.json")]
        self.assertEqual(sorted(standin["stages"]), sorted(ids))
        self.assertEqual(standin["reference"]["sample_ms"], 1000)       # the stand-in calibration: one second at speed 1

    def test_the_sample_was_timed_on_the_reference_device(self):
        self.assertGreater(self.data["reference"]["sample_ms"], 100)
        self.assertTrue(self.data["reference"]["device"])
        self.assertTrue((PATCHER / "native" / "calibrate_sample.cpp").is_file())
        self.assertTrue(0 < self.data["parallel_efficiency"] <= 1)
        self.assertTrue(0 <= self.data["io_share"] <= 1)

    def test_the_app_reads_these_keys_and_orders_its_sources(self):
        for key in ("cpu_s", "cpu_s_full", "s_full", "class_factor", "parallel_efficiency", "io_share", "sample_ms"):
            self.assertIn(f'"{key}"', self.java, key)
        # finished stages before the sample, the sample before the class's guess
        factor = self.java[self.java.index("double factor(RunState state)"):self.java.index("String factorSource")]
        self.assertLess(factor.index("reference >= 20000"), factor.index("state.speedFactor > 0"))
        self.assertLess(factor.index("state.speedFactor > 0"), factor.index("classFactor.optDouble"))
        pipeline = (JAVA / "Pipeline.java").read_text(encoding="utf-8")
        self.assertIn("factorFromSample", pipeline)
        self.assertIn("estimate.csv", pipeline)


class ProgressLines(unittest.TestCase):
    def test_lines_of_the_protocol(self):
        self.assertEqual(patcherapp.parse_progress("@progress 312 937 compiling"), (312, 937, "compiling"))
        self.assertEqual(patcherapp.parse_progress("@progress 0 0 converting\n"), (0, 0, "converting"))
        self.assertEqual(patcherapp.parse_progress("@progress 5 5"), (5, 5, ""))
        self.assertEqual(patcherapp.parse_progress("@progress 1 3 file with spaces.cpp"), (1, 3, "file with spaces.cpp"))

    def test_other_lines_are_log_lines(self):
        for line in ("compiling 3 of 9", "@progress", "@progress x 9 text", "@progress 10 9 over the total",
                     "@progress -1 9 text", " @progress 1 9 text", "@pid 1234"):
            self.assertIsNone(patcherapp.parse_progress(line), line)

    def test_a_written_line_reads_back(self):
        self.assertEqual(patcherapp.parse_progress(patcherapp.progress_line(3, 9, "Assembly-CSharp__7.cpp")),
                         (3, 9, "Assembly-CSharp__7.cpp"))
        self.assertEqual(patcherapp.progress_line(0, 0), "@progress 0 0")

    def test_the_stand_in_and_the_engine_use_this_format(self):
        tool = (PATCHER / "native" / "standin.c").read_text(encoding="utf-8")
        engine = (JAVA / "Pipeline.java").read_text(encoding="utf-8")
        self.assertIn('printf("@progress %ld %ld %s\\n"', tool)
        self.assertIn('line.startsWith("@progress ")', engine)
        self.assertIn('line.startsWith("@pid ")', engine)
        self.assertIn('printf("@pid %d\\n"', (PATCHER / "native" / "k2crun.c").read_text(encoding="utf-8"))


class AppSources(unittest.TestCase):
    def test_manifest_declares_what_the_app_relies_on(self):
        manifest = (MAIN / "AndroidManifest.xml").read_text(encoding="utf-8")
        gradle = (PATCHER / "app" / "build.gradle.kts").read_text(encoding="utf-8")
        self.assertIn(f'namespace = "{patcherapp.PACKAGE}"', gradle)
        self.assertIn(f'applicationId = "{patcherapp.PACKAGE}"', gradle)
        self.assertIn(f"minSdk = {patcherapp.MIN_SDK}", gradle)
        self.assertIn(f"targetSdk = {patcherapp.TARGET_SDK}", gradle)
        self.assertIn('android:extractNativeLibs="true"', manifest)            # tools run from the native library directory
        self.assertIn("useLegacyPackaging = true", gradle)
        self.assertIn('android:foregroundServiceType="specialUse"', manifest)   # no six-hour limit
        self.assertNotIn('foregroundServiceType="dataSync"', manifest)
        for permission in ("FOREGROUND_SERVICE_SPECIAL_USE", "POST_NOTIFICATIONS", "WAKE_LOCK", "REQUEST_INSTALL_PACKAGES"):
            self.assertIn(f"android.permission.{permission}", manifest)
        self.assertNotIn('android:debuggable="', manifest)                      # only the test build is debuggable
        self.assertIn('android:icon="@mipmap/ic_launcher"', manifest)

    def test_the_default_server_is_the_public_one(self):
        gradle = (PATCHER / "app" / "build.gradle.kts").read_text(encoding="utf-8")
        self.assertIn('buildConfigField("String", "DEFAULT_SERVER", "\\"k2c.911bob.dev\\"")', gradle)
        # The only names under the project's domain anywhere in the app are the public ones.
        for path in sources(".kt", ".java", ".kts", ".xml", ".json", ".txt"):
            for host in re.findall(r"[a-z0-9.-]*911bob\.dev", path.read_text(encoding="utf-8").lower()):
                self.assertIn(host, {"k2c.911bob.dev", "play.k2c.911bob.dev"}, path.name)

    def test_the_browser_build_is_offered_only_when_the_build_says_so(self):
        # On by default since the browser build and Both were proven on the emulator; an APK built
        # with --no-browser shows them as not available in step 1, and the service never starts
        # their stages, whatever a stored choice or an intent asks.
        import inspect
        gradle = (PATCHER / "app" / "build.gradle.kts").read_text(encoding="utf-8")
        self.assertIn('(providers.gradleProperty("k2c.browser").orNull ?: "off") == "on"', gradle)
        self.assertIn('buildConfigField("boolean", "BROWSER_TARGET", browserTarget.toString())', gradle)
        self.assertIs(inspect.signature(patcherapp.build).parameters["browser"].default, True)
        source = Path(patcherapp.__file__).read_text(encoding="utf-8")
        self.assertIn('parser.add_argument("--browser", action=argparse.BooleanOptionalAction, default=True,', source)
        service = (JAVA / "PatchService.java").read_text(encoding="utf-8")
        self.assertIn('if (!"android".equals(target) && !browserOffered(this)) {', service)

    def test_without_the_browser_build_its_programs_stay_out_of_the_apk(self):
        # Node.js and wasm-opt (about 50 MB) serve only the browser stages, which such an app never runs.
        with tempfile.TemporaryDirectory() as folder:
            bundle = Path(folder) / "bundle"
            (bundle / "x86_64" / "lib").mkdir(parents=True)
            for name in ("libk2cclang.so", "libk2cnode.so", "libk2cwasmopt.so"):
                (bundle / "x86_64" / "lib" / name).write_bytes(b"program")
            (bundle / "x86_64" / "tools-x86_64.k2cb.xz").write_bytes(b"archive")
            (bundle / "x86_64" / "bundle.json").write_text(json.dumps({"id": "abc", "archive": "tools-x86_64.k2cb.xz"}),
                                                          encoding="utf-8")
            with unittest.mock.patch.object(patcherapp, "build_native", return_value=[]):
                for browser, wanted in ((False, ["libk2cclang.so"]), (True, ["libk2cclang.so", "libk2cnode.so", "libk2cwasmopt.so"])):
                    generated, bundled = patcherapp.generated_layout(None, Path(folder) / "work", ("x86_64",), bundle, False,
                                                                     say=lambda *_: None, browser=browser)
                    self.assertEqual(sorted(path.name for path in (generated / "jniLibs" / "x86_64").iterdir()), wanted)
                    self.assertEqual(bundled["x86_64"]["programs"], wanted)

    def test_tags_the_device_test_looks_for_exist(self):
        screens = "\n".join(text for name, text in kotlin().items() if name.startswith("ui/"))
        tags = set(re.findall(r'"([a-z][a-z0-9_]*)"', screens))
        tags |= {f"{row}_{part}" for row in tags if row.startswith("row_") for part in ("state", "retry")}
        tags |= {f"copy_{command}" for command in tags if command.startswith("cmd_")}
        tags |= {f"{prefix}{item}{suffix}" for item in ("game", "apk", "bundle", "work", "tools", "unity")
                 for prefix, suffix in (("storage_", ""), ("storage_", "_where"), ("storage_", "_size"), ("storage_", "_title"),
                                        ("button_delete_", ""))}
        tags |= {f"{group}_{choice}" for group, choices in (("radio", patcherapp.TARGETS), ("theme", ("system", "light", "dark", "black")),
                                                           ("generics", ("auto", "full", "default"))) for choice in choices}
        test = (ROOT / "tests" / "integration" / "test_patcher_app.py").read_text(encoding="utf-8")
        wanted = set(re.findall(r'\bid="(\w+)"', test))
        self.assertTrue(wanted, "the device test names no ids")
        self.assertEqual(wanted - tags, set())
        self.assertIn("testTagsAsResourceId = true", screens)                   # what makes a tag an id for the test

    def test_the_fixed_wording_is_on_the_screens(self):
        flow = kotlin()["ui/Flow.kt"]
        for line in ("Your password goes to Steam only and is not saved.",
                     "These files come from Unity under Unity's terms.",
                     "I want to download it myself"):
            self.assertIn(line, flow)
        dlc = ("DLC ownership can't be verified this way. You won't be able to access DLC content. "
               "To play with your DLC, go back and sign in with Steam.")
        self.assertIn(dlc, re.sub(r'"\s*\+\s*"', "", flow))
        # A copy the player brought never turns DLC on, and no screen offers a list to tick.
        config = (JAVA / "PhoneBuildConfig.java").read_text(encoding="utf-8")
        self.assertIn('if (!"steam".equals(state.source)) {', config)
        about = kotlin()["ui/More.kt"]
        self.assertIn("Inspired by the Morphe manager", about)
        self.assertIn("No code of theirs is included.", about)

    def test_the_password_is_not_kept_or_logged(self):
        for path in sorted(JAVA.glob("*.java")):
            source = path.read_text(encoding="utf-8")
            self.assertNotRegex(source, r"Log\.\w+\([^)]*(password|secret|token|guardCode)", path.name)
            self.assertNotRegex(source, r"put(String|Extra)\([^)]*(password|secret|refreshToken)", path.name)
            if path.name != "Redactor.java":
                # A line for the Steam log has one way out: the redactor.
                self.assertNotRegex(source, r"System\.(out|err)\.print", path.name)
        for name, source in kotlin().items():
            self.assertNotRegex(source, r"Log\.\w+\([^)]*(password|secret|token|guardCode)", name)
            self.assertNotRegex(source, r"put(String|Extra)\([^)]*(password|secret|refreshToken)", name)
            self.assertNotRegex(source, r"\bprintln\(", name)
        screen = kotlin()["ui/Flow.kt"]
        typed = screen[screen.index("val secret = password.toCharArray()"):]
        self.assertLess(typed.index('password = ""'), typed.index("login.send(secret)"))
        # The sign-in in the model hands the array on and keeps no password of its own.
        login = kotlin()["SteamLogin.kt"]
        self.assertNotRegex(login, r"va[lr] password")
        self.assertIn('steam.signIn(name, password, "")', login)
        self.assertIn("override fun signIn(account: String, password: CharArray, code: String) = "
                      "Engine.steamSignIn(context, account, password, code)", kotlin()["MainActivity.kt"])
        self.assertNotIn("rememberSaveable", screen)                            # nothing typed outlives the screen
        engine = kotlin()["Engine.kt"]
        sign_in = engine[engine.index("fun steamSignIn("):engine.index("fun steamWaitForApproval(")]
        self.assertRegex(sign_in, r"finally \{\s+password\.fill\('\\u0000'\)")
        # The token goes to the keystore-sealed vault and nowhere else; the vault never sees a password.
        vault = (JAVA / "TokenVault.java").read_text(encoding="utf-8")
        self.assertIn('"AndroidKeyStore"', vault)
        self.assertNotIn("password", vault.split("final class TokenVault")[1])
        backend = (JAVA / "JavaSteamBackend.java").read_text(encoding="utf-8")
        self.assertIn("details.password = null;", backend)
        # The library's own logging is only ever switched on by the anonymous probe.
        users = [p.name for p in JAVA.glob("*.java") if "JavaSteamBackend.diagnostics(" in p.read_text(encoding="utf-8")]
        self.assertEqual(users, ["RealSteamSource.java"])
        probe = (JAVA / "RealSteamSource.java").read_text(encoding="utf-8").split("String probeAnonymous()")[1]
        self.assertIn("JavaSteamBackend.diagnostics(log)", probe)
        self.assertIn("steam.anonymous();", probe)

    def test_the_fake_steam_is_only_for_the_debuggable_build(self):
        source = (JAVA / "RealSteamSource.java").read_text(encoding="utf-8")
        self.assertRegex(source, r"FLAG_DEBUGGABLE\) != 0;\s+if \(!debuggable \|\| on == fake\) \{\s+return false;")

    def test_the_six_dlc_and_no_other(self):
        source = (JAVA / "SteamSignIn.java").read_text(encoding="utf-8")
        ids = [int(x) for x in re.search(r"int\[\] DLC = \{([^}]*)\}", source).group(1).split(",")]
        self.assertEqual(ids, [1708680, 2736340, 3062350, 3062360, 3939430, 4742120])
        self.assertIn("static final int APP = 701160;", source)
        self.assertIn("static final int DEPOT = 701162;", source)

    def test_removing_a_folder_never_follows_a_link(self):
        # The work folder of a build links to Unity's sources and to the compiler's headers. A
        # delete that followed those links emptied both after every finished build.
        for name, method in (("Runs.java", "static void delete(File file)"),
                             ("Tools.java", "private static void makeWritable(File file)")):
            source = (JAVA / name).read_text(encoding="utf-8")
            body = source[source.index(method):]
            self.assertLess(body.index("Files.isSymbolicLink(file.toPath())"), body.index("file.listFiles()"), name)
        for name in sorted(path.name for path in JAVA.glob("*.java")):
            source = (JAVA / name).read_text(encoding="utf-8")
            for found in re.finditer(r"\.listFiles\(\)", source):
                before = source[max(0, found.start() - 400):found.start()]
                recursive = re.search(r"static void (\w+)\(File \w+\)[^;]*$", before, re.S)
                if recursive:
                    self.assertIn("isSymbolicLink", before, f"{name}: {recursive.group(1)} walks a folder")

    def test_nothing_is_fetched_from_unity_before_the_player_agrees(self):
        from k2c import unityfetch
        service = (JAVA / "PatchService.java").read_text(encoding="utf-8")
        pipeline = (JAVA / "Pipeline.java").read_text(encoding="utf-8")
        # the run's consent is what the player chose on the screen ...
        self.assertIn('state.unityConsent = context.getSharedPreferences("choices", MODE_PRIVATE).getBoolean("unity_consent", false);',
                      service)
        # ... the test switch counts in the debuggable build only ...
        test_only = service[service.index("state.pipeline = switches.getString("):]
        test_only = test_only[:test_only.index("}")]
        self.assertIn('switches.getBoolean("unity_consent", false)', test_only)
        self.assertEqual(service.count('switches.getBoolean("unity_consent"'), 1)
        # ... the choice is written in one place, the "I agree" box of step 3 ...
        code = kotlin()
        self.assertEqual(sum(text.count('putBoolean("unity_consent"') for text in code.values()), 1)
        self.assertEqual(sum(len(re.findall(r"unityConsent = ", text)) for text in code.values()), 1)
        screen = code["ui/Flow.kt"]
        row = screen[screen.index("These files come from Unity under Unity's terms."):]
        self.assertLess(row.index("model.choices.unityConsent = it"), row.index('Text("I agree"'))
        self.assertIn('else -> Primary(if (running) "Downloading…" else "Download", enabled = agreed && model.downloadsReady != null,', screen)
        self.assertIn("if (!choices.unityConsent) return", code["MainActivity.kt"])
        # ... and it reaches the fetch as the variable the fetch refuses without.
        self.assertIn(f'environment.put("{unityfetch.CONSENT_VARIABLE}", state.unityConsent ? "1" : "0")', pipeline)
        self.assertIn('"ensure"', pipeline)
        by_id = {stage["id"]: stage for stage in patcherapp.load_pipeline()}
        self.assertEqual(by_id["unity"]["command"], ["@builtin:unity"])


class StagesKeptBetweenRuns(unittest.TestCase):
    """What a stage reads and keeps (``inputs``, ``outputs``), from which the app decides what an
    Update leaves out (StagePlan.java; the rule itself is tested on the JVM, StagePlanTest.kt)."""

    def setUp(self):
        self.lists = {"real": patcherapp.load_pipeline(), "standin": patcherapp.load_pipeline(ASSETS / "pipeline-standin.json")}

    def test_only_what_fetches_unpacks_or_measures_is_kept_across_runs(self):
        for name, stages in self.lists.items():
            kept = [stage["id"] for stage in stages if "outputs" in stage]
            fetched = ["webtools"] if name == "real" else []              # the browser target's libraries
            self.assertEqual(kept, ["source", "tools", "unity", *fetched, "calibrate"], name)

    def test_nothing_kept_reads_the_patch_and_everything_built_does(self):
        for name, stages in self.lists.items():
            for stage in stages:
                kept = "outputs" in stage
                self.assertEqual("patch" in stage.get("inputs", []), not kept and stage["id"] not in ("finish", "web"),
                                 f"{name}: {stage['id']}")
                if not kept and stage["id"] not in ("finish", "web"):
                    self.assertTrue({"options", "abi"} <= set(stage["inputs"]), f"{name}: {stage['id']}")

    def test_the_app_and_the_pc_know_the_same_inputs(self):
        java = (JAVA / "StagePlan.java").read_text(encoding="utf-8")
        listed = re.search(r'INPUTS = Collections.unmodifiableList\(Arrays.asList\(([^)]*)\)\)', java).group(1)
        self.assertEqual(tuple(re.findall(r'"(\w+)"', listed)), patcherapp.STAGE_INPUTS)
        inputs = (JAVA / "StageInputs.java").read_text(encoding="utf-8")
        for name in patcherapp.STAGE_INPUTS:
            self.assertIn(f'out.put("{name}", ', inputs)

    def test_a_list_with_an_unknown_input_or_bad_outputs_is_refused(self):
        for change in ({"inputs": ["weather"]}, {"outputs": "a path"}, {"outputs": [""]}):
            stages = json.loads(json.dumps(self.lists["real"]))
            stages[0].update(change)
            path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "pipeline.json"
            path.write_text(json.dumps({"stages": stages}), encoding="utf-8")
            with self.subTest(change), self.assertRaises(ValueError):
                patcherapp.load_pipeline(path)

    def test_the_record_lies_outside_the_run_folder_a_new_run_deletes(self):
        record = (JAVA / "StageRecord.java").read_text(encoding="utf-8")
        self.assertIn('new File(context.getFilesDir(), "stages.json")', record)
        pipeline = (JAVA / "Pipeline.java").read_text(encoding="utf-8")
        start = pipeline[pipeline.index("private int runStage("):]
        # a stage that starts forgets its own record and that of everything built on it, before it runs
        self.assertLess(start.index("StageRecord.forget(context, stale)"), start.index("runBuiltin(def"))
        self.assertIn("StageRecord.put(context, def.id, stage.fingerprint)", start)


class ReleaseSigning(unittest.TestCase):
    """The patcher APK for players is signed with the release key; the throwaway key only with --test-signing."""

    def keystore(self) -> Path:
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "release.p12"
        path.write_bytes(b"not read by these tests")
        return path

    def test_a_release_without_the_release_key_is_refused_before_anything_is_built(self):
        with tempfile.TemporaryDirectory() as folder:
            with self.assertRaises(ToolError) as refused:
                patcherapp.build(Path(folder) / "p.apk", Path(folder) / "work", debuggable=False, say=lambda *_: None)
            self.assertIn("--keystore", str(refused.exception))
            self.assertIn("--test-signing", str(refused.exception))
            self.assertFalse((Path(folder) / "work").exists(), "something was made before the refusal")
            with self.assertRaises(ToolError):
                patcherapp.choose_signing(True, None, False, Path(folder))

    def test_the_command_line_refuses_too_and_takes_no_password(self):
        with tempfile.TemporaryDirectory() as folder, unittest.mock.patch("sys.stderr"):
            self.assertEqual(patcherapp.main(["--release", "--work", folder]), 1)
            self.assertEqual(patcherapp.main(["--key-alias", "k2c", "--work", folder]), 1)       # an alias needs a keystore
            for option in ("--password", "--keystore-password", "--key-pass", "--storepass"):
                with self.assertRaises(SystemExit):
                    patcherapp.main(["--release", option, "secret"])

    def test_the_password_comes_from_the_environment_or_a_prompt(self):
        path = self.keystore()
        asked = []
        prompt = lambda text: asked.append(text) or "typed"
        key = patcherapp.release_keystore(path, "release", {patcherapp.KEY_PASSWORD_VARIABLE: "from-env"}, prompt)
        self.assertEqual((key.alias, key.password, asked), ("release", "from-env", []))
        key = patcherapp.release_keystore(path, "release", {}, prompt)
        self.assertEqual((key.password, len(asked)), ("typed", 1))
        self.assertNotIn("typed", asked[0])
        with self.assertRaises(ToolError):
            patcherapp.release_keystore(path, "release", {}, lambda text: "")
        with self.assertRaises(ToolError):
            patcherapp.release_keystore(path, "", {patcherapp.KEY_PASSWORD_VARIABLE: "x"}, prompt)
        with self.assertRaises(ToolError):
            patcherapp.release_keystore(path.with_name("absent.p12"), "release", {patcherapp.KEY_PASSWORD_VARIABLE: "x"}, prompt)
        release_key = patcherapp.apktool.Keystore(path, "release", "from-env")
        self.assertEqual(patcherapp.choose_signing(True, release_key, False, path.parent), (release_key, "release"))

    def test_the_report_names_the_signing_certificate(self):
        report = ("Verifies\nVerified using v2 scheme (APK Signature Scheme v2): true\n"
                  "Signer #1 certificate DN: CN=K2C\nSigner #1 certificate SHA-256 digest: " + "AB" * 32 + "\n")
        self.assertEqual(patcherapp.certificate_sha256(report), "ab" * 32)
        self.assertEqual(patcherapp.certificate_sha256("Verifies\n"), "")
        source = (ROOT / "k2c" / "patcherapp.py").read_text(encoding="utf-8")
        self.assertIn('"certificate_sha256": certificate', source)
        self.assertNotIn("keystore.password)", source.split("def gradle(")[0].split("def check_keystore")[0])


class SteamLibraries(unittest.TestCase):
    def test_every_library_is_a_pinned_release_with_a_checksum(self):
        spec = patcherapp.load_steam_libs()
        names = {lib["module"]: lib for lib in spec["libraries"]}
        self.assertEqual(names["javasteam"]["licence"], "MIT")
        for needed in ("javasteam", "protobuf-java", "bcprov-jdk18on", "xz", "zstd-jni", "kotlin-stdlib", "okhttp-jvm"):
            self.assertIn(needed, names)
        self.assertEqual(len({lib["file"] for lib in spec["libraries"]}), len(spec["libraries"]))
        # Licences that can be combined with this AGPL project, as the projects declare them.
        self.assertLessEqual({lib["licence"] for lib in spec["libraries"]},
                             {"MIT", "Apache-2.0", "BSD-3-Clause", "BSD-2-Clause", "0BSD"})
        self.assertTrue(spec["repository"].startswith("https://"))

    def test_a_list_without_checksum_or_with_a_snapshot_is_refused(self):
        good = json.loads(patcherapp.STEAM_LIBS.read_text(encoding="utf-8"))
        for change in ({"sha256": "abc"}, {"version": "1.0-SNAPSHOT"}, {"file": "tool.exe"}, {"licence": ""}):
            with self.subTest(change=change), tempfile.TemporaryDirectory() as folder:
                bad = json.loads(json.dumps(good))
                bad["libraries"][0].update(change)
                path = Path(folder) / "libs.json"
                path.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError):
                    patcherapp.load_steam_libs(path)

    def test_a_download_with_the_wrong_content_is_deleted_and_stops_the_build(self):
        import io
        with tempfile.TemporaryDirectory() as folder:
            asked = []

            def opener(url):
                asked.append(url)
                return io.BytesIO(b"not the jar")

            with self.assertRaises(ToolError):
                patcherapp.fetch_steam_libs(Path(folder), say=lambda *_: None, opener=opener)
            self.assertEqual(len(asked), 1)
            self.assertTrue(asked[0].startswith("https://repo1.maven.org/maven2/"))
            self.assertEqual(list(Path(folder).iterdir()), [])

    def test_no_jar_is_in_the_repository(self):
        found = sources(".jar", ".aar", ".dex", ".so", ".apk")
        found += [p for place in (ROOT / "k2c", ROOT / "tests") for p in place.rglob("*") if p.suffix in (".jar", ".aar", ".dex")]
        self.assertEqual(found, [])

    def test_gradle_is_pinned_and_checked_and_no_wrapper_is_kept(self):
        self.assertRegex(patcherapp.GRADLE_SHA256, r"^[0-9a-f]{64}$")
        self.assertIn(patcherapp.GRADLE_VERSION, patcherapp.GRADLE_URL)
        self.assertFalse((PATCHER / "gradlew").exists())
        self.assertFalse((PATCHER / "gradle" / "wrapper").exists())
        with tempfile.TemporaryDirectory() as folder:
            class Wrong:
                def __enter__(self):
                    return self

                def __exit__(self, *_):
                    return False

                def read(self, *_):
                    data, self.data = getattr(self, "data", b"not gradle"), b""
                    return data
            with self.assertRaises(ToolError):
                patcherapp.ensure_gradle(Path(folder), say=lambda *_: None, opener=lambda *_a, **_k: Wrong())
            self.assertEqual([p for p in Path(folder).rglob("*") if p.is_file()], [])

    def test_every_dependency_gradle_downloads_is_checked(self):
        listed = (PATCHER / "gradle" / "verification-metadata.xml").read_text(encoding="utf-8")
        self.assertIn("<verify-metadata>true</verify-metadata>", listed)
        self.assertGreater(listed.count("<sha256 "), 100)
        self.assertLess(len(listed.encode("utf-8")), 524288)                    # the commit guard's limit for one file
        settings = (PATCHER / "settings.gradle.kts").read_text(encoding="utf-8")
        self.assertIn("FAIL_ON_PROJECT_REPOS", settings)
        properties = (PATCHER / "gradle.properties").read_text(encoding="utf-8")
        for line in ("org.gradle.jvmargs=-Xmx2g", "org.gradle.workers.max=1", "org.gradle.parallel=false"):
            self.assertIn(line, properties)


def jdk() -> str:
    try:
        return patcherapp.find_javac()
    except (ToolError, OSError) as error:
        return ""


def make_junctions(base: Path) -> bool:
    """For SteamTests' prune test: a game folder with two Windows junctions to a folder outside it.
    False (nothing made) where junctions cannot be made: not Windows."""
    try:
        import _winapi
        create = _winapi.CreateJunction
    except (ImportError, AttributeError):
        return False
    data = base / "root" / "KingdomTwoCrowns.app" / "Contents" / "Resources" / "Data"
    data.mkdir(parents=True)
    (data / "level0").write_bytes(b"a")
    inside = base / "outside" / "inside"
    inside.mkdir(parents=True)
    (inside / "keep.txt").write_text("not the depot's", encoding="utf-8")
    create(str(inside), str(data / "Linked"))
    create(str(inside), str(data / "ListedLink"))
    return True


@unittest.skipUnless(jdk(), "no JDK 17 here")
class SteamSideOnThePc(unittest.TestCase):
    """The download's bookkeeping, the sign-in's steps and the clean log, against a made-up Steam
    (apps/android-patcher/javatest/.../SteamTests.java): no Steam, no account, no Android."""

    def test_the_java_tests_pass(self):
        import subprocess
        javac = Path(jdk())
        java = javac.with_name("java.exe" if javac.suffix == ".exe" else "java")
        sources = [JAVA / name for name in ("Redactor.java", "DepotDownload.java", "SteamBackend.java", "SteamSource.java",
                                            "SteamSignIn.java", "FakeSteamBackend.java")]
        sources.append(PATCHER / "javatest" / "org" / "k2c" / "patcher" / "SteamTests.java")
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "classes"
            out.mkdir()
            subprocess.run([str(javac), "-Xlint:-options", "-source", "8", "-target", "8", "-encoding", "UTF-8",
                            "-d", str(out), *map(str, sources)], check=True, capture_output=True, text=True)
            scratch = Path(folder) / "scratch"
            scratch.mkdir()
            junctions = make_junctions(scratch / "prune-links")
            ran = subprocess.run([str(java), "-cp", str(out), "org.k2c.patcher.SteamTests", str(scratch)],
                                 capture_output=True, text=True, timeout=300)
            if junctions:
                self.assertTrue((scratch / "prune-links" / "outside" / "inside" / "keep.txt").is_file())
        lines = ran.stdout.splitlines()
        failed = [line for line in lines if line.startswith("FAIL")]
        self.assertEqual(failed, [], ran.stdout + ran.stderr)
        self.assertEqual(ran.returncode, 0, ran.stdout + ran.stderr)
        passed = [line.split()[1] for line in lines if line.startswith("PASS")]
        self.assertGreaterEqual(len(passed), 18)
        for wanted in ("resume_after_network_loss_fetches_only_the_rest", "log_has_no_name_password_code_or_token",
                       "wrong_password_is_refused_and_nothing_stored", "no_free_space_stops_before_writing",
                       "owned_dlc_depot_is_fetched_and_the_soundtrack_never",
                       "the_supported_game_version_is_asked_for_not_the_public_one",
                       "download_signs_in_again_after_the_connection_dropped",
                       "a_cancelled_sign_in_takes_no_code_and_a_new_one_starts",
                       "an_error_inside_the_app_stops_at_once_and_does_not_blame_the_connection"):
            self.assertIn(wanted, passed)
        if junctions:
            self.assertIn("prune_deletes_a_junction_as_a_link_and_never_enters_one", passed)

    def test_every_source_has_the_licence_header(self):
        files = sources(".java", ".c", ".cpp", ".kt", ".kts", ".xml") + [ROOT / "k2c" / "patcherapp.py", ROOT / "k2c" / "patchbundle.py"]
        files = [path for path in files if path.name != "verification-metadata.xml"]      # Gradle writes that one
        self.assertGreater(len(files), 40)
        for path in files:
            self.assertIn("SPDX-License-Identifier: AGPL-3.0-or-later", path.read_text(encoding="utf-8")[:200], path.name)


def build_tools() -> str:
    """Empty when the APK can be built here, else why not."""
    try:
        sdk = AndroidSdk.locate()
        sdk.tool("aapt2"), sdk.android_jar(), sdk.ndk()
        patcherapp.find_javac()
    except (ToolError, OSError) as error:
        return str(error).splitlines()[0]
    if not (patcherapp.GRADLE_DIR / f"gradle-{patcherapp.GRADLE_VERSION}" / ".k2c-checked").is_file():
        return "Gradle is not fetched yet (python -m k2c patcherapp fetches it)"
    return ""


@unittest.skipIf(build_tools(), f"the patcher APK cannot be built here: {build_tools()}")
class Build(unittest.TestCase):
    def test_the_apk_holds_the_app_its_tools_and_its_data(self):
        with tempfile.TemporaryDirectory() as folder:
            out = Path(folder) / "patcher.apk"
            report = patcherapp.build(out, Path(folder) / "work", abis=("x86_64", "arm64-v8a"), say=lambda *_: None)
            self.assertEqual(report["package"], patcherapp.PACKAGE)
            self.assertEqual(report["gradle"], patcherapp.GRADLE_VERSION)
            with zipfile.ZipFile(out) as archive:
                names = set(archive.namelist())
                for wanted in ("AndroidManifest.xml", "classes.dex", "resources.arsc", "assets/pipeline.json",
                               "assets/depot.json", "res/mipmap-anydpi-v26/ic_launcher.xml",
                               "lib/x86_64/libzstd-jni-1.5.7-6.so", "lib/arm64-v8a/libzstd-jni-1.5.7-6.so",
                               "META-INF/services/io.ktor.client.HttpClientEngineContainer",
                               "assets/device_classes.json", "lib/x86_64/libk2crun.so", "lib/x86_64/libk2cstandin.so",
                               "lib/arm64-v8a/libk2crun.so", "lib/arm64-v8a/libk2cstandin.so"):
                    self.assertIn(wanted, names)
                self.assertEqual(json.loads(archive.read("assets/pipeline.json"))["stages"][0]["id"], "source")
                self.assertEqual(json.loads(archive.read("assets/depot.json"))["manifest"], patcherapp.GAME_MANIFEST)
                for name in names:
                    if name.startswith("lib/"):
                        self.assertEqual(archive.read(name)[:4], b"\x7fELF", name)
            badging = patcherapp.apktool.badging(AndroidSdk.locate(), out)
            self.assertIn(f"package: name='{patcherapp.PACKAGE}'", badging)
            self.assertRegex(badging, r"(minSdkVersion|sdkVersion):'28'")
            self.assertIn("targetSdkVersion:'36'", badging)
            self.assertIn("application-debuggable", badging)
            self.assertIn("native-code: 'arm64-v8a' 'x86_64'", badging)
            # a test build: the throwaway key, and the report names its certificate
            self.assertEqual(report["signing"]["key"], "test")
            self.assertRegex(report["signing"]["certificate_sha256"], r"^[0-9a-f]{64}$")
            # Its output, key and caches stayed in its own work folder: a device test's build in
            # work/patcher-app was not touched.
            self.assertTrue((patcherapp.gradle_dirs(Path(folder) / "work")["build"] / "app" / "outputs").is_dir())
            self.assertTrue((Path(folder) / "work" / "debug-key").is_dir())


class BuildsKeptApart(unittest.TestCase):
    """Two builds at once (this suite's Build test and a device test's) must not share Gradle's
    output, its caches or the signing key; they once did, and a device test installed an APK
    signed with the unit test's temporary key, or Kotlin's incremental cache broke."""

    def test_every_work_folder_has_its_own_gradle_folders(self):
        with tempfile.TemporaryDirectory() as folder:
            one, two = patcherapp.gradle_dirs(Path(folder) / "a"), patcherapp.gradle_dirs(Path(folder) / "b")
            for name in ("build", "project_cache", "kotlin"):
                self.assertNotEqual(one[name], two[name])
                self.assertTrue(one[name].is_relative_to((Path(folder) / "a").resolve()), name)
                self.assertFalse(one[name].is_relative_to(patcherapp.PATCHER_DIR), name)

    def test_gradle_is_told_the_folders(self):
        seen = {}

        def fake_run(argv, env=None, timeout=None, **_):
            seen["argv"] = [str(part) for part in argv]
            return ""
        with tempfile.TemporaryDirectory() as folder, \
                unittest.mock.patch.object(patcherapp, "ensure_gradle", return_value="gradle"), \
                unittest.mock.patch.object(patcherapp, "java_home", return_value=Path(folder)), \
                unittest.mock.patch.object(patcherapp, "run", fake_run):
            patcherapp.gradle([":app:assembleDebug"], Path(folder) / "work")
            dirs = patcherapp.gradle_dirs(Path(folder) / "work")
        argv = seen["argv"]
        self.assertEqual(argv[argv.index("--project-cache-dir") + 1], str(dirs["project_cache"]))
        self.assertIn(f"-Pk2c.buildDir={dirs['build'].as_posix()}", argv)
        self.assertIn(f"-Pkotlin.project.persistent.dir={dirs['kotlin'].as_posix()}", argv)

    def test_the_gradle_project_takes_the_build_folder(self):
        root = (patcherapp.PATCHER_DIR / "build.gradle.kts").read_text(encoding="utf-8")
        self.assertIn('providers.gradleProperty("k2c.buildDir")', root)
        self.assertIn("layout.buildDirectory.set(", root)
        # The signing key of a build is the one of its own work folder.
        with tempfile.TemporaryDirectory() as folder:
            key, kind = patcherapp.choose_signing(False, None, False, Path(folder) / "work")
            self.assertEqual(kind, "test")
            self.assertTrue(Path(key.path).resolve().is_relative_to((Path(folder) / "work").resolve()))


class DepotList(unittest.TestCase):
    """The list a copy the player brought is checked against (k2c/data/depot-<manifest>.json)."""

    def test_the_list_names_the_files_a_build_reads_and_nothing_of_their_content(self):
        listed = json.loads((patcherapp.DATA_DIR / f"depot-{patcherapp.GAME_MANIFEST}.json").read_text(encoding="utf-8"))
        self.assertEqual((listed["app"], listed["depot"], listed["manifest"]),
                         (patcherapp.GAME_APP, patcherapp.GAME_DEPOT, patcherapp.GAME_MANIFEST))
        self.assertRegex(listed["game_version"], r"^\d+\.\d+\.\d+$")
        # Both patchers are for the same copy of the game: the PC patcher's manifest and version.
        from k2c import pcpatcher
        self.assertEqual((listed["manifest"], listed["game_version"]), (pcpatcher.DEPOT_MANIFEST, pcpatcher.GAME_VERSION))
        self.assertGreater(len(listed["files"]), 100)
        self.assertEqual(listed["bytes"], sum(item["size"] for item in listed["files"]))
        for item in listed["files"]:
            self.assertEqual(set(item), {"path", "size", "sha256"})
            self.assertTrue(item["path"].startswith(patcherapp.DEPOT_WANTED), item["path"])
            self.assertRegex(item["sha256"], r"^[0-9a-f]{64}$")

    def test_a_list_is_made_from_a_copy_and_a_folder_without_the_game_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            depot = Path(folder)
            data = depot / "KingdomTwoCrowns.app" / "Contents" / "Resources" / "Data"
            (data / "Managed").mkdir(parents=True)
            (depot / "KingdomTwoCrowns.app" / "Contents" / "Info.plist").write_bytes(b"plist")
            (depot / "KingdomTwoCrowns.app" / "Contents" / "MacOS").mkdir()
            (depot / "KingdomTwoCrowns.app" / "Contents" / "MacOS" / "game").write_bytes(b"not read by a build")
            with self.assertRaises(ToolError):
                patcherapp.depot_list(depot, "1.0.0")
            (data / "Managed" / "Assembly-CSharp.dll").write_bytes(b"code")
            listed = patcherapp.depot_list(depot, "1.0.0", "7")
            self.assertEqual([item["path"] for item in listed["files"]],
                             ["KingdomTwoCrowns.app/Contents/Info.plist",
                              "KingdomTwoCrowns.app/Contents/Resources/Data/Managed/Assembly-CSharp.dll"])
            self.assertEqual(listed["bytes"], 9)
            self.assertEqual(listed["manifest"], "7")

    @staticmethod
    def steam_manifest_bytes(files: dict, manifest: int = 7, encrypted: bool = False) -> bytes:
        """A made-up Steam depot manifest: a folder entry, then each file's name, size and SHA-1."""
        import hashlib
        import struct

        def varint(value):
            out = bytearray()
            while True:
                byte, value = value & 0x7F, value >> 7
                out.append(byte | (0x80 if value else 0))
                if not value:
                    return bytes(out)

        def field(number, value):
            if isinstance(value, int):
                return varint(number << 3) + varint(value)
            return varint(number << 3 | 2) + varint(len(value)) + value

        mappings = field(1, field(1, b"KingdomTwoCrowns.app") + field(2, 0) + field(3, 64))
        for name, content in files.items():
            mappings += field(1, field(1, name.replace("/", "\\").encode()) + field(2, len(content)) + field(3, 0)
                              + field(5, hashlib.sha1(content).digest()) + field(6, field(1, b"x" * 20)))
        meta = field(1, 701162) + field(2, manifest) + field(4, int(encrypted))
        return (struct.pack("<II", 0x71F617D0, len(mappings)) + mappings + struct.pack("<II", 0x1F4812BE, len(meta))
                + meta + struct.pack("<II", 0x1B81B817, 0) + struct.pack("<I", 0x32C415AB))

    def test_a_list_is_made_only_from_a_copy_that_has_steams_sizes_and_sums(self):
        code, plist = b"code" * 100, b"plist"
        with tempfile.TemporaryDirectory() as folder:
            depot = Path(folder) / "depot"
            managed = depot / "KingdomTwoCrowns.app" / "Contents" / "Resources" / "Data" / "Managed"
            managed.mkdir(parents=True)
            (managed / "Assembly-CSharp.dll").write_bytes(code)
            (depot / "KingdomTwoCrowns.app" / "Contents" / "Info.plist").write_bytes(plist)
            steam = Path(folder) / "701162_7.manifest"
            steam.write_bytes(self.steam_manifest_bytes({
                "KingdomTwoCrowns.app/Contents/Info.plist": plist,
                "KingdomTwoCrowns.app/Contents/Resources/Data/Managed/Assembly-CSharp.dll": code}))
            manifest, files = patcherapp.steam_manifest(steam)
            self.assertEqual(manifest, "7")
            self.assertEqual(sorted(files), ["KingdomTwoCrowns.app/Contents/Info.plist",
                                             "KingdomTwoCrowns.app/Contents/Resources/Data/Managed/Assembly-CSharp.dll"])
            self.assertEqual(patcherapp.depot_list(depot, "1.0.0", "7", steam)["bytes"], len(code) + len(plist))
            # Steam's own update of an earlier download can leave old bytes at the end of a file
            # that got smaller (2.5.0 to 2.5.3): such a copy gives no list.
            (managed / "Assembly-CSharp.dll").write_bytes(code + b"left over from the earlier version")
            with self.assertRaisesRegex(ToolError, "1 files .* not the ones in Steam's manifest 7: .*Assembly-CSharp.dll"):
                patcherapp.depot_list(depot, "1.0.0", "7", steam)
            (managed / "Assembly-CSharp.dll").write_bytes(code)
            with self.assertRaisesRegex(ToolError, "manifest 7, not 8"):
                patcherapp.depot_list(depot, "1.0.0", "8", steam)
            steam.write_bytes(self.steam_manifest_bytes({"a": b"a"}, encrypted=True))
            with self.assertRaisesRegex(ToolError, "encrypted file names"):
                patcherapp.steam_manifest(steam)
            steam.write_bytes(b"not a manifest")
            with self.assertRaisesRegex(ToolError, "not a Steam depot manifest"):
                patcherapp.steam_manifest(steam)
            import contextlib
            import io
            said = io.StringIO()
            with contextlib.redirect_stderr(said), contextlib.redirect_stdout(said):
                self.assertNotEqual(patcherapp.main(["--depot-list", str(depot), "--game-version", "1.0.0"]), 0)
            self.assertIn("needs --steam-manifest", said.getvalue())

    def test_the_list_has_the_names_and_sizes_of_steams_manifest_when_steam_has_it_here(self):
        from k2c import steam
        listed = json.loads((patcherapp.DATA_DIR / f"depot-{patcherapp.GAME_MANIFEST}.json").read_text(encoding="utf-8"))
        cached = [root / "depotcache" / f"{patcherapp.GAME_DEPOT}_{patcherapp.GAME_MANIFEST}.manifest"
                  for root in steam.steam_roots()]
        cached = [path for path in cached if path.is_file()]
        if not cached:
            self.skipTest("Steam's manifest of the pinned version is not on this machine")
        manifest, files = patcherapp.steam_manifest(cached[0])
        self.assertEqual(manifest, patcherapp.GAME_MANIFEST)
        for item in listed["files"]:
            self.assertEqual(files.get(item["path"], (None,))[0], item["size"], item["path"])

    def test_the_public_key_of_patches_is_read_from_a_pem_file(self):
        with tempfile.TemporaryDirectory() as folder:
            pem = Path(folder) / "public.pem"
            pem.write_text("-----BEGIN PUBLIC KEY-----\n" + "A" * 64 + "\n" + "B" * 60 + "\n-----END PUBLIC KEY-----\n", encoding="ascii")
            self.assertEqual(patcherapp.patch_key_text(pem), "A" * 64 + "B" * 60)
            pem.write_text("not a key", encoding="ascii")
            with self.assertRaises(ToolError):
                patcherapp.patch_key_text(pem)
        self.assertEqual(patcherapp.patch_key_text(None), "")


if __name__ == "__main__":
    unittest.main()
