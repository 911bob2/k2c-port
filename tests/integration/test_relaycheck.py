# SPDX-License-Identifier: AGPL-3.0-or-later
"""``python -m k2c relaycheck`` against the real relay, built from source (``k2c.relaydev``) and
started on a loopback port with a web root, open and then closed with a key. Every step that can
run without TLS and a proxy must pass. Skips without Go (and without a relay built before)."""
from __future__ import annotations

import json
import shutil
import tempfile
import unittest
from pathlib import Path

from k2c import relaycheck, relaydev

KEY = "integration-key-0123456789abcdef"


def quiet(*args, **kwargs) -> None:
    pass


@unittest.skipIf(shutil.which("go") is None and not relaydev.BINARY.is_file(),
                 "Go toolchain not installed (needed to build the relay in services/relay/)")
class RelayCheckLive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="k2c-relaycheck-")
        self.addCleanup(tmp.cleanup)
        self.web = Path(tmp.name)
        (self.web / "index.html").write_text("<!doctype html><title>K2C</title><p>K2C relay</p>\n", encoding="utf-8")
        (self.web / "release.json").write_text('{"version":"0.0.0-test"}\n', encoding="utf-8")

    def check(self, url: str) -> dict:
        return relaycheck.RelayCheck(url, say=quiet, timeout=5, idle_seconds=2).run()

    def test_open_relay(self):
        with relaydev.LocalRelay.start(env={"K2C_RELAY_WEB_ROOT": str(self.web)}, name="relaycheck") as relay:
            result = self.check(f"ws://127.0.0.1:{relay.port}")
        by_name = {step["name"]: step for step in result["steps"]}
        self.assertTrue(result["ok"], relaycheck.render(result))
        self.assertTrue(result["open"])
        self.assertEqual({name for name, step in by_name.items() if step["status"] != relaycheck.OK},
                         {"tls", "http-to-https", "stun"}, relaycheck.render(result))
        self.assertEqual(result["frames_received"], 80)

    def test_closed_relay(self):
        env = {"K2C_RELAY_WEB_ROOT": str(self.web), "K2C_RELAY_KEY": KEY}
        with relaydev.LocalRelay.start(env=env, name="relaycheck-closed") as relay:
            without = self.check(f"ws://127.0.0.1:{relay.port}")
            wrong = self.check(f"ws://wrong-key@127.0.0.1:{relay.port}")
            right = self.check(f"ws://{KEY}@127.0.0.1:{relay.port}")
            log = relay.read_log()
        self.assertFalse(without["open"])
        self.assertFalse(without["ok"])
        self.assertEqual({s["name"]: s["status"] for s in without["steps"]}["relay"], relaycheck.INFO)
        wrong_relay = {s["name"]: s for s in wrong["steps"]}["relay"]
        self.assertEqual(wrong_relay["status"], relaycheck.FAIL)
        self.assertIn("key_required", wrong_relay["detail"])
        self.assertTrue(right["ok"], relaycheck.render(right))
        self.assertNotIn(KEY, json.dumps(right) + log)


if __name__ == "__main__":
    unittest.main()
