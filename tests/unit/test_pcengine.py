# SPDX-License-Identifier: AGPL-3.0-or-later
"""The window and the console program (k2c/pcengine.py, k2c/pcgui.py's ChildEngine): each job runs in
``python -m k2c.pcpatcher frontend <job>`` with the stand-in engine, and what it says comes back as
the console's lines and events; questions are answered across the pipe; Stop ends the job and the
processes it started; a job whose window went away stops by itself. No display, nothing built."""
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

from k2c import pcengine, pcgui, pcpatcher, pcsteam
from k2c.androidsdk import ToolError

ROOT = Path(__file__).resolve().parents[2]
PASSWORD = "S3cret!pipe-pass"
CHOICES = {"target": "android", "out_apk": Path("k2c-port.apk"), "depot": None, "server": pcpatcher.DEFAULT_SERVER,
           "low_memory": False, "use_anyway": False, "signed_in": True}


def recorder():
    posted = []
    return posted, (lambda kind, **fields: posted.append((kind, fields)))


class JobTests(unittest.TestCase):
    """The jobs, through the console program, with the stand-in engine."""

    def setUp(self):
        self.state = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, self.state, True)

    def engine(self, **options) -> pcgui.ChildEngine:
        return pcgui.ChildEngine.stand_in(self.state / "stand-in.json", **options)

    def test_find_server_and_the_files_route(self):
        engine = self.engine(server_answers=True)
        found = engine.find_source()
        self.assertEqual((found["version"], found["dlc"]), ("2.5.0", []))
        self.assertTrue(found["depot"].endswith("depot_701162"))
        ok, text = engine.check_server(pcpatcher.DEFAULT_SERVER)
        self.assertTrue(ok)
        self.assertTrue(text.startswith("Reachable, version 0.1.0"))
        posted, post = recorder()
        asked = []
        result = engine.prepare("files", r"D:\Games\differs\depot_701162", pcgui.GuiConsole(post, "source"),
                                pcgui._closed, pcgui._closed, lambda checked: asked.append(checked) or True)
        self.assertEqual(result, {"source": r"D:\Games\differs\depot_701162"})
        self.assertEqual(asked, [{"state": "differs"}])                    # the question crossed the pipe
        kinds = [kind for kind, _ in posted]
        self.assertIn("check", kinds)
        verdict = next(fields for kind, fields in posted if kind == "verdict")
        self.assertEqual((verdict["job"], verdict["state"], len(verdict["names"])), ("source", "differs", 4))
        with self.assertRaises(ToolError) as refused:                     # "Use another copy": an error, as before
            engine.prepare("files", r"D:\differs", pcgui.GuiConsole(post, "source"), pcgui._closed, pcgui._closed,
                           lambda checked: False)
        self.assertIn("did not pass the check", str(refused.exception))
        with self.assertRaises(ToolError):
            engine.prepare("files", r"D:\not-the-game", pcgui.GuiConsole(post, "source"), pcgui._closed,
                           pcgui._closed, lambda checked: True)
        self.assertEqual([job for job, _ in engine.calls], ["find", "server", "prepare", "prepare", "prepare"])
        self.assertEqual(engine.children, set())

    def test_the_sign_in_questions_cross_the_pipe_and_the_password_stays_out_of_the_lines(self):
        engine = self.engine(holds=("game",))
        engine.release("game")
        posted, post = recorder()
        questions = pcgui.Questions(post, "guard-player", PASSWORD)
        codes = iter(["13579", pcengine.StandInEngine.RIGHT_CODE])

        def answer():
            for _ in range(2):
                while not any(kind == "ask" for kind, _ in posted[answer.seen:]):
                    time.sleep(0.05)
                answer.seen = len(posted)
                questions.answer(next(codes))
        answer.seen = 0
        threading.Thread(target=answer, daemon=True).start()
        result = engine.prepare("steam", "", pcgui.GuiConsole(post, "source"), questions.ask, questions.ask_secret,
                                pcgui.Choice(post))
        self.assertTrue(result["source"].endswith("depot"))
        lines = [fields["text"] for kind, fields in posted if kind == "line"]
        self.assertIn(pcsteam.WRONG_CODE_TEXT, lines)
        self.assertIn(pcengine.StandInEngine.STEAM_SUMMARY, lines)
        self.assertEqual([fields["question"] for kind, fields in posted if kind == "ask"], ["code", "code"])
        self.assertNotIn(PASSWORD, repr(posted))
        # No answer: the job ends as a stopped one would (the end of the input).
        with self.assertRaises(EOFError):
            engine.prepare("steam", "", pcgui.GuiConsole(post, "source"), pcgui._closed, pcgui._closed, None)

    def test_stop_then_a_failed_stage_then_the_result(self):
        engine = self.engine(holds=("android:compile",), fail={2: "android:link-native"})
        posted, post = recorder()
        console = pcgui.GuiConsole(post, "build")

        def stop_when_compiling():
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline and not any(
                    kind == "stage" and fields["id"] == "compile" and fields["state"] == "running" for kind, fields in posted):
                time.sleep(0.05)
            console.stop()
        threading.Thread(target=stop_when_compiling, daemon=True).start()
        started = time.monotonic()
        with self.assertRaises(pcgui.Stopped):
            engine.build(dict(CHOICES), console)
        self.assertLess(time.monotonic() - started, 60)
        self.assertIsInstance(console.process, pcgui.Child)
        self.assertIsNotNone(console.process.poll())                  # the job's program has ended
        plan = next(fields for kind, fields in posted if kind == "plan")
        self.assertIn("convert", [stage[0] for stage in plan["stages"]])   # the engine's events, as data
        engine.release("android:compile")                              # let go in the later jobs too
        with self.assertRaises(ToolError) as failed:                   # the second attempt fails
            engine.build(dict(CHOICES), pcgui.GuiConsole(post, "build"))
        self.assertIn("Link the game's library", str(failed.exception))
        posted.clear()
        report = engine.build(dict(CHOICES), pcgui.GuiConsole(post, "build"))
        self.assertEqual(report["apk"]["path"], str(Path("k2c-port.apk").absolute()))
        skipped = [fields["id"] for kind, fields in posted if kind == "stage" and fields["state"] == "skipped"]
        self.assertIn("convert", skipped)                              # the stages done before, from the state file

    def test_an_error_the_program_did_not_expect_comes_back_with_its_trace(self):
        engine = self.engine()
        with self.assertRaises(pcgui.ChildFailure) as crashed:
            engine.build({"server": "x", "out_apk": "y"}, pcgui.GuiConsole(lambda *a, **k: None, "build"))
        self.assertIn("KeyError", crashed.exception.text)
        self.assertIn("Traceback", crashed.exception.trace)


class DeleteAnswerTests(unittest.TestCase):
    """The third answer to "use files that did not pass the check?": delete the old copy, offered only
    for a copy in the patcher's own folder. Through the console program with the real engine, on
    made-up files in a temporary folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_the_answer_crosses_the_pipe_and_the_copy_in_the_patchers_folder_is_deleted(self):
        import plistlib
        import zipfile
        for name, version in (("old", "2.5.0"), ("right", "2.5.3")):
            data = self.root / name / "depot_701162" / "KingdomTwoCrowns.app" / "Contents" / "Resources" / "Data"
            (data / "Managed").mkdir(parents=True)
            (data / "Managed" / "Assembly-CSharp.dll").write_bytes(b"code")
            (data / "globalgamemanagers").write_bytes(b"ggm")
            (data / "level0").write_bytes(name.encode() * 1000)
            with open(data.parent.parent / "Info.plist", "wb") as handle:
                plistlib.dump({"CFBundleShortVersionString": version}, handle)
        parts = self.root / "parts"
        parts.mkdir()
        (parts / "game-2.5.3.json").write_text(json.dumps(pcpatcher.make_expected(self.root / "right" / "depot_701162")),
                                               encoding="utf-8")
        archive = self.root / "old.zip"
        with zipfile.ZipFile(archive, "w") as out:
            for path in (self.root / "old").rglob("*"):
                if path.is_file():
                    out.write(path, path.relative_to(self.root / "old").as_posix())
        storage = self.root / "patcher"
        engine = pcgui.ChildEngine.real(storage=storage, parts=parts)
        posted, post = recorder()
        asked = []
        with self.assertRaises(ToolError) as caught:
            engine.prepare("files", str(archive), pcgui.GuiConsole(post, "source"), pcgui._closed, pcgui._closed,
                           lambda checked: asked.append(checked) or pcpatcher.DELETE)
        self.assertTrue(asked, str(caught.exception))
        self.assertEqual(asked[0]["state"], "other-version")
        size = asked[0]["delete"]["bytes"]
        self.assertGreater(size, 0)
        verdict = next(fields for kind, fields in posted if kind == "verdict")
        self.assertEqual((verdict["state"], verdict["delete"]), ("other-version", {"bytes": size}))
        self.assertTrue(str(caught.exception).startswith(f"Deleted the old copy ({pcpatcher.gb_text(size)})."))
        self.assertFalse((storage / "depot").exists())
        self.assertTrue(archive.is_file())
        # A folder the player gave: no offer, and a delete answer is a plain no.
        asked.clear()
        with self.assertRaises(ToolError) as caught:
            engine.prepare("files", str(self.root / "old" / "depot_701162"), pcgui.GuiConsole(post, "source"),
                           pcgui._closed, pcgui._closed, lambda checked: asked.append(checked) or pcpatcher.DELETE)
        self.assertNotIn("delete", asked[0])
        self.assertIn("another version", str(caught.exception))
        self.assertTrue((self.root / "old" / "depot_701162").is_dir())
        self.assertEqual(engine.children, set())

    def test_the_programs_side_reads_the_answer(self):
        replies = []

        class Window(io.BytesIO):
            """The window's end of the pipe: answers each question with the next reply."""
            def write(self, data):
                asked = json.loads(data.decode("utf-8"))
                threading.Thread(target=questions.give, args=(asked["id"], replies.pop(0))).start()
                return len(data)

        questions = pcengine.Questions(pcengine.Channel(io.BytesIO(), Window()))
        offered = {"state": "other-version", "delete": {"bytes": 5}}
        for message, checked, expected in (({"delete": True, "value": False}, offered, pcpatcher.DELETE),
                                           ({"delete": True, "value": False}, {"state": "differs"}, False),
                                           ({"value": True}, offered, True), ({"value": False}, offered, False),
                                           ({"eof": True}, offered, False)):
            replies.append(message)
            self.assertEqual(questions.decide(checked), expected, message)


class ChildTests(unittest.TestCase):
    """The window's side of a job's process, with made-up console programs."""

    def program(self, code: str) -> list[str]:
        return [sys.executable, "-c", code]

    def test_a_program_of_another_protocol_is_refused_and_stray_lines_are_shown(self):
        engine = pcgui.ChildEngine(local=pcgui.StandInLocal(), command=self.program(
            "import json, sys\nprint('not json', flush=True)\n"
            "print(json.dumps({'event': 'hello', 'protocol': 99}), flush=True)\nsys.stdin.readline()\n"))
        posted, post = recorder()
        with self.assertRaises(ToolError) as refused:
            engine.run("find", {}, pcgui.GuiConsole(post, "source"))
        self.assertIn("protocol 99", str(refused.exception))
        self.assertIn(("line", {"job": "source", "text": "not json"}), posted)

    def test_a_missing_console_program_is_named(self):
        engine = pcgui.ChildEngine(command=[str(Path(tempfile.gettempdir()) / "no-such-folder" / "K2C_Patcher_cli.exe")])
        with self.assertRaises(ToolError) as missing:
            engine.run("find", {}, pcgui.GuiConsole(lambda *a, **k: None, "source"))
        self.assertIn("K2C_Patcher_cli.exe could not be started", str(missing.exception))
        self.assertIn("same folder as this window", str(missing.exception))

    def test_a_program_that_ends_without_an_answer(self):
        engine = pcgui.ChildEngine(command=self.program("import sys\nsys.stderr.write('broken here\\n')\nsys.exit(3)\n"))
        posted, post = recorder()
        with self.assertRaises(ToolError) as ended:
            engine.run("find", {}, pcgui.GuiConsole(post, "source"))
        self.assertIn("exit code 3", str(ended.exception))
        self.assertIn("broken here", str(ended.exception))

    def test_stop_ends_a_program_that_does_not_listen_and_what_it_started(self):
        folder = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, folder, True)
        beat = folder / "beat.txt"
        # The program starts a second one that writes a heartbeat, then ignores the stop.
        grandchild = f"import time\nwhile True:\n    open({str(beat)!r}, 'a').write('x')\n    time.sleep(0.1)\n"
        code = ("import json, subprocess, sys, time\n"
                f"subprocess.Popen([sys.executable, '-c', {grandchild!r}])\n"
                "print(json.dumps({'event': 'hello', 'protocol': 1}), flush=True)\n"
                "time.sleep(120)\n")
        child = pcgui.Child(self.program(code), {"protocol": 1}, grace=1.0)
        deadline = time.monotonic() + 30
        while not (beat.is_file() and beat.stat().st_size > 3):
            self.assertLess(time.monotonic(), deadline, "the second program did not start")
            time.sleep(0.1)
        started = time.monotonic()
        child.stop()
        self.assertIsNotNone(child.poll())
        self.assertLess(time.monotonic() - started, 30)
        time.sleep(0.5)
        size = beat.stat().st_size
        time.sleep(1.0)
        self.assertEqual(beat.stat().st_size, size, "the program it started still runs")
        child.finish()

    def test_a_job_whose_window_went_away_stops_by_itself(self):
        command = [sys.executable, "-m", "k2c.pcpatcher", "frontend", "build"]
        state = Path(tempfile.mkdtemp())
        self.addCleanup(__import__("shutil").rmtree, state, True)
        spec = {"engine": "stand-in", "holds": ["android:compile"], "state": str(state / "s.json")}
        proc = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                cwd=str(ROOT), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        self.addCleanup(proc.stdout.close)
        self.addCleanup(lambda: proc.poll() is None and proc.kill())
        proc.stdin.write((json.dumps({"protocol": pcengine.PROTOCOL, "spec": spec,
                                      "args": {"choices": {**CHOICES, "out_apk": "k2c-port.apk"}}}) + "\n").encode())
        proc.stdin.flush()
        seen = []
        for raw in proc.stdout:
            message = json.loads(raw)
            seen.append(message["event"])
            if message["event"] == "engine" and message["kind"] == "stage" and message["fields"]["id"] == "compile":
                break
        self.assertEqual(seen[0], "hello")
        proc.stdin.close()                                         # the window is gone
        rest = [json.loads(raw)["event"] for raw in proc.stdout]
        self.assertEqual(proc.wait(timeout=60), 130)
        self.assertEqual(rest[-1], "stopped")


class ProtocolTests(unittest.TestCase):
    def test_the_two_sides_speak_one_protocol(self):
        self.assertEqual(pcgui.PROTOCOL, pcengine.PROTOCOL)
        self.assertEqual(set(pcengine.JOBS), {"find", "prepare", "server", "build", "updates", "patch"})

    def test_the_channel_reads_objects_and_skips_the_rest(self):
        reader = io.BytesIO(b'not json\n[1]\n{"answer": 1, "value": "x"}\n')
        channel = pcengine.Channel(reader, io.BytesIO())
        self.assertEqual(channel.read(), {"answer": 1, "value": "x"})
        self.assertIsNone(channel.read())
        channel.send({"event": "line", "text": "ü", "path": Path("a")})
        self.assertEqual(json.loads(channel.writer.getvalue().decode("utf-8")),
                         {"event": "line", "text": "ü", "path": "a"})

    def test_the_window_imports_nothing_that_builds(self):
        code = ("import sys\nfrom k2c import pcgui\n"
                "print(sorted(name for name in sys.modules if name.startswith('k2c')))\n")
        found = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, cwd=str(ROOT),
                               env=dict(os.environ, PYTHONPATH=str(ROOT)), timeout=120)
        modules = set(eval(found.stdout))                          # noqa: S307 - our own print of a list
        self.assertEqual(modules, {"k2c", "k2c.pcgui", "k2c.pcpatcher", "k2c.pcsteam", "k2c.layout", "k2c.version",
                                   "k2c.androidsdk"})


if __name__ == "__main__":
    unittest.main()
