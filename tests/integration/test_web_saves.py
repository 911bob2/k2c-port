# SPDX-License-Identifier: AGPL-3.0-or-later
"""Saves of the browser build against the page's ``.k2csave`` export and import, the PC tool, the
desktop rig and the Android app's archive code (docs/port/saves.md, "In a browser").

A save that survives a reload is checked in ``test_web_game.py`` and not repeated here.

* ``BrowserArchives``, one browser instance: a campaign is played and saved; the page's export
  (``window.k2c.saves.export()``) holds the file the page lists (``.list()``) and the PC tool accepts
  it (``k2c.saves.read_archive`` and ``python -m k2c saves info``); played on and saved again, the
  export is imported (``.import(base64, reload)``) over the newer save: the page reloads, the
  campaign continues at the exported day with the exported purse and position, and the newer
  save is kept in ``Release.backup``. Then an archive written by the Android app's archive code
  (``SaveArchive.java`` run on the desktop JVM by the harness of ``test_saves_java.py``, from the
  save files the browser game wrote) is imported the same way. The save inside it was made by the
  browser build, not on a phone: the Android build and the browser build run the same game code
  and write the same file, and what is Android's in that leg is the archive.
* ``PcSavesAndTheBrowser``, the desktop rig and a browser instance one after the other: a campaign
  played on a rig instance (the PC build's own code), packed with the PC tool, continues in the
  browser at the same day with the same purse; played on there and exported by the page, it is
  accepted by the PC tool, installed into a fresh rig instance's data folder and continues there.
* ``SaveHelpersInChrome``: the instance helpers these tests use, against the page with a stand-in
  engine (``test_web_page.py``), no build needed.

Runs through ``python -m k2c test web-saves`` (K2C_RUN_WEB=1); needs a build in ``dist/web``, the
rig for ``PcSavesAndTheBrowser`` and a JDK for the Android leg.
"""
import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from k2c import saves
from tests.integration import test_saves_java as java_saves
from tests.integration import test_saves_rig as rig_saves
from tests.integration import web_support as web

ROOT = Path(__file__).resolve().parents[2]
FIELDS = rig_saves.FIELDS
HELPERS = web.RUN or os.environ.get("K2C_RUN_WEB_BROWSER") == "1"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def pc_tool_info(archive: Path) -> tuple[int, dict | None, str]:
    """``python -m k2c saves info <archive>``: exit code, its JSON (None if it printed none), stderr."""
    done = subprocess.run([sys.executable, "-m", "k2c", "saves", "info", str(archive)], cwd=ROOT,
                          capture_output=True, text=True, timeout=120)
    try:
        report = json.loads(done.stdout)
    except ValueError:
        report = None
    return done.returncode, report, done.stderr


def ride_and_play(game, hours: float) -> tuple[dict, dict]:
    """Ride off the starting place, then the rig test's own play-and-save."""
    game.request("input", move=1.0, gallop=True, seconds=3)
    time.sleep(3.5)
    return rig_saves._play_and_save(game, hours)


class _Results(unittest.TestCase):
    def result(self, key):
        if key not in self.r:
            self.fail(f"the scenario did not reach '{key}': {self.r.get('scenario_error')}")
        return self.r[key]

    def same_progress(self, first: dict, second: dict):
        self.assertEqual({key: first[key] for key in FIELDS}, {key: second[key] for key in FIELDS})


@unittest.skipUnless(web.RUN, web.SKIP_REASON)
class BrowserArchives(_Results):
    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.r = r = {}
        cls.instance = None
        try:
            cls.instance, game = web.start("web-saves", "Sam")
            page = cls.instance
            game.new_game()
            r["made"], r["made_player"] = ride_and_play(game, 28)
            r["build_version"] = page.evaluate("window.k2c.build.game_version")
            archive, r["export"] = page.saves_export()       # the page asks the game to save first
            r["listed"] = page.saves_list()
            exported = cls.dir / "from-browser.k2csave"
            exported.write_bytes(archive)
            r["manifest"], r["files"] = saves.read_archive(exported)
            r["info"] = pc_tool_info(exported)
            if not java_saves.NO_JDK:
                release = cls.dir / "android" / "Release"
                release.mkdir(parents=True)
                for name, raw in r["files"].items():
                    (release / name).write_bytes(raw)
                android = cls.dir / "from-android-code.k2csave"
                done = java_saves.run_java("write", str(release), str(android))
                r["java_write"] = (done.returncode, done.stdout + done.stderr)
                r["android_manifest"], _ = saves.read_archive(android)
                r["android_archive"] = android.read_bytes()

            # Played on and saved: the import below goes over a newer save.
            r["newer"], _ = rig_saves._play_and_save(game, 24)
            r["listed_newer"] = page.saves_list()
            r["imported"] = page.saves_import(archive)
            game = page.client(timeout=web.DIAL_TIMEOUT)
            r["continued"] = game.request("continue_game", timeout=260)
            r["after_import"], r["after_import_player"] = game.state(), game.request("player")
            folder = page.data_path()
            r["backup"] = page.read_files(folder + "/Release.backup", depth=0)
            r["backup_folder"] = folder + "/Release.backup"
            r["exceptions"] = [r["after_import"]["exceptions_logged"]]

            if "android_archive" in r:
                rig_saves._play_and_save(game, 24)
                r["android_imported"] = page.saves_import(r["android_archive"])
                game = page.client(timeout=web.DIAL_TIMEOUT)
                r["android_continued"] = game.request("continue_game", timeout=260)
                r["after_android"], r["after_android_player"] = game.state(), game.request("player")
                r["exceptions"].append(r["after_android"]["exceptions_logged"])
            r["fatal"] = page.fatal_lines()
            game.quit()
            page.wait(30)
        except Exception as error:
            r["scenario_error"] = f"{type(error).__name__}: {error}"

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "instance", None) is not None:
            cls.instance.kill()
        java_saves.tearDownModule()
        cls.tmp.cleanup()

    def test_the_campaign_made_progress_worth_carrying(self):
        self.assertEqual(self.result("made")["game_state"], "Playing")
        self.assertGreaterEqual(self.result("made")["day"], 2)
        self.assertGreater(self.result("newer")["day"], self.result("made")["day"])

    def test_the_export_holds_the_saves_the_page_lists(self):
        manifest, files = self.result("manifest"), self.result("files")
        self.assertEqual(manifest["origin"], "web")
        self.assertEqual(manifest["game_version"], self.result("build_version"))
        self.assertTrue(manifest["game_version"])
        self.assertIn(saves.GLOBAL_NAME, files)
        listed = {item["name"]: item["sha256"] for item in self.result("listed")}
        self.assertEqual({name: sha(raw) for name, raw in files.items()}, listed)
        self.assertEqual(self.result("export")["files"], len(files))
        print(f"\n  the game's save before the export: {self.result('export')['saved']}")

    def test_the_pc_tool_accepts_the_browser_export(self):
        code, report, stderr = self.result("info")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(report["manifest"]["origin"], "web")
        self.assertIn(saves.GLOBAL_NAME, [item["name"] for item in report["files"]])

    def test_an_import_over_a_newer_save_continues_the_exported_campaign(self):
        self.assertEqual(self.result("imported"), len(self.result("files")))
        self.assertEqual(self.result("continued")["game_state"], "Playing")
        self.same_progress(self.result("made"), self.result("after_import"))
        self.assertAlmostEqual(self.result("after_import_player")["x"], self.result("made_player")["x"], delta=0.05)
        self.assertEqual(self.result("after_import_player")["has_crown"], self.result("made_player")["has_crown"])

    def test_the_save_it_replaced_is_kept_as_a_backup(self):
        backup = self.result("backup")
        name = f"{self.result('backup_folder')}/{saves.GLOBAL_NAME}"
        self.assertIn(name, backup, sorted(backup))
        newer = {item["name"]: item["sha256"] for item in self.result("listed_newer")}
        self.assertEqual(sha(backup[name]), newer[saves.GLOBAL_NAME])

    @unittest.skipIf(java_saves.NO_JDK, "no JDK on PATH: the Android app's archive code runs on a desktop JVM")
    def test_an_archive_written_by_the_android_app_code_continues_in_the_browser(self):
        code, output = self.result("java_write")
        self.assertEqual(code, 0, output)
        self.assertEqual(self.result("android_manifest")["origin"], "android")
        self.assertEqual(self.result("android_imported"), len(self.result("files")))
        self.assertEqual(self.result("android_continued")["game_state"], "Playing")
        self.same_progress(self.result("made"), self.result("after_android"))
        self.assertAlmostEqual(self.result("after_android_player")["x"], self.result("made_player")["x"], delta=0.05)

    def test_nothing_broke(self):
        self.assertEqual(self.result("fatal"), [])
        self.assertEqual(set(self.result("exceptions")), {0})


@unittest.skipUnless(web.RUN, web.SKIP_REASON)
class PcSavesAndTheBrowser(_Results):
    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites() or rig_saves._prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import rig
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.r = r = {}
        cls.instances = []
        try:
            the_rig = rig.build_rig("macos")
            # 1. The PC: the rig plays, saves and stops; the PC tool packs its save folder.
            pc = rig.launch(the_rig, "websaves-pc", automation=True, fresh=True)
            cls.instances.append(pc)
            game = pc.client(timeout=120)
            game.new_game()
            r["pc"], r["pc_player"] = ride_and_play(game, 28)
            r["pc_exceptions"] = game.state()["exceptions_logged"]
            rig_saves._stop(pc, game)
            r["pc_file"] = pc.save_file.read_bytes()
            to_browser = cls.dir / "from-pc.k2csave"
            saves.pack(pc.data_dir / "Release", to_browser, origin="pc")

            # 2. The browser: a fresh profile imports it, continues, plays on, exports.
            browser, game = web.start("websaves-browser", "Webby")
            cls.instances.append(browser)
            r["imported"] = browser.saves_import(to_browser.read_bytes())
            game = browser.client(timeout=web.DIAL_TIMEOUT)
            r["continued"] = game.request("continue_game", timeout=260)
            r["web"], r["web_player"] = game.state(), game.request("player")
            r["web_later"], r["web_later_player"] = rig_saves._play_and_save(game, 24)
            r["web_exceptions"] = game.state()["exceptions_logged"]
            archive, _ = browser.saves_export()
            back = cls.dir / "from-browser.k2csave"
            back.write_bytes(archive)
            r["info"] = pc_tool_info(back)
            r["fatal"] = browser.fatal_lines()
            rig_saves._stop(browser, game)

            # 3. Back on the PC: a fresh rig instance gets the browser's archive and continues.
            root = the_rig.instances / "websaves-back"
            shutil.rmtree(root, ignore_errors=True)
            r["installed"] = saves.unpack(back, root / "data" / "Release")
            pc_again = rig.launch(the_rig, "websaves-back", automation=True, fresh=False)
            cls.instances.append(pc_again)
            game = pc_again.client(timeout=120)
            r["pc_continue"] = game.request("continue_game", timeout=260)
            r["pc_again"], r["pc_again_player"] = game.state(), game.request("player")
            r["pc_again_exceptions"] = r["pc_again"]["exceptions_logged"]
            rig_saves._stop(pc_again, game)
        except Exception as error:
            r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            for instance in cls.instances:
                instance.kill()

    @classmethod
    def tearDownClass(cls):
        for instance in getattr(cls, "instances", []):
            instance.kill()
        cls.tmp.cleanup()

    def test_a_pc_save_continues_in_the_browser(self):
        self.assertGreaterEqual(self.result("pc")["day"], 2)
        self.assertEqual(self.result("imported"), 1)
        self.assertEqual(self.result("continued")["game_state"], "Playing")
        self.same_progress(self.result("pc"), self.result("web"))
        self.assertAlmostEqual(self.result("web_player")["x"], self.result("pc_player")["x"], delta=0.05)
        self.assertEqual(self.result("web_player")["has_crown"], self.result("pc_player")["has_crown"])

    def test_the_pc_tool_accepts_the_browser_export(self):
        code, report, stderr = self.result("info")
        self.assertEqual(code, 0, stderr)
        self.assertEqual(report["manifest"]["origin"], "web")

    def test_a_browser_save_continues_on_the_pc(self):
        self.assertGreater(self.result("web_later")["day"], self.result("pc")["day"])
        self.assertEqual(self.result("pc_continue")["game_state"], "Playing")
        self.same_progress(self.result("web_later"), self.result("pc_again"))
        self.assertAlmostEqual(self.result("pc_again_player")["x"], self.result("web_later_player")["x"], delta=0.05)

    def test_no_exceptions_on_either_side(self):
        self.assertEqual((self.result("pc_exceptions"), self.result("web_exceptions"), self.result("pc_again_exceptions")),
                         (0, 0, 0))
        self.assertEqual(self.result("fatal"), [])


@unittest.skipUnless(HELPERS, "starts Chrome; run with K2C_RUN_WEB_BROWSER=1 or K2C_RUN_WEB=1")
class SaveHelpersInChrome(unittest.TestCase):
    """``WebInstance``'s save and storage helpers against the real page with the stand-in engine of
    ``test_web_page.py`` (its file system keeps the synced files in localStorage)."""

    @classmethod
    def setUpClass(cls):
        from tests.integration import test_web_page
        import importlib.util
        if importlib.util.find_spec("lz4") is None:
            raise unittest.SkipTest("lz4 is not installed in this Python (the k2c test command provides it)")
        from k2c import cdp, webrun, webserve
        from k2c.androidsdk import ToolError
        try:
            cdp.find_chrome()
        except ToolError as error:
            raise unittest.SkipTest(str(error).splitlines()[0])
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        root = Path(cls.tmp.name) / "site"
        root.mkdir()
        test_web_page.make_build(root)
        cls.server = webserve.serve(root, port=0)
        cls.instance = None
        try:
            cls.instance = webrun.launch(cls.server.url, "save-helpers", with_automation=False,
                                         profiles=Path(cls.tmp.name) / "profiles")
            cls.instance.wait_state("running", timeout=60)
        except BaseException:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        if cls.instance is not None:
            cls.instance.kill()
        cls.server.close()
        cls.tmp.cleanup()

    def test_import_list_read_export(self):
        from tests.integration import saves_corpus
        page = self.instance
        self.assertEqual(page.data_path(), "/idbfs/fixture")
        self.assertEqual(page.saves_list(), [])
        files = {"global-v35": saves_corpus.global_save(marker="helpers"), "island-v35-c0-l1": gzip.compress(b"{}")}
        packed = io.BytesIO()
        saves.write_archive(files, packed, origin="pc", game_version="2.5.0")
        origin = page.evaluate("performance.timeOrigin")
        self.assertEqual(page.saves_import(packed.getvalue(), timeout=60), 2)
        self.assertNotEqual(page.evaluate("performance.timeOrigin"), origin, "the page did not reload")
        self.assertEqual({item["name"]: item["sha256"] for item in page.saves_list()},
                         {name: sha(raw) for name, raw in files.items()})
        self.assertEqual(page.read_files("/idbfs/fixture/Release"),
                         {f"/idbfs/fixture/Release/{name}": raw for name, raw in files.items()})
        page.sync_storage()
        archive, answer = page.saves_export()
        manifest, exported = saves.read_archive(io.BytesIO(archive))
        self.assertEqual((exported, manifest["origin"], answer["files"]), (files, "web", 2))
        self.assertEqual(answer["saved"]["result"], "skipped")

    def test_page_commands_answer(self):
        self.assertEqual(self.instance.ask("state", "state")["where"], "menu")
        self.assertEqual(self.instance.ask("save", "saved")["result"], "skipped")


if __name__ == "__main__":
    unittest.main()
