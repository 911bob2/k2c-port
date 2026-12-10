# SPDX-License-Identifier: AGPL-3.0-or-later
"""The one release command (k2c/release.py): its plan, skip rules, refusals, checks and side files.
No real build: the steps are stand-ins that write their outputs."""
import argparse
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from k2c import release
from k2c.__main__ import COMMANDS
from k2c.patcherapp import VERSION_CODE, VERSION_NAME
from k2c.pcpatcher import PATCHER_VERSION

COMMIT = "6123a8f88efd0a2727eb7cde2d41dd0a30939936"


def names(steps):
    return [step.name for step in steps]


class PlanTest(unittest.TestCase):
    def test_both_files_for_arm64_by_default(self):
        self.assertEqual(names(release.plan()), [
            "rtc", "phonepatch-arm64-v8a", "python-arm64-v8a", "parts", "bundle-arm64-v8a", "apk-arm64-v8a",
            "pcparts", "package", "zip"])

    def test_only_one_of_the_two(self):
        self.assertEqual(names(release.plan(only="apk")),
                         ["rtc", "phonepatch-arm64-v8a", "python-arm64-v8a", "parts", "bundle-arm64-v8a", "apk-arm64-v8a"])
        self.assertEqual(names(release.plan(only="pc")), ["rtc", "pcparts", "package", "zip"])

    def test_every_abi_asked_gets_its_own_steps_and_apk(self):
        steps = names(release.plan(("arm64-v8a", "x86_64", "arm64-v8a"), "apk"))
        self.assertEqual(steps.count("parts"), 1, "the parts are made once for all ABIs")
        for abi in ("arm64-v8a", "x86_64"):
            for kind in ("phonepatch", "python", "bundle", "apk"):
                self.assertEqual(steps.count(f"{kind}-{abi}"), 1)
        self.assertLess(steps.index("bundle-x86_64"), steps.index("apk-arm64-v8a"))

    def test_unknown_abi(self):
        with self.assertRaises(release.ReleaseError):
            release.plan(("armeabi-v7a",))

    def test_every_step_comes_after_what_it_needs(self):
        steps = names(release.plan(("arm64-v8a", "x86_64")))
        for position, step in enumerate(release.plan(("arm64-v8a", "x86_64"))):
            for needed in release.upstream(step):
                self.assertLess(steps.index(needed), position, f"{step.name} needs {needed} first")

    def test_registered_as_a_command(self):
        self.assertEqual(COMMANDS["release"][0], "k2c.release")

    def test_file_names(self):
        self.assertEqual(release.apk_name("arm64-v8a"), f"k2c-patcher-{VERSION_NAME}-arm64-v8a.apk")
        self.assertEqual(release.zip_name("windows-x64"), f"k2c-patcher-{PATCHER_VERSION}-windows-x64.zip")
        self.assertEqual(release.zip_name("linux-x64"), f"k2c-patcher-{PATCHER_VERSION}-linux-x64.tar.gz")


def git(root, *arguments):
    subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.invalid", *arguments], cwd=root,
                   check=True, capture_output=True)


class Workspace(unittest.TestCase):
    """A tiny git repository standing in for the tree, a work folder and an out folder."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name)
        self.root = base / "tree"
        for name in ("k2c/rtc.py", "k2c/devicepy.py", "k2c/phonetools.py", "port/mod/a.cs", "apps/android-patcher/a.kt",
                     "apps/pc-patcher/a.java", "requirements.txt"):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_text(name, encoding="utf-8")
        git(self.root, "init", "-q")
        git(self.root, "add", ".")
        git(self.root, "commit", "-q", "-m", "start")
        self.settings = release.Settings(out=base / "out", work=base / "work", test_signing=True, commit=COMMIT,
                                         game={"depot": "D", "version": "2.5.0"}, root=self.root)
        self.calls = []

    def action(self, settings, step, say):
        self.calls.append(step.name)
        say(f"making {step.name}")
        for path in release.outputs(settings, step):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(step.name.encode())
        if step.kind == "apk":
            return {"version_name": VERSION_NAME, "version_code": "1", "game_version": "2.5.0", "patch_version": "0.1.0",
                    "signing": {"key": "test", "certificate_sha256": "ab" * 32}, "patch_key": False,
                    "update_check": True, "tool_bundle": {"id": "a9ed95f44dcaaab4", "archive_bytes": 5},
                    "unit_tests": {"tests": 32, "failures": 0, "errors": 0, "skipped": 0}}
        if step.kind == "zip":
            return {"files": 3, "version": "K2C Port Patcher 0.1.0 (patch 0.1.0)", "help": "usage: k2c-patcher"}
        return {"made": step.name}

    def run_all(self, steps=None):
        steps = steps or release.plan()
        return release.run_steps(self.settings, steps, {kind: self.action for kind in release.KINDS}, say=lambda _: None)


class SkipRuleTest(Workspace):
    def test_a_second_run_skips_everything(self):
        self.run_all()
        self.assertEqual(len(self.calls), 9)
        self.calls.clear()
        done = self.run_all()
        self.assertEqual(self.calls, [])
        self.assertEqual(done["apk-arm64-v8a"]["result"]["tool_bundle"]["id"], "a9ed95f44dcaaab4",
                         "a skipped step still hands on what it made")

    def test_a_changed_source_reruns_its_step_and_what_follows(self):
        self.run_all()
        self.calls.clear()
        (self.root / "port" / "mod" / "a.cs").write_text("changed", encoding="utf-8")
        self.run_all()
        self.assertEqual(self.calls, ["parts", "bundle-arm64-v8a", "apk-arm64-v8a", "pcparts", "package", "zip"],
                         "the library, the patch tool and the device Python do not read the mod")

    def test_a_change_to_the_pc_side_leaves_the_apk_alone(self):
        self.run_all()
        self.calls.clear()
        (self.root / "apps" / "pc-patcher" / "a.java").write_text("changed", encoding="utf-8")
        self.run_all()
        self.assertEqual(self.calls, ["pcparts", "package", "zip"])

    def test_an_untracked_file_is_not_an_input(self):
        self.run_all()
        self.calls.clear()
        (self.root / "k2c" / "scratch.txt").write_text("not tracked", encoding="utf-8")
        self.run_all()
        self.assertEqual(self.calls, [])

    def test_signing_options_rebuild_only_what_carries_them(self):
        self.run_all()
        self.calls.clear()
        self.settings.release_url = "https://example.invalid/release.json"
        self.run_all()
        self.assertEqual(self.calls, ["apk-arm64-v8a"])
        self.calls.clear()
        key = Path(self._tmp.name) / "public.pem"
        key.write_text("key one", encoding="ascii")
        self.settings.patch_key = key
        self.run_all()
        key.write_text("key two", encoding="ascii")
        self.run_all()
        self.assertEqual(self.calls, ["apk-arm64-v8a", "package", "zip"] * 2,
                         "the key goes into the APK and the PC package; its content counts, not its name")
        self.calls.clear()
        self.settings.browser = False                   # --no-browser: an APK without the browser build
        self.run_all()
        self.assertEqual(self.calls, ["apk-arm64-v8a"])

    def test_the_browser_build_is_on_unless_turned_off(self):
        self.assertTrue(release.Settings(out=Path("o"), work=Path("w")).browser)
        parser_help = Path(release.__file__).read_text(encoding="utf-8")
        self.assertIn('parser.add_argument("--browser", action=argparse.BooleanOptionalAction, default=True,', parser_help)
        self.assertIn("browser=settings.browser)", parser_help)

    def test_another_game_copy_remakes_the_parts(self):
        self.run_all()
        self.calls.clear()
        self.settings.game = {"depot": "D", "version": "2.5.1"}
        self.run_all()
        self.assertEqual(self.calls, ["parts", "bundle-arm64-v8a", "apk-arm64-v8a", "pcparts", "package", "zip"])

    def test_a_missing_output_reruns_the_step(self):
        self.run_all()
        self.calls.clear()
        (self.settings.out / release.zip_name()).unlink()
        self.run_all()
        self.assertEqual(self.calls, ["zip"])

    def test_clean_starts_over_but_keeps_links_and_the_test_key(self):
        self.run_all()
        kept = [self.settings.work / "python-home" / "dl" / "cached.tgz", self.settings.work / "app-work" / "debug-key" / "k"]
        for path in kept:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="ascii")
        release.clean(self.settings.work)
        self.assertFalse((self.settings.work / "stamps").exists())
        self.assertTrue(all(path.is_file() for path in kept))
        self.calls.clear()
        self.run_all()
        self.assertEqual(len(self.calls), 9)

    def test_should_skip(self):
        made = Path(self._tmp.name) / "made"
        made.write_text("x", encoding="ascii")
        self.assertTrue(release.should_skip({"digest": "d"}, "d", [made]))
        self.assertFalse(release.should_skip({"digest": "d"}, "e", [made]))
        self.assertFalse(release.should_skip(None, "d", [made]))
        self.assertFalse(release.should_skip({"digest": "d"}, "d", [made.with_name("gone")]))


class FailedStepTest(Workspace):
    def test_a_failed_step_names_its_log_and_leaves_no_stamp(self):
        def broken(settings, step, say):
            say("compiling")
            raise RuntimeError("the compiler stopped\nmore detail")
        actions = {kind: self.action for kind in release.KINDS}
        actions["parts"] = broken
        with self.assertRaises(release.ReleaseError) as caught:
            release.run_steps(self.settings, release.plan(only="apk"), actions, say=lambda _: None)
        log = self.settings.work / "logs" / "parts.log"
        self.assertIn("parts failed: the compiler stopped", str(caught.exception))
        self.assertIn(str(log), str(caught.exception))
        self.assertIn("RuntimeError", log.read_text(encoding="utf-8"))
        self.assertFalse((self.settings.work / "stamps" / "parts.json").exists())
        self.assertEqual(self.calls, ["rtc", "phonepatch-arm64-v8a", "python-arm64-v8a"], "nothing after it ran")

    def test_a_step_that_exits_is_a_failed_step(self):
        def exits(settings, step, say):
            raise SystemExit("publishing k2c-phonepatch failed")
        with self.assertRaises(release.ReleaseError) as caught:
            release.run_steps(self.settings, [release.Step("phonepatch", "arm64-v8a")], {"phonepatch": exits},
                              say=lambda _: None)
        self.assertIn("phonepatch-arm64-v8a.log", str(caught.exception))


class SideFilesTest(Workspace):
    def test_side_files_and_the_list(self):
        steps = release.plan()
        done = self.run_all(steps)
        listing = release.release_files(self.settings, steps, done)
        apk = self.settings.out / release.apk_name("arm64-v8a")
        digest = hashlib.sha256(apk.read_bytes()).hexdigest()
        self.assertEqual(Path(f"{apk}.sha256").read_text(encoding="ascii"), f"{digest}  {apk.name}\n")
        line = json.loads(Path(f"{apk}.json").read_text(encoding="utf-8"))["version"]
        self.assertEqual(line, f"K2C Port patcher {VERSION_NAME} for Android (arm64-v8a), for game 2.5.0, patch 0.1.0, "
                               f"test-signed trial build, commit {COMMIT}")
        zipped = json.loads(Path(f"{self.settings.out / release.zip_name()}.json").read_text(encoding="utf-8"))["version"]
        self.assertIn("unsigned trial build", zipped)
        written = json.loads((self.settings.out / "release-files.json").read_text(encoding="utf-8"))
        self.assertEqual(written, json.loads(json.dumps(listing)))
        self.assertEqual(written["commit"], COMMIT)
        self.assertTrue(written["trial"])
        self.assertEqual(written["signing"], {"key": "test", "certificate_sha256": "ab" * 32})
        self.assertEqual([entry["name"] for entry in written["files"]], [apk.name, release.zip_name()])
        self.assertEqual(written["files"][0]["sha256"], digest)
        self.assertEqual(written["files"][0]["bytes"], apk.stat().st_size)
        self.assertEqual(written["files"][0]["tool_bundle"]["id"], "a9ed95f44dcaaab4")
        self.assertEqual(written["files"][0]["unit_tests"]["tests"], 32)

    def test_a_release_and_a_dirty_tree_say_so(self):
        self.settings.keystore = argparse.Namespace(alias="k2c-release")
        self.settings.test_signing, self.settings.dirty = False, True
        line = release.version_line("apk", self.settings, {"game_version": "2.5.0"}, "arm64-v8a")
        self.assertTrue(line.endswith(f"release build, commit {COMMIT}, with uncommitted changes"), line)
        self.assertNotIn("trial", release.version_line("zip", self.settings, {}))

    def test_only_the_files_of_the_run_are_listed(self):
        steps = release.plan(only="pc")
        listing = release.release_files(self.settings, steps, self.run_all(steps))
        self.assertEqual([entry["kind"] for entry in listing["files"]], ["pc-patcher"])


class RefusalTest(unittest.TestCase):
    RECORD = {"suites": [{"name": "unit", "status": "PASS", "commit": COMMIT[:7], "uncommitted_changes": False}]}

    def args(self, **given):
        values = dict(keystore=None, key_alias="", test_signing=True, patch_key=None, only=None, allow_dirty=False,
                      skip_tests=False, run_tests=False, out=release.DEFAULT_OUT, work=release.DEFAULT_WORK)
        values.update(given)
        return argparse.Namespace(**values)

    def refused(self, record=RECORD, dirty=False, host="windows-x64", **given):
        return release.refusal(self.args(**given), COMMIT, dirty, record, host)

    def test_a_trial_build_at_a_tested_commit_starts(self):
        self.assertIsNone(self.refused())

    def test_signing_must_be_named(self):
        problem = self.refused(test_signing=False)
        self.assertIn("--keystore P12 --key-alias NAME", problem)
        self.assertIn("--test-signing", problem)
        self.assertEqual(len(problem.splitlines()), 1)
        self.assertIn("exclude", self.refused(keystore=Path("release.p12"), key_alias="k"))
        self.assertIn("--key-alias", self.refused(test_signing=False, keystore=Path("release.p12")))
        self.assertIn("--keystore", self.refused(key_alias="k"))
        self.assertIsNone(self.refused(test_signing=False, keystore=Path("release.p12"), key_alias="k"))

    def test_uncommitted_changes(self):
        self.assertIn("--allow-dirty", self.refused(dirty=True))
        record = {"suites": [dict(self.RECORD["suites"][0], uncommitted_changes=True)]}
        self.assertIn("uncommitted", self.refused(dirty=True, allow_dirty=True, record=record))
        self.assertIsNone(self.refused(dirty=True, allow_dirty=True, skip_tests=True))

    def test_the_unit_suite_must_have_passed_at_this_commit(self):
        self.assertIn("no run", self.refused(record=None))
        other = {"suites": [dict(self.RECORD["suites"][0], commit="98ffe76")]}
        self.assertIn("98ffe76", self.refused(record=other))
        failed = {"suites": [dict(self.RECORD["suites"][0], status="FAIL")]}
        self.assertIn("did not pass", self.refused(record=failed))
        self.assertIsNone(self.refused(record=None, skip_tests=True))
        self.assertIsNone(self.refused(record=None, run_tests=True))

    def test_the_pc_file_is_made_on_windows_and_linux(self):
        self.assertIsNone(self.refused(host="linux-x64"))
        self.assertIn("--only apk", self.refused(host="macos-arm64"))
        self.assertIsNone(self.refused(host="macos-arm64", only="apk"))

    def test_no_output_in_the_tracked_tree(self):
        self.assertIn("tracked tree", self.refused(out=release.ROOT / "k2c" / "out"))
        self.assertIsNone(self.refused(out=release.ROOT / "dist" / "release"))

    def test_a_patch_key_that_is_not_there(self):
        self.assertIn("no patch key", self.refused(patch_key=Path("no-such-public.pem")))


class CheckTest(unittest.TestCase):
    BADGING = (f"package: name='org.k2c.patcher' versionCode='{VERSION_CODE}' versionName='{VERSION_NAME}' platformBuildVersionName='16'\n"
               "targetSdkVersion:'36'\nnative-code: 'arm64-v8a'\n")
    CERT = "5fa734abbbe48f5fb201097ab23d44757dfc8260e1b69694c0799d61e90abb20"
    SIGNER = f"Verifies\nVerified using v2 scheme (APK Signature Scheme v2): true\nSigner #1 certificate SHA-256 digest: {CERT}\n"
    LIBS = {"lib/arm64-v8a/libk2crun.so": 183, "lib/arm64-v8a/libk2cclang.so": 183}

    def problems(self, badging=BADGING, libraries=None, signer=SIGNER, certificate=CERT, tools_id="a9ed"):
        return release.apk_problems(release.badging_facts(badging), "arm64-v8a",
                                    self.LIBS if libraries is None else libraries, signer, certificate, tools_id, "a9ed")

    def test_a_good_apk(self):
        self.assertEqual(self.problems(), [])
        self.assertEqual(release.badging_facts(self.BADGING)["native_code"], ["arm64-v8a"])

    def test_what_a_release_must_not_be(self):
        self.assertIn("debuggable", " ".join(self.problems(self.BADGING + "application-debuggable\n")))
        self.assertIn("native code", " ".join(self.problems(self.BADGING.replace("'arm64-v8a'", "'arm64-v8a' 'x86_64'"))))
        self.assertIn("e_machine 62", " ".join(self.problems(libraries={"lib/arm64-v8a/libk2crun.so": 62})))
        self.assertIn("not in lib/arm64-v8a", " ".join(self.problems(libraries={"lib/x86_64/libk2crun.so": 62})))
        self.assertIn("does not verify", " ".join(self.problems(signer=self.SIGNER.replace("Verifies\n", ""))))
        self.assertIn("certificate", " ".join(self.problems(certificate="00" * 32)))
        self.assertIn("tool archive", " ".join(self.problems(tools_id="")))
        self.assertIn("version", " ".join(self.problems(self.BADGING.replace(f"versionCode='{VERSION_CODE}'", f"versionCode='{VERSION_CODE + 1}'"))))

    def test_elf_machine(self):
        head = b"\x7fELF\x02\x01\x01" + b"\0" * 11 + (183).to_bytes(2, "little") + b"\0" * 44
        self.assertEqual(release.elf_machine(head), 183)
        self.assertIsNone(release.elf_machine(b"MZ" + b"\0" * 62))
        self.assertIsNone(release.elf_machine(b"\x7fELF\x01\x01" + b"\0" * 58), "32-bit is not a phone's 64-bit ABI")

    def test_unit_test_counts(self):
        with tempfile.TemporaryDirectory() as folder:
            for name, tests in (("A", 5), ("B", 27)):
                Path(folder, f"TEST-{name}.xml").write_text(
                    f'<?xml version="1.0"?>\n<testsuite name="{name}" tests="{tests}" skipped="0" failures="0" '
                    f'errors="0"><testcase/></testsuite>', encoding="utf-8")
            self.assertEqual(release.unit_test_counts(Path(folder)), {"tests": 32, "failures": 0, "errors": 0, "skipped": 0})

    def test_the_zip_holds_the_folder_at_its_root(self):
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder, "package")
            (package / "_internal").mkdir(parents=True)
            (package / "K2C_Patcher_cli.exe").write_bytes(b"MZ")
            (package / "_internal" / "base.zip").write_bytes(b"x")
            target = Path(folder, "out", "k2c.zip")
            self.assertEqual(release.zip_folder(package, target), 2)
            import zipfile
            self.assertEqual(sorted(zipfile.ZipFile(target).namelist()), ["K2C_Patcher_cli.exe", "_internal/base.zip"])
            self.assertFalse(Path(f"{target}.partial").exists())

    @unittest.skipUnless(os.name == "nt", "the Windows release file")
    def test_a_zip_without_the_window_is_refused(self):
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder, "package")
            package.mkdir()
            (package / "K2C_Patcher_cli.exe").write_bytes(b"MZ")
            target = Path(folder, "out", "k2c.zip")
            release.zip_folder(package, target)
            with self.assertRaises(release.ReleaseError) as refused:
                release.check_zip(target, Path(folder, "check"), say=lambda *_: None)
            self.assertIn("K2C_Patcher_gui.exe", str(refused.exception))

    @unittest.skipIf(os.name == "nt", "the Linux file's program bit")
    def test_the_tar_gz_holds_one_folder_and_keeps_the_program_bit(self):
        import tarfile
        with tempfile.TemporaryDirectory() as folder:
            package = Path(folder, "package")
            (package / "_internal").mkdir(parents=True)
            (package / "k2c-patcher").write_bytes(b"\x7fELF")
            os.chmod(package / "k2c-patcher", 0o755)
            (package / "_internal" / "base.zip").write_bytes(b"x")
            target = Path(folder, "out", "k2c.tar.gz")
            self.assertEqual(release.tar_folder(package, target), 2)
            with tarfile.open(target) as archive:
                members = {item.name: item for item in archive.getmembers()}
            self.assertEqual(sorted(members), ["k2c-patcher", "k2c-patcher/_internal", "k2c-patcher/_internal/base.zip",
                                               "k2c-patcher/k2c-patcher"])
            self.assertEqual(members["k2c-patcher/k2c-patcher"].mode & 0o111, 0o111)
            self.assertEqual({item.uname for item in members.values()}, {""})


@unittest.skipIf(shutil.which("git") is None, "git is not installed")
class SourceDigestTest(Workspace):
    def test_tracked_content_counts(self):
        before = release.source_digest(self.root, ("k2c",))
        self.assertEqual(before, release.source_digest(self.root, ("k2c",)))
        (self.root / "k2c" / "rtc.py").write_text("changed", encoding="utf-8")
        self.assertNotEqual(before, release.source_digest(self.root, ("k2c",)))
        self.assertEqual(release.source_digest(self.root, ("port",)), release.source_digest(self.root, ("port",)))


class LinkFolderTest(unittest.TestCase):
    """The work folder shows a checkout's download caches through links; the checkout can change."""

    def test_a_link_left_by_a_deleted_checkout_is_pointed_at_this_one(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            old, new, link = root / "old" / "cache", root / "new" / "cache", root / "work" / "cache"
            release.link_folder(link, old)
            (old / "kept.txt").write_text("old", encoding="utf-8")
            release.link_folder(link, old)
            self.assertTrue((link / "kept.txt").is_file(), "the same target: nothing changes")
            shutil.rmtree(root / "old")
            release.link_folder(link, new)
            (link / "made.txt").write_text("new", encoding="utf-8")
            self.assertTrue((new / "made.txt").is_file(), "the link shows the new checkout's cache")

    def test_a_real_folder_is_left_alone(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "work" / "cache").mkdir(parents=True)
            (root / "work" / "cache" / "own.txt").write_text("own", encoding="utf-8")
            release.link_folder(root / "work" / "cache", root / "shared")
            self.assertIsNone(release.link_target(root / "work" / "cache"))
            self.assertTrue((root / "work" / "cache" / "own.txt").is_file())


class RtcSourcesTest(unittest.TestCase):
    """A new clone with an older work folder: the library is there, the fetched sources are not."""

    class Rtc:
        def __init__(self, folder):
            self.file, self.fetched = Path(folder) / "LICENSE", 0

        def licences(self):
            return [{"project": "one", "file": str(self.file)}]

        def fetch(self, say=print):
            self.fetched += 1
            self.file.write_text("text", encoding="utf-8")
            return {"one": "fetched", "two": "present"}

    def test_missing_licence_files_are_fetched_once(self):
        with tempfile.TemporaryDirectory() as folder:
            rtc, said = self.Rtc(folder), []
            release.rtc_sources(rtc, said.append)
            self.assertEqual((rtc.fetched, said), (1, ["rtc: one: fetched"]))
            release.rtc_sources(rtc, said.append)
            self.assertEqual(rtc.fetched, 1, "sources that are there are not fetched again")


if __name__ == "__main__":
    unittest.main()
