# SPDX-License-Identifier: AGPL-3.0-or-later
"""The optional extras and the debug console in the browser build.

The rig's own test classes run here with browser instances: their scenarios and every assertion
are the rig's, only the instances (and how an instance is restarted or its files are read) are
the browser's. A restart of a rig instance is a reload of the same page (same browser profile,
same IndexedDB); a file the rig test reads from the instance's data folder is read from the
page's file system (``Module.k2cFS``); a second rig instance is a second Chrome profile.

* ``QolInTheBrowser`` (tests/integration/test_qol.py ``QolOnTheRig``): the Mod page driven by its
  own controls, the coin and stamina numbers against the game, number sizes and placement, the
  zoom against the cameras, the live toggle, the settings kept across a restart. The pad of the
  touch-then-pad step is the page's stand-in (``k2c.webrun.GAMEPAD_STANDIN``), not the rig's.
* ``QolCoopHashesInTheBrowser`` (``QolCoopHashes``): two browser instances in one game through a
  local relay, options on at one side only; the paired state hashes match.
* ``CheatsInTheBrowser`` (tests/integration/test_cheats.py ``CheatsAlone``): the debug console
  alone, off and on, every command, the menu column, the mark in the save across a restart, SAVE +
  QUIT, an archive to another instance and back, a challenge run.
* ``ConsoleSwitchInTheBrowser`` and ``ConsoleSwitchOnlineInTheBrowser``
  (tests/integration/test_debug_console_setting.py): the switch on the Mod page alone, and online
  only the host has it; added here: a joined player's command is refused until the host allows
  the console, then it runs on the host (host-gated cheats, as ``CheatsOnline`` checks on the rig).

What does not carry over from the rig and why is said at each class. Runs through
``python -m k2c test web-extras`` (K2C_RUN_WEB=1); needs a build in ``dist/web``, and Go (or a
relay built before) for the two online classes.
"""
import gzip
import io
import json
import tempfile
import time
import unittest
from pathlib import Path

from k2c import saves, webrun
from tests.integration import test_cheats as rig_cheats
from tests.integration import test_debug_console_setting as rig_switch
from tests.integration import test_qol as rig_qol
from tests.integration import web_support as web

#: Unity's web player keeps PlayerPrefs in a file of this name in the persistent data folder.
PREFERENCE_FILE = "PlayerPrefs"
#: The Connect directly row (port/mod/K2C.Mod/Net/DirectSetting.cs), which a browser does not show.
DIRECT = "net.direct"


def save_file(instance) -> bytes:
    """The page's ``Release/global-v35``, as the rig tests read ``instance.save_file``."""
    folder = instance.data_path() + "/Release"
    files = instance.read_files(folder, depth=0)
    name = folder + "/" + saves.GLOBAL_NAME
    if name not in files:
        raise AssertionError(f"the page has no {name}: {sorted(files)}")
    return files[name]


def preference_store(instance) -> dict[str, bytes]:
    """The page's stored preferences: the file named ``PlayerPrefs`` under the data folder (or
    anywhere in ``/idbfs``); failing that, any stored file that is not a save and holds one of
    the mod's preference keys."""
    for folder in (instance.data_path(), "/idbfs"):
        files = instance.read_files(folder)
        named = {path: data for path, data in files.items() if path.rsplit("/", 1)[-1] == PREFERENCE_FILE}
        if named:
            return named
    return {path: data for path, data in instance.read_files("/idbfs").items()
            if b"K2C.Mod." in data and not saves.is_save_name(path.rsplit("/", 1)[-1])}


class PreferenceView:
    """A browser instance as the rig tests look at an instance: everything is the instance's,
    except ``root``, a local folder whose ``prefs.json`` is a copy of the page's preference store
    (the rig keeps its preferences in that file; the browser in Unity's own PlayerPrefs file). The
    rig tests only look for the mod's key names in it. While the page runs the copy is made
    afresh on every look; afterwards the last copy stays."""

    def __init__(self, instance, folder: Path):
        self._instance = instance
        self._folder = Path(folder)

    def __getattr__(self, name):
        return getattr(self._instance, name)

    def snapshot(self) -> Path:
        store = preference_store(self._instance)
        self._folder.mkdir(parents=True, exist_ok=True)
        target = self._folder / "prefs.json"
        target.unlink(missing_ok=True)
        if store:
            target.write_bytes(b"\n".join(store[path] for path in sorted(store)))
        return target

    @property
    def root(self) -> Path:
        if self._instance.running():
            self.snapshot()
        return self._folder


class _Restart:
    """``rig.launch(rig, name, fresh=False)`` for the one browser instance of a test: the same
    profile, the page loaded again (what a restart of a rig instance with its data folder is)."""

    def __init__(self, owner):
        self.owner = owner

    def launch(self, rig, name, *, automation=True, fresh=False, **_):
        instance = self.owner.instance
        instance.reload(timeout=120)
        instance.wait_state("running", timeout=web.LOAD_TIMEOUT)
        return instance


def _skip_unless_web(cls):
    """The rig classes are marked to skip unless their own switch is set; subclasses inherit that
    mark, so it is set here from the browser suites' switch instead."""
    cls.__unittest_skip__ = not web.RUN
    cls.__unittest_skip_why__ = web.SKIP_REASON
    return cls


def _relay(name: str):
    from k2c.relaydev import LocalRelay
    return LocalRelay.start(name=name, env={"K2C_RELAY_ALLOWED_ORIGINS": web.site().rstrip("/")})


@_skip_unless_web
class QolInTheBrowser(rig_qol.QolOnTheRig):
    """The rig's scenario and checks. Restart: the page is reloaded after ``quit`` (which in a page
    saves the preferences and syncs the storage, then closes the automation connection). The check
    that the live toggle is not stored reads the page's preference store (``PreferenceView``)."""

    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        cls.rig, cls.rig_module = None, _Restart(cls)
        cls.r = {}
        cls.tmp = tempfile.TemporaryDirectory()
        browser, cls.game = web.start("web-qol", init_scripts=(webrun.GAMEPAD_STANDIN,))
        cls.page = browser
        cls.instance = PreferenceView(browser, Path(cls.tmp.name) / "root")
        try:
            cls._scenario()
        except Exception as error:
            cls.r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.events = list(cls.game.events) if cls.game else []
            cls._stop()
            try:
                cls.instance.snapshot()     # the store as the page left it, for the check that runs afterwards
            except Exception as error:
                cls.r.setdefault("snapshot_error", str(error))
            browser.kill()

    def test_a_marker_tap_on_a_fresh_page_keeps_its_row(self):
        """A browser has no direct path, so the page has no Connect directly row (DirectSetting):
        freshly opened it fits all its rows and shows no marker to tap. Then every row must be in
        sight; when the page does scroll, the rig's checks hold."""
        opened = self.result("open")
        if opened["more_below"]:
            return super().test_a_marker_tap_on_a_fresh_page_keeps_its_row()
        visible = [row for row in opened["rows"] if row["visible"]]
        self.assertNotIn(DIRECT, [row["key"] for row in visible])
        self.assertLessEqual(len(visible), opened["capacity"], opened)
        self.assertTrue(all(row["shown"] for row in visible), f"a row is out of sight with no marker below: {opened}")
        self.assertTrue(opened["selected"], f"the freshly opened page has no row: {opened}")
        self.assertTrue(self.result("fresh_marker_fit")["clean"], self.result("fresh_marker_fit")["problems"])

    @classmethod
    def _pad(cls, action, **fields):
        """The page's stand-in pad in place of the rig's (in a browser the mod reads the pads from the
        page's Gamepad API). A connect waits until Rewired has the pad as a joystick."""
        page = cls.page
        if action == "connect":
            state = page.gamepad_connect(fields.get("name"))
            for _ in range(60):
                report = cls.game.request("pad_report", check=False)
                if any(joystick.get("connected") for joystick in report.get("joysticks", [])):
                    return {"ok": bool(state.get("connected")), "state": state}
                time.sleep(0.25)
            return {"ok": False, "error": "Rewired did not get the page's pad within 15 s", "report": report}
        if action == "set":
            return {"ok": True, "state": page.gamepad(buttons={str(index): 1 for index in fields.get("pressed", ())})}
        if action == "release":
            return {"ok": True, "state": page.gamepad_release()}
        if action == "disconnect":
            return {"ok": True, "state": page.evaluate("window.__k2cPad.disconnect()")}
        raise ValueError(f"no pad action {action!r}")

    @classmethod
    def _stop(cls):
        """The rig's stop without ending the browser: quit, wait for the connection to close."""
        if getattr(cls, "game", None) is not None:
            try:
                cls.game.quit()
            except Exception:
                pass
            cls.instance.wait(30)
            cls.game.close()
            cls.game = None

    @classmethod
    def tearDownClass(cls):
        if getattr(cls, "tmp", None) is not None:
            cls.tmp.cleanup()


@_skip_unless_web
class QolCoopHashesInTheBrowser(rig_qol.QolCoopHashes):
    """The rig's scenario and checks with two browser instances; the relay accepts the page's origin."""

    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites() or web.relay_missing()
        if missing:
            raise unittest.SkipTest(missing)
        cls.relay = _relay("web-qol")
        cls.r, cls.games, cls.instances = {}, {}, {}
        try:
            cls._scenario()
        except Exception as error:
            cls.r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.events = {name: list(game.events) for name, game in cls.games.items()}
            for game in cls.games.values():
                try:
                    game.quit()
                except Exception:
                    pass
            for instance in cls.instances.values():
                instance.wait(30)
            for game in cls.games.values():
                game.close()
            for instance in cls.instances.values():
                instance.kill()
            cls.relay.stop()

    @classmethod
    def _start(cls, name, player):
        instance, game = web.start(name, player)
        cls.instances[name] = instance
        cls.games[name] = game
        return game


@_skip_unless_web
class ConsoleSwitchInTheBrowser(rig_switch.SwitchAlone):
    """The rig's scenario and checks; the preference file it reads is the page's store (``PreferenceView``)."""

    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        cls.r = {}
        cls.tmp = tempfile.TemporaryDirectory()
        browser, cls.game = web.start("web-debug-console-setting")
        cls.instance = PreferenceView(browser, Path(cls.tmp.name) / "root")
        try:
            cls._scenario()
        except Exception as error:
            cls.r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.events = list(cls.game.events)
            try:
                cls.game.quit()
            except Exception:
                pass
            browser.wait(30)
            cls.game.close()
            browser.kill()
            cls.tmp.cleanup()


@_skip_unless_web
class ConsoleSwitchOnlineInTheBrowser(rig_switch.SwitchOnline):
    """The rig's scenario and checks with two browser instances through a local relay, then the
    host gate on a joined player's commands (what ``CheatsOnline`` checks on the rig, without its
    hostile raw-frame program and watcher)."""

    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites() or web.relay_missing()
        if missing:
            raise unittest.SkipTest(missing)
        cls.relay = _relay("web-debug-console")
        cls.pool = web.BrowserInstances()
        cls.r = {}
        try:
            cls._scenario()
        except Exception as error:
            cls.r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.pool.close()
            cls.relay.stop()

    @classmethod
    def _scenario(cls):
        super()._scenario()
        r = cls.r
        host, client = cls.pool.games["dcs-H"], cls.pool.games["dcs-C"]
        # The host's switch is off again here: a joined player's command is refused, nothing runs.
        rig_cheats._until(client, "allowed", False)
        r["c_off"] = rig_cheats._cheat(client, "coins 5", via="direct")
        r["h_after_off"] = host.request("cheats")
        # Allowed by the host: the joined player's command runs on the host, for the joined monarch.
        host.request("cheats", value=1)
        rig_cheats._until(client, "allowed", True)
        r["h_before"], r["c_before"] = host.request("cheats"), client.request("cheats")
        r["c_coins"] = rig_cheats._cheat(client, "coins 5", via="direct")
        time.sleep(2)
        r["h_after_coins"], r["c_after_coins"] = host.request("cheats"), client.request("cheats")
        host.request("cheats", value=0)
        r["games"] = {"H": host.state(), "C": client.state()}

    def test_a_joined_players_command_is_refused_while_the_host_does_not_allow_it(self):
        self.assertEqual(self.result("c_off")["status"], "refused", self.result("c_off"))
        host = self.result("h_after_off")
        self.assertEqual(host["executed"], 0)
        self.assertFalse(host["marked"])

    def test_once_allowed_a_joined_players_command_runs_on_the_host(self):
        coins = self.result("c_coins")
        self.assertEqual(coins["status"], "done", coins)
        before_h, after_h = self.result("h_before"), self.result("h_after_coins")
        before_c, after_c = self.result("c_before"), self.result("c_after_coins")
        self.assertEqual(after_h["p2_coins"], before_h["p2_coins"] + 5, "the joined monarch on the host")
        self.assertEqual(after_c["p2_coins"], before_c["p2_coins"] + 5, "the joined monarch on the joined side")
        self.assertEqual(after_h["p1_coins"], before_h["p1_coins"], "the host's own purse changed")
        self.assertTrue(after_h["marked"] and after_c["marked"])

    def test_no_exceptions(self):
        for name, state in self.result("games").items():
            self.assertEqual(state["exceptions_logged"], 0, name)


@_skip_unless_web
class CheatsInTheBrowser(rig_cheats.CheatsAlone):
    """The rig's checks on the same scenario with browser instances. Where the rig differs:

    * the rig kills the program after the save; here the page's storage is synced and the page is
      reloaded (a killed tab keeps what reached IndexedDB);
    * SAVE + QUIT ends the desktop program; in a page the game hands "quit" to the page, which
      stores and reloads: the automation connection ends the same way;
    * the archive goes from the first instance to a second browser profile, then from there through
      the PC tool and back into the second instance over its own save (the rig installs it into the
      first instance's folder, which a browser profile that has been closed no longer has);
    * the challenge's save is changed through an archive imported by the page, not on disk.
    """

    @classmethod
    def _launch(cls, name: str):
        instance, game = web.start(name)
        cls.instances.append(instance)
        return instance, game

    @classmethod
    def _save_copy(cls, instance, name: str) -> Path:
        path = cls.dir / name
        path.write_bytes(save_file(instance))
        return path

    @classmethod
    def setUpClass(cls):
        missing = web.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.instances = []
        cls.r = r = {}
        cheat, settle = rig_cheats._cheat, rig_cheats._settle
        try:
            cls.a, game = cls._launch("cheats-a")
            game.new_game()
            r["start"] = game.request("cheats")
            r["start_state"] = game.state()
            r["off_direct"] = cheat(game, "coins 5", via="direct")
            r["off_console"] = game.request("cheat_console", action="open", wait=5, timeout=40, check=False)
            r["off_help"] = cheat(game, "help", via="direct")
            r["off_after"] = game.request("cheats")
            game.request("cheat_console", action="close", check=False)
            r["page_menu"] = game.request("cheat_console", action="menu", timeout=60)
            r["page_before"] = game.request("cheat_console", action="dump")["dump"]
            r["offline_menu"] = game.request("offline_menu")
            game.request("cheats", value=1)
            time.sleep(1.5)
            r["page_on"] = game.request("cheat_console", action="dump")["dump"]
            game.request("cheats", value=0)
            time.sleep(1.5)
            r["page_after"] = game.request("cheat_console", action="dump")["dump"]
            game.request("cheat_console", action="close", check=False)
            r["allow"] = game.request("cheats", value=1)
            r["coins"] = cheat(game, "coins 5")
            r["dump"] = game.request("cheat_console", action="dump")
            r["back"] = game.request("cheat_console", action="back")
            r["gems"] = cheat(game, "gems 2")
            r["invulnerable"] = cheat(game, "invulnerable on")
            r["money"] = cheat(game, "infinite_money on")
            game.request("cheat_console", action="close")
            before_skip = game.state()
            r["skip"] = cheat(game, "skip dawn", via="direct", wait=180)
            r["skip_states"] = (before_skip, game.state())
            r["end_state"] = game.request("cheats")
            r["end_game"] = game.state()
            game.request("cheat_console", action="open")
            r["paused_skip"] = cheat(game, "skip dusk", via="direct", wait=1)
            r["paused_clock"] = game.state()
            mark = len(game.events)
            r["disallow"] = game.request("cheats", value=0)
            r["skip_stopped"] = game.wait_event("cheat", lambda e: e.get("command") == "skip dusk", timeout=15, since=mark)
            r["after_stop_clock"] = game.state()
            game.request("cheat_console", action="close", check=False)
            r["after_disallow"] = cheat(game, "coins 1", via="direct")
            r["reallow"] = game.request("cheats", value=1)
            r["invulnerable_again"] = cheat(game, "invulnerable on", via="direct")
            r["dawn_again"] = cheat(game, "skip dawn", via="direct", wait=180)
            r["saved"] = game.save()
            r["before_kill"] = game.request("cheats")
            r["exceptions_a"] = game.state()["exceptions_logged"]
            # The rig kills the program here. A page: its storage synced, then loaded again.
            cls.a.sync_storage()
            on_disk = cls._save_copy(cls.a, "a.global-v35")
            r["on_disk"] = rig_cheats._marked_on_disk(on_disk)
            r["hints_on_disk"] = rig_cheats._hints(on_disk)
            r["flags_on_disk"] = rig_cheats._monarch_flags(on_disk)
            game.close()
            cls.a.reload(timeout=120)
            game = web.back_after_reload(cls.a)
            r["restart_continue"] = game.request("continue_game", timeout=260)
            r["restart"] = settle(game, lambda s: s["saved_invulnerability_cleared"] > 0, 20)
            r["restart_menu"] = game.request("cheat_console", action="open", wait=5, timeout=40, check=False)
            game.request("cheats", value=1)
            cheat(game, "invulnerable on", via="direct")
            cheat(game, "infinite_money on", via="direct")
            r["before_quit"] = game.request("cheats")
            r["exceptions_a2"] = game.state()["exceptions_logged"]
            # SAVE + QUIT: the page stores and reloads; the connection ends as the program's would.
            mark = cls.a.page.event_mark()
            try:
                r["save_quit"] = game.request("cheat_console", action="save_quit", wait=150, timeout=200, check=False)
            except Exception as error:
                r["save_quit"] = {"closed": str(error)}
            r["save_quit_exit"] = cls.a.wait(90)
            game.close()
            game = web.back_after_reload(cls.a, mark)
            after_quit = cls._save_copy(cls.a, "a-quit.global-v35")
            r["flags_after_quit"] = rig_cheats._monarch_flags(after_quit)
            r["hints_after_quit"] = rig_cheats._hints(after_quit)
            r["quit_continue"] = game.request("continue_game", timeout=260)
            r["after_quit"] = settle(game, lambda s: not s["invulnerable_note"], 20)
            r["exceptions_a2b"] = game.state()["exceptions_logged"]

            # Export to another instance (the "phone": a second browser profile) ...
            archive, _ = cls.a.saves_export()
            _, files = saves.read_archive(io.BytesIO(archive))
            r["info"] = saves.inspect_file("global-v35", files["global-v35"])
            rig_cheats._stop(cls.a, game)
            cls.b, game = cls._launch("cheats-b")
            cls.b.saves_import(archive)
            game = cls.b.client(timeout=web.DIAL_TIMEOUT)
            r["b_continue"] = game.request("continue_game", timeout=260)
            r["b"] = game.request("cheats")
            game.request("skip_time", hours=2, timeout=60)
            r["b_saved"] = game.save()
            # ... and back through the PC tool, installed over the save that instance has now.
            archive, _ = cls.b.saves_export()
            _, files = saves.read_archive(io.BytesIO(archive))
            repacked = io.BytesIO()
            saves.write_archive(files, repacked, origin="android")
            cls.b.saves_import(repacked.getvalue())
            game = cls.b.client(timeout=web.DIAL_TIMEOUT)
            r["a3_continue"] = game.request("continue_game", timeout=260)
            r["a3"] = game.request("cheats")
            rig_cheats._stop(cls.b, game)
        except Exception as error:
            r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            for instance in cls.instances:
                instance.kill()
        try:
            cls._browser_challenge()
        except Exception as error:
            r["challenge_error"] = f"{type(error).__name__}: {error}"
        finally:
            for instance in cls.instances:
                instance.kill()
        try:
            # The rig's run through a lost crown, sailing and a loss reload; the save as the page
            # has stored it (its storage synced first).
            cls._keeps(lambda name: cls._launch(name), lambda instance: (instance.sync_storage(), save_file(instance))[1])
        except Exception as error:
            r["keeps_error"] = f"{type(error).__name__}: {error}"
        finally:
            for instance in cls.instances:
                instance.kill()

    @classmethod
    def _browser_challenge(cls):
        r = cls.r
        maker, game = cls._launch("cheats-c")
        game.new_game()
        known = [entry["id"] for entry in game.request("challenges")["challenges"] if entry["type"] != "None"]
        if not known:
            raise AssertionError("the game lists no challenges")
        game.save()
        data = json.loads(gzip.decompress(save_file(maker)))
        challenge = json.loads(json.dumps(data["campaigns"][data["_currentCampaign"]]))
        challenge["challengeId"] = known[0]
        data["challenges"] = [challenge]
        data["_currentChallenge"] = known[0]
        r["challenge_id"] = known[0]
        packed = io.BytesIO()
        saves.write_archive({"global-v35": gzip.compress(json.dumps(data).encode("utf-8"))}, packed, origin="pc")
        maker.saves_import(packed.getvalue())
        game = maker.client(timeout=web.DIAL_TIMEOUT)
        r["challenge_continue"] = game.request("continue_game", timeout=260)
        r["challenge_current"] = game.request("challenges")["current"]
        game.request("cheats", value=1)
        r["challenge_coins"] = rig_cheats._cheat(game, "coins 3", via="direct")
        r["challenge_saved"] = game.save()
        raw = save_file(maker)
        rig_cheats._stop(maker, game)
        r["challenge_info"] = saves.inspect_file("global-v35", raw)
        data = json.loads(gzip.decompress(raw))
        r["challenge_marked"] = saves.cheated_challenges(data)
        r["challenge_campaigns_marked"] = saves.cheated_campaigns(data)


if __name__ == "__main__":
    unittest.main()
