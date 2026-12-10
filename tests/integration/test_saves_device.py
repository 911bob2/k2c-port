# SPDX-License-Identifier: AGPL-3.0-or-later
"""Save export and import through the app on a connected device.

The device's own saves are exported first and put back at the end. In between: a campaign is
played and saved on the device, exported through the app, the app's data is wiped, the archive
is imported through the app and the campaign continues where it was; then a save made by the
PC build's code (a desktop rig instance) is imported and continued on the device.

Runs only through `python -m k2c test saves` (K2C_RUN_SAVES=1) and skips without a device that
has the port installed. ``K2C_DEVICE`` picks the device when several are connected.
"""
import gzip
import json
import os
import tempfile
import time
import unittest
from pathlib import Path

from k2c import saves

RUN = os.environ.get("K2C_RUN_SAVES") == "1"
FIELDS = ("day", "land", "biome", "coins")


def _device():
    from k2c.androidsdk import ToolError
    from k2c.device import PORT_PACKAGE, Device
    try:
        device = Device.pick()
    except ToolError as error:
        raise unittest.SkipTest(str(error).splitlines()[0])
    if device.installed(PORT_PACKAGE) is None:
        raise unittest.SkipTest(f"{PORT_PACKAGE} is not installed on {device.serial}")
    return device


def _progress(state: dict) -> dict:
    return {key: state[key] for key in FIELDS}


@unittest.skipUnless(RUN, "drives a device; run with `python -m k2c test saves`")
class SavesThroughTheApp(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from k2c.devicetest import Game
        cls.device = _device()
        cls.package = "org.k2c.port"
        cls.tmp = tempfile.TemporaryDirectory()
        cls.dir = Path(cls.tmp.name)
        cls.game = Game(cls.device, cls.package)
        cls.game.enable()
        cls.kept = cls.dir / "kept.k2csave"
        cls.had_saves = True
        try:
            saves.export_from_device(cls.device, cls.kept, cls.package)
        except saves.SaveError as error:
            if "no saves yet" not in str(error):
                cls.game.disable()
                raise
            cls.had_saves = False
        try:
            cls._run()
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def _play(cls, client, hours: float) -> tuple[dict, dict]:
        client.timescale(20)
        for _ in range(int(hours // 2)):
            client.skip_time(2)
        client.timescale(1)
        client.request("input", move=-1.0, seconds=2)
        time.sleep(2.5)
        saved = client.save()
        assert saved.get("written"), saved
        return client.state(), client.request("player")

    @classmethod
    def _run(cls):
        device, game, package = cls.device, cls.game, cls.package
        # A campaign made and saved on the device.
        game.kill()
        device.shell(f"pm clear {package}")
        client = game.start()
        client.new_game()
        cls.played, cls.played_monarch = cls._play(client, 28)
        game.kill()

        # Export through the app; wipe; the wiped app has no campaign.
        cls.archive = cls.dir / "from-device.k2csave"
        cls.exported = saves.export_from_device(device, cls.archive, package)
        device.shell(f"pm clear {package}")
        game.enable()
        client = game.start()
        deadline = time.monotonic() + 120
        cls.wiped = client.state()
        while cls.wiped["program_state"] != "ShowingSplash" and time.monotonic() < deadline:
            time.sleep(1)
            cls.wiped = client.state()
        from k2c.automation import AutomationError
        try:
            client.request("continue_game", timeout=120)
            cls.wiped_continue_error = None
        except AutomationError as error:
            cls.wiped_continue_error = str(error)

        # Import through the app while the game is running: the app stops it first.
        cls.pid_before_import = device.pid(package)
        cls.imported = saves.import_to_device(device, cls.archive, package)
        time.sleep(2)
        cls.pid_after_import = device.pid(package)
        client = game.start()
        cls.continued = client.request("continue_game", timeout=300)
        cls.restored, cls.restored_monarch = client.state(), client.request("player")
        cls.exceptions = cls.restored["exceptions_logged"]
        game.kill()

        # A save made by the PC build's code, imported over the device's.
        cls.pc_state = cls.pc_archive = cls.pc_on_device = None
        try:
            from tests.integration.test_rig import _prerequisites
            missing = _prerequisites()
        except Exception as error:  # the rig's prerequisites are optional here
            missing = str(error)
        cls.pc_skipped = missing
        if not missing:
            from k2c import rig
            instance = rig.launch(rig.build_rig("macos"), "saves-for-device", automation=True)
            pc = instance.client(timeout=120)
            try:
                pc.new_game()
                pc.timescale(20)
                for _ in range(26):
                    pc.skip_time(2)
                pc.timescale(1)
                assert pc.save().get("written")
                cls.pc_state = pc.state()
                pc.quit()
                instance.wait(60)
            finally:
                pc.close()
                instance.kill()
            cls.pc_archive = cls.dir / "from-pc.k2csave"
            saves.pack(instance.data_dir / "Release", cls.pc_archive, origin="pc")
            cls.pc_import = saves.import_to_device(device, cls.pc_archive, package)
            client = game.start()
            client.request("continue_game", timeout=300)
            cls.pc_on_device = client.state()
            game.kill()

    @classmethod
    def tearDownClass(cls):
        game = getattr(cls, "game", None)
        if game is not None:
            game.kill()
            if getattr(cls, "had_saves", False):
                saves.import_to_device(cls.device, cls.kept, cls.package)
            else:
                cls.device.shell(f"pm clear {cls.package}")
            game.disable()
        if getattr(cls, "tmp", None) is not None:
            cls.tmp.cleanup()

    def test_the_export_is_a_valid_archive_written_by_the_app(self):
        manifest, files = saves.read_archive(self.archive)
        self.assertEqual(manifest["origin"], "android")
        self.assertIn("global-v35", files)
        data = json.loads(gzip.decompress(files["global-v35"]))
        self.assertGreaterEqual(len(data["campaigns"]), 1)
        self.assertEqual(self.exported["device"]["files"], sorted(files))

    def test_the_wiped_app_has_no_campaign(self):
        self.assertIsNotNone(self.wiped_continue_error)
        self.assertIn("no campaign", self.wiped_continue_error)

    def test_importing_stops_the_running_game(self):
        self.assertIsNotNone(self.pid_before_import)
        self.assertNotEqual(self.pid_after_import, self.pid_before_import)

    def test_the_imported_campaign_continues_where_it_was(self):
        self.assertEqual(self.continued["game_state"], "Playing")
        self.assertEqual(_progress(self.played), _progress(self.restored))
        self.assertAlmostEqual(self.restored_monarch["x"], self.played_monarch["x"], delta=0.1)
        self.assertEqual(self.exceptions, 0)

    def test_a_pc_save_continues_on_the_device(self):
        if self.pc_skipped:
            self.skipTest(f"no desktop rig for the PC leg: {self.pc_skipped}")
        self.assertEqual(self.pc_on_device["game_state"], "Playing")
        self.assertEqual(_progress(self.pc_state), _progress(self.pc_on_device))
        self.assertEqual(self.pc_on_device["platform"], "Android")
        self.assertIsNotNone(self.pc_import.get("backup"), "the device's own save was not kept as a backup")


if __name__ == "__main__":
    unittest.main()
