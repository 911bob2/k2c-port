# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC patcher's Steam sign-in (k2c/pcsteam.py, apps/pc-patcher/steam): the pinned jars for a plain
Java runtime, and the whole route against the made-up Steam (FakeSteamBackend) through the real line
protocol and the patcher's own step 2: sign-in with a Steam Guard code, the approval in the app, the
licences, the download, the file check, the DLC list, a resumed download, an interrupted one, the
refusals, and no password or code anywhere in a captured run. No real Steam and no account."""
import io
import json
import os
import shutil
import subprocess
import tempfile
import unittest
import zipfile
from pathlib import Path

from k2c import layout, patcherapp, pcpatcher, pcsteam
from k2c.androidsdk import ToolError

PASSWORD = "S3cret!pass-word"
WRONG_CODE = "13579"
RIGHT_CODE = "24680"           # FakeSteamBackend.RIGHT_CODE
FAKE_DLC = [1708680, 4742120]  # FakeSteamBackend.ownedDlc: the made-up account's licences


def javac() -> Path | None:
    try:
        return pcsteam.find_javac()
    except ToolError:
        return None


class Pins(unittest.TestCase):
    def test_the_plain_java_set_has_no_android_archive(self):
        spec, libs = pcsteam.load_libraries(patcherapp.STEAM_LIBS)
        files = [lib["file"] for lib in libs]
        self.assertIn("zstd-jni-1.5.7-6.jar", files)
        self.assertNotIn("zstd-jni-1.5.7-6.aar", files)
        self.assertFalse([name for name in files if not name.endswith(".jar")])
        self.assertIn("javasteam-1.8.0.jar", files)
        self.assertEqual(len(files), len(spec["libraries"]))
        jvm = spec["jvm_libraries"][0]
        self.assertEqual((jvm["platform"], jvm["replaces"]), ("jvm", "zstd-jni-1.5.7-6.aar"))
        self.assertEqual(jvm["sha256"], "8d6feb1da335f3ab13c584c613e23c7b3c61b392e37956872057baf8f0ca1d6f")
        self.assertIn(jvm["licence"], {"MIT", "Apache-2.0", "BSD-3-Clause", "BSD-2-Clause", "0BSD"})
        # The phone app's list is what it was: its Gradle build and patcherapp read "libraries" only.
        self.assertIn("zstd-jni-1.5.7-6.aar", [lib["file"] for lib in spec["libraries"]])
        gradle = (layout.ANDROID_PATCHER / "app" / "build.gradle.kts").read_text(encoding="utf-8")
        self.assertIn('steam["libraries"]', gradle)
        self.assertNotIn("jvm_libraries", gradle)
        self.assertIn("jvm_libraries", spec["platforms"])

    def test_a_bad_plain_java_entry_is_refused(self):
        good = json.loads(patcherapp.STEAM_LIBS.read_text(encoding="utf-8"))
        for change in ({"platform": "android"}, {"replaces": "nothing.aar"}, {"file": "x.aar"}, {"sha256": "ab"},
                       {"version": "1-SNAPSHOT"}):
            with self.subTest(change=change):
                bad = json.loads(json.dumps(good))
                bad["jvm_libraries"][0].update(change)
                with self.assertRaises(ValueError):
                    pcsteam.jvm_libraries(bad)
        bad = json.loads(json.dumps(good))
        bad["jvm_libraries"] = []
        with self.assertRaises(ValueError):            # the .aar would be left without a counterpart
            pcsteam.jvm_libraries(bad)

    def made_up_pins(self, folder: Path, payload: dict[str, bytes]) -> Path:
        import hashlib
        libs = [{"group": "org.example", "module": name.split("-")[0], "version": "1.0", "file": name,
                 "sha256": hashlib.sha256(data).hexdigest(), "licence": "MIT", "bytes": len(data)}
                for name, data in payload.items()]
        spec = {"repository": "https://repo.example.org/", "libraries": libs[:-1] + [dict(libs[-1], file="d-1.0.aar")],
                "jvm_libraries": [dict(libs[-1], platform="jvm", replaces="d-1.0.aar")]}
        path = folder / "pins.json"
        path.write_text(json.dumps(spec), encoding="utf-8")
        return path

    def test_jars_are_fetched_once_and_checked(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            payload = {"a-1.0.jar": b"first jar", "d-1.0.jar": b"plain java counterpart"}
            pins = self.made_up_pins(temp, payload)
            asked = []

            def opener(url):
                asked.append(url)
                return io.BytesIO(payload[url.rsplit("/", 1)[-1]])

            paths = pcsteam.fetch_libraries(temp / "steam", say=lambda *_: None, opener=opener, pins=pins)
            self.assertEqual([path.name for path in paths], ["a-1.0.jar", "d-1.0.jar"])
            self.assertEqual(len(asked), 2)
            self.assertTrue(all(url.startswith("https://repo.example.org/org/example/") for url in asked))
            pcsteam.fetch_libraries(temp / "steam", say=lambda *_: None, opener=opener, pins=pins)
            self.assertEqual(len(asked), 2, "a second run downloads nothing")
            (temp / "steam" / "a-1.0.jar").write_bytes(b"changed")
            pcsteam.fetch_libraries(temp / "steam", say=lambda *_: None, opener=opener, pins=pins)
            self.assertEqual((temp / "steam" / "a-1.0.jar").read_bytes(), b"first jar", "a changed jar is replaced")

    def test_a_download_with_the_wrong_content_is_deleted_and_stops(self):
        with tempfile.TemporaryDirectory() as temp:
            temp = Path(temp)
            pins = self.made_up_pins(temp, {"a-1.0.jar": b"first jar", "d-1.0.jar": b"second"})
            with self.assertRaises(ToolError):
                pcsteam.fetch_libraries(temp / "steam", say=lambda *_: None, opener=lambda url: io.BytesIO(b"other"),
                                        pins=pins)
            self.assertEqual(list((temp / "steam").iterdir()), [])


class ShippedTool(unittest.TestCase):
    def test_the_shipped_tool_has_no_made_up_steam_and_no_secret_in_its_arguments(self):
        names = [path.name for path in pcsteam.tool_sources()]
        self.assertNotIn("FakeSteamBackend.java", names)
        self.assertNotIn("PcSteamFake.java", names)
        for name in pcsteam.SHARED_SOURCES:             # taken from the phone app's own folder, not copied
            self.assertTrue((pcsteam.SHARED_DIR / name).is_file())
            self.assertFalse(list(layout.PC_PATCHER.rglob(name)), f"a copy of {name} under apps/pc-patcher")
        main = (pcsteam.TOOL_DIR / "PcSteamMain.java").read_text(encoding="utf-8")
        self.assertNotIn("Fake", main.split("*/", 1)[1])
        self.assertIn('steam.deviceName = "K2C Port patcher (PC)"', main)
        self.assertIn("steam.persistentSession = false", main)
        command = pcsteam.java_command(Path("java.exe"), [Path("tool.jar")], pcsteam.TOOL_MAIN,
                                       ["download", "--dest", "C:/p/steam/depot"])
        self.assertEqual(command[-4:], [pcsteam.TOOL_MAIN, "download", "--dest", "C:/p/steam/depot"])
        source = Path(pcsteam.__file__).read_text(encoding="utf-8")
        self.assertNotIn("password", source.split("def java_command")[1].split("def real_command")[0])
        # The phone keeps its token (a long session); only the PC front asks for a short one.
        backend = (pcsteam.SHARED_DIR / "JavaSteamBackend.java").read_text(encoding="utf-8")
        self.assertIn('String deviceName = "K2C Port patcher (Android)";', backend)
        self.assertIn("boolean persistentSession = true;", backend)

    def test_the_package_carries_the_tool_and_the_pin_list(self):
        work = Path("C:/scratch/work")
        args = pcpatcher.package_plan(Path("C:/scratch/out"), work)["pyinstaller"]
        data = [args[i + 1] for i, value in enumerate(args) if value == "--add-data"]
        self.assertIn(f"{work / 'steamtool'}{os.pathsep}k2c/steamtool", data)
        self.assertEqual(pcsteam.PACKAGED, Path(pcsteam.__file__).resolve().parent / "steamtool")
        self.assertFalse(pcsteam.PACKAGED.exists(), "the compiled tool is never in the source tree")

    @unittest.skipUnless(javac(), "no JDK here")
    def test_the_real_tool_compiles_with_the_pinned_jars(self):
        folders = [layout.ROOT / "tools" / "pc-patcher" / "steam", patcherapp.STEAM_LIB_DIR]
        _, libs = pcsteam.load_libraries(patcherapp.STEAM_LIBS)
        found = []
        for lib in libs:
            path = next((folder / lib["file"] for folder in folders if (folder / lib["file"]).is_file()), None)
            if path is None:
                self.skipTest(f"{lib['file']} is not fetched here")
            found.append(path)
        with tempfile.TemporaryDirectory() as temp:
            jar = pcsteam.compile_tool(Path(temp) / "k2c-steam.jar", found)
            with zipfile.ZipFile(jar) as archive:
                names = archive.namelist()
        self.assertIn("org/k2c/patcher/PcSteamMain.class", names)
        self.assertIn("org/k2c/patcher/JavaSteamBackend.class", names)
        self.assertFalse([name for name in names if "Fake" in name])


class Answers:
    """The player at the console: the replies in order, and every prompt asked."""

    def __init__(self, *replies):
        self.replies = list(replies)
        self.prompts = []

    def __call__(self, prompt):
        self.prompts.append(prompt)
        if not self.replies:
            raise EOFError
        return self.replies.pop(0)


@unittest.skipUnless(javac(), "no JDK here")
class FakeSteamRoute(unittest.TestCase):
    """The sign-in route end to end, against the made-up Steam."""

    @classmethod
    def setUpClass(cls):
        cls.temp = Path(tempfile.mkdtemp(prefix="k2c-pcsteam-"))
        javac_path = javac()
        cls.java = javac_path.with_name("java.exe" if javac_path.suffix.lower() == ".exe" else "java")
        sources = [pcsteam.SHARED_DIR / name for name in pcsteam.SHARED_SOURCES if name != "JavaSteamBackend.java"]
        sources += [pcsteam.SHARED_DIR / "FakeSteamBackend.java", pcsteam.TOOL_DIR / "PcSteamTool.java",
                    pcsteam.FAKE_DIR / "PcSteamFake.java"]
        cls.classes = pcsteam.compile_classes(sources, cls.temp / "classes", javac=javac_path)
        cls.commands = []
        # The list of expected files, made from one download of the made-up depot (the real one ships
        # with the patcher's parts as game-<version>.json).
        reference = cls.temp / "reference"
        # The made-up DLC's files are left out of it: the real DLC content is in the base depot.
        pcsteam.sign_in_and_download(reference, cls.fake("--no-dlc-depot"), ask=Answers("plain"), ask_secret=Answers(PASSWORD),
                                     say=lambda *_: None)
        cls.parts = cls.temp / "parts"
        cls.parts.mkdir()
        cls.expected = pcpatcher.make_expected(reference / "steam" / "depot")
        (cls.parts / "game-2.5.0.json").write_text(json.dumps(cls.expected), encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.temp, ignore_errors=True)

    @classmethod
    def fake(cls, *extra):
        def command(*arguments):
            made = [str(cls.java), "-cp", str(cls.classes), pcsteam.FAKE_MAIN, *arguments, *extra]
            cls.commands.append(made)
            return made
        return command

    def storage(self) -> Path:
        path = Path(tempfile.mkdtemp(dir=self.temp))
        return path

    def step2(self, storage, account, secrets=(), extra=(), use_anyway=False, parts=None):
        """pcpatcher's step 2 with --steam: returns (source, dlc, report, console text, said)."""
        stream = io.StringIO()
        report = {}
        source, dlc = pcpatcher.prepare_source(None, storage, parts or self.parts, pcpatcher.Console(stream=stream),
                                               use_anyway, report, steam=True, steam_command=self.fake(*extra),
                                               ask=Answers(account), ask_secret=Answers(*secrets))
        return source, dlc, report, stream.getvalue()

    def owned_file(self, storage):
        return storage / "steam" / "owned.json"

    def test_a_guard_code_wrong_then_right_downloads_checks_and_writes_the_owned_list(self):
        storage = self.storage()
        secret_answers = Answers(PASSWORD, WRONG_CODE, RIGHT_CODE)
        stream = io.StringIO()
        report = {}
        source, dlc = pcpatcher.prepare_source(None, storage, self.parts, pcpatcher.Console(stream=stream), False,
                                               report, steam=True, steam_command=self.fake(),
                                               ask=Answers("guard-player"), ask_secret=secret_answers)
        text = stream.getvalue()
        self.assertEqual(source, storage / "steam" / "depot")
        self.assertEqual(secret_answers.prompts, ["Password: ", "Steam Guard code from the Steam app: ",
                                                  "Steam Guard code from the Steam app: "])
        self.assertIn(pcsteam.WRONG_CODE_TEXT, text)
        self.assertIn("2 of 6 DLC: Norse Lands, Pharaoh Lands. The build will have exactly these.", text)
        self.assertIn("All files match.", text)
        self.assertEqual(report["source"]["from"], "sign-in")
        self.assertEqual(report["source"]["check"], "ok")
        # The manifest of the game version the patcher supports, not whatever the public branch is at
        # (the made-up Steam refuses any other).
        self.assertEqual(self.commands[-1][-5:], ["download", "--dest", str(source), "--manifest",
                                                  pcpatcher.DEPOT_MANIFEST])
        log = (storage / "steam" / "steam.log").read_text(encoding="utf-8")
        self.assertIn(f"manifest {pcpatcher.DEPOT_MANIFEST} (the public branch is at 4242)", log)
        # Exactly what the sign-in reported, written as the phone writes owned.json, and the list the build uses.
        self.assertEqual(dlc, FAKE_DLC)
        self.assertEqual(report["source"]["dlc"], FAKE_DLC)
        self.assertEqual(json.loads(self.owned_file(storage).read_text(encoding="utf-8")),
                         {"app": 701160, "game": True, "dlc": FAKE_DLC})
        # The owned DLC's own depot came into the same folder; the soundtrack's did not.
        self.assertTrue((source / "KingdomTwoCrowns.app/Contents/Resources/Data/dlc1708680/part0.assets").is_file())
        self.assertFalse((source / "KingdomTwoCrowns.app/Contents/Resources/Data/dlc988810").exists())

    def test_the_list_follows_the_licences_and_nothing_else(self):
        storage = self.storage()
        _, dlc, report, _ = self.step2(storage, "plain-player", [PASSWORD], ["--owned", "none"])
        self.assertEqual(dlc, [])
        self.assertEqual(json.loads(self.owned_file(storage).read_text(encoding="utf-8"))["dlc"], [])
        _, dlc, _, _ = self.step2(storage, "plain-player", [PASSWORD], ["--owned", "2736340"])
        self.assertEqual(dlc, [2736340])

    def test_approval_in_the_steam_app_and_a_code_by_email(self):
        storage = self.storage()
        _, dlc, _, text = self.step2(storage, "approve-player", [PASSWORD, ""])
        self.assertIn(pcsteam.APPROVAL_TEXT, text)
        self.assertEqual(dlc, FAKE_DLC)
        secret_answers = Answers(PASSWORD, RIGHT_CODE)
        pcsteam.sign_in_and_download(self.storage(), self.fake(), ask=Answers("email-player"),
                                     ask_secret=secret_answers, say=lambda *_: None)
        self.assertEqual(secret_answers.prompts[1], "Steam Guard code from the e-mail Steam sent you: ")

    def refused(self, account, secrets, kind, extra=()):
        storage = self.storage()
        pcsteam.folder(storage).mkdir(parents=True)
        # A list left by an earlier run is never used for another download.
        self.owned_file(storage).write_text('{"app": 701160, "game": true, "dlc": [1708680]}', encoding="utf-8")
        with self.assertRaises(pcsteam.SteamError) as caught:
            self.step2(storage, account, secrets, extra)
        self.assertEqual(caught.exception.kind, kind, str(caught.exception))
        self.assertFalse(self.owned_file(storage).exists())
        return storage, str(caught.exception)

    def test_a_wrong_password_is_refused(self):
        storage, text = self.refused("wrong-player", [PASSWORD], "wrong-password")
        self.assertIn("did not accept the account name or the password", text)
        self.assertFalse((storage / "steam" / "depot").exists())

    def test_a_wrong_code_five_times_ends_the_sign_in(self):
        self.refused("guard-player", [PASSWORD] + [WRONG_CODE] * 5, "wrong-code")

    def test_an_account_without_the_game_is_refused(self):
        _, text = self.refused("notowned-player", [PASSWORD], "not-owned")
        self.assertIn("does not own Kingdom Two Crowns", text)

    def test_offline_throttled_and_cancelled(self):
        self.refused("offline-player", [PASSWORD], "offline")
        self.refused("throttled-player", [PASSWORD], "throttled")
        self.refused("guard-player", [PASSWORD, ""], "cancelled")
        self.refused("guard-player", [PASSWORD], "cancelled")         # the input ends: no endless questions

    def test_a_lost_network_stops_and_the_next_run_goes_on_from_there(self):
        storage = self.storage()
        with self.assertRaises(pcsteam.SteamError) as caught:
            self.step2(storage, "plain-player", [PASSWORD], ["--cut-after", "25"])
        self.assertEqual(caught.exception.kind, "failed")
        self.assertIn("Run the patcher again", str(caught.exception))
        self.assertFalse(self.owned_file(storage).exists())
        parts = list((storage / "steam" / "depot").rglob("*.k2c-part"))
        self.assertTrue(parts, "the file being written is kept as a part file")
        _, dlc, report, text = self.step2(storage, "plain-player", [PASSWORD])
        self.assertEqual(report["source"]["check"], "ok")
        self.assertEqual(dlc, FAKE_DLC)
        self.assertFalse(list((storage / "steam" / "depot").rglob("*.k2c-part")))
        log = (storage / "steam" / "steam.log").read_text(encoding="utf-8")
        second = log.rsplit("steam: depot 701162: ", 1)[1].split("\n", 1)[0]
        already = int(second.split(" files, ")[1].split(" already complete")[0])
        self.assertGreater(already, 0, second)          # complete files were not fetched again

    def test_an_interrupted_run_leaves_nothing_a_later_run_trusts(self):
        storage = self.storage()
        pcsteam.folder(storage).mkdir(parents=True)
        self.owned_file(storage).write_text('{"app": 701160, "game": true, "dlc": [1708680]}', encoding="utf-8")

        def interrupt(done, total, text):
            if done >= 1:
                raise KeyboardInterrupt           # Ctrl+C at the console, in the middle of the download

        with self.assertRaises(KeyboardInterrupt):
            pcsteam.sign_in_and_download(storage, self.fake("--delay-ms", "25"), ask=Answers("plain-player"),
                                         ask_secret=Answers(PASSWORD), say=lambda *_: None, progress=interrupt)
        self.assertFalse(self.owned_file(storage).exists())
        # The half-written copy does not pass the check, so nothing builds from it.
        checked = pcpatcher.check_source(storage / "steam" / "depot", self.expected)
        self.assertNotEqual(checked["state"], "ok")
        _, dlc, report, _ = self.step2(storage, "plain-player", [PASSWORD])
        self.assertEqual((report["source"]["check"], dlc), ("ok", FAKE_DLC))

    def test_files_that_fail_the_check_write_no_list_unless_used_anyway(self):
        parts = self.temp / "parts-other"
        parts.mkdir(exist_ok=True)
        other = json.loads(json.dumps(self.expected))
        name = sorted(other["files"])[-1]
        other["files"][name][1] = "0" * 40
        (parts / "game-2.5.0.json").write_text(json.dumps(other), encoding="utf-8")
        storage = self.storage()
        with self.assertRaises(ToolError) as caught:
            self.step2(storage, "plain-player", [PASSWORD], parts=parts)
        self.assertIn("--use-anyway", str(caught.exception))
        self.assertFalse(self.owned_file(storage).exists())
        _, dlc, report, _ = self.step2(storage, "plain-player", [PASSWORD], use_anyway=True, parts=parts)
        self.assertEqual((report["source"]["check"], dlc), ("bypassed", FAKE_DLC))

    def test_steam_and_a_folder_do_not_go_together(self):
        with self.assertRaises(ToolError):
            pcpatcher.resolve_source(Path("somewhere"), self.storage(), pcpatcher.Console(stream=io.StringIO()),
                                     steam=True, steam_command=self.fake())

    def test_no_password_or_code_anywhere_in_a_whole_run(self):
        """Every byte a run leaves: the console, the log, every file of the patcher's folder, the tool's
        own stdout and stderr, its command lines."""
        captured = []
        start = len(self.commands)
        for account, secrets in (("guard-player", [PASSWORD, WRONG_CODE, RIGHT_CODE]),
                                 ("approve-player", [PASSWORD, WRONG_CODE, RIGHT_CODE]),
                                 ("wrong-player", [PASSWORD]), ("notowned-player", [PASSWORD])):
            storage = self.storage()
            try:
                _, _, _, text = self.step2(storage, account, secrets)
                captured.append(text)
            except ToolError as error:
                captured.append(str(error))
            for path in storage.rglob("*"):
                if path.is_file():
                    captured.append(path.read_bytes().decode("utf-8", "replace"))
        log = "\n".join(captured)
        self.assertIn("steam: signed in; the token stays in this process", log)       # the log was there to read
        for command in self.commands[start:]:
            captured.append(" ".join(command))
        # The tool itself, with nothing between it and this test.
        raw = subprocess.run([str(self.java), "-cp", str(self.classes), pcsteam.FAKE_MAIN, "download", "--dest",
                              str(self.storage() / "raw")],
                             input=f"guard-player\n{PASSWORD}\n{WRONG_CODE}\n{RIGHT_CODE}\n".encode(),
                             capture_output=True, timeout=120)
        self.assertEqual(raw.returncode, 0, raw.stdout + raw.stderr)
        self.assertIn(b"@done ", raw.stdout)
        captured += [raw.stdout.decode("utf-8", "replace"), raw.stderr.decode("utf-8", "replace")]
        whole = "\n".join(captured)
        self.assertGreater(len(whole), 2000)
        for secret in (PASSWORD, WRONG_CODE, RIGHT_CODE):
            self.assertNotIn(secret, whole)
            self.assertNotIn(secret.lower(), whole.lower())
        self.assertNotIn(FAKE_TOKEN, whole)

    def test_this_side_cleans_what_it_typed_once_more(self):
        self.assertEqual(pcsteam._clean(f"error: logon with {PASSWORD.upper()} code {RIGHT_CODE}",
                                        [PASSWORD, RIGHT_CODE]), "error: logon with [hidden] code [hidden]")


FAKE_TOKEN = "fake-refresh-token-0123456789"


@unittest.skipUnless(os.environ.get("K2C_STEAM_PROBE") == "1", "connects to the real Steam as nobody; "
                     "set K2C_STEAM_PROBE=1 to run it")
class RealSteamAsNobody(unittest.TestCase):
    def test_the_real_backend_connects_and_reads_the_public_facts(self):
        facts = pcsteam.probe(layout.ROOT / "tools" / "pc-patcher", say=lambda *_: None)
        self.assertEqual(facts["os"], "macos")
        self.assertIn(701162, facts["depots"])
        self.assertFalse(facts["anonymous_got_manifest"])


if __name__ == "__main__":
    unittest.main()
