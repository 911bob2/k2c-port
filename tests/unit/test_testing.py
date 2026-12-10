# SPDX-License-Identifier: AGPL-3.0-or-later
"""The test runner's record: written after every suite, completed by running only what is missing."""
import contextlib
import io
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from k2c import testing
from k2c.testing import FAIL, PASS, SKIP

KNOWN = ["quick", "long", "device"]


def entry(name: str, status: str = PASS, commit: str = "abc1234", strict: bool = True, **more) -> dict:
    return dict({"name": name, "status": status, "summary": "ok", "seconds": 1.0, "started": "2026-12-05T10:00:00",
                 "commit": commit, "uncommitted_changes": False, "strict": strict}, **more)


class Record(unittest.TestCase):
    def test_a_fresh_run_starts_the_record_anew(self):
        old = testing.merge_record(None, [entry("quick"), entry("long", FAIL)], KNOWN, True)
        new = testing.merge_record(old, [entry("quick", commit="def5678")], KNOWN, True)
        self.assertEqual([s["name"] for s in new["suites"]], ["quick"])
        self.assertFalse(new["all_suites"])
        self.assertFalse(new["passed"])

    def test_later_entries_replace_their_own_and_keep_the_rest_in_the_runners_order(self):
        record = testing.merge_record(None, [entry("device", SKIP), entry("quick"), entry("long", FAIL)], KNOWN, True)
        self.assertEqual([s["name"] for s in record["suites"]], KNOWN)
        self.assertFalse(record["passed"])
        record = testing.merge_record(record, [entry("long")], KNOWN, False)
        self.assertEqual([(s["name"], s["status"]) for s in record["suites"]], [("quick", PASS), ("long", PASS), ("device", SKIP)])
        self.assertFalse(record["passed"], "a skipped suite is not a passed one")
        record = testing.merge_record(record, [entry("device")], KNOWN, False)
        self.assertTrue(record["passed"] and record["all_suites"] and record["strict"])
        self.assertEqual((record["commit"], record["commits"]), ("abc1234", ["abc1234"]))

    def test_the_record_says_when_suites_ran_at_different_commits_or_not_strict(self):
        record = testing.merge_record(None, [entry(name) for name in KNOWN], KNOWN, True)
        mixed = testing.merge_record(record, [entry("long", commit="def5678")], KNOWN, False)
        self.assertEqual((mixed["commit"], mixed["commits"]), ("mixed", ["abc1234", "def5678"]))
        lenient = testing.merge_record(record, [entry("long", strict=False)], KNOWN, False)
        self.assertFalse(lenient["strict"])
        self.assertFalse(lenient["passed"], "the strict view needs every suite run with --strict")
        dirty = testing.merge_record(record, [entry("long", uncommitted_changes=True)], KNOWN, False)
        self.assertTrue(dirty["uncommitted_changes"])

    def test_suites_that_no_longer_exist_are_dropped(self):
        record = testing.merge_record(None, [entry("gone"), entry("quick")], KNOWN, True)
        self.assertEqual([s["name"] for s in record["suites"]], ["quick"])

    def test_what_has_not_passed(self):
        record = testing.merge_record(None, [entry("quick"), entry("long", FAIL)], KNOWN, True)
        self.assertEqual(testing.not_passed(record, KNOWN), ["long", "device"])     # failed, and never reached
        self.assertEqual(testing.not_passed(None, KNOWN), KNOWN)


class Runner(unittest.TestCase):
    """main() with made-up suites and a record in a temporary folder."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.record = Path(folder.name) / "reports" / "test-run.json"
        self.calls: list[str] = []
        self.outcome = {"quick": (PASS, "fine"), "long": (FAIL, "one check"), "device": (SKIP, "no device")}

        def make(name):
            def suite():
                self.calls.append(name)
                self.ran_while[name] = self.holding
                return self.outcome[name]
            return suite

        self.holding, self.ran_while = None, {}

        @contextlib.contextmanager
        def hold(what, **_):
            # Stands in for k2c/devicelock.py: no real device is asked for or held in a unit test.
            self.holding = what
            try:
                yield "emulator-0000"
            finally:
                self.holding = None

        patches = (mock.patch.object(testing, "SUITES", {name: make(name) for name in KNOWN}),
                   mock.patch.object(testing, "RECORD", self.record),
                   mock.patch.object(testing, "_load_optional_suites", lambda: None),
                   mock.patch.object(testing, "_git_state", lambda: ("abc1234", False)),
                   mock.patch("k2c.devicelock.the_picked_device", hold),
                   mock.patch("k2c.env.ensure_python_packages", lambda *args, **kwargs: None))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def run_tests(self, *arguments: str) -> tuple[int, str]:
        self.calls.clear()
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = testing.main(list(arguments))
        return code, out.getvalue()

    def saved(self) -> dict:
        return json.loads(self.record.read_text(encoding="utf-8"))

    def test_a_full_run_then_only_what_did_not_pass(self):
        code, text = self.run_tests("--strict")
        self.assertEqual((code, self.calls), (1, KNOWN))
        self.assertIn("1 passed, 1 failed, 1 skipped", text)
        self.assertIn("python -m k2c test --failed --strict", text)
        self.assertFalse(self.saved()["passed"])

        self.outcome["long"] = (PASS, "fine now")
        code, text = self.run_tests("--failed", "--strict")
        self.assertEqual(self.calls, ["long", "device"], "the suite that passed is not run again")
        self.assertEqual(code, 1, "the device suite is still skipped")
        self.assertIn("(recorded 2026-", text)                 # the kept result is shown, marked as recorded
        self.assertIn("2 passed, 0 failed, 1 skipped", text)

        self.outcome["device"] = (PASS, "phone")
        code, text = self.run_tests("--failed", "--strict")
        self.assertEqual((code, self.calls), (0, ["device"]))
        self.assertIn("3 passed, 0 failed, 0 skipped", text)
        saved = self.saved()
        self.assertTrue(saved["passed"] and saved["all_suites"] and saved["strict"])
        self.assertEqual([s["summary"] for s in saved["suites"]], ["fine", "fine now", "phone"])

        code, text = self.run_tests("--failed", "--strict")
        self.assertEqual((code, self.calls), (0, []), "nothing left to run")

    def test_the_record_is_written_after_every_suite(self):
        seen = []

        def long_suite():
            seen.append([s["name"] for s in self.saved()["suites"]])
            raise KeyboardInterrupt

        testing.SUITES["long"] = long_suite
        with self.assertRaises(KeyboardInterrupt):
            self.run_tests("--strict")
        self.assertEqual(seen, [["quick"]], "the first suite's result was on disk while the second ran")
        self.assertEqual([s["name"] for s in self.saved()["suites"]], ["quick"])
        # The stopped run is completed, not started again.
        testing.SUITES["long"] = lambda: (PASS, "fine")
        self.outcome["device"] = (PASS, "phone")
        code, _ = self.run_tests("--failed", "--strict")
        self.assertEqual(code, 0)
        self.assertEqual([s["name"] for s in self.saved()["suites"]], KNOWN)

    def test_named_suites_replace_their_entries_only(self):
        self.run_tests("--strict")
        self.outcome["long"] = (PASS, "fine now")
        code, text = self.run_tests("long", "--strict")
        self.assertEqual((code, self.calls), (0, ["long"]))
        self.assertIn("1 passed, 0 failed, 0 skipped", text)   # of the suites named
        self.assertEqual([(s["name"], s["status"]) for s in self.saved()["suites"]],
                         [("quick", PASS), ("long", PASS), ("device", SKIP)])

    def test_an_experiment_leaves_the_record_alone(self):
        self.run_tests("--strict")
        before = self.record.read_text(encoding="utf-8")
        self.outcome["long"] = (PASS, "another build on the device")
        code, text = self.run_tests("long", "--no-record")
        self.assertEqual((code, self.calls), (0, ["long"]))
        self.assertIn("another build on the device", text)
        self.assertEqual(self.record.read_text(encoding="utf-8"), before)
        with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
            self.run_tests("--no-record")                       # a run of everything is the record

    def test_a_finished_run_of_everything_is_kept_under_its_own_name(self):
        self.outcome["long"], self.outcome["device"] = (PASS, "fine"), (PASS, "phone")
        self.run_tests("--strict")
        kept = sorted((self.record.parent / "runs").glob("test-run-*.json"))
        self.assertEqual(len(kept), 1)
        whole = json.loads(kept[0].read_text(encoding="utf-8"))
        self.assertTrue(whole["passed"])
        self.assertIn(whole["commit"], kept[0].name)
        # A later run of one suite changes the record, not the kept copy.
        self.outcome["long"] = (FAIL, "broken since")
        self.run_tests("long", "--strict")
        self.assertFalse(self.saved()["passed"])
        self.assertEqual(json.loads(kept[0].read_text(encoding="utf-8")), whole)
        self.assertEqual(len(list((self.record.parent / "runs").glob("*.json"))), 1)

    def test_a_crashing_suite_fails_and_the_run_goes_on(self):
        def crash():
            raise RuntimeError("boom")
        testing.SUITES["quick"] = crash
        code, text = self.run_tests()
        self.assertEqual(code, 1)
        self.assertIn("RuntimeError: boom", text)
        self.assertEqual(len(self.saved()["suites"]), 3)

    def test_a_suite_that_drives_a_device_holds_it_and_the_others_do_not(self):
        self.run_tests()
        self.assertEqual(self.ran_while, {"quick": None, "long": None, "device": "the device suite"})
        self.assertIsNone(self.holding, "given back when the suite ends")

    def test_a_device_another_run_has_fails_that_suite_and_the_run_goes_on(self):
        from k2c.androidsdk import ToolError

        @contextlib.contextmanager
        def taken(what, **_):
            raise ToolError("emulator-0000 has been in use by another test run for 60 minutes (a soak, from elsewhere)")
            yield

        testing.SUITES["after"] = lambda: (self.calls.append("after"), (PASS, "fine"))[1]
        with mock.patch("k2c.devicelock.the_picked_device", taken):
            code, text = self.run_tests("device", "after")
        self.assertEqual((code, self.calls), (1, ["after"]), "the device suite did not start, the next one ran")
        self.assertIn("in use by another test run", text)

    def test_failed_needs_a_record_and_takes_no_names(self):
        for arguments in (("--failed",), ("--failed", "quick")):
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                testing.main(list(arguments))


if __name__ == "__main__":
    unittest.main()
