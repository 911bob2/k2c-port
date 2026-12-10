# SPDX-License-Identifier: AGPL-3.0-or-later
"""The clean-checkout proof's own parts: which build it runs in the clone, and what it keeps of it."""
import json
import tempfile
import unittest
from pathlib import Path

from k2c import cleanbuild
from k2c.androidsdk import ToolError


class CommandTest(unittest.TestCase):
    def test_the_command_is_the_one_a_user_types(self):
        self.assertEqual(cleanbuild.build_command("android", "arm64-v8a", None), (["build"], "python -m k2c build"))
        self.assertEqual(cleanbuild.build_command("android", "x86_64", "wss://relay.example"),
                         (["build", "--abi", "x86_64", "--relay", "wss://relay.example"],
                          "python -m k2c build --abi x86_64 --relay wss://relay.example"))
        self.assertEqual(cleanbuild.build_command("web", "arm64-v8a", None),
                         (["build", "--target", "web"], "python -m k2c build --target web"))
        self.assertEqual(cleanbuild.build_command("web", "x86_64", "ws://127.0.0.1:1")[1],
                         "python -m k2c build --target web --relay ws://127.0.0.1:1", "a browser build has no ABI")


class WebBuildKeptTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.clone, self.root = Path(self._tmp.name) / "clone", Path(self._tmp.name) / "root"

    def built(self, wasm: bytes = b"new") -> None:
        out = self.clone / "dist" / "web"
        (out / "code").mkdir(parents=True)
        (out / "code" / "k2c.wasm").write_bytes(wasm)
        (out / "k2c-build.json").write_text("{}", encoding="utf-8")
        (self.clone / "dist" / "web.json").write_text(json.dumps({"out": str(out), "opt": "O2"}), encoding="utf-8")

    def test_the_folder_moves_into_this_checkout_in_place_of_an_older_one(self):
        self.built()
        old = self.root / "dist" / "web"
        (old / "audio").mkdir(parents=True)
        (old / "audio" / "left-over.ogg").write_bytes(b"old")
        report = cleanbuild.keep_web_build(self.clone, self.root, keep=False)
        self.assertEqual(Path(report["out"]), old)
        self.assertEqual((old / "code" / "k2c.wasm").read_bytes(), b"new")
        self.assertFalse((old / "audio").exists(), "nothing of the older build is left")
        self.assertFalse((self.clone / "dist" / "web").exists())
        written = json.loads((self.root / "dist" / "web.json").read_text(encoding="utf-8"))
        self.assertEqual(written, {"out": str(old), "opt": "O2"})

    def test_a_kept_clone_keeps_its_build(self):
        self.built()
        report = cleanbuild.keep_web_build(self.clone, self.root, keep=True)
        self.assertEqual(Path(report["out"]), self.clone / "dist" / "web")
        self.assertTrue((self.clone / "dist" / "web" / "k2c-build.json").is_file())
        self.assertFalse((self.root / "dist").exists())

    def test_a_build_that_left_nothing_is_an_error(self):
        (self.clone / "dist").mkdir(parents=True)
        with self.assertRaises(ToolError):
            cleanbuild.keep_web_build(self.clone, self.root, keep=False)


if __name__ == "__main__":
    unittest.main()
