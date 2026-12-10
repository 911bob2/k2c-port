# SPDX-License-Identifier: AGPL-3.0-or-later
"""Whether the APK carries the direct path's library (k2c/build.py ``_rtc_library``): by default
it does, built first when it is missing, so one command gives the whole product on a fresh
checkout; left out, with a line saying so, only where it cannot be built or fails its checks
(the game then plays over the relay only). ``--with-rtc`` requires it; ``--no-rtc`` leaves it
out and fetches nothing."""
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k2c import build, rtc
from k2c.androidsdk import ToolError


class RtcInBuild(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.library = Path(self.tmp.name) / "libk2c_rtc.so"
        self.library.write_bytes(b"\x7fELF" + b"\0" * 60)

    def tearDown(self):
        self.tmp.cleanup()

    def patched(self, built: bool, checks: bool = True, buildable: bool = True):
        def check(target):
            if not checks:
                raise ToolError("does not export k2c_rtc_abi")
            return {}

        def ensure(target, say=print):
            self.ensured.append(target)
            if not buildable:
                raise ToolError("CMake is needed (it is not installed or not on PATH)")
            return self.library
        return [mock.patch.object(rtc, "built_library", return_value=self.library if built else None),
                mock.patch.object(rtc, "check_target", side_effect=check),
                mock.patch.object(rtc, "notices", return_value=b"notices"),
                mock.patch.object(rtc, "ensure_library", side_effect=ensure),
                mock.patch.object(rtc, "fetch", side_effect=AssertionError("fetching is ensure_library's job")),
                mock.patch.object(rtc, "build_target", side_effect=AssertionError("building is ensure_library's job"))]

    def run_with(self, wanted, built, checks=True, buildable=True):
        self.ensured, self.said = [], []
        patches = self.patched(built, checks, buildable)
        for p in patches:
            p.start()
        try:
            return build._rtc_library("arm64-v8a", wanted, self.said.append)
        finally:
            for p in patches:
                p.stop()

    def test_default_takes_a_built_library(self):
        library, note = self.run_with(None, built=True)
        self.assertEqual(library, self.library)
        self.assertIn("included", note)
        self.assertEqual((self.ensured, self.said), ([], []), "nothing is fetched or built for a library that is there")

    def test_default_builds_a_missing_library_and_says_what_it_fetches(self):
        library, note = self.run_with(None, built=False)
        self.assertEqual(library, self.library)
        self.assertIn("included", note)
        self.assertEqual(self.ensured, ["android-arm64-v8a"])
        self.assertIn("Fetching its pinned sources", self.said[0])
        self.assertIn("--no-rtc skips this", self.said[0])

    def test_default_where_it_cannot_be_built_plays_on_the_relay_and_says_so(self):
        library, note = self.run_with(None, built=False, buildable=False)
        self.assertIsNone(library)
        self.assertIn("could not be built", note)
        self.assertIn("CMake is needed", note)
        self.assertIn("relay only", note)

    def test_default_leaves_out_a_library_that_fails_its_checks(self):
        library, note = self.run_with(None, built=True, checks=False)
        self.assertIsNone(library)
        self.assertIn("left out", note)

    def test_with_rtc_requires_it(self):
        with self.assertRaises(ToolError) as refused:
            self.run_with(True, built=False, buildable=False)
        self.assertIn("could not be built", str(refused.exception))
        with self.assertRaises(ToolError):
            self.run_with(True, built=True, checks=False)
        library, _ = self.run_with(True, built=True)
        self.assertEqual(library, self.library)
        library, _ = self.run_with(True, built=False)
        self.assertEqual((library, self.ensured), (self.library, ["android-arm64-v8a"]))

    def test_no_rtc_leaves_it_out_and_fetches_nothing(self):
        for built in (True, False):
            library, note = self.run_with(False, built=built)
            self.assertIsNone(library)
            self.assertIn("relay only", note)
            self.assertEqual(self.ensured, [])


class EnsureLibrary(unittest.TestCase):
    """k2c.rtc.ensure_library: what `k2c rtc build --target` does, for one target, when needed."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.lib = Path(self.tmp.name) / "lib"
        self.calls = []
        for patch in (mock.patch.object(rtc, "LIB", self.lib), mock.patch.object(rtc, "BUILD", Path(self.tmp.name) / "build"),
                      mock.patch.object(rtc, "REPORT", self.lib / "rtc.json"),
                      mock.patch.object(rtc, "licences", return_value=[])):
            patch.start()
            self.addCleanup(patch.stop)

    def built(self, target, jobs=4, say=print):
        self.calls.append(("build", target))
        folder = self.lib / target
        folder.mkdir(parents=True)
        (folder / rtc.LIBRARY[target]).write_bytes(b"\x7fELF")
        (rtc.BUILD / target).mkdir(parents=True)
        return {"bytes": 4, "exports": ["k2c_rtc_abi"], "seconds": 1.0, "path": str(folder / rtc.LIBRARY[target])}

    def fetched(self, say=print, verify_trees=True):
        self.calls.append(("fetch",))
        return {"libdatachannel": "fetched", "mbedtls": "present"}

    def test_a_missing_library_is_fetched_built_recorded_and_its_tree_removed(self):
        said = []
        with mock.patch.object(rtc, "fetch", side_effect=self.fetched), mock.patch.object(rtc, "build_target", side_effect=self.built):
            library = rtc.ensure_library("android-arm64-v8a", said.append)
            self.assertEqual(self.calls, [("fetch",), ("build", "android-arm64-v8a")])
            self.assertTrue(library.is_file())
            self.assertIn("rtc: libdatachannel: fetched", said)
            self.assertNotIn("rtc: mbedtls: present", said)
            self.assertTrue((self.lib / "rtc.json").is_file())
            self.assertFalse((rtc.BUILD / "android-arm64-v8a").exists())
            # The second time nothing is fetched or built.
            self.assertEqual(rtc.ensure_library("android-arm64-v8a", said.append), library)
            self.assertEqual(len(self.calls), 2)

    def test_a_network_failure_is_a_tool_error(self):
        with mock.patch.object(rtc, "fetch", side_effect=OSError("no route to host")), \
                mock.patch.object(rtc, "build_target", side_effect=AssertionError("not reached")):
            with self.assertRaises(ToolError) as failed:
                rtc.ensure_library("android-arm64-v8a", lambda text: None)
        self.assertIn("no route to host", str(failed.exception))

    def test_command_line(self):
        with mock.patch.object(build, "build") as run, mock.patch.object(build, "ensure_python_packages"):
            build.main([])
            self.assertIsNone(run.call_args.kwargs["with_rtc"])
            build.main(["--with-rtc"])
            self.assertTrue(run.call_args.kwargs["with_rtc"])
            build.main(["--no-rtc"])
            self.assertIs(run.call_args.kwargs["with_rtc"], False)


if __name__ == "__main__":
    unittest.main()
