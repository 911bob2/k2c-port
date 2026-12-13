# SPDX-License-Identifier: AGPL-3.0-or-later
"""The PC patcher's window (k2c/pcgui.py): the flow without a display (which screen follows which,
what the primary button allows, how the engine's callbacks land), the sign-in's questions, the
console the engine writes to, the icon drawn from the SVG, the sign-in against the made-up Steam with
no password in the log, and one walk through every screen of a real window with the stand-in engine
(skipped without a display)."""
import io
import json
import os
import queue
import shutil
import struct
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import zlib
from pathlib import Path

from k2c import layout, pcengine, pcgui, pcpatcher, pcsteam
from k2c.androidsdk import ToolError

PASSWORD = "S3cret!window-pass"
WRONG_CODE = "13579"
RIGHT_CODE = "24680"           # FakeSteamBackend.RIGHT_CODE
FAKE_DLC = [1708680, 4742120]  # FakeSteamBackend.ownedDlc


def javac() -> Path | None:
    try:
        return pcsteam.find_javac()
    except ToolError:
        return None


def display() -> bool:
    try:
        import tkinter
        root = tkinter.Tk()
        root.destroy()
        return True
    except Exception:
        return False


def flow(**options) -> pcgui.Flow:
    return pcgui.Flow(outputs={"android": r"C:\out\k2c-port.apk", "web": r"C:\out\game.k2cweb", "both": r"C:\out\K2C"},
                      **options)


class FlowTests(unittest.TestCase):
    """The window's state, no display."""

    def test_the_screens_follow_each_other_and_step_two_needs_a_checked_copy(self):
        state = flow()
        self.assertEqual((state.screen, state.step(), state.primary()), ("start", None, ("Start", True, "next")))
        self.assertFalse(state.can_go_back())
        state.next()
        self.assertEqual((state.screen, state.step(), state.title()), ("target", 1, "What do you want to build?"))
        state.next()
        self.assertEqual((state.screen, state.step()), ("game", 2))
        self.assertEqual(state.primary(fields_ok=False), ("Sign in", False, "sign-in"))
        self.assertEqual(state.primary(fields_ok=True), ("Sign in", True, "sign-in"))
        with self.assertRaises(ValueError):
            state.next()                     # no copy checked yet
        state.back()
        self.assertEqual(state.screen, "target")

    def test_the_copy_found_here_is_a_route_only_when_there_is_one(self):
        state = flow()
        state.on_event("found", {"value": None})
        self.assertEqual(state.routes(), ["steam", "files"])
        with self.assertRaises(ValueError):
            state.choose_route("found")
        state.on_event("found", {"value": {"depot": Path("C:/depot"), "version": "2.5.0", "dlc": []}})
        self.assertEqual(state.routes(), ["steam", "found", "files"])
        state.screen = "game"
        state.choose_route("found")
        self.assertEqual(state.primary(), ("Check this copy", True, "check"))
        state.choose_route("files")
        self.assertEqual(state.primary(), ("Check the files", False, "check"))
        state.set_files(r"D:\Games\depot_701162")
        self.assertEqual(state.primary(), ("Check the files", True, "check"))

    def test_while_step_two_works_the_button_says_what_happens(self):
        state = flow()
        state.screen, state.source_busy = "game", True
        self.assertEqual(state.primary(), ("Signing in…", False, None))
        state.on_event("ask", {"job": "source", "question": "code", "email": True})
        self.assertEqual((state.signin, state.code_email), ("code", True))
        self.assertEqual(state.primary(fields_ok=False), ("Send code", False, "send-code"))
        state.on_event("line", {"job": "source", "text": pcsteam.WRONG_CODE_TEXT})
        self.assertEqual(state.signin_note, pcsteam.WRONG_CODE_TEXT)
        state.on_event("ask", {"job": "source", "question": "approval", "email": False})
        self.assertEqual(state.primary(), ("Continue", True, "approve"))
        state.on_event("line", {"job": "source", "text": pcengine.StandInEngine.STEAM_SUMMARY})
        self.assertEqual((state.signin, state.owned), ("waiting", pcengine.StandInEngine.STEAM_SUMMARY))
        state.on_event("game", {"job": "source", "done": 700, "total": 2800})
        self.assertEqual((state.activity, state.fraction, state.detail),
                         ("Downloading the game from Steam", 0.25, "700 of 2,800 MB"))
        self.assertEqual(state.primary(), ("Downloading…", False, None))
        state.on_event("check", {"job": "source", "done": 11, "total": 211})
        self.assertEqual(state.primary(), ("Checking…", False, None))
        state.on_event("verdict", {"job": "source", "state": "differs", "text": "3 files differ", "names": ["a"]})
        state.on_event("decide", {"job": "source"})
        self.assertEqual(state.primary(), ("Next", False, None))
        state.on_event("done", {"job": "source", "result": {"source": "C:/copy"}})
        self.assertEqual((state.source_ready, state.source, state.deciding), (True, "C:/copy", False))
        self.assertEqual(state.primary(), ("Next", True, "next"))
        state.next()
        self.assertEqual(state.screen, "downloads")

    def test_a_failed_check_says_why_in_plain_words(self):
        state = flow()
        state.screen, state.source_busy = "game", True
        state.on_event("failed", {"job": "source", "text": "the game files did not pass the check. Use --use-anyway "
                                                          "to build with them all the same."})
        self.assertFalse(state.source_busy)
        self.assertEqual(state.error, "The game files did not pass the check. Choose another copy, or use these "
                                      "files anyway.")
        self.assertIn("error: " + state.error, state.log)

    def test_another_version_and_the_offer_to_delete_the_old_copy(self):
        state = flow()
        state.screen, state.route, state.source_busy = "game", "steam", True
        state.on_event("verdict", {"job": "source", "state": "other-version", "names": [],
                                   "text": "This is Kingdom Two Crowns 2.5.0; this patcher builds version 2.5.3.",
                                   "delete": {"bytes": 3 * 2**30}})
        state.on_event("decide", {"job": "source", "delete": {"bytes": 3 * 2**30}})
        self.assertEqual((state.deciding, state.delete_offer), (True, {"bytes": 3 * 2**30}))
        self.assertEqual(pcgui.delete_label(state.delete_offer["bytes"]), "Delete the old copy (3.0 GB)")
        state.on_event("failed", {"job": "source", "text": "Deleted the old copy (3.0 GB). Sign in with Steam to "
                                                          "download version 2.5.3, or give a copy of version 2.5.3."})
        self.assertEqual((state.deciding, state.delete_offer), (False, None))
        self.assertTrue(state.error.startswith("Deleted the old copy (3.0 GB)."))
        # A copy the player gave: no offer.
        state.on_event("decide", {"job": "source"})
        self.assertIsNone(state.delete_offer)
        state.on_event("failed", {"job": "source", "text": "the game files are of another version than this patcher "
                                                          "builds. Use --use-anyway to build with them all the same."})
        self.assertEqual(state.error, "The game files are of another version than this patcher builds. Choose "
                                      "another copy, or use these files anyway.")

    def test_the_terms_gate_the_downloads_screen_and_change_with_the_target(self):
        state = flow()
        state.screen = "downloads"
        self.assertEqual(state.primary(), ("Next", False, "next"))
        state.agree(True)
        self.assertEqual(state.primary(), ("Next", True, "next"))
        state.choose_target("android")
        self.assertTrue(state.agreed)            # the same target: still agreed
        state.choose_target("web")
        self.assertFalse(state.agreed)
        with self.assertRaises(ValueError):
            state.choose_target("ios")

    def test_the_server_field(self):
        state = flow()
        state.screen = "server"
        self.assertEqual(state.primary(), ("Next", True, "next"))
        state.set_server("")
        self.assertEqual(state.server_text(), pcpatcher.DEFAULT_SERVER)
        self.assertTrue(state.server_valid())
        state.set_server("KEY@not a host")
        self.assertEqual(state.primary(), ("Next", False, "next"))
        state.set_server("abc123-made-up-key@" + pcpatcher.DEFAULT_SERVER)
        self.assertTrue(state.server_valid())
        state.set_server("short@" + pcpatcher.DEFAULT_SERVER)
        self.assertFalse(state.server_valid())
        state.set_server("")
        self.assertTrue(state.server_valid())
        state.server_busy = True
        self.assertFalse(state.primary()[1])
        state.on_event("done", {"job": "server", "result": [True, "Server is up"]})
        self.assertEqual((state.server_busy, state.server_result), (False, (True, "Server is up")))

    def test_the_build_is_called_with_no_dlc_list(self):
        state = flow()
        with self.assertRaises(ValueError):
            state.build_choices()
        state.source_ready, state.source = True, r"C:\Users\you\AppData\Local\k2c-patcher\steam\depot"
        choices = state.build_choices()
        self.assertNotIn("dlc", choices)
        self.assertEqual(choices, {"target": "android", "out_apk": Path(r"C:\out\k2c-port.apk"), "depot": None,
                                   "server": pcpatcher.DEFAULT_SERVER, "low_memory": False, "use_anyway": False,
                                   "signed_in": True})
        state.route, state.source_ready, state.source = "files", True, r"D:\Games\depot_701162"
        choices = state.build_choices()
        self.assertEqual((choices["depot"], choices["signed_in"]), (Path(r"D:\Games\depot_701162"), False))
        state.route = "found"
        self.assertEqual((state.build_choices()["depot"], state.build_choices()["signed_in"]), (None, False))
        # Every name the build is called with is one pcpatcher.build takes.
        import inspect
        accepted = inspect.signature(pcpatcher.build).parameters
        for name in choices:
            self.assertIn(name, accepted)

    def test_the_build_events_fill_the_building_screen(self):
        state = flow()
        state.screen, state.target = "build", "android"
        state.start_build(now=100.0)
        self.assertEqual((state.screen, state.build_state, state.parts), ("building", "running", ["android"]))
        self.assertFalse(state.can_go_back())
        state.on_event("phase", {"job": "build", "name": "tools", "target": "android"})
        self.assertEqual(state.phase, "Getting the build tools (once)")
        state.on_event("download", {"job": "build", "done": 2**20, "total": 2**22})
        self.assertEqual(state.build_detail, "1 of 4 MB")
        state.on_event("plan", {"job": "build", "web": False,
                                "stages": [("convert", "Convert the game's code to C++"), ("compile", "Compile C++")]})
        self.assertEqual([row[1] for row in state.stages], ["Translate the game's code", "Compile for Android phones"])
        state.on_event("stage", {"job": "build", "id": "convert", "state": "done", "seconds": 61.0})
        state.on_event("stage", {"job": "build", "id": "compile", "state": "running"})
        self.assertEqual(state.phase, "Compile for Android phones")
        state.on_event("progress", {"job": "build", "overall": 0.5, "done": 300, "total": 1200})
        self.assertEqual((state.overall(), state.build_detail), (0.5, "300 of 1,200"))
        self.assertEqual(state.left_text(now=160.0), "about 1 min left")
        self.assertEqual(state.elapsed_text(now=165.0), "Elapsed 0:01:05")
        state.on_event("failed", {"job": "build", "text": "stage 'Compile C++' failed (exit 1). Run the same command "
                                                         "again to go on from this stage."}, now=170.0)
        self.assertEqual(state.screen, "failure")
        self.assertEqual(state.reason, "Stage 'Compile for Android phones' failed (exit 1). Retry goes on from this "
                                       "stage.")
        self.assertEqual(state.stages[1][2], "failed")
        self.assertEqual(state.primary(), ("Retry", True, "retry"))
        state.back()
        self.assertEqual(state.screen, "build")

    def test_a_stopped_build_goes_on_and_a_finished_one_shows_its_files(self):
        state = flow()
        state.target = "both"
        state.start_build(now=0.0)
        self.assertEqual(state.parts, ["android", "web"])
        state.on_event("phase", {"job": "build", "name": "tools", "target": "web"})
        state.on_event("progress", {"job": "build", "overall": 0.5})
        self.assertAlmostEqual(state.overall(), pcgui.PART_SHARE["android"] + pcgui.PART_SHARE["web"] * 0.5)
        state.on_event("stopped", {"job": "build"})
        self.assertEqual((state.screen, state.title(), state.primary()[0]), ("failure", "Stopped", "Go on"))
        state.start_build(now=10.0)
        report = {"target": "both", "android": {"apk": {"path": r"C:\out\K2C\k2c-port.apk", "bytes": 3 * 2**30}},
                  "web": {"bundle": {"path": r"C:\out\K2C\game.k2cweb", "bytes": 2**30}}}
        state.on_event("done", {"job": "build", "result": report}, now=20.0)
        self.assertEqual(state.screen, "result")
        self.assertEqual(state.results(), [("android", r"C:\out\K2C\k2c-port.apk", 3 * 2**30),
                                           ("web", r"C:\out\K2C\game.k2cweb", 2**30)])
        self.assertEqual(state.last[0], {"kind": "android", "path": r"C:\out\K2C\k2c-port.apk", "bytes": 3 * 2**30})
        self.assertEqual(state.primary(), ("Close", True, "close"))
        self.assertFalse(state.can_go_back())
        state.agree(True)
        state.build_something_else()
        self.assertEqual((state.screen, state.agreed, state.build_state), ("target", False, None))

    def test_the_log_keeps_the_newest_lines(self):
        state = flow()
        for number in range(state.LOG_LIMIT + 10):
            state.add_log(f"line {number}")
        self.assertEqual(len(state.log), state.LOG_LIMIT)
        self.assertEqual(state.log[-1], f"line {state.LOG_LIMIT + 9}")
        state.on_event("moving", {"job": "build", "text": "a"}, now=1000.0)
        state.on_event("moving", {"job": "build", "text": "b"}, now=1001.0)   # at most one each 10 s
        self.assertEqual(state.log[-1], "  a")

    def test_the_disk_lines_and_the_default_places(self):
        state = flow(free_gb=lambda path: 40.0)
        state.screen = "build"
        if os.name == "nt":
            state.outputs["android"] = r"Z:\elsewhere\k2c-port.apk"
            lines = state.disk_lines()
            self.assertEqual(lines[1], "The result (about 3 GB) is saved on Z:, which has 40 GB free.")
        else:                                       # Linux: another file system is another drive
            state.outputs["android"] = "/media/you/USB/k2c-port.apk"
            with unittest.mock.patch.object(pcgui, "device_of", lambda path: 2 if "USB" in str(path) else 1), \
                    unittest.mock.patch.object(pcgui, "mount_point", lambda path: "/media/you/USB"):
                lines = state.disk_lines()
            self.assertEqual(lines[1], "The result (about 3 GB) is saved on /media/you/USB, which has 40 GB free.")
            state.outputs["android"] = str(Path.home() / "k2c-port.apk")
            self.assertEqual(len(state.disk_lines()), 1)      # the same file system as the home folder
        self.assertIn("You have 40 GB.", lines[0])
        places = pcgui.default_outputs(Path("C:/Users/you/Downloads"))
        self.assertEqual(Path(places["android"]).name, pcpatcher.APK_NAME)
        self.assertEqual(Path(places["web"]).name, pcpatcher.BUNDLE_NAME)

    def test_plain_words(self):
        self.assertEqual(pcgui.plain_reason("run the patcher again: it goes on from where it stopped."),
                         "Run the patcher again: it goes on from where it stopped.")
        self.assertEqual(pcgui.stage_words("compile", "Compile", True), "Compile for the browser")
        self.assertEqual(pcgui.stage_words("unknown", "Its title", False), "Its title")
        self.assertEqual(pcgui.size_text(3 * 2**30), "3.00 GB")
        self.assertEqual(pcgui.size_text(5 * 2**20), "5 MB")
        self.assertIn(pcpatcher.DEPOT_MANIFEST, pcgui.depot_command())


class QuestionsTests(unittest.TestCase):
    """The sign-in's answers go to the engine once and nowhere else."""

    def test_the_password_is_given_once_and_a_code_when_steam_asks(self):
        posted = []
        questions = pcgui.Questions(lambda kind, **fields: posted.append((kind, fields)), "guard-player", PASSWORD)
        self.assertEqual(questions.ask(pcsteam.ACCOUNT_PROMPT), "guard-player")
        self.assertEqual(questions.ask_secret(pcsteam.PASSWORD_PROMPT), PASSWORD)
        with self.assertRaises(EOFError):
            questions.ask_secret(pcsteam.PASSWORD_PROMPT)        # asked again: not kept
        with self.assertRaises(EOFError):
            questions.ask("Something else: ")
        threading.Timer(0.1, questions.answer, args=(RIGHT_CODE,)).start()
        self.assertEqual(questions.ask_secret(pcsteam.CODE_PROMPTS["email"]), RIGHT_CODE)
        self.assertEqual(posted, [("ask", {"job": "source", "question": "code", "email": True})])
        threading.Timer(0.1, questions.close).start()
        with self.assertRaises(EOFError):
            questions.ask_secret(pcsteam.APPROVAL_PROMPT)
        self.assertEqual(posted[-1], ("ask", {"job": "source", "question": "approval", "email": False}))
        self.assertNotIn(PASSWORD, repr(posted) + repr(vars(questions)))

    def test_the_choice_on_files_that_differ(self):
        posted = []
        choice = pcgui.Choice(lambda kind, **fields: posted.append(kind))
        threading.Timer(0.1, choice.give, args=(True,)).start()
        self.assertTrue(choice({"state": "differs"}))
        self.assertEqual(posted, ["decide"])
        threading.Timer(0.1, choice.close).start()
        self.assertFalse(choice({"state": "differs"}))

    def test_the_choice_to_delete_is_given_only_where_it_was_offered(self):
        posted = []
        choice = pcgui.Choice(lambda kind, **fields: posted.append((kind, fields)))
        offered = {"state": "other-version", "delete": {"bytes": 5}}
        threading.Timer(0.1, choice.give, args=(pcpatcher.DELETE,)).start()
        self.assertEqual(choice(offered), pcpatcher.DELETE)
        self.assertEqual(posted, [("decide", {"job": "source", "delete": {"bytes": 5}})])
        threading.Timer(0.1, choice.give, args=(pcpatcher.DELETE,)).start()
        self.assertIs(choice({"state": "differs"}), False)
        self.assertEqual(posted[-1], ("decide", {"job": "source"}))


class ConsoleTests(unittest.TestCase):
    """The engine's console for the window."""

    def test_lines_and_events_go_to_the_queue_and_stop_ends_the_worker(self):
        posted = []
        console = pcgui.GuiConsole(lambda kind, **fields: posted.append((kind, fields)), "build")
        console.line("hello")
        console.event("stage", id="convert", state="running")
        self.assertEqual(posted, [("line", {"job": "build", "text": "hello"}),
                                  ("stage", {"job": "build", "id": "convert", "state": "running"})])
        self.assertEqual(console.stream.getvalue(), "")             # nothing printed
        sleeper = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        self.addCleanup(lambda: sleeper.poll() is None and sleeper.kill())
        console.event("process", process=sleeper)
        self.assertEqual(len(posted), 2)                              # the process is kept, not shown
        console.stop()
        self.assertIsNotNone(sleeper.wait(timeout=30))                # the window's kill path ended it
        with self.assertRaises(pcgui.Stopped):
            console.line("after the stop")
        self.assertTrue(issubclass(pcgui.Stopped, KeyboardInterrupt))

    def test_the_engine_reports_to_the_console(self):
        events = []

        class Recording(pcpatcher.Console):
            def event(self, kind, **fields):
                events.append((kind, fields))
        console = Recording(stream=io.StringIO())
        report = pcpatcher._reporter(console, "check", lambda done, total, text: f"{done}/{total}")
        report(5, 10, "x")
        self.assertEqual(events, [("check", {"done": 5, "total": 10, "text": "x"})])
        self.assertIn("5/10", console.stream.getvalue())
        pcpatcher.Console(stream=io.StringIO()).event("anything", value=1)   # the console's own: nothing


class IconTests(unittest.TestCase):
    """The icon, drawn from design/icons/chosen/patcher.svg at packaging time."""

    def test_the_icon_file_holds_every_size(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, folder, True)
        made = pcgui.write_icon(pcgui.ICON_SVG, folder / "patcher.ico", folder / "patcher.png")
        data = (folder / "patcher.ico").read_bytes()
        reserved, kind, count = struct.unpack("<HHH", data[:6])
        self.assertEqual((reserved, kind, count), (0, 1, len(pcgui.ICON_SIZES)))
        for index, size in enumerate(pcgui.ICON_SIZES):
            width, height, _, _, planes, bits, length, offset = struct.unpack("<BBBBHHII", data[6 + 16 * index:22 + 16 * index])
            self.assertEqual((width, height, planes, bits), (size % 256, size % 256, 1, 32))
            self.assertEqual(data[offset:offset + 8], b"\x89PNG\r\n\x1a\n")
            self.assertEqual(struct.unpack(">II", data[offset + 16:offset + 24]), (size, size))
        self.assertEqual(made["bytes"], len(data))
        self.assertEqual((folder / "patcher.png").read_bytes()[:8], b"\x89PNG\r\n\x1a\n")

    def test_the_grid_and_the_png_writer(self):
        cells, rows = pcgui.icon_grid(pcgui.ICON_SVG.read_text(encoding="utf-8"))
        self.assertEqual(len(rows), cells)
        self.assertTrue(all(len(row) == cells * 4 for row in rows))
        self.assertTrue(any(row[3::4].strip(b"\x00") for row in rows), "the icon is not empty")
        png = pcgui.png_bytes(2, 1, bytes([255, 0, 0, 255, 0, 0, 255, 128]))
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        idat = png.index(b"IDAT")
        length = struct.unpack(">I", png[idat - 4:idat])[0]
        self.assertEqual(zlib.decompress(png[idat + 4:idat + 4 + length]), b"\x00" + bytes([255, 0, 0, 255, 0, 0, 255, 128]))

    def test_the_drawn_marks(self):
        # Every state's mark and the toggle's triangles, in the asked colour, with smooth edges.
        self.assertEqual(set(pcgui.STATE_MARKS.values()) | {"ring", "right", "down"}, set(pcgui.MARK_SHAPES))
        self.assertEqual(pcgui.DRAWN_MARKS, os.name != "nt")
        for shape in pcgui.MARK_SHAPES:
            pixels = pcgui.mark_pixels(shape, 14, "#9ad6a8")
            self.assertEqual(len(pixels), 14 * 14 * 4, shape)
            self.assertEqual(set(zip(pixels[0::4], pixels[1::4], pixels[2::4])), {(0x9a, 0xd6, 0xa8)}, shape)
            alpha = pixels[3::4]
            self.assertEqual(alpha[0], 0, shape)                                  # the corner stays clear
            self.assertEqual(max(alpha), 255, shape)
            self.assertTrue(any(0 < value < 255 for value in alpha), f"{shape}: no smooth edge")
        centre = lambda shape: pcgui.mark_pixels(shape, 14, "#ffffff")[(7 * 14 + 7) * 4 + 3]  # noqa: E731
        self.assertEqual(centre("dot"), 255)
        self.assertEqual(centre("ring"), 0)

    def test_the_package_draws_the_icon_from_the_svg_and_commits_none(self):
        self.assertEqual(pcgui.ICON_SVG, pcpatcher.ICON_SVG)
        tracked = subprocess.run(["git", "ls-files", "*.ico"], cwd=layout.ROOT, capture_output=True, text=True)
        self.assertEqual(tracked.stdout.strip(), "")


@unittest.skipUnless(javac(), "no JDK here")
class FakeSteamSignIn(unittest.TestCase):
    """Step 2's sign-in from the window, against the made-up Steam: the password and the codes reach
    the engine and nothing else."""

    @classmethod
    def setUpClass(cls):
        cls.temp = Path(tempfile.mkdtemp(prefix="k2c-pcgui-"))
        javac_path = javac()
        cls.java = javac_path.with_name("java.exe" if javac_path.suffix.lower() == ".exe" else "java")
        sources = [pcsteam.SHARED_DIR / name for name in pcsteam.SHARED_SOURCES if name != "JavaSteamBackend.java"]
        sources += [pcsteam.SHARED_DIR / "FakeSteamBackend.java", pcsteam.TOOL_DIR / "PcSteamTool.java",
                    pcsteam.FAKE_DIR / "PcSteamFake.java"]
        cls.classes = pcsteam.compile_classes(sources, cls.temp / "classes", javac=javac_path)
        reference = cls.temp / "reference"
        pcsteam.sign_in_and_download(reference, cls.fake("--no-dlc-depot"), ask=lambda prompt: "plain-player",
                                     ask_secret=lambda prompt: PASSWORD, say=lambda *_: None)
        cls.parts = cls.temp / "parts"
        cls.parts.mkdir()
        (cls.parts / "game-2.5.0.json").write_text(json.dumps(pcpatcher.make_expected(reference / "steam" / "depot")),
                                                   encoding="utf-8")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.temp, ignore_errors=True)

    @classmethod
    def prefix(cls) -> list[str]:
        return [str(cls.java), "-cp", str(cls.classes), pcsteam.FAKE_MAIN]

    @classmethod
    def fake(cls, *extra):
        return lambda *arguments: [*cls.prefix(), *arguments, *extra]

    def engine(self) -> tuple[pcgui.ChildEngine, Path]:
        """The real engine in the console program, with the made-up Steam."""
        storage = Path(tempfile.mkdtemp(dir=self.temp))
        return pcgui.ChildEngine.real(storage=storage, parts=self.parts, steam_prefix=self.prefix()), storage

    def everything_written(self, storage: Path) -> str:
        return "\n".join(path.read_bytes().decode("utf-8", "replace") for path in storage.rglob("*") if path.is_file())

    def test_a_wrong_code_then_the_right_one_without_a_display(self):
        engine, storage = self.engine()
        state = flow()
        state.screen, state.route, state.source_busy = "game", "steam", True
        events: queue.Queue = queue.Queue()
        post = lambda kind, **fields: events.put((kind, fields))
        questions = pcgui.Questions(post, "guard-player", PASSWORD)
        console = pcgui.GuiConsole(post, "source")
        result = {}

        def work():
            try:
                result["done"] = engine.prepare("steam", "", console, questions.ask, questions.ask_secret,
                                                pcgui.Choice(post))
            except Exception as error:      # shown below
                result["error"] = error
        worker = threading.Thread(target=work)
        worker.start()
        codes = [WRONG_CODE, RIGHT_CODE]
        deadline = time.monotonic() + 180
        while worker.is_alive() or not events.empty():
            self.assertLess(time.monotonic(), deadline, "the sign-in did not end")
            try:
                kind, fields = events.get(timeout=0.2)
            except queue.Empty:
                continue
            state.on_event(kind, fields)
            if kind == "ask":
                self.assertEqual(state.primary(fields_ok=True), ("Send code", True, "send-code"))
                questions.answer(codes.pop(0))
        worker.join()
        questions.close()
        self.assertNotIn("error", result, result.get("error"))
        state.on_event("done", {"job": "source", "result": result["done"]})
        self.assertEqual(codes, [])
        self.assertTrue(state.source_ready)
        self.assertEqual(Path(state.source), storage / "steam" / "depot")
        self.assertIn("2 of 6 DLC: Norse Lands, Pharaoh Lands.", state.owned)
        self.assertIn(pcsteam.WRONG_CODE_TEXT, state.log)
        self.assertEqual(json.loads((storage / "steam" / "owned.json").read_text(encoding="utf-8")),
                         {"app": 701160, "game": True, "dlc": FAKE_DLC})
        self.assertTrue(state.build_choices()["signed_in"])
        whole = state.log_text() + repr(vars(state)) + self.everything_written(storage)
        self.assertIn("Signed in.", whole)
        for secret in (PASSWORD, WRONG_CODE, RIGHT_CODE):
            self.assertNotIn(secret, whole)

    @unittest.skipUnless(display(), "no display")
    def test_the_window_signs_in_and_keeps_no_password(self):
        engine, storage = self.engine()
        steps = [["wait", "found-known", 30], ["press", "primary"], ["press", "primary"], ["route", "steam"],
                 ["type", "account", "guard-player"], ["type", "password", PASSWORD], ["press", "primary"],
                 ["wait", "asking:code", 120], ["type", "code", WRONG_CODE], ["press", "primary"], ["wait", "note", 60],
                 ["wait", "asking:code", 60], ["type", "code", RIGHT_CODE], ["press", "primary"],
                 ["wait", "source-ready", 180]]
        seen = {}

        def look(driver):
            window = driver.window
            seen["fields"] = {name: field.get() for name, field in window.fields.items()}
            seen["log"] = window.flow.log_text()
            seen["state"] = repr(vars(window.flow))
            seen["questions"] = window.questions
            window._shut()
        window = pcgui.Window(engine, hidden=True)
        driver = pcgui.Driver(window, steps, None, look)
        driver.start()
        window.root.mainloop()
        self.assertIsNone(driver.failure, driver.failure)
        self.assertEqual(seen["fields"]["password"], "")          # cleared when Sign in was pressed
        self.assertIsNone(seen["questions"])                     # let go once step 2 ended
        self.assertIn("Signed in.", seen["log"])
        whole = seen["log"] + seen["state"] + self.everything_written(storage)
        for secret in (PASSWORD, WRONG_CODE, RIGHT_CODE):
            self.assertNotIn(secret, whole)


@unittest.skipUnless(display(), "no display")
class WindowWalk(unittest.TestCase):
    """Every screen of a real window, with the stand-in engine: the self-test's script without pictures."""

    def test_every_screen(self):
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state, True)
        engine = pcgui.ChildEngine.stand_in(state / "stand-in.json", holds=("game", "android:compile"),
                                            fail={2: "android:link-native"})
        driver = pcgui.run_script(pcgui.SELF_TEST, None, engine, hidden=True)
        self.assertIsNone(driver.failure, driver.failure)
        builds = [call[1]["choices"] for call in engine.calls if call[0] == "build"]
        self.assertEqual(len(builds), 3)                          # stopped, failed, then done
        self.assertEqual(builds[0]["target"], "android")
        self.assertNotIn("dlc", builds[0])
        self.assertEqual(engine.local.remembered[0]["kind"], "android")
        routes = [call[1]["route"] for call in engine.calls if call[0] == "prepare"]
        self.assertEqual(routes, ["steam", "files", "found"])
        self.assertEqual(engine.children, set())                  # every job's console program has ended
        self.assertEqual(json.loads((state / "stand-in.json").read_text(encoding="utf-8"))["attempt"], 3)


@unittest.skipUnless(display(), "no display")
class UpdateNotice(unittest.TestCase):
    """The version check's line on the start screen of a real (hidden) window: shown when the console
    program's ``update`` event arrives, its link opened only by a click (the opener stubbed)."""

    def test_the_line_and_its_link(self):
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state, True)
        engine = pcgui.ChildEngine.stand_in(state / "stand-in.json")
        window = pcgui.Window(engine, hidden=True)
        opened, seen = [], {}
        window.open_link = opened.append

        def look(driver):
            seen["text"] = window.start_update_text.cget("text")
            seen["placed"] = bool(window.start_update.winfo_manager())
            seen["link"] = bool(window.start_update_link.winfo_manager())
            window._shut()
        steps = [["wait", "update", 60], ["sleep", 0.2], ["press", "update-page"]]
        driver = pcgui.Driver(window, steps, None, look)
        driver.start()
        window.root.mainloop()
        self.assertIsNone(driver.failure, driver.failure)
        newer = pcgui.stand_in_release()["patcher"]["version"]
        self.assertEqual(seen["text"], f"Patcher {newer} is available. You have {pcpatcher.PATCHER_VERSION}.")
        self.assertTrue(seen["placed"] and seen["link"])
        self.assertEqual(opened, [pcgui.stand_in_release()["patcher"]["page"]])          # one click, one opening
        self.assertIn(("updates", {"force": False}), engine.calls)


@unittest.skipUnless(display(), "no display")
class DeleteOffer(unittest.TestCase):
    """Step 2 of a real (hidden) window: the third button, with the copy's size, shows only while the
    check's question offers to delete a copy in the patcher's folder."""

    def test_the_button_names_the_size_and_shows_only_with_the_offer(self):
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state, True)
        window = pcgui.Window(pcgui.ChildEngine.stand_in(state / "stand-in.json"), hidden=True)
        seen = {}

        def look(driver):
            flow = window.flow
            flow.screen, flow.route, flow.source_busy = "game", "files", True
            flow.verdict = {"state": "other-version", "names": [],
                            "text": "This is Kingdom Two Crowns 2.5.0; this patcher builds version 2.5.3."}
            flow.deciding, flow.delete_offer = True, {"bytes": 3 * 2**30}
            window.refresh()
            seen["offered"] = (bool(window.delete_button.winfo_manager()), window.delete_button.text)
            flow.delete_offer = None
            window.refresh()
            seen["plain"] = bool(window.delete_button.winfo_manager())
            flow.source_busy = False
            window._shut()
        driver = pcgui.Driver(window, [["wait", "found-known", 30]], None, look)
        driver.start()
        window.root.mainloop()
        self.assertIsNone(driver.failure, driver.failure)
        self.assertEqual(seen["offered"], (True, "Delete the old copy (3.0 GB)"))
        self.assertFalse(seen["plain"])

    def test_the_window_asks_before_it_deletes_and_cancel_keeps_the_copy(self):
        """The real engine on made-up files: a zip of another game version, unpacked into a temporary
        patcher folder. The delete button asks first; Cancel deletes nothing and leaves the question
        as it was; Delete deletes the unpacked copy and keeps the zip."""
        import plistlib
        import zipfile
        root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, root, True)
        for name, version in (("old", "2.5.0"), ("right", "2.5.3")):
            data = root / name / "depot_701162" / "KingdomTwoCrowns.app" / "Contents" / "Resources" / "Data"
            (data / "Managed").mkdir(parents=True)
            (data / "Managed" / "Assembly-CSharp.dll").write_bytes(b"code")
            (data / "globalgamemanagers").write_bytes(b"ggm")
            (data / "level0").write_bytes(name.encode() * 1000)
            with open(data.parent.parent / "Info.plist", "wb") as handle:
                plistlib.dump({"CFBundleShortVersionString": version}, handle)
        parts = root / "parts"
        parts.mkdir()
        (parts / "game-2.5.3.json").write_text(json.dumps(pcpatcher.make_expected(root / "right" / "depot_701162")),
                                               encoding="utf-8")
        archive = root / "old.zip"
        with zipfile.ZipFile(archive, "w") as out:
            for path in (root / "old").rglob("*"):
                if path.is_file():
                    out.write(path, path.relative_to(root / "old").as_posix())
        storage = root / "patcher"
        window = pcgui.Window(pcgui.ChildEngine.real(storage=storage, parts=parts), hidden=True)
        seen = {}

        def texts(widget):
            found = [widget.cget("text")] if isinstance(widget, pcgui.tk.Label) else []
            for child in widget.winfo_children():
                found += texts(child)
            return found

        def after_delete(driver):
            seen["after"] = {"failure": driver.failure, "depot": (storage / "depot").exists(),
                             "zip": archive.is_file(), "reason": window.flow.error,
                             "deciding": window.flow.deciding}
            window._shut()

        def at_the_question(driver):
            if driver.failure:
                seen["failure"] = driver.failure
                window._shut()
                return
            flow = window.flow
            size = flow.delete_offer["bytes"]
            seen["size"] = size
            window.press("delete-old-copy")
            seen["asked"] = (flow.confirm, texts(window.overlay) if window.overlay is not None else None)
            window.press("confirm-no")
            seen["cancelled"] = {"overlay": window.overlay, "confirm": flow.confirm, "deciding": flow.deciding,
                                 "offer": flow.delete_offer, "depot": (storage / "depot").is_dir(),
                                 "button": bool(window.delete_button.winfo_manager())}
            window.press("delete-old-copy")
            window.press("confirm-yes")
            pcgui.Driver(window, [["wait", "source-idle", 60]], None, after_delete).start()

        steps = [["wait", "found-known", 30], ["press", "primary"], ["press", "primary"], ["route", "files"],
                 ["type", "files", str(archive)], ["press", "primary"], ["wait", "deciding", 120]]
        driver = pcgui.Driver(window, steps, None, at_the_question)
        driver.start()
        window.root.mainloop()
        self.assertNotIn("failure", seen, seen.get("failure"))
        gb = pcpatcher.gb_text(seen["size"])
        self.assertEqual(seen["asked"], ("delete", [f"Delete the old copy ({gb})?",
                                                    "It is the game copy in the patcher's folder; the files are "
                                                    "deleted for good."]))
        self.assertEqual(seen["cancelled"], {"overlay": None, "confirm": None, "deciding": True,
                                             "offer": {"bytes": seen["size"]}, "depot": True, "button": True})
        after = seen["after"]
        self.assertIsNone(after["failure"], after["failure"])
        self.assertEqual((after["depot"], after["zip"], after["deciding"]), (False, True, False))
        self.assertTrue(str(after["reason"]).startswith(f"Deleted the old copy ({gb})."), after["reason"])


@unittest.skipUnless(sys.platform.startswith("linux") and display(), "Linux with a display only")
class LinuxPictures(unittest.TestCase):
    """Linux: the self-test's pictures come from the X server (the window itself, not the screen)."""

    def test_a_picture_of_the_window(self):
        import tkinter
        root = tkinter.Tk()
        try:
            root.geometry("200x120+40+40")
            root.configure(bg="#c03030")
            for _ in range(20):                  # until the desktop has mapped it
                root.update()
                if root.winfo_viewable() and root.winfo_width() == 200:
                    break
                time.sleep(0.1)
            with tempfile.TemporaryDirectory() as folder:
                path = pcgui.capture(root, Path(folder) / "window.png")
                data = path.read_bytes()
        finally:
            root.destroy()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack(">II", data[16:24]), (200, 120))
        pixels = zlib.decompress(data[data.index(b"IDAT") + 4:])
        self.assertEqual(pixels[1 + 4 * 100:1 + 4 * 100 + 3], b"\xc0\x30\x30")   # row 0, column 100: the colour


@unittest.skipIf(os.name == "nt" or sys.platform == "darwin", "Linux only")
class LinuxOpener(unittest.TestCase):
    def test_a_folder_opens_with_the_desktops_opener_or_not_at_all(self):
        window = pcgui.Window.__new__(pcgui.Window)
        with tempfile.TemporaryDirectory() as folder:
            with unittest.mock.patch.object(pcgui.shutil, "which", lambda name: "/usr/bin/gio" if name == "gio" else None), \
                    unittest.mock.patch.object(pcgui.subprocess, "Popen") as popen:
                window._open_folder(folder)
            self.assertEqual(popen.call_args[0][0], ["gio", "open", folder])
            with unittest.mock.patch.object(pcgui.shutil, "which", lambda name: None), \
                    unittest.mock.patch.object(pcgui.subprocess, "Popen") as popen:
                window._open_folder(folder)                   # a bare system: nothing, no error
            popen.assert_not_called()


class LaunchTests(unittest.TestCase):
    def test_the_window_runs_no_command_of_the_console_program(self):
        with unittest.mock.patch.object(pcpatcher, "main", return_value=7) as console, \
                unittest.mock.patch("sys.stderr", new_callable=io.StringIO) as said:
            self.assertEqual(pcgui.launch(["source", "steps"]), 2)
        console.assert_not_called()
        self.assertIn(f"{pcpatcher.first_program()} --help", said.getvalue())

    def test_the_console_program_is_beside_the_window(self):
        self.assertEqual(pcgui.console_command(), [sys.executable, "-m", "k2c.pcpatcher"])     # a checkout
        with unittest.mock.patch.object(sys, "frozen", True, create=True), \
                unittest.mock.patch.object(sys, "executable", str(Path("C:/K2C/K2C_Patcher_gui.exe"))):
            self.assertEqual(pcgui.console_command(), [str(Path("C:/K2C") / pcpatcher.first_program())])


if __name__ == "__main__":
    unittest.main()
