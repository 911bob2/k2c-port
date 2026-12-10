# SPDX-License-Identifier: AGPL-3.0-or-later
"""Save transfer through real game instances on the desktop rig.

One instance plays, saves and quits; its save folder is packed into a ``.k2csave`` archive the
way a PC save is; a second instance with an empty data folder gets the archive installed and
continues the campaign; its progress travels back the same way. The rig runs the PC build's
own code, so the first leg is the "PC save" case.

It boots the game several times (about two minutes), so it runs only through
`python -m k2c test saves` (which sets K2C_RUN_SAVES=1).
"""
import hashlib
import os
import shutil
import tempfile
import unittest
from pathlib import Path

from k2c import saves

RUN = os.environ.get("K2C_RUN_SAVES") == "1"
FIELDS = ("day", "night", "land", "biome", "coins")


def _prerequisites() -> str | None:
    from tests.integration.test_rig import _prerequisites as rig_prerequisites
    return rig_prerequisites()


def _play_and_save(game, hours: float) -> tuple[dict, dict]:
    """Advance the clock, then save. Returns the game state and the player as saved."""
    game.timescale(20)
    remaining = hours
    while remaining > 0:
        game.skip_time(min(2.0, remaining))
        remaining -= 2.0
    game.timescale(1)
    state, player = game.state(), game.request("player")
    saved = game.save()
    if not saved.get("written"):
        raise AssertionError(f"the game did not write its save: {saved}")
    return state, player


def _stop(instance, game) -> int | None:
    try:
        game.quit()
        return instance.wait(60)
    finally:
        game.close()
        instance.kill()


@unittest.skipUnless(RUN, "boots the game; run with `python -m k2c test saves`")
class SaveTravelsBetweenInstances(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = _prerequisites()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import rig
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.rig = rig.build_rig("macos")
        cls.instances = []

        def launch(name: str, fresh: bool):
            instance = rig.launch(cls.rig, name, automation=True, fresh=fresh)
            cls.instances.append(instance)
            return instance, instance.client(timeout=120)

        try:
            # 1. The "PC": new campaign, ride off so the position is not the default, day 2, save.
            cls.pc, game = launch("saves-pc", fresh=True)
            game.new_game()
            game.request("input", move=1.0, gallop=True, seconds=3)
            import time
            time.sleep(3.5)
            cls.pc_state, cls.pc_player = _play_and_save(game, 28)
            cls.pc_errors = game.state()["exceptions_logged"]
            _stop(cls.pc, game)
            cls.pc_file = cls.pc.save_file.read_bytes()
            cls.to_phone = cls.dir / "from-pc.k2csave"
            cls.to_phone_manifest = saves.pack(cls.pc.data_dir / "Release", cls.to_phone, origin="pc")

            # 2. The "phone": empty data folder, install the archive, continue, play on, save.
            phone_root = cls.rig.instances / "saves-phone"
            shutil.rmtree(phone_root, ignore_errors=True)
            cls.install_on_phone = saves.unpack(cls.to_phone, phone_root / "data" / "Release")
            cls.phone, game = launch("saves-phone", fresh=False)
            cls.phone_continue = game.request("continue_game", timeout=260)
            cls.phone_state, cls.phone_player = game.state(), game.request("player")
            cls.phone_later, cls.phone_later_player = _play_and_save(game, 24)
            cls.phone_errors = game.state()["exceptions_logged"]
            _stop(cls.phone, game)
            cls.to_pc = cls.dir / "from-phone.k2csave"
            saves.pack(cls.phone.data_dir / "Release", cls.to_pc, origin="android")

            # 3. Back on the "PC": install over the existing save (a backup is kept), continue.
            cls.install_on_pc = saves.unpack(cls.to_pc, cls.pc.data_dir / "Release")
            cls.pc_again, game = launch("saves-pc", fresh=False)
            cls.pc_continue = game.request("continue_game", timeout=260)
            cls.pc_again_state, cls.pc_again_player = game.state(), game.request("player")
            cls.pc_again_errors = game.state()["exceptions_logged"]
            _stop(cls.pc_again, game)
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        for instance in getattr(cls, "instances", []):
            instance.kill()
        if getattr(cls, "tmp", None) is not None:
            cls.tmp.cleanup()

    def same_progress(self, first: dict, second: dict):
        self.assertEqual({key: first[key] for key in FIELDS}, {key: second[key] for key in FIELDS})

    def test_the_first_instance_made_progress_worth_carrying(self):
        self.assertEqual(self.pc_state["game_state"], "Playing")
        self.assertGreaterEqual(self.pc_state["day"], 2)
        self.assertGreater(self.pc_player["x"], -44 + 5, "the monarch did not ride off")

    def test_the_archive_holds_the_save_file_unchanged(self):
        manifest, files = saves.read_archive(self.to_phone)
        self.assertEqual(manifest["origin"], "pc")
        self.assertEqual(list(files), ["global-v35"])
        self.assertEqual(files["global-v35"], self.pc_file)
        self.assertEqual(self.to_phone_manifest["files"][0]["sha256"], hashlib.sha256(self.pc_file).hexdigest())

    def test_the_second_instance_continues_where_the_first_stopped(self):
        self.assertIsNone(self.install_on_phone["backup"])
        self.assertEqual(self.phone_continue["game_state"], "Playing")
        self.same_progress(self.pc_state, self.phone_state)
        self.assertAlmostEqual(self.phone_player["x"], self.pc_player["x"], delta=0.05)
        self.assertEqual(self.phone_player["has_crown"], self.pc_player["has_crown"])

    def test_progress_made_on_the_second_instance_travels_back(self):
        self.assertGreater(self.phone_later["day"], self.pc_state["day"])
        self.assertEqual(self.pc_continue["game_state"], "Playing")
        self.same_progress(self.phone_later, self.pc_again_state)
        self.assertAlmostEqual(self.pc_again_player["x"], self.phone_later_player["x"], delta=0.05)

    def test_installing_over_a_save_keeps_it_as_a_backup(self):
        backup = Path(self.install_on_pc["backup"])
        self.assertEqual(backup, self.pc.data_dir / "Release.backup")
        self.assertEqual((backup / "global-v35").read_bytes(), self.pc_file)

    def test_no_exceptions_on_either_side(self):
        self.assertEqual((self.pc_errors, self.phone_errors, self.pc_again_errors), (0, 0, 0))


if __name__ == "__main__":
    unittest.main()
