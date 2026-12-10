# SPDX-License-Identifier: AGPL-3.0-or-later
"""Patch bundles in the PC patcher (k2c/pcpatches.py, the offer in k2c/pcupdates.py, the build and
the window): when a patch is offered, the download, the checks and their refusals, the install that
keeps the old patch until the new one is in place, a build that takes the installed bundle and runs
its code, and the window's Update. No request leaves this computer: bundles come from a local HTTP
stand-in or a stub. The signature checks with real keys need the package ``cryptography`` (the
system Python has it; the tools venv does not) and make throwaway keys under ``work/``."""
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock
import zipfile
from pathlib import Path

from k2c import patchbundle, pcengine, pcgui, pcpatcher, pcpatches, pctools, pcupdates
from k2c import version as versions

ROOT = Path(__file__).resolve().parents[2]
GAME, OWN = pcpatcher.GAME_VERSION, pcpatcher.PATCHER_VERSION
CARRIED = versions.PATCH_VERSION
_PARTS = [int(part) for part in CARRIED.split("-")[0].split(".")] + [0, 0]
#: Two patches newer than the one this patcher carries.
NEWER_PATCH = f"{_PARTS[0]}.{_PARTS[1]}.{_PARTS[2] + 1}"
NEXT_PATCH = f"{_PARTS[0]}.{_PARTS[1]}.{_PARTS[2] + 2}"
KEY_ID = "a" * 64
#: A stand-in key file for the stub checks (their verify ignores it).
STUB_KEY = Path("stub-public.pem")
GOOD = "R09PRA=="                      # base64 the stub takes as a good signature


def stub_verify(data: bytes, signature: str, key) -> bool:
    return signature == GOOD


def crypto() -> bool:
    try:
        import cryptography  # noqa: F401
    except ImportError:
        return False
    return True


def bundle_files(version: str = NEWER_PATCH) -> dict[str, bytes]:
    """Every file a PC build needs from a bundle (made up), plus a stage module the tests can tell apart."""
    files = {name: f"{name} of {version}\n".encode() for name in pcpatches.NEEDED if name != "patch.json"}
    files["k2c/__init__.py"] = b""
    files["parts/mod/plan.d/a.json"] = b"{}"
    files["parts/lib/arm64-v8a/libk2c_rtc.so"] = b"\x7fELF"
    return files


def make_bundle(version: str = NEWER_PATCH, games=(GAME,), min_patcher: str = "0.0.1", files=None) -> bytes:
    return patchbundle.pack(bundle_files(version) if files is None else files, version, list(games), min_patcher, 1,
                            "Fixes.")


def release(patch: str = NEWER_PATCH, data: bytes | None = None, min_patcher: str = "0.0.1",
            url: str = "https://example.org/k2c/bundle.zip", key_id: str = KEY_ID, patcher: str = OWN,
            signature: str = GOOD) -> dict:
    data = make_bundle(patch) if data is None else data
    return {"patcher": {"version": patcher, "page": "https://example.org/r",
                        "pc": {"version": patcher, "file": "k2c-patcher.zip", "url": "https://example.org/p.zip",
                               "bytes": 1, "sha256": "0" * 64}},
            "games": {GAME: {"patch": patch, "protocol": 1, "min_patcher": min_patcher, "note": "Fixes.",
                             "bundle": {"url": url, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest(),
                                        "signature": signature, "key_id": key_id}}}}


class Home(unittest.TestCase):
    def setUp(self):
        self.home = Path(tempfile.mkdtemp(prefix="k2c-pcpatches-"))
        self.addCleanup(shutil.rmtree, self.home, True)

    def install(self, data: bytes, **options):
        options.setdefault("key", STUB_KEY)
        options.setdefault("verify", stub_verify)
        return pcpatches.install(data, GOOD, self.home, **options)


# -- when a patch is offered ------------------------------------------------------------------------

class OfferTests(unittest.TestCase):
    def notice(self, value, key=KEY_ID, own_patch=CARRIED, own=OWN):
        return pcupdates.notice(value, own, own_patch, GAME, key_id=key)

    def test_a_patch_this_patcher_can_apply_is_offered(self):
        told = self.notice(release())
        self.assertTrue(told["update"])
        self.assertEqual(told["text"], f"Patch {NEWER_PATCH} is available. You have {CARRIED}.")
        offer = told["offer"]
        self.assertEqual((offer["patch"], offer["url"], offer["signature"], offer["game"]),
                         (NEWER_PATCH, "https://example.org/k2c/bundle.zip", GOOD, GAME))
        self.assertEqual(offer["sha256"], hashlib.sha256(make_bundle()).hexdigest())
        self.assertIn("updates patch", pcupdates.console_line(told))      # the command that downloads it
        self.assertNotIn("updates patch", pcupdates.console_line(told, hint=False))

    def test_without_a_key_the_line_says_to_get_a_new_patcher_as_before(self):
        told = self.notice(release(), key=None)
        self.assertFalse(told["update"])
        self.assertIsNone(told["offer"])
        self.assertIn("no newer PC patcher is out yet", told["text"])

    def test_a_patch_that_needs_a_newer_patcher_is_named_and_not_offered(self):
        for key in (KEY_ID, None):
            told = self.notice(release(min_patcher="9.0.0"), key=key)
            self.assertEqual(told["text"], f"Patch {NEWER_PATCH} needs patcher 9.0.0 or newer. You have {OWN}.")
            self.assertEqual((told["needs_patcher"], told["update"], told["offer"]), ("9.0.0", False, None))
            self.assertEqual(told["page"], "https://example.org/r")
            self.assertTrue(pcupdates.console_line(told).endswith("Download: https://example.org/r"))

    def test_a_bundle_the_patcher_cannot_take_is_not_offered(self):
        for odd in (release(url="http://example.org/b.zip"), release(key_id="b" * 64), release(signature="not base64!")):
            self.assertFalse(self.notice(odd)["update"])
        big = release()
        big["games"][GAME]["bundle"]["bytes"] = pcupdates.MAX_BUNDLE_BYTES + 1
        self.assertFalse(self.notice(big)["update"])
        bad_sum = release()
        bad_sum["games"][GAME]["bundle"]["sha256"] = "A" * 64
        self.assertFalse(self.notice(bad_sum)["update"])
        unsigned = release(signature="")                     # the signature then comes from <url>.sig
        self.assertTrue(self.notice(unsigned)["update"])

    def test_too_old_comes_first_and_offers_nothing(self):
        value = release()
        value["patcher"]["min_version"] = "9.0.0"
        value["patcher"]["version"] = value["patcher"]["pc"]["version"] = "9.0.0"
        told = self.notice(value)
        self.assertTrue(told["too_old"])
        self.assertFalse(told["update"])
        self.assertTrue(told["text"].startswith("This patcher is too old."))

    def test_a_newer_patcher_beside_the_patch_and_nothing_once_installed(self):
        told = self.notice(release(patcher="9.0.0"))
        self.assertEqual(told["text"], f"Patch {NEWER_PATCH} is available. You have {CARRIED}. Patcher 9.0.0 is "
                                       "available too.")
        self.assertTrue(pcupdates.console_line(told).endswith("Download: https://example.org/r"))
        self.assertIsNone(self.notice(release(), own_patch=NEWER_PATCH))   # the installed patch is the newest


# -- the checks of a bundle ---------------------------------------------------------------------------

def raw_zip(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


class CheckTests(unittest.TestCase):
    def refused(self, data: bytes, signature: str = GOOD, **options) -> str:
        options.setdefault("key", STUB_KEY)
        with self.assertRaises(pcpatches.PatchRefused) as caught:
            pcpatches.check(data, signature, options.pop("key"), verify=stub_verify, **options)
        return str(caught.exception)

    def test_a_good_bundle(self):
        listing, files = pcpatches.check(make_bundle(), GOOD, STUB_KEY, verify=stub_verify)
        self.assertEqual(listing["patch_version"], NEWER_PATCH)
        self.assertEqual(files, bundle_files())

    def test_the_refusals_in_the_phone_patchers_words(self):
        data = make_bundle()
        self.assertEqual(self.refused(data, "bad"), "The patch's signature does not verify.")
        self.assertEqual(self.refused(data, ""), "The patch's signature does not verify.")
        self.assertEqual(self.refused(data, key=None), "This patcher has no key to check patches with.")
        self.assertEqual(self.refused(make_bundle(min_patcher="9.0.0")), "This patch needs patcher 9.0.0 or newer.")
        self.assertEqual(self.refused(make_bundle(games=("2.6.0",))), f"This patch is not for game {GAME}.")
        self.assertIn("lacks files a build needs: k2c/pcpatcher.py",
                      self.refused(make_bundle(files={k: v for k, v in bundle_files().items()
                                                      if k != "k2c/pcpatcher.py"})))
        self.assertEqual(self.refused(data, expected="0.9.9"),
                         f"The downloaded patch is {NEWER_PATCH}, not the patch 0.9.9 the release file names.")
        self.assertEqual(self.refused(b"not a zip"), "The patch's manifest cannot be read.")
        self.assertEqual(self.refused(raw_zip({"k2c/a.py": b"x"})), "The patch has no manifest.")

    def test_files_that_are_not_the_manifests_are_refused(self):
        listing = json.loads(zipfile.ZipFile(io.BytesIO(make_bundle())).read("patch.json"))
        files = bundle_files()
        changed = dict(files, **{"k2c/pcpatcher.py": b"something else"})
        self.assertEqual(self.refused(raw_zip({"patch.json": json.dumps(listing).encode(), **changed})),
                         "A file of the patch is not what its manifest says.")
        one_less = {k: v for k, v in files.items() if k != "parts/mod/plan.d/a.json"}
        self.assertEqual(self.refused(raw_zip({"patch.json": json.dumps(listing).encode(), **one_less})),
                         "The patch's files are not the ones its manifest lists.")
        one_more = dict(files, **{"k2c/extra.py": b"x"})
        self.assertEqual(self.refused(raw_zip({"patch.json": json.dumps(listing).encode(), **one_more})),
                         "The patch's files are not the ones its manifest lists.")


# -- the install --------------------------------------------------------------------------------------

class InstallTests(Home):
    def current(self):
        return pcpatches.current(self.home, STUB_KEY, verify=stub_verify)

    def test_an_installed_bundle_is_the_patch_builds_use(self):
        self.assertEqual(self.current()["source"], "built-in")
        listing = self.install(make_bundle())
        self.assertEqual(listing["patch_version"], NEWER_PATCH)
        now = self.current()
        self.assertEqual((now["version"], now["source"]), (NEWER_PATCH, "downloaded"))
        folder = self.home / "patch" / "current"
        self.assertEqual(Path(now["parts"]), folder / "parts")
        self.assertEqual(Path(now["code"]), folder)
        self.assertEqual((folder / "k2c" / "pcpatcher.py").read_bytes(), bundle_files()["k2c/pcpatcher.py"])
        self.assertEqual(sorted(p.name for p in (self.home / "patch").iterdir()), ["current"])   # no new/, no old/

    def test_a_refused_bundle_leaves_the_patch_in_use(self):
        self.install(make_bundle())
        before = (self.home / "patch" / "current" / "bundle.zip").read_bytes()
        for bad in (dict(data=make_bundle(NEXT_PATCH, min_patcher="9.0.0")), dict(data=make_bundle(NEXT_PATCH, games=("x",)))):
            with self.assertRaises(pcpatches.PatchRefused):
                self.install(bad["data"])
        with self.assertRaises(pcpatches.PatchRefused):
            pcpatches.install(make_bundle(NEXT_PATCH), "bad", self.home, STUB_KEY, verify=stub_verify)
        self.assertEqual((self.home / "patch" / "current" / "bundle.zip").read_bytes(), before)
        self.assertEqual(self.current()["version"], NEWER_PATCH)

    def test_rollback_keeps_the_old_patch_when_the_new_one_cannot_be_put_in_place(self):
        self.install(make_bundle())
        calls = []

        def failing(source, target):
            calls.append((Path(source).name, Path(target).name))
            if len(calls) == 2:                        # current -> old went, new -> current fails
                raise PermissionError("in use")
            os.replace(source, target)
        with self.assertRaises(pcpatches.PatchRefused) as caught:
            self.install(make_bundle(NEXT_PATCH), replace=failing)
        self.assertEqual(str(caught.exception), "The patch could not be put in place.")
        self.assertEqual(calls, [("current", "old"), ("new", "current")])
        self.assertEqual(self.current()["version"], NEWER_PATCH)       # the old one, back and still good
        self.assertEqual(sorted(p.name for p in (self.home / "patch").iterdir()), ["current"])

    def test_an_install_that_stopped_halfway_is_mended(self):
        self.install(make_bundle())
        os.replace(self.home / "patch" / "current", self.home / "patch" / "old")    # the process ended here
        self.assertEqual(self.current()["version"], NEWER_PATCH)

    def test_a_changed_or_older_installed_patch_is_not_used(self):
        self.install(make_bundle())
        target = self.home / "patch" / "current" / "k2c" / "phonebuild.py"
        target.write_bytes(b"changed afterwards")
        now = self.current()
        self.assertEqual((now["source"], now["unused"]), ("built-in", "The downloaded patch's files were changed."))
        self.install(make_bundle(CARRIED))
        now = self.current()
        self.assertEqual(now["source"], "built-in")
        self.assertIn("is not newer than this patcher's own", now["unused"])
        # A patcher with another key (or none) does not take it.
        self.install(make_bundle())
        self.assertEqual(pcpatches.current(self.home, None, verify=stub_verify)["source"], "built-in")
        self.assertEqual(pcpatches.current(self.home, STUB_KEY, verify=lambda *a: False)["source"], "built-in")
        # A __pycache__ beside the code is no change.
        (self.home / "patch" / "current" / "k2c" / "__pycache__").mkdir()
        (self.home / "patch" / "current" / "k2c" / "__pycache__" / "x.pyc").write_bytes(b"x")
        self.assertEqual(self.current()["source"], "downloaded")


# -- the download -------------------------------------------------------------------------------------

class BundleServer(http.server.BaseHTTPRequestHandler):
    files: dict = {}
    seen: list = []

    def do_GET(self):
        type(self).seen.append((self.path, dict(self.headers)))
        data = self.files.get(self.path)
        if data is None:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


class LocalBundleServer(Home):
    def setUp(self):
        super().setUp()
        BundleServer.files, BundleServer.seen = {}, []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), BundleServer)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def offer(self, data: bytes, path: str = "/b.zip", signature: str = GOOD, served: bytes | None = None) -> dict:
        BundleServer.files[path] = data if served is None else served
        return {"patch": NEWER_PATCH, "url": self.base + path, "bytes": len(data),
                "sha256": hashlib.sha256(data).hexdigest(), "signature": signature}

    def fetch(self, offer, **options):
        return pcpatches.fetch_and_install(offer, self.home, STUB_KEY, verify=stub_verify, **options)


class DownloadTests(LocalBundleServer):
    def test_download_check_and_install(self):
        data = make_bundle()
        progress = []
        listing = self.fetch(self.offer(data), progress=lambda done, total: progress.append((done, total)))
        self.assertEqual(listing["patch_version"], NEWER_PATCH)
        self.assertEqual(progress[-1], (len(data), len(data)))
        path, headers = BundleServer.seen[0]
        self.assertEqual(path, "/b.zip")
        self.assertEqual(headers["User-Agent"], "K2C-Patcher")      # nothing of the player or this computer
        self.assertNotIn(OWN, json.dumps(BundleServer.seen))

    def test_the_signature_beside_the_bundle_when_the_release_file_has_none(self):
        data = make_bundle()
        BundleServer.files["/b.zip.sig"] = GOOD.encode() + b"\n"
        self.fetch(self.offer(data, signature=""))
        self.assertEqual([path for path, _ in BundleServer.seen], ["/b.zip", "/b.zip.sig"])

    def test_a_wrong_file_is_refused_and_nothing_changes(self):
        data = make_bundle()
        other = make_bundle(NEXT_PATCH)
        cases = [(self.offer(data, served=other[:len(data)].ljust(len(data), b"\0")),
                  "The downloaded patch is not the file the release file names."),
                 (self.offer(data, "/big.zip", served=data + b"more"), "The patch is larger than the release file says."),
                 (dict(self.offer(data, "/c.zip"), url=self.base + "/missing.zip"),
                  "The patch could not be downloaded (HTTP 404)."),
                 (self.offer(data, "/s.zip", signature="bad"), "The patch's signature does not verify.")]
        for offer, words in cases:
            with self.assertRaises(pcpatches.PatchRefused, msg=words) as caught:
                self.fetch(offer)
            self.assertEqual(str(caught.exception), words)
        self.assertFalse((self.home / "patch" / "current").exists())


# -- the commands ------------------------------------------------------------------------------------

class CommandTests(LocalBundleServer):
    def setUp(self):
        super().setUp()
        self.data = make_bundle()
        BundleServer.files["/b.zip"] = self.data
        value = release(data=self.data, url="https://example.org/k2c/b.zip")
        BundleServer.files["/release.json"] = json.dumps(value).encode()
        pcupdates.save_settings(self.home, release_url=self.base + "/release.json", server="none")
        # The release file names https://; the stub fetch sends it to the local stand-in.
        download = pcpatches.http_download
        self.fetch_bundle = lambda url, limit, progress=None: download(
            url.replace("https://example.org/k2c", self.base), limit, progress)
        for name, value in (("key_file", lambda: STUB_KEY), ("key_id", lambda key=...: KEY_ID),
                            ("_verify", stub_verify)):
            patcher = unittest.mock.patch.object(pcpatches, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_updates_patch_downloads_only_when_asked(self):
        check = pcupdates.Check(self.home)
        said = []
        pcupdates.at_start(home=self.home, say=said.append)
        self.assertEqual([path for path, _ in BundleServer.seen], ["/release.json"])   # told, nothing downloaded
        self.assertTrue(said[0].startswith(f"Patch {NEWER_PATCH} is available."), said)
        self.assertEqual(pcupdates.patch_command(check, said.append, fetch=self.fetch_bundle), 0)
        self.assertEqual([path for path, _ in BundleServer.seen], ["/release.json", "/b.zip"])
        self.assertEqual(said[-1], f"Patch {NEWER_PATCH} is installed. Builds use it from now on.")
        self.assertEqual(pcpatches.current(self.home)["version"], NEWER_PATCH)
        self.assertEqual(pcupdates.patch_command(check, said.append), 0)       # nothing newer now
        self.assertEqual(said[-1], f"No newer patch: builds use patch {NEWER_PATCH}.")
        self.assertIsNone(check.notice())

    def test_a_refusal_names_the_patch_that_stays(self):
        check = pcupdates.Check(self.home)
        BundleServer.files["/b.zip"] = self.data[:20] + bytes([self.data[20] ^ 1]) + self.data[21:]
        with self.assertRaises(pcpatcher.ToolError) as caught:
            pcupdates.patch_command(check, lambda _: None, fetch=self.fetch_bundle)
        self.assertEqual(str(caught.exception), "The downloaded patch is not the file the release file names. The "
                                                f"patcher keeps building patch {CARRIED}.")

    def test_off_asks_nobody_and_a_too_new_patch_is_not_downloaded(self):
        pcupdates.save_settings(self.home, update_check=False)
        said = []
        self.assertEqual(pcupdates.patch_command(pcupdates.Check(self.home), said.append), 1)
        self.assertEqual(BundleServer.seen, [])
        pcupdates.save_settings(self.home, update_check=True)
        BundleServer.files["/release.json"] = json.dumps(release(data=self.data, min_patcher="9.0.0")).encode()
        self.assertEqual(pcupdates.patch_command(pcupdates.Check(self.home), said.append), 1)
        self.assertTrue(said[-1].startswith(f"Patch {NEWER_PATCH} needs patcher 9.0.0 or newer. You have {OWN}."))
        self.assertEqual([path for path, _ in BundleServer.seen], ["/release.json"])

    def test_the_wizard_asks_first(self):
        told = pcupdates.Check(self.home).notice()
        said = []
        pcupdates.offer_in_wizard(told, ask=lambda prompt: said.append(prompt) or "n", say=said.append, home=self.home)
        self.assertIn(f"Download patch {NEWER_PATCH}", said[0])
        self.assertEqual(said[1], f"Building with patch {CARRIED}.")
        self.assertEqual([path for path, _ in BundleServer.seen], ["/release.json"])
        with unittest.mock.patch.object(pcpatches, "http_download", self.fetch_bundle):
            pcupdates.offer_in_wizard(told, ask=lambda prompt: "", say=said.append, home=self.home)
        self.assertEqual(said[-1], f"Patch {NEWER_PATCH} is installed. Builds use it from now on.")

    def test_the_updates_command_says_which_patch_builds_use(self):
        out = io.StringIO()
        with unittest.mock.patch.dict(os.environ, {"K2C_PATCHER_HOME": str(self.home)}), \
                unittest.mock.patch("sys.stdout", out):
            self.assertEqual(pcpatcher.main(["updates"]), 0)
        self.assertIn(f"Builds use this patcher's own patch {CARRIED}. Patch downloads: on, only when you ask.",
                      out.getvalue())


# -- the build -----------------------------------------------------------------------------------------

class BuildTests(Home):
    def test_the_stages_get_the_patchs_parts_and_code_and_keep_the_patchers_tools(self):
        pcpatches.install(make_bundle(), GOOD, self.home, STUB_KEY, verify=stub_verify)
        shipped = self.home / "shipped-parts"
        (shipped / "phonepatch").mkdir(parents=True)
        seen = {}

        def stages(config_path, console, isolated, wait_for_memory, web=False, code=None):
            config = json.loads(Path(config_path).read_text(encoding="utf-8"))
            seen.update(config=config, code=code, command=pcpatcher.stage_command("patch", config_path, web, code))
            out = Path(config["out"])
            out.mkdir(parents=True, exist_ok=True)
            (out / f"k2c-port-{GAME}-{NEWER_PATCH}.apk").write_bytes(b"apk")
            return {"stages": {}, "audit": {"outside_the_patcher": []}}

        lines = []
        console = pcpatcher.Console()
        console.line = lines.append
        with unittest.mock.patch.dict(os.environ, {"K2C_PATCHER_HOME": str(self.home)}), \
                unittest.mock.patch.object(pcpatches, "key_file", lambda: STUB_KEY), \
                unittest.mock.patch.object(pcpatches, "_verify", stub_verify), \
                unittest.mock.patch.object(pcpatcher, "default_parts", lambda: shipped), \
                unittest.mock.patch.object(pcpatcher, "prepare_source", return_value=(self.home / "depot", [])), \
                unittest.mock.patch.object(pcpatcher, "provision",
                                           return_value={"bytes_downloaded": 0, "bytes_on_disk": 0}) as provided, \
                unittest.mock.patch.object(pctools.Tools, "missing", return_value=[]), \
                unittest.mock.patch.object(pcpatcher, "run_stages", stages):
            report = pcpatcher.build("android", self.home / "out" / "game.apk", server=None, accept_terms=True,
                                     console=console)
        folder = (self.home / "patch" / "current").resolve()
        self.assertEqual(report["patch"], {"version": NEWER_PATCH, "source": "downloaded"})
        self.assertIn(f"building with the downloaded patch {NEWER_PATCH}", lines)
        self.assertEqual(Path(seen["config"]["parts"]), folder / "parts")
        self.assertEqual(Path(seen["config"]["tools"]["phonepatch"]), (shipped / "phonepatch").resolve())
        self.assertEqual(provided.call_args[0][1], shipped)               # Unity's lists and the key maker
        self.assertEqual(Path(seen["code"]).resolve(), folder)
        self.assertEqual(seen["command"][-2:], ["--patch-code", str(seen["code"])])
        self.assertEqual(Path(report["apk"]["path"]).name, "game.apk")

    def test_given_parts_and_no_download_use_this_patchers_own(self):
        self.assertEqual(pcpatcher.patch_for_build(self.home, True)["source"], "built-in")
        self.assertEqual(pcpatcher.patch_for_build(self.home, False)["source"], "built-in")
        self.assertNotIn("--patch-code", pcpatcher.stage_command("patch", Path("c.json")))

    def test_a_stage_runs_the_patchs_own_code(self):
        code = self.home / "code"
        (code / "k2c").mkdir(parents=True)
        (code / "k2c" / "__init__.py").write_text("", encoding="utf-8")
        marker = self.home / "ran.json"
        (code / "k2c" / "pcpatcher.py").write_text(
            "import json, sys\nfrom pathlib import Path\n\n\ndef main(argv):\n"
            f"    Path({str(marker)!r}).write_text(json.dumps({{'argv': argv, 'file': __file__, "
            "'bytecode': sys.dont_write_bytecode}), encoding='utf-8')\n    return 7\n", encoding="utf-8")
        command = pcpatcher.stage_command("compile", self.home / "c.json", True, code)
        ran = subprocess.run(command, cwd=str(ROOT), capture_output=True, text=True, timeout=120)
        self.assertEqual(ran.returncode, 7, ran.stderr)
        seen = json.loads(marker.read_text(encoding="utf-8"))
        self.assertEqual(seen["argv"], ["stage", "compile", "--config", str(self.home / "c.json"), "--web"])
        self.assertEqual(Path(seen["file"]).resolve(), (code / "k2c" / "pcpatcher.py").resolve())
        self.assertTrue(seen["bytecode"])
        self.assertFalse((code / "k2c" / "__pycache__").exists())
        missing = subprocess.run(pcpatcher.stage_command("compile", self.home / "c.json", False, self.home / "none"),
                                 cwd=str(ROOT), capture_output=True, text=True, timeout=120)
        self.assertEqual(missing.returncode, 1)
        self.assertIn("holds no patch code", missing.stderr)


# -- the window ---------------------------------------------------------------------------------------

def stand_in_offer() -> dict:
    """A release file the stand-in engine takes as offering a patch (its made-up key signed it)."""
    return release(key_id=pcengine.STAND_IN_KEY_ID)


class WindowFlowTests(unittest.TestCase):
    def test_the_offer_the_update_and_its_end(self):
        flow = pcgui.Flow(outputs={"android": "a", "web": "w", "both": "b"})
        told = pcupdates.notice(release(), key_id=KEY_ID)
        flow.on_event("update", {"job": "updates", "notice": told})
        self.assertTrue(flow.update["offer"])
        self.assertTrue(flow.can_update())
        self.assertEqual(flow.primary(), ("Start", True, "next"))
        flow.start_patch()
        self.assertFalse(flow.can_update())
        self.assertEqual(flow.primary(), ("Start", False, None))             # no build while a patch comes
        flow.on_event("download", {"job": "patch", "done": 2048, "total": 4096, "text": "the patch"})
        self.assertEqual(flow.patch_detail, f"Downloading patch {NEWER_PATCH}: 2 of 4 KB")
        flow.on_event("failed", {"job": "patch", "text": "The patch's signature does not verify. The patcher keeps "
                                                         "building patch 0.1.0."})
        self.assertEqual(flow.patching, "failed")
        self.assertTrue(flow.can_update())                                   # it may be tried again
        flow.start_patch()
        flow.on_event("done", {"job": "patch", "result": {"patch": NEWER_PATCH, "text": "Patch is installed."}})
        self.assertEqual((flow.patching, flow.update["offer"], flow.update["text"]), ("done", False, "Patch is installed."))
        self.assertEqual(flow.primary(), ("Start", True, "next"))
        self.assertEqual(flow.screen, "start")

    def test_news_that_is_no_offer_has_no_update(self):
        flow = pcgui.Flow(outputs={"android": "a", "web": "w", "both": "b"})
        flow.on_event("update", {"job": "updates", "notice": pcupdates.notice(release(min_patcher="9.0.0"),
                                                                              key_id=KEY_ID)})
        self.assertFalse(flow.can_update())
        too_old = {"text": "This patcher is too old.", "too_old": True, "update": True}
        flow.on_event("update", {"job": "updates", "notice": too_old})
        self.assertFalse(flow.can_update())


class WindowUpdate(unittest.TestCase):
    """The start screen of a real (hidden) window with the stand-in engine in the console program:
    the line, Update, the made-up download and the line afterwards. Nothing is fetched."""

    def test_update_on_the_start_screen(self):
        state = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, state, True)
        engine = pcgui.ChildEngine.stand_in(state / "stand-in.json", release=stand_in_offer())
        window = pcgui.Window(engine, hidden=True)
        seen = {}

        def look(driver):
            seen["text"] = window.start_update_text.cget("text")
            seen["button"] = bool(window.start_update_button.winfo_manager())
            seen["state"] = window.flow.patching
            window._shut()
        steps = [["wait", "update", 60], ["sleep", 0.2], ["press", "update-patch"], ["wait", "patched", 60]]
        driver = pcgui.Driver(window, steps, None, look)
        driver.start()
        window.root.mainloop()
        self.assertIsNone(driver.failure, driver.failure)
        self.assertEqual(seen["state"], "done")
        self.assertEqual(seen["text"], f"Patch {NEWER_PATCH} is installed. Builds use it from now on.")
        self.assertFalse(seen["button"])
        self.assertIn(("patch", {}), engine.calls)


# -- the real signature ---------------------------------------------------------------------------------

@unittest.skipUnless(crypto(), "the Python package 'cryptography' is not installed")
class SignedTests(LocalBundleServer):
    def setUp(self):
        super().setUp()
        (ROOT / "work").mkdir(exist_ok=True)
        keys = Path(tempfile.mkdtemp(prefix="test-pc-patch-key-", dir=ROOT / "work"))
        self.addCleanup(shutil.rmtree, keys, True)
        self.private, self.public = patchbundle.keygen(keys / "key")
        _, self.other_public = patchbundle.keygen(keys / "other")

    def test_a_bundle_signed_with_the_key_built_in_and_no_other(self):
        data = make_bundle()
        signature = patchbundle.sign(data, self.private)
        listing = pcpatches.fetch_and_install(self.offer(data, signature=signature), self.home, self.public)
        self.assertEqual(listing["patch_version"], NEWER_PATCH)
        self.assertEqual(pcpatches.current(self.home, self.public)["source"], "downloaded")
        self.assertEqual(pcpatches.current(self.home, self.other_public)["source"], "built-in")
        newer = make_bundle(NEXT_PATCH)
        with self.assertRaises(pcpatches.PatchRefused):
            pcpatches.fetch_and_install(self.offer(newer, "/n.zip", signature=patchbundle.sign(newer, self.private)),
                                        self.home, self.other_public)
        with self.assertRaises(pcpatches.PatchRefused):              # signed over other bytes
            pcpatches.fetch_and_install(self.offer(newer, "/m.zip", signature=signature), self.home, self.public)
        self.assertEqual(pcpatches.current(self.home, self.public)["version"], NEWER_PATCH)

    def test_the_key_id_and_the_offer(self):
        ours = pcpatches.key_id(self.public)
        self.assertEqual(ours, patchbundle.key_id(self.private))
        self.assertIsNone(pcpatches.key_id(None))
        value = release(key_id=patchbundle.key_id(self.other_public))
        self.assertFalse(pcupdates.notice(value, key_id=ours)["update"])             # another key signed it
        self.assertTrue(pcupdates.notice(release(key_id=ours), key_id=ours)["update"])
        with unittest.mock.patch.dict(os.environ, {pcpatches.KEY_ENVIRONMENT: str(self.public)}):
            self.assertEqual(pcpatches.key_file(), self.public)
            self.assertEqual(pcpatches.key_id(), ours)
        with unittest.mock.patch.dict(os.environ, {pcpatches.KEY_ENVIRONMENT: ""}):
            self.assertIsNone(pcpatches.key_file())

    def test_the_window_job_with_the_real_engine(self):
        """The window's Update as the console program does it (``Engine.update_patch``), with the key
        named by ``K2C_PATCH_KEY`` (a build from source), a release file and a bundle from the local
        stand-in, the real signature check."""
        data = make_bundle()
        signature = patchbundle.sign(data, self.private)
        BundleServer.files["/b.zip"] = data
        value = release(data=data, url=self.base + "/b.zip", key_id=pcpatches.key_id(self.public), signature=signature)
        BundleServer.files["/release.json"] = json.dumps(value).encode()
        pcupdates.save_settings(self.home, release_url=self.base + "/release.json", server="none")
        # An offer needs an https:// bundle address; the local stand-in is let through as one. That
        # cannot be done inside the console program, so the real engine's job runs in this process
        # (the code the console program's ``frontend patch`` runs).
        posted = []
        console = pcgui.GuiConsole(lambda kind, **fields: posted.append((kind, fields)), "patch")
        engine = pcengine.Engine(storage=self.home)
        with unittest.mock.patch.dict(os.environ, {pcpatches.KEY_ENVIRONMENT: str(self.public)}), \
                unittest.mock.patch.object(pcupdates, "_https", lambda address: address if isinstance(address, str)
                                           and address.startswith(("https://", "http://127.0.0.1")) else ""):
            result = engine.update_patch(console)
        self.assertEqual(result, {"patch": NEWER_PATCH, "text": f"Patch {NEWER_PATCH} is installed. Builds use it "
                                                                "from now on."})
        self.assertTrue(any(kind == "download" for kind, _ in posted))
        self.assertEqual(pcpatches.current(self.home, self.public)["version"], NEWER_PATCH)


if __name__ == "__main__":
    unittest.main()
