# SPDX-License-Identifier: AGPL-3.0-or-later
"""The cheat console on the desktop rig (docs/port/debug-console.md).

Alone (one instance, then a second one for the archive's other end):

- with cheats off every command is refused and the pause menu has no console button; refused
  commands and help leave the campaign unmarked;
- allowed, the console (pause menu -> CHEATS -> field -> run) adds coins; that first command marks
  the campaign; the open console holds the menu's "back" and gives it back; the other commands
  work; past the dawn save the switch and lasting cheats stay;
- switching cheats off stops a waiting skip, closes the console, moves the selection, ends the
  lasting cheats but not the mark; the mark survives saving and a restart (the switch does not),
  invulnerability saved by the game does not come back, SAVE + QUIT (the program ends) brings back
  neither the switch nor the lasting cheats, and
  the mark travels in a ``.k2csave`` archive to another instance and back; ``saves info`` names it;
- a challenge run is marked as a challenge;
- the same campaign through the game's own ends of a reign or a land (``cheat_test_end``): a loss
  that reloads a save made before the first command, a lost crown, sailing to the next land and
  back keep the switch, the lasting commands and the mark, which never drops on the way.

Online (a local relay, host H, client C, watcher W):

- raw frames from the hostile program: no answer without a place, refused while off, the rate
  limit, broken cheat frames as framing errors, a watcher refused and sent home;
- C's and W's commands are refused while H does not allow cheats, and C's console has no button;
- once H allows them, C's commands run on H (coins, invulnerability that holds against a blow on
  either side, skips through dusk and midnight), H's own command reaches C, W can do nothing, the
  host's campaign is marked, everyone sees the mark, and the paired state hashes keep matching;
- the host sails to another land (W has left: a land change ends watching): its switch and mark
  stay, and C follows and gets no notice for it.

Boots several game instances; runs only with K2C_RUN_CHEATS=1:
``K2C_RUN_CHEATS=1 python -m unittest -v tests.integration.test_cheats``.
"""
from __future__ import annotations

import gzip
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from pathlib import Path

from k2c import saves
from tests.integration import mp_support as mp

RUN = os.environ.get("K2C_RUN_CHEATS") == "1"
SKIP_REASON = "boots several game instances; run with K2C_RUN_CHEATS=1"


def _prerequisites() -> str | None:
    from tests.integration.test_rig import _prerequisites as rig_prerequisites
    return rig_prerequisites()


def _marked_on_disk(save_file: Path) -> list[int]:
    data = json.loads(gzip.decompress(save_file.read_bytes()))
    return saves.cheated_campaigns(data)


def _stop(instance, game) -> None:
    try:
        game.quit()
        instance.wait(60)
    finally:
        game.close()
        instance.kill()


def _cheat(game, text: str, *, via: str = "console", wait: float = 60.0) -> dict:
    return game.request("cheat", text=text, what=via, wait=wait, timeout=wait + 60)


def _settle(game, done, seconds: float) -> dict:
    """``cheats`` once ``done`` holds for it, or after ``seconds`` as it is then."""
    deadline = time.monotonic() + seconds
    while True:
        state = game.request("cheats")
        if done(state) or time.monotonic() > deadline:
            return state
        time.sleep(0.5)


#: What ``_through`` keeps of each ``cheats`` reply it sees on the way.
_SEEN = ("program_state", "game_state", "allowed", "infinite_money", "marked", "mark_drops", "land", "reign")


def _through(game, what: str, value: int | None = None, timeout: float = 300.0) -> dict:
    """``cheat_test_end``: the game's own end of a reign or a land (``lose``, ``loss_reload``,
    ``sail`` to land ``value``), then on through its screens as a player would go (the loss
    screens moved on with the tap's signal, the monarch screen confirmed by ``continue_game``)
    until the game plays again. The hook's reply, every ``cheats`` state seen until the game had
    left its land, and the state once it plays again."""
    params = {"what": what} if value is None else {"what": what, "value": value}
    started = game.request("cheat_test_end", **params)
    seen = []
    deadline = time.monotonic() + timeout
    while True:
        state = game.request("cheats", timeout=60)
        seen.append({key: state.get(key) for key in _SEEN})
        if state["program_state"] != "RunningGame":
            break
        if state["game_state"] in ("Loss", "LossReload", "SailingAway"):
            game.request("cheat_test_end", what="advance", check=False)
        if time.monotonic() > deadline:
            raise AssertionError(f"the game did not leave its land after {what}: {seen[-1]}")
        time.sleep(0.5)
    back = game.request("continue_game", timeout=timeout)
    return {"started": started, "seen": seen, "back": back, "after": game.request("cheats")}


def _cheated(raw: bytes) -> list[int]:
    """The marked campaigns of a ``global-v35`` file's bytes."""
    return saves.cheated_campaigns(json.loads(gzip.decompress(raw)))


def _monarch_flags(save_file: Path) -> list[bool]:
    """The damage flag of each saved monarch (``Damageable`` data of the player objects)."""
    data = json.loads(gzip.decompress(save_file.read_bytes()))
    flags = []

    def walk(node):
        if isinstance(node, dict):
            if str(node.get("prefabPath", "")).endswith("Characters/Player"):
                for component in node.get("componentData2") or []:
                    if component.get("name") == "Damageable":
                        flags.append(bool(json.loads(component["data"]).get("invulnerable")))
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)
    walk(data)
    return flags


def _hints(save_file: Path) -> list:
    data = json.loads(gzip.decompress(save_file.read_bytes()))
    return data["campaigns"][data["_currentCampaign"]].get(saves.CHEAT_MARK_MEMBER) or []


@unittest.skipUnless(RUN, SKIP_REASON)
class CheatsAlone(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = _prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import rig
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.rig = mp.rig()
        cls.instances = []
        cls.r = {}

        def launch(name: str, fresh: bool):
            instance = rig.launch(cls.rig, name, automation=True, fresh=fresh)
            cls.instances.append(instance)
            return instance, instance.client(timeout=150)

        r = cls.r
        try:
            cls.a, game = launch("cheats-a", fresh=True)
            game.new_game()
            r["start"] = game.request("cheats")
            r["start_state"] = game.state()
            # Off: the runner refuses, the menu has no button, help still answers.
            r["off_direct"] = _cheat(game, "coins 5", via="direct")
            r["off_console"] = game.request("cheat_console", action="open", wait=5, timeout=40, check=False)
            r["off_help"] = _cheat(game, "help", via="direct")
            r["off_after"] = game.request("cheats")
            game.request("cheat_console", action="close", check=False)
            # The pause menu's main page as the game lays it out, with the button (switched on
            # while the menu shows), and once it is gone again.
            r["page_menu"] = game.request("cheat_console", action="menu", timeout=60)
            r["page_before"] = game.request("cheat_console", action="dump")["dump"]
            r["offline_menu"] = game.request("offline_menu")  # the same open menu: no cloud-save login
            game.request("cheats", value=1)
            time.sleep(1.5)
            r["page_on"] = game.request("cheat_console", action="dump")["dump"]
            game.request("cheats", value=0)
            time.sleep(1.5)
            r["page_after"] = game.request("cheat_console", action="dump")["dump"]
            game.request("cheat_console", action="close", check=False)
            # Allowed: through the console as a player.
            r["allow"] = game.request("cheats", value=1)
            r["coins"] = _cheat(game, "coins 5")
            r["dump"] = game.request("cheat_console", action="dump")
            # The console's own close (Escape, CLOSE): the menu stays and gets its "back" again.
            r["back"] = game.request("cheat_console", action="back")
            r["gems"] = _cheat(game, "gems 2")
            r["invulnerable"] = _cheat(game, "invulnerable on")
            r["money"] = _cheat(game, "infinite_money on")
            game.request("cheat_console", action="close")
            before_skip = game.state()
            r["skip"] = _cheat(game, "skip dawn", via="direct", wait=180)
            r["skip_states"] = (before_skip, game.state())
            # Past the dawn and its autosave the switch and the lasting cheats are still on.
            r["end_state"] = game.request("cheats")
            r["end_game"] = game.state()
            # Off again while a skip waits (the menu is open, the game paused) with the console
            # open: the skip stops, the console closes, the selection leaves the hidden button.
            game.request("cheat_console", action="open")
            r["paused_skip"] = _cheat(game, "skip dusk", via="direct", wait=1)
            r["paused_clock"] = game.state()
            mark = len(game.events)
            r["disallow"] = game.request("cheats", value=0)
            r["skip_stopped"] = game.wait_event("cheat", lambda e: e.get("command") == "skip dusk", timeout=15, since=mark)
            r["after_stop_clock"] = game.state()
            game.request("cheat_console", action="close", check=False)
            r["after_disallow"] = _cheat(game, "coins 1", via="direct")
            # Invulnerable while the game saves, then the game is killed: what comes back is the save.
            r["reallow"] = game.request("cheats", value=1)
            r["invulnerable_again"] = _cheat(game, "invulnerable on", via="direct")
            r["dawn_again"] = _cheat(game, "skip dawn", via="direct", wait=180)
            r["saved"] = game.save()
            r["before_kill"] = game.request("cheats")
            r["exceptions_a"] = game.state()["exceptions_logged"]
            game.close()
            cls.a.kill()
            r["on_disk"] = _marked_on_disk(cls.a.save_file)
            r["hints_on_disk"] = _hints(cls.a.save_file)
            r["flags_on_disk"] = _monarch_flags(cls.a.save_file)

            # A restart: the mark is back, the switch is not, and neither is invulnerability.
            cls.a2, game = launch("cheats-a", fresh=False)
            r["restart_continue"] = game.request("continue_game", timeout=260)
            r["restart"] = _settle(game, lambda s: s["saved_invulnerability_cleared"] > 0, 20)
            r["restart_menu"] = game.request("cheat_console", action="open", wait=5, timeout=40, check=False)
            # The menu's own "save and quit" with cheats on (on the desktop build it ends the
            # program; the title screen is only reached at start): the campaign comes back with
            # neither the switch nor the lasting cheats.
            game.request("cheats", value=1)
            _cheat(game, "invulnerable on", via="direct")
            _cheat(game, "infinite_money on", via="direct")
            r["before_quit"] = game.request("cheats")
            r["exceptions_a2"] = game.state()["exceptions_logged"]
            try:
                r["save_quit"] = game.request("cheat_console", action="save_quit", wait=150, timeout=200, check=False)
            except Exception as error:  # the program ends before it answers
                r["save_quit"] = {"closed": str(error)}
            r["save_quit_exit"] = cls.a2.wait(90)
            game.close()
            r["flags_after_quit"] = _monarch_flags(cls.a.save_file)
            r["hints_after_quit"] = _hints(cls.a.save_file)
            cls.a2b, game = launch("cheats-a", fresh=False)
            r["quit_continue"] = game.request("continue_game", timeout=260)
            r["after_quit"] = _settle(game, lambda s: not s["invulnerable_note"], 20)
            r["exceptions_a2b"] = game.state()["exceptions_logged"]
            _stop(cls.a2b, game)

            # Export to another instance (the "phone") ...
            archive = cls.dir / "marked.k2csave"
            saves.pack(cls.a.data_dir / "Release", archive, origin="pc")
            r["info"] = saves.inspect_file("global-v35", saves.read_archive(archive)[1]["global-v35"])
            root = cls.rig.instances / "cheats-b"
            shutil.rmtree(root, ignore_errors=True)
            saves.unpack(archive, root / "data" / "Release")
            cls.b, game = launch("cheats-b", fresh=False)
            r["b_continue"] = game.request("continue_game", timeout=260)
            r["b"] = game.request("cheats")
            game.request("skip_time", hours=2, timeout=60)
            r["b_saved"] = game.save()
            _stop(cls.b, game)
            # ... and back, over a save of the first instance.
            back = cls.dir / "back.k2csave"
            saves.pack(cls.b.data_dir / "Release", back, origin="android")
            saves.unpack(back, cls.a.data_dir / "Release")
            cls.a3, game = launch("cheats-a", fresh=False)
            r["a3_continue"] = game.request("continue_game", timeout=260)
            r["a3"] = game.request("cheats")
            _stop(cls.a3, game)
        except Exception as error:
            r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            for instance in cls.instances:
                instance.kill()
        try:
            cls._challenge(launch)
        except Exception as error:
            r["challenge_error"] = f"{type(error).__name__}: {error}"
        finally:
            for instance in cls.instances:
                instance.kill()
        try:
            cls._keeps(lambda name: launch(name, fresh=True), lambda instance: instance.save_file.read_bytes())
        except Exception as error:
            r["keeps_error"] = f"{type(error).__name__}: {error}"
        finally:
            for instance in cls.instances:
                instance.kill()

    # The same campaign through the game's own ends of a reign or a land: the switch, the lasting
    # commands and the mark stay, and the mark never drops on the way (docs/port/debug-console.md,
    # "The switch"). ``launch(name)`` gives a fresh (instance, client); ``disk(instance)`` the bytes
    # of its global-v35 as stored now. A browser class passes its own two.
    @classmethod
    def _keeps(cls, launch, disk):
        r = cls.r
        instance, game = launch("cheats-d")
        game.new_game()
        game.save()
        r["keep_clean_on_disk"] = _cheated(disk(instance))
        r["keep_allow"] = game.request("cheats", value=1)
        r["keep_coins"] = _cheat(game, "coins 5", via="direct")
        r["keep_money"] = _cheat(game, "infinite_money on", via="direct")
        r["keep_before"] = game.request("cheats")
        # A loss that reloads the last save (the game's own after a Greed Queen fight): that save
        # was made before the first command, so the copy that comes back has no mark of its own.
        r["keep_reload"] = _through(game, "loss_reload")
        # The crown lost: a new reign of the same campaign; the game saves on the way.
        r["keep_lose"] = _through(game, "lose")
        r["keep_lose_on_disk"] = _cheated(disk(instance))
        # Sailing to the next land and back to the first.
        r["keep_sail"] = _through(game, "sail", 1)
        r["keep_sail_back"] = _through(game, "sail", 0)
        game.save()
        r["keep_on_disk"] = _cheated(disk(instance))
        r["keep_exceptions"] = game.state()["exceptions_logged"]
        _stop(instance, game)

    # A challenge run: the save says one of the game's challenges is being played, its campaign a
    # copy of an ordinary unmarked one (as test_saves_rig does). A command marks the challenge's
    # campaign, not the ordinary one, and `saves info` lists it.
    @classmethod
    def _challenge(cls, launch):
        r = cls.r
        maker, game = launch("cheats-c", fresh=True)
        game.new_game()
        known = [entry["id"] for entry in game.request("challenges")["challenges"] if entry["type"] != "None"]
        if not known:
            raise AssertionError("the game lists no challenges")
        game.save()
        _stop(maker, game)
        data = json.loads(gzip.decompress(maker.save_file.read_bytes()))
        challenge = json.loads(json.dumps(data["campaigns"][data["_currentCampaign"]]))
        challenge["challengeId"] = known[0]
        data["challenges"] = [challenge]
        data["_currentChallenge"] = known[0]
        maker.save_file.write_bytes(gzip.compress(json.dumps(data).encode("utf-8")))
        r["challenge_id"] = known[0]
        runner, game = launch("cheats-c", fresh=False)
        r["challenge_continue"] = game.request("continue_game", timeout=260)
        r["challenge_current"] = game.request("challenges")["current"]
        game.request("cheats", value=1)
        r["challenge_coins"] = _cheat(game, "coins 3", via="direct")
        r["challenge_saved"] = game.save()
        _stop(runner, game)
        raw = runner.save_file.read_bytes()
        r["challenge_info"] = saves.inspect_file("global-v35", raw)
        data = json.loads(gzip.decompress(raw))
        r["challenge_marked"] = saves.cheated_challenges(data)
        r["challenge_campaigns_marked"] = saves.cheated_campaigns(data)

    @classmethod
    def tearDownClass(cls):
        for instance in getattr(cls, "instances", []):
            instance.kill()
        if getattr(cls, "tmp", None) is not None:
            cls.tmp.cleanup()

    def result(self, key):
        if key not in self.r:
            self.fail(f"scenario did not reach '{key}': "
                      f"{self.r.get('scenario_error') or self.r.get('challenge_error') or self.r.get('keeps_error')}")
        return self.r[key]

    def _kept(self, key: str) -> dict:
        """The state after one of ``_keeps``'s ends: the campaign still has its switch, its lasting
        command and its mark, and the mark was never dropped on the way."""
        before, passage = self.result("keep_before"), self.result(key)
        after = passage["after"]
        self.assertTrue(passage["back"].get("game_state"), passage["back"])
        self.assertTrue(after["allowed"], (key, "the debug console's switch went off", after))
        self.assertTrue(after["infinite_money"], (key, "a lasting command ended", after))
        self.assertTrue(after["marked"], (key, "the mark is gone", after))
        self.assertEqual([s for s in passage["seen"] if not (s["allowed"] and s["marked"])], [], key)
        self.assertEqual(after["mark_drops"], before["mark_drops"], (key, "the mark dropped while the land loaded"))
        return after

    def test_a_loss_that_reloads_the_last_save_keeps_the_switch_and_the_mark(self):
        self.assertEqual(self.result("keep_clean_on_disk"), [], "the save reloaded must predate the first command")
        self.assertEqual(self.result("keep_coins")["status"], "done", self.result("keep_coins"))
        after = self._kept("keep_reload")
        self.assertEqual(after["reign"], self.result("keep_before")["reign"], "a reload is not a new reign")

    def test_a_lost_crown_keeps_the_switch_and_the_mark(self):
        after = self._kept("keep_lose")
        self.assertEqual(after["reign"], self.result("keep_before")["reign"] + 1, "the crown was not lost")
        self.assertNotEqual(self.result("keep_lose_on_disk"), [], "the game's save after the loss has no mark")

    def test_sailing_there_and_back_keeps_the_switch_and_the_mark(self):
        self.assertEqual(self._kept("keep_sail")["land"], 1)
        self.assertEqual(self._kept("keep_sail_back")["land"], 0)
        self.assertNotEqual(self.result("keep_on_disk"), [])
        self.assertEqual(self.result("keep_exceptions"), 0)

    def test_cheats_start_off_and_unmarked(self):
        start = self.result("start")
        self.assertFalse(start["allowed"])
        self.assertTrue(start["can_set"])
        self.assertFalse(start["marked"])

    def test_with_cheats_off_commands_are_refused_and_do_not_mark(self):
        self.assertEqual(self.result("off_direct")["status"], "refused")
        self.assertFalse(self.result("off_console")["ok"], "the console opened with cheats off")
        self.assertIn("no debug console button", self.result("off_console")["error"])
        self.assertEqual(self.result("off_help")["status"], "info")
        self.assertTrue(self.result("off_help")["result"].startswith("Debug console commands"), self.result("off_help")["result"])
        after = self.result("off_after")
        self.assertFalse(after["marked"])
        self.assertEqual(after["executed"], 0)
        self.assertEqual(after["p1_coins"], self.result("start")["p1_coins"])

    def test_the_first_command_through_the_console_adds_coins_and_marks(self):
        coins = self.result("coins")
        self.assertEqual(coins["status"], "done", coins)
        self.assertEqual(coins["p1_coins"], self.result("start")["p1_coins"] + 5)
        self.assertTrue(coins["marked"])
        self.assertEqual(coins["executed"], 1)
        self.assertTrue(coins["console_open"])
        self.assertTrue(coins["mark_label"], "no CHEATED label in the pause menu")
        self.assertIn("> coins 5", coins["console_lines"])

    def test_the_console_sits_in_the_pause_menu(self):
        dump = self.result("dump")["dump"]
        button = [line for line in dump if line.startswith("button: K2C Cheats Button [shown]")]
        self.assertTrue(button, dump)
        self.assertIn('text="DEBUG CONSOLE"', button[0])
        # The label fits its button without shrinking (it is the menu's own button and type).
        want = int(button[0].split(" label_w=")[1].split()[0])
        have = int(button[0].split(" box_w=")[1].split()[0])
        self.assertLessEqual(want, have, button[0])
        self.assertNotIn(" bestfit", button[0])
        print("BUTTON " + button[0] + " SIBLINGS " + " | ".join(line for line in dump if line.startswith("  sibling")))
        self.assertTrue(any(line.startswith("field: K2C Console Field [shown]") for line in dump), dump)

    def test_the_console_sheet_fits_and_links_its_controls(self):
        from k2c.touch import console_dump_rows
        rows = {row["label"]: row for row in console_dump_rows(self.result("dump")["dump"])}
        # a fixed text size: the output shows the newest lines that fit, never shrinks them
        self.assertFalse(rows["output"].get("bestfit"), rows["output"])
        for label in ("run", "close"):
            row = rows[label]
            self.assertEqual(row.get("fits"), "yes", row)
            self.assertLessEqual(abs(row.get("label_offset_y", 99)), 1, f"{label}: the label is off its button's middle")
            self.assertEqual(row.get("nav"), "Explicit", row)
        self.assertEqual(rows["field"].get("nav"), "Explicit", rows["field"])
        if rows["mark"]["shown"]:  # the campaign is marked by now ("coins 5")
            self.assertEqual(rows["mark"].get("fits"), "yes", rows["mark"])
        for label in ("output", "field", "run", "close", "mark"):
            self.assertEqual(rows[label].get("missing", ""), "", f"{label}: letters the font lacks")

    def test_the_open_pause_menu_offers_no_cloud_save_login(self):
        # Not the console's, but its menu is open here (port/mod/plan.d/offline-menu.json, every platform).
        state = self.result("offline_menu")
        self.assertTrue(state["menu_shown"], state)
        for key in ("cloud_saves_enabled", "cloud_panel_shown", "login_shown", "promo_popup_shown", "user_panel_shown",
                    "restore_purchases_shown", "google_play_shown"):
            self.assertFalse(state[key], key)
        self.assertEqual(state["dlc_prompt_seen"], 2)

    def test_the_menu_column_makes_room_and_goes_back(self):
        from k2c.touch import console_button_problems, console_dump_column, console_dump_rows
        before, on, after = (self.result(key) for key in ("page_before", "page_on", "page_after"))
        width, height = console_dump_column(on)["screen_size"]
        problems = console_button_problems(console_dump_rows(on), width, height, before=console_dump_rows(before),
                                           after=console_dump_rows(after))
        self.assertEqual(problems, [], "\n".join(on))
        self.assertEqual(console_dump_column(on)["shifted"], "yes")
        self.assertEqual(console_dump_column(after)["shifted"], "no")
        self.assertEqual(console_dump_column(after)["pivot_y"], console_dump_column(before)["pivot_y"])

    def test_the_open_console_holds_the_menus_back_and_gives_it_back(self):
        open_ = self.result("dump")
        self.assertTrue(open_["holding_menu"])
        self.assertFalse(open_["menu_interactable"], "the menu would close on Escape while typing")
        back = self.result("back")
        self.assertFalse(back["console_open"])
        self.assertTrue(back["menu_shown"], "closing the console closed the menu")
        self.assertFalse(back["holding_menu"])
        self.assertTrue(back["menu_interactable"], "the menu did not get its back again")
        self.assertEqual(back["selected"], "K2C Cheats Button")

    def test_the_other_commands_work(self):
        self.assertEqual(self.result("gems")["status"], "done", self.result("gems"))
        self.assertEqual(self.result("gems")["p1_gems"], self.result("start")["p1_gems"] + 2)
        self.assertTrue(self.result("invulnerable")["p1_invulnerable"])
        self.assertTrue(self.result("money")["wallet_infinite_money"])
        skip = self.result("skip")
        self.assertEqual(skip["status"], "done", skip)
        before, after = self.result("skip_states")
        self.assertFalse(after["night"])
        self.assertGreater(after["day"], before["day"])

    def test_the_switch_and_lasting_cheats_survive_the_dawn_save(self):
        end = self.result("end_state")
        self.assertTrue(end["allowed"])
        self.assertTrue(end["invulnerable"] and end["p1_invulnerable"])
        self.assertTrue(end["infinite_money"] and end["wallet_infinite_money"])

    def test_cheats_off_stops_a_waiting_skip_and_closes_the_console(self):
        waiting = self.result("paused_skip")
        self.assertEqual(waiting["status"], "pending", waiting)
        self.assertTrue(waiting["skipping"])
        self.assertTrue(waiting["console_open"])
        off = self.result("disallow")
        self.assertFalse(off["skipping"], "the skip went on after cheats were switched off")
        self.assertFalse(off["console_open"], "the console stayed open")
        self.assertFalse(off["console_button"])
        self.assertTrue(off["selected"] and off["selected"] != "K2C Cheats Button", off["selected"])
        stopped = self.result("skip_stopped")
        self.assertEqual(stopped["status"], "failed", stopped)
        self.assertIn("switched off", stopped["text"])
        self.assertEqual(self.result("after_stop_clock")["day"], self.result("paused_clock")["day"])
        self.assertEqual(self.result("after_stop_clock")["night"], self.result("paused_clock")["night"])

    def test_cheats_off_ends_lasting_cheats_but_not_the_mark(self):
        off = self.result("disallow")
        self.assertFalse(off["allowed"])
        self.assertFalse(off["infinite_money"] or off["wallet_infinite_money"])
        self.assertFalse(off["invulnerable"] or off["p1_invulnerable"])
        self.assertTrue(off["marked"])
        self.assertEqual(self.result("after_disallow")["status"], "refused")

    def test_the_mark_is_saved_and_survives_a_restart(self):
        self.assertTrue(self.result("saved").get("written"), self.result("saved"))
        self.assertTrue(self.result("on_disk"), "the save file holds no mark")
        restart = self.result("restart")
        self.assertTrue(restart["marked"])
        self.assertFalse(restart["allowed"], "the switch was remembered across a restart")
        self.assertFalse(self.result("restart_menu")["ok"])

    def test_invulnerability_saved_by_the_game_does_not_come_back(self):
        self.assertTrue(self.result("before_kill")["invulnerable_note"])
        self.assertIn("k2c.invulnerable", self.result("hints_on_disk"))
        self.assertTrue(self.result("flags_on_disk") and all(self.result("flags_on_disk")),
                        ("the game did not save the flag", self.result("flags_on_disk")))
        restart = self.result("restart")
        self.assertFalse(restart["p1_invulnerable"] or restart["p2_invulnerable"], "the monarchs came back invulnerable")
        self.assertFalse(restart["invulnerable_note"])

    def test_save_and_quit_with_cheats_on_brings_back_none(self):
        self.assertTrue(self.result("before_quit")["allowed"] and self.result("before_quit")["p1_invulnerable"])
        self.assertIsNotNone(self.result("save_quit_exit"), ("the program did not end", self.result("save_quit")))
        self.assertTrue(all(self.result("flags_after_quit")), self.result("flags_after_quit"))
        self.assertIn("k2c.invulnerable", self.result("hints_after_quit"))
        after = self.result("after_quit")
        self.assertFalse(after["allowed"] or after["invulnerable"] or after["infinite_money"])
        self.assertFalse(after["wallet_infinite_money"])
        self.assertFalse(after["p1_invulnerable"] or after["p2_invulnerable"])
        self.assertFalse(after["invulnerable_note"])
        self.assertTrue(after["marked"])

    def test_the_mark_travels_in_an_archive_both_ways(self):
        self.assertTrue(self.result("info")["cheated_campaigns"])
        self.assertEqual(self.result("b_continue")["game_state"], "Playing")
        self.assertTrue(self.result("b")["marked"])
        self.assertTrue(self.result("b_saved").get("written"))
        self.assertEqual(self.result("a3_continue")["game_state"], "Playing")
        self.assertTrue(self.result("a3")["marked"])

    def test_a_challenge_run_is_marked(self):
        self.assertEqual(self.result("challenge_current"), self.result("challenge_id"))
        self.assertEqual(self.result("challenge_coins")["status"], "done", self.result("challenge_coins"))
        self.assertEqual(self.result("challenge_marked"), [self.result("challenge_id")])
        self.assertEqual(self.result("challenge_campaigns_marked"), [], "the ordinary campaign was marked")
        self.assertEqual(self.result("challenge_info")["cheated_challenges"], [self.result("challenge_id")])

    def test_no_exceptions(self):
        self.assertNotIn("scenario_error", self.r, self.r.get("scenario_error"))
        self.assertEqual((self.result("exceptions_a"), self.result("exceptions_a2"), self.result("exceptions_a2b")), (0, 0, 0))


def _until(game, key, value, timeout=60):
    return mp.wait_until(lambda: (lambda s: s if s.get(key) == value else None)(game.request("cheats")), timeout,
                         what=f"{key} == {value}")


@unittest.skipUnless(RUN, SKIP_REASON)
class CheatsOnline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = mp.prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c.relaydev import LocalRelay
        from tests.integration.test_multiplayer import _Instances
        cls.relay = LocalRelay.start(name="cheats")
        cls.pool = _Instances()
        cls.r = {}
        try:
            cls._scenario()
        except Exception as error:
            cls.r["scenario_error"] = f"{type(error).__name__}: {error}"
        finally:
            cls.events = {name: list(game.events) for name, game in cls.pool.games.items()}
            cls.pool.close()
            cls.relay.stop()

    @classmethod
    def _scenario(cls):
        r = cls.r
        url = cls.relay.url
        H = cls.pool.start("cheats-H", "Hosty")
        C = cls.pool.start("cheats-C", "Cleo")
        W = cls.pool.start("cheats-W", "Walt")
        for game in (H, C, W):
            game.new_game()
        for game in (C, W):
            game.save()
        code = H.host(url)["code"]
        net = H.net_state()["net"]

        # Raw frames from the hostile program first (tests/unit/net, "cheat-player" and "cheat-watcher").
        from tests.integration.test_multiplayer_hostile import _Hostile
        from tests.unit.test_net_framing import build_net_tests
        dll = build_net_tests()

        def settled():
            s = H.net_state()
            return s if s["state"] == "Hosting" and s["watchers"] == 0 and s["peers"] == 0 else None

        player = _Hostile(dll, url, code, net, "cheat-player")
        player.wait_line("STEP off", 90)
        H.request("cheats", value=1)
        r["hostile_player"] = player.result()
        mp.wait_until(settled, 60, what="host alone")
        r["hostile_watcher"] = _Hostile(dll, url, code, net, "cheat-watcher").result()
        H.request("cheats", value=0)
        mp.wait_until(settled, 60, what="host alone")
        r["h_after_hostile"] = H.request("cheats")

        C.join(url, code)
        mp.wait_until(lambda: H.net_state()["state"] == "Connected", 60, what="host connected")
        r["watch"] = mp.watch(W, url, code)
        mp.wait_until(lambda: H.net_state()["watcher_phase"] == "Live", 300, what="watcher live")
        time.sleep(5)  # past the joiners' settling time: a notice would have been given by now
        r["c_join_clean"] = C.request("cheats")
        r["w_join_clean"] = W.request("cheats")

        # Off: refused on the joiners' side; the host runs nothing.
        r["c_start"] = _until(C, "host_knows_cheats", True)
        r["c_off"] = _cheat(C, "coins 5", via="direct")
        r["c_off_console"] = C.request("cheat_console", action="open", wait=5, timeout=40, check=False)
        C.request("cheat_console", action="close", check=False)
        r["w_off"] = _cheat(W, "invulnerable on", via="direct")
        r["h_after_off"] = H.request("cheats")

        # Allowed by the host.
        r["h_allow"] = H.request("cheats", value=1)
        r["c_allowed"] = _until(C, "allowed", True)
        r["w_allowed"] = _until(W, "allowed", True)
        r["w_console"] = W.request("cheat_console", action="open", wait=5, timeout=40, check=False)
        W.request("cheat_console", action="close", check=False)
        r["c_set"] = C.request("cheats", value=1, check=False)  # a client cannot turn the switch
        r["c_on_notice"] = _settle(C, lambda s: s["notice_why"] == "on", 15)
        r["w_on_notice"] = _settle(W, lambda s: s["notice_why"] == "on", 15)
        r["h_on_notice"] = _settle(H, lambda s: s["notice_why"] == "host_on", 15)
        r["h_before"] = H.request("cheats")
        r["c_before"] = C.request("cheats")
        H.hash_stream(0.5)
        r["c_coins"] = _cheat(C, "coins 5")
        C.request("cheat_console", action="close")
        time.sleep(2)
        r["h_after_coins"] = H.request("cheats")
        r["c_after_coins"] = C.request("cheats")
        r["c_marked_notice"] = _settle(C, lambda s: s["notice_why"] == "marked", 15)
        r["w_marked_notice"] = _settle(W, lambda s: s["notice_why"] == "marked", 15)

        # A blow on the client's monarch where damage is decided (the host): first without the
        # cheat (it costs coins, so the blow is real), then with it (nothing changes).
        r["hit_plain"] = H.request("cheat_test_hit", value=2, check=False)
        time.sleep(2)
        r["h_after_plain_hit"] = H.request("cheats")
        r["c_invulnerable"] = _cheat(C, "invulnerable on", via="direct")
        r["c_inv_state"] = _settle(C, lambda s: s["p1_invulnerable"] and s["p2_invulnerable"], 10)
        r["h_inv_state"] = H.request("cheats")
        r["hit_guarded"] = H.request("cheat_test_hit", value=2, check=False)
        time.sleep(2)
        r["h_after_guarded_hit"] = H.request("cheats")
        r["c_after_guarded_hit"] = C.request("cheats")

        # The clock: to dusk, then on through midnight to dawn, both asked by the client.
        before_skip = H.state()
        r["c_skip"] = _cheat(C, "skip dusk", via="direct", wait=180)
        # The client's clock follows the host's time updates a moment later.
        r["skip_states"] = (before_skip, H.state(),
                            mp.wait_until(lambda: (lambda s: s if s["night"] else None)(C.state()), 30, what="client night"))
        r["c_dawn"] = _cheat(C, "skip dawn", via="direct", wait=180)
        host_dawn = H.state()
        r["dawn_states"] = (before_skip, host_dawn, mp.wait_until(
            lambda: (lambda s: s if not s["night"] and s["day"] == host_dawn["day"] else None)(C.state()), 30,
            what="client dawn"))

        # The host's own command online, and the watcher's (refused: only the monarchs cheat).
        r["h_coins_before"] = H.request("cheats")
        r["h_coins"] = _cheat(H, "coins 3", via="direct")
        r["c_sees_h_coins"] = _settle(C, lambda s: s["p1_coins"] == r["h_coins"]["p1_coins"], 15)
        r["w_coins"] = _cheat(W, "coins 1", via="direct")
        r["w_invulnerable"] = _cheat(W, "invulnerable off", via="direct")
        r["c_money"] = _cheat(C, "infinite_money on", via="direct")
        time.sleep(2)
        r["h_end"] = H.request("cheats")
        r["c_end"] = _until(C, "infinite_money", True)
        r["w_end"] = _until(W, "marked", True)

        # Hashes after everything: the paired samples agree.
        last = max([e["seq"] for e in H.events if e.get("event") == "hash" and e.get("role") == "host"], default=0)
        mp.wait_until(lambda: len([p for p in mp.pair_samples(H.events, C.events) if p[0]["seq"] > last]) >= 8,
                      90, what="hash pairs after the cheats")
        pairs = mp.pair_samples(H.events, C.events)
        r["pairs_total"] = len(pairs)
        r["pairs_after_dawn"] = len([h for h, _ in pairs if h.get("day", 0) >= host_dawn["day"]])
        r["mismatches"] = [(h["seq"], mp.differing(h, c)) for h, c in pairs if h["hash"] != c["hash"]]
        r["h_marked_notices"] = H.request("cheats")

        # Off and on again within the popup's five seconds: two notices, and the game's popup shows
        # the second once the first has gone (its own queue), neither covers the other.
        H.request("cheats", value=0)
        time.sleep(1.5)
        H.request("cheats", value=1)
        r["c_two_handed_over"] = _settle(C, lambda s: s["notice_why"] == "on", 15)
        r["c_two_second_shown"] = _settle(C, lambda s: "CONSOLE SWITCHED ON" in (s["notice_popup_text"] or ""), 20)

        # Switched off mid-session, then everyone joins the marked campaign again.
        H.request("cheats", value=0)
        r["c_off_notice"] = _settle(C, lambda s: s["notice_why"] == "off", 15)
        r["w_off_notice"] = _settle(W, lambda s: s["notice_why"] == "off", 15)
        last = max([e["seq"] for e in H.events if e.get("event") == "hash" and e.get("role") == "host"], default=0)
        mp.wait_until(lambda: len([p for p in mp.pair_samples(H.events, C.events) if p[0]["seq"] > last]) >= 4,
                      90, what="hash pairs after switching off")
        H.hash_stream(0)
        pairs = mp.pair_samples(H.events, C.events)
        r["pairs_total"] = len(pairs)
        r["mismatches"] = [(h["seq"], mp.differing(h, c)) for h, c in pairs if h["hash"] != c["hash"]]
        r["games"] = {name: game.state() for name, game in (("H", H), ("C", C), ("W", W))}
        counts = (C.request("cheats")["notice_count"], W.request("cheats")["notice_count"])
        W.leave()
        C.leave()
        mp.wait_until(lambda: (lambda s: s if s["state"] == "Hosting" and s["watchers"] == 0 else None)(H.net_state()),
                      90, what="host alone again")
        r["rejoin_counts"] = counts
        # The player joins the marked campaign with the console on: one notice that says both ...
        H.request("cheats", value=1)
        C.join(url, code)
        mp.wait_until(lambda: H.net_state()["state"] == "Connected", 120, what="host connected again")
        r["c_rejoin_notice"] = _settle(C, lambda s: s["notice_count"] > counts[0], 20)
        time.sleep(2)
        r["c_rejoin_later"] = C.request("cheats")
        # ... the watcher with it off: the mark alone.
        H.request("cheats", value=0)
        _settle(C, lambda s: s["notice_why"] == "off", 15)
        mp.watch(W, url, code)
        mp.wait_until(lambda: H.net_state()["watcher_phase"] == "Live", 300, what="watcher live again")
        r["w_rejoin_notice"] = _settle(W, lambda s: s["notice_count"] > counts[1], 20)
        r["games_after_rejoin"] = {name: game.state() for name, game in (("H", H), ("C", C), ("W", W))}

        # The host sails to another land: the same campaign, so its switch and mark stay and the
        # player is told nothing new (before, the host's word dropped both while the land loaded:
        # CONSOLE SWITCHED OFF, then a second MARKED AS CHEATED). The watcher leaves first: a land
        # change ends watching (docs/port/multiplayer.md), it would be sent home on the way.
        W.leave()
        mp.wait_until(lambda: (lambda s: s if s["watchers"] == 0 else None)(H.net_state()), 90, what="the watcher gone")
        H.request("cheats", value=1)
        _settle(C, lambda s: s["notice_why"] == "on", 15)
        time.sleep(7)  # the popup's five seconds: nothing of the switch is still on its way
        r["land_before"] = {"C": C.request("cheats")}

        # The player follows the host to the new land (the game's HostChangedLand, then the host's
        # world again): its game leaves the state it plays in and comes back to it (a joiner's
        # game runs inside the director's JoiningGame, so `game_running` is never set there).
        # Watched from before the sail on its own connection, as the host's own passage takes
        # about as long.
        def follows(seconds):
            playing = C.state()["game_state"]
            left, deadline = None, time.monotonic() + seconds
            while time.monotonic() < deadline:
                state = C.state()
                if state["game_state"] != playing:
                    left = left or state
                elif left is not None:
                    r["land_joiner"] = {"left": left, "back": state}
                    return
                time.sleep(0.5)
            r["land_joiner"] = {"timeout": f"no new land within {seconds} s", "left": left}

        follower = threading.Thread(target=follows, args=(300,), daemon=True)
        follower.start()
        r["land_sail"] = _through(H, "sail", 1)
        follower.join(330)
        time.sleep(7)  # a notice given on the way would have been counted by now
        r["land_after"] = {"H": H.request("cheats"), "C": C.request("cheats")}
        r["games_after_land"] = {name: game.state() for name, game in (("H", H), ("C", C))}

    def result(self, key):
        if key not in self.r:
            self.fail(f"scenario did not reach '{key}': {self.r.get('scenario_error')}")
        return self.r[key]

    def test_raw_cheat_frames_from_a_player(self):
        result = self.result("hostile_player")
        self.assertTrue(result.startswith("RESULT ok"), result)

    def test_raw_cheat_frames_from_a_watcher(self):
        result = self.result("hostile_watcher")
        self.assertTrue(result.startswith("RESULT ok"), result)

    def test_hostile_frames_ran_and_marked_nothing(self):
        h = self.result("h_after_hostile")
        self.assertEqual(h["executed"], 0)
        self.assertFalse(h["marked"])
        self.assertFalse(h["allowed"])

    def test_joiners_learn_the_policy_from_the_host(self):
        start = self.result("c_start")
        self.assertTrue(start["follows_host"])
        self.assertFalse(start["allowed"])
        self.assertFalse(start["can_set"])

    def test_commands_are_refused_while_the_host_does_not_allow_cheats(self):
        self.assertEqual(self.result("c_off")["status"], "refused")
        self.assertFalse(self.result("c_off_console")["ok"])
        self.assertEqual(self.result("w_off")["status"], "refused")
        h = self.result("h_after_off")
        self.assertEqual(h["executed"], 0)
        self.assertFalse(h["marked"])
        self.assertFalse(h["p1_invulnerable"])

    def test_only_the_host_turns_the_switch(self):
        self.assertFalse(self.result("c_set")["ok"])

    def test_a_clients_command_runs_on_the_host(self):
        coins = self.result("c_coins")
        self.assertEqual(coins["status"], "done", coins)
        before_h, after_h = self.result("h_before"), self.result("h_after_coins")
        before_c, after_c = self.result("c_before"), self.result("c_after_coins")
        self.assertEqual(after_h["p2_coins"], before_h["p2_coins"] + 5, "the client's monarch on the host")
        self.assertEqual(after_c["p2_coins"], before_c["p2_coins"] + 5, "the client's monarch on the client")
        self.assertEqual(after_h["p1_coins"], before_h["p1_coins"], "the host's own purse changed")
        self.assertEqual(after_h["executed"], 1)
        self.assertTrue(after_h["marked"], "the host's campaign is not marked")
        self.assertTrue(after_c["marked"], "the client does not show the host's mark")

    def test_invulnerability_reaches_the_client_and_holds_against_a_blow(self):
        self.assertTrue(self.result("hit_plain")["ok"], self.result("hit_plain"))
        self.assertLess(self.result("h_after_plain_hit")["p2_coins"], self.result("h_after_coins")["p2_coins"],
                        "the unguarded blow did nothing, so the guarded one proves nothing")
        self.assertEqual(self.result("c_invulnerable")["status"], "done", self.result("c_invulnerable"))
        c, h = self.result("c_inv_state"), self.result("h_inv_state")
        self.assertTrue(c["p1_invulnerable"] and c["p2_invulnerable"], "the client's monarchs are not invulnerable there")
        self.assertTrue(h["p1_invulnerable"] and h["p2_invulnerable"])
        self.assertTrue(h["invulnerable_note"], "the host's campaign does not note the cheat")
        self.assertTrue(self.result("hit_guarded")["ok"], self.result("hit_guarded"))
        self.assertEqual(self.result("h_after_guarded_hit")["p2_coins"], h["p2_coins"])
        self.assertEqual(self.result("c_after_guarded_hit")["p2_coins"], c["p2_coins"])

    def test_the_clock_jumps_on_both_sides(self):
        self.assertEqual(self.result("c_skip")["status"], "done", self.result("c_skip"))
        _, host, client = self.result("skip_states")
        self.assertTrue(host["night"])
        self.assertTrue(client["night"])

    def test_a_clients_skip_through_midnight(self):
        self.assertEqual(self.result("c_dawn")["status"], "done", self.result("c_dawn"))
        before, host, client = self.result("dawn_states")
        self.assertGreater(host["day"], before["day"])
        self.assertEqual(client["day"], host["day"])
        self.assertFalse(host["night"] or client["night"])
        self.assertGreater(self.result("pairs_after_dawn"), 0, "no hash pairs after the dawn")

    def test_the_hosts_own_command_online(self):
        coins = self.result("h_coins")
        self.assertEqual(coins["status"], "done", coins)
        self.assertEqual(coins["p1_coins"], self.result("h_coins_before")["p1_coins"] + 3)
        self.assertEqual(self.result("c_sees_h_coins")["p1_coins"], coins["p1_coins"])

    def test_a_watcher_cannot_cheat(self):
        self.assertTrue(self.result("w_allowed")["is_watcher"])
        self.assertFalse(self.result("w_allowed")["can_use"])
        self.assertFalse(self.result("w_console")["ok"])
        self.assertIn("watcher", self.result("w_console")["error"])
        for key in ("w_coins", "w_invulnerable"):
            self.assertEqual(self.result(key)["status"], "refused", self.result(key))
            self.assertTrue(self.result(key)["result"].startswith("Only the monarchs"), self.result(key))
        h = self.result("h_end")
        self.assertTrue(h["invulnerable"] and h["p1_invulnerable"] and h["p2_invulnerable"],
                        "a watcher's 'invulnerable off' reached the host")

    def test_lasting_cheats_reach_every_side(self):
        self.assertTrue(self.result("c_money")["status"] == "done")
        self.assertTrue(self.result("h_end")["wallet_infinite_money"])
        self.assertTrue(self.result("c_end")["wallet_infinite_money"])
        self.assertTrue(self.result("w_end")["marked"])
        self.assertTrue(self.result("w_end")["wallet_infinite_money"])

    def test_no_notice_for_a_clean_campaign_with_the_console_off(self):
        for key in ("c_join_clean", "w_join_clean"):
            self.assertEqual(self.result(key)["notice_count"], 0, self.result(key)["notice_text"])
            self.assertNotIn("CHEATED", self.result(key)["net_status"])

    def test_joiners_are_told_when_the_console_goes_on(self):
        c, w = self.result("c_on_notice"), self.result("w_on_notice")
        self.assertEqual(c["notice_why"], "on", c["notice_text"])
        self.assertIn("YOU CAN USE IT FROM THE PAUSE MENU", c["notice_text"])
        self.assertEqual(w["notice_why"], "on", w["notice_text"])
        self.assertNotIn("YOU CAN USE IT", w["notice_text"], "a watcher cannot use it")
        self.assertTrue(c["notice_popup"], "the game's notification popup was not available")
        self.assertIn("DEBUG CONSOLE ON", c["net_status"])
        h = self.result("h_on_notice")
        self.assertEqual(h["notice_why"], "host_on", h["notice_text"])
        self.assertIn("CAN USE IT TOO", h["notice_text"])

    def test_joiners_are_told_when_the_campaign_becomes_marked(self):
        for key in ("c_marked_notice", "w_marked_notice"):
            self.assertEqual(self.result(key)["notice_why"], "marked", self.result(key)["notice_text"])
            # "CAMPAIGN MARKED AS CHEATED", or "MARKED AS CHEATED, DEBUG CONSOLE ON" while it is on
            self.assertIn("MARKED AS CHEATED", self.result(key)["net_status"])
        self.assertNotEqual(self.result("h_marked_notices")["notice_why"], "marked", "the host was warned of its own mark")

    def test_joiners_are_told_when_the_console_goes_off(self):
        for key in ("c_off_notice", "w_off_notice"):
            self.assertEqual(self.result(key)["notice_why"], "off", self.result(key)["notice_text"])
            self.assertIn("CONSOLE SWITCHED OFF", self.result(key)["notice_text"])

    def test_joining_a_marked_campaign_with_the_console_on_gives_one_notice(self):
        state, counts = self.result("c_rejoin_notice"), self.result("rejoin_counts")
        self.assertEqual(state["notice_why"], "join_marked_on", state["notice_text"])
        self.assertEqual(state["notice_text"], "MARKED AS CHEATED\nTHE DEBUG CONSOLE IS ON.")
        self.assertEqual(self.result("c_rejoin_later")["notice_count"], counts[0] + 1, "more than one notice at join")
        self.assertTrue(state["mark_label"] or state["marked"])

    def test_two_notices_close_together_are_both_shown(self):
        handed = self.result("c_two_handed_over")
        self.assertEqual(handed["notice_why"], "on", handed["notice_text"])
        # the first ("off") still in the popup, the second waiting in the game's own queue
        self.assertIn("CONSOLE SWITCHED OFF", handed["notice_popup_text"], handed)
        self.assertGreaterEqual(handed["notice_popup_queued"], 1, handed)
        second = self.result("c_two_second_shown")
        self.assertIn("CONSOLE SWITCHED ON", second["notice_popup_text"], second)

    def test_joining_a_marked_campaign_tells_the_joiner(self):
        state = self.result("w_rejoin_notice")
        self.assertEqual(state["notice_why"], "join_marked", state["notice_text"])
        self.assertEqual(state["notice_text"], "MARKED AS CHEATED\nTHE DEBUG CONSOLE WAS USED HERE.")
        self.assertTrue(state["mark_label"] or state["marked"])
        for name, state in self.result("games_after_rejoin").items():
            self.assertEqual(state["exceptions_logged"], 0, name)

    def test_a_land_change_on_the_host_keeps_its_switch_and_mark_and_tells_the_player_nothing(self):
        sail, before, after = self.result("land_sail"), self.result("land_before"), self.result("land_after")
        host = after["H"]
        self.assertEqual(host["land"], 1)
        self.assertTrue(host["allowed"] and host["marked"], host)
        self.assertEqual(host["mark_drops"], sail["seen"][0]["mark_drops"], "the host's mark dropped while the land loaded")
        joiner = self.result("land_joiner")
        self.assertIn("back", joiner, ("the player did not follow the host to the new land", joiner))
        player = after["C"]
        self.assertTrue(player["allowed"] and player["marked"], player)
        self.assertEqual(player["notice_count"], before["C"]["notice_count"],
                         ("a notice on the land change", player["notice_text"], player["notice_why"]))
        for name, state in self.result("games_after_land").items():
            self.assertEqual(state["exceptions_logged"], 0, name)

    def test_hashes_keep_matching(self):
        self.assertGreaterEqual(self.result("pairs_total"), 8)
        self.assertEqual(self.result("mismatches"), [])

    def test_no_exceptions(self):
        self.assertNotIn("scenario_error", self.r, self.r.get("scenario_error"))
        for name, events in self.events.items():
            self.assertFalse(mp.exceptions(events), f"{name}: {mp.exceptions(events)[:3]}")
        for name, state in self.result("games").items():
            self.assertEqual(state["exceptions_logged"], 0, name)

if __name__ == "__main__":
    unittest.main()
