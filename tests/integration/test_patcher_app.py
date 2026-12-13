# SPDX-License-Identifier: AGPL-3.0-or-later
"""The phone patcher app (apps/android-patcher) on a device, with its stand-in pipeline.

Opt-in, because it installs an app and clears that app's data: pick the device with K2C_DEVICE and
switch the run on:

    K2C_PATCHER_APP=1 K2C_DEVICE=emulator-5554 python -m unittest tests.integration.test_patcher_app -v

What it does: builds the debuggable APK (k2c/patcherapp.py), installs it, and walks the five
steps by touch: what to build, the sign-in (against a made-up Steam inside the test build; no
account is ever used), the "download it yourself" step with a copy that fails the file check and
is used after the warning, the download step with Unity's consent box, the server step (its check
asks a stand-in on this PC, never a real server), and the build with the warning on a phone with
little memory. It then runs the stand-in pipeline to the result screen, reads the progress ring
and the technical panel, kills the app's process in the middle of a stage and checks that the run
goes on where it stopped, makes a stage fail and tries again, stops a run, saves the browser
build through Android's file picker, and takes a signed patch bundle from the stand-in server
(a bundle signed with another key is refused). Progress is read from the screen with
``uiautomator dump`` (the screens' Compose test tags are exposed as resource ids); the run's own
record (``files/run/state.json``) is read with ``run-as``.

The warning for little memory is expected on a device that reports up to 4.5 GB; on a bigger
device that check is skipped. Screenshots, every screen in light and dark among them, go to
``work/reports/patcher-app/``.

The progress screen changes twice a second, and ``uiautomator dump`` waits for an idle screen:
the test asks the app to hold its screens still for a few seconds (extra ``hold_still``) before a
dump of that screen.
"""
import hashlib
import http.server
import json
import os
import re
import tempfile
import threading
import time
import unittest
import xml.etree.ElementTree as ElementTree
import zipfile
from pathlib import Path

from k2c import patchbundle, patcherapp
from k2c.androidsdk import ToolError
from k2c.build import PORT_VERSION
from k2c.device import Device
from k2c.version import RELAY_PROTOCOL

# The game and patch versions the app is built with (patcherapp.build: the pinned depot's file list
# and the tree's patch version).
APP_GAME_VERSION = json.loads((patcherapp.DATA_DIR / f"depot-{patcherapp.GAME_MANIFEST}.json")
                              .read_text(encoding="utf-8"))["game_version"]

ROOT = Path(__file__).resolve().parents[2]
REPORT = ROOT / "work" / "reports" / "patcher-app"
WORK = ROOT / "work" / "patcher-app"
PACKAGE = patcherapp.PACKAGE
COMPONENT = f"{PACKAGE}/.MainActivity"
GAME_PACKAGE = "org.k2c.port"
DUMP = "/data/local/tmp/k2c-patcher-ui.xml"
MARKER = "KingdomTwoCrowns.app/Contents/Resources/Data/Managed/Assembly-CSharp.dll"
BUNDLE = "/sdcard/Download/game.k2cweb"     # the name is kept: the picker is asked for no file type
SHARED = "/sdcard/Download/K2C_Patcher"       # the public folder of the game files and results (Shared.java)
EXTERNAL_FILES = f"/sdcard/Android/data/{PACKAGE}/files"


#: The only hosts under the project's domain that the repository may name.
PUBLIC_HOSTS = {"k2c.911bob.dev", "play.k2c.911bob.dev"}


def assert_public_hosts_only(test: unittest.TestCase, text: str) -> None:
    """Every name under the project's domain in ``text`` is one of the public ones."""
    for host in re.findall(r"[a-z0-9.-]*911bob\.dev", text.lower()):
        test.assertIn(host, PUBLIC_HOSTS, "a host that is not public")


def pick_device():
    if os.environ.get("K2C_PATCHER_APP") != "1":
        return None, "set K2C_PATCHER_APP=1 (and K2C_DEVICE) to run the patcher app on a device; it clears the app's data"
    if not os.environ.get("K2C_DEVICE"):
        return None, "K2C_DEVICE names no device"
    try:
        return Device.pick(), ""
    except ToolError as error:
        return None, f"no device: {error}"


DEVICE, REASON = pick_device()


class Screen:
    """The screen as ``uiautomator dump`` sees it, and touches on it."""

    def __init__(self, device: Device):
        self.device = device
        width, height = re.search(r"(\d+)x(\d+)", device.shell("wm size")).groups()
        self.width, self.height = int(width), int(height)

    def dump(self, hold: bool = False) -> list[dict]:
        for _ in range(4):
            if hold:
                self.device.shell(f"am start -n {COMPONENT} --ei hold_still 8")
                time.sleep(0.8)
            text = self.device.shell(f"rm -f {DUMP}; uiautomator dump {DUMP} >/dev/null 2>&1; cat {DUMP}", timeout=60)
            if text.lstrip().startswith("<?xml"):
                break
            time.sleep(1)
        else:
            raise AssertionError(f"no UI dump from the device: {text[:200]}")
        nodes = []
        for element in ElementTree.fromstring(text).iter("node"):
            left, top, right, bottom = (int(v) for v in re.findall(r"\d+", element.get("bounds", "[0,0][0,0]")))
            nodes.append({"text": element.get("text", ""), "id": element.get("resource-id", "").split("/")[-1],
                          "desc": element.get("content-desc", ""), "class": element.get("class", ""),
                          "package": element.get("package", ""), "box": (left, top, right, bottom),
                          "enabled": element.get("enabled", "true") == "true"})
        return nodes

    def visible(self, node: dict) -> bool:
        left, top, right, bottom = node["box"]
        return right > left and bottom - top >= 20 and bottom <= self.height - 40 and top >= 0

    @staticmethod
    def matches(node: dict, id=None, text=None, contains=None, desc=None) -> bool:
        return ((id is None or node["id"] == id) and (text is None or node["text"] == text)
                and (contains is None or contains in node["text"]) and (desc is None or desc in node["desc"]))

    def find(self, nodes: list[dict], **query) -> dict | None:
        return next((node for node in nodes if self.matches(node, **query)), None)

    def wait(self, timeout: float = 25, hold: bool = False, **query) -> dict:
        """The first node that matches, scrolling down when it is not on screen yet."""
        deadline = time.monotonic() + timeout
        swipes = 0
        nodes = []
        while True:
            nodes = self.dump(hold)
            node = self.find(nodes, **query)
            if node is not None and self.visible(node):
                return node
            if time.monotonic() > deadline:
                raise AssertionError(f"not on screen: {query}; texts: {[n['text'] for n in nodes if n['text']][:40]}")
            if swipes < 8 and any(n["class"].endswith("ScrollView") for n in nodes):
                self.swipe_up()
                swipes += 1
            else:
                time.sleep(1)

    def hide_keyboard(self) -> None:
        """Close the on-screen keyboard if it is up (BACK would leave the screen when it is not)."""
        if "mInputShown=true" in self.device.shell("dumpsys input_method | grep mInputShown"):
            self.device.shell("input keyevent KEYCODE_BACK")
            time.sleep(0.8)

    def swipe_up(self) -> None:
        middle = self.width // 2
        # Slow, so that the list does not fling on: wait() must not scroll past what it looks for.
        self.device.shell(f"input swipe {middle} {int(self.height * 0.72)} {middle} {int(self.height * 0.32)} 1200")
        time.sleep(0.6)

    def tap(self, node: dict) -> None:
        left, top, right, bottom = node["box"]
        self.device.shell(f"input tap {(left + right) // 2} {(top + bottom) // 2}")
        time.sleep(0.7)

    def tap_on(self, timeout: float = 25, hold: bool = False, **query) -> None:
        self.tap(self.wait(timeout, hold, **query))

    def texts(self, hold: bool = False) -> str:
        return "\n".join(node["text"] for node in self.dump(hold) if node["text"])


class Stub:
    """A server on this PC that stands for the relay's ``/healthz`` and for a release folder
    (``release.json`` and a patch bundle). The device reaches it through ``adb reverse``; nothing
    outside this PC is asked. It counts what was asked and keeps the conditions sent."""

    def __init__(self, device: Device):
        self.device = device
        self.files: dict[str, bytes] = {}
        self.asked: list[tuple[str, str | None]] = []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_GET(self):
                stub.asked.append((self.path, self.headers.get("If-None-Match")))
                if self.path == "/healthz":
                    # A K2C relay's answer (k2c/relaycheck.py): service, version, relay protocol, open.
                    body, tag = json.dumps({"status": "ok", "service": "k2c-relay", "version": "9.9.9-test",
                                            "protocol": RELAY_PROTOCOL, "open": True}).encode(), None
                elif self.path.lstrip("/") in stub.files:
                    body = stub.files[self.path.lstrip("/")]
                    tag = '"' + hashlib.sha256(body).hexdigest()[:16] + '"'
                else:
                    self.send_error(404)
                    return
                if tag is not None and self.headers.get("If-None-Match") == tag:
                    self.send_response(304)
                    self.send_header("ETag", tag)
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "application/json" if self.path.endswith(("json", "healthz")) else "application/zip")
                self.send_header("Content-Length", str(len(body)))
                if tag is not None:
                    self.send_header("ETag", tag)
                self.end_headers()
                self.wfile.write(body)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.address = f"http://127.0.0.1:{self.port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        device.adb("reverse", f"tcp:{self.port}", f"tcp:{self.port}")

    def count(self, path: str) -> int:
        return sum(1 for asked, _ in self.asked if asked == path)

    def close(self) -> None:
        self.device.adb("reverse", "--remove", f"tcp:{self.port}", check=False)
        self.server.shutdown()
        self.server.server_close()


def release_file(game: str, patch: str, url: str, data: bytes, patcher: str, page: str, note: str = "") -> bytes:
    """A release file in the tree's one format (the sample ``apps/site/release.json``): the patcher
    by platform, the patch by game version. The bundle's signature lies beside it (``<url>.sig``)."""
    return json.dumps({
        "patcher": {"version": patcher, "page": page,
                    "android": {"version": patcher, "file": f"k2c-patcher-{patcher}.apk", "url": page + "/patcher.apk",
                                "bytes": 1, "sha256": "0" * 64}},
        "games": {game: {"patch": patch, "protocol": 1, "min_patcher": "0.1.0", "note": note,
                         "bundle": {"url": url, "bytes": len(data), "sha256": hashlib.sha256(data).hexdigest()}}},
    }).encode()


def test_patch_key() -> tuple[Path, Path]:
    """A signing key for patch bundles that exists only for tests, under the work folder."""
    folder = WORK / "test-patch-key"
    if not (folder / "private.pem").is_file():
        patchbundle.keygen(folder)
    return folder / "private.pem", folder / "public.pem"


@unittest.skipIf(DEVICE is None, REASON)
class PatcherAppOnDevice(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.device = DEVICE
        REPORT.mkdir(parents=True, exist_ok=True)
        cls.apk = WORK / "k2c-patcher-test.apk"
        abi = cls.device.prop("ro.product.cpu.abi")
        cls.private_key, public_key = test_patch_key()
        # Built with the version check off: from its first start the app asks no real server; test 8
        # turns it on, pointed at the stub on this PC.
        cls.build = patcherapp.build(cls.apk, WORK, abis=(abi,), debuggable=True, say=lambda *_: None, patch_key=public_key,
                                     update_check=False)
        try:
            cls.device.install(cls.apk, PACKAGE, timeout=300)
        except ToolError as error:
            if "UPDATE_INCOMPATIBLE" not in str(error):
                raise
            # A test build signed with another throwaway key is on the device: its data is cleared
            # below anyway, so it is replaced.
            cls.device.shell(f"pm uninstall {PACKAGE}")
            cls.device.install(cls.apk, PACKAGE, timeout=300)
        cls.device.shell(f"pm clear {PACKAGE}")
        cls.device.shell(f"rm -rf {SHARED}")
        cls.device.shell(f"pm grant {PACKAGE} android.permission.POST_NOTIFICATIONS")
        cls.device.shell("cmd uimode night no")
        cls.screen = Screen(cls.device)
        cls.stub = Stub(cls.device)
        cls.ram_gib = int(re.search(r"MemTotal:\s+(\d+)", cls.device.shell("cat /proc/meminfo")).group(1)) / 1048576
        # A game the patcher installed earlier stays (its saves are the player's); the home card
        # then counts it as built, and the tests expect that.
        cls.game_installed = f"package:{GAME_PACKAGE}" in cls.device.shell(f"pm list packages {GAME_PACKAGE}").split()
        cls.report = {"device": cls.device.describe(), "ram_gib": round(cls.ram_gib, 2), "build": cls.build, "checks": {},
                      "game_installed": cls.game_installed}

    @classmethod
    def tearDownClass(cls):
        cls.device.stop(PACKAGE)
        cls.stub.close()
        cls.device.shell("cmd uimode night no")
        cls.device.shell(f"rm -rf {DUMP} {BUNDLE} {EXTERNAL_FILES}/test-copy.zip {EXTERNAL_FILES}/depot {SHARED}")
        (REPORT / "report.json").write_text(json.dumps(cls.report, indent=1), encoding="utf-8")

    # ---- helpers ----

    def state(self) -> dict | None:
        text = self.device.shell(f"run-as {PACKAGE} cat files/run/state.json 2>/dev/null")
        try:
            return json.loads(text)
        except ValueError:
            return None

    def wait_state(self, what: str, check, timeout: float = 120) -> dict:
        deadline = time.monotonic() + timeout
        state = None
        while time.monotonic() < deadline:
            state = self.state()
            if state is not None and check(state):
                return state
            time.sleep(0.7)
        self.fail(f"the run did not reach: {what}; last state: {json.dumps(state)[:1500]}")

    def tools(self) -> list[str]:
        return [line for line in self.device.shell("ps -A -o PID,ARGS").splitlines() if "libk2cstandin" in line]

    def fresh(self, answers: bool = False) -> None:
        """No run, no results, the app stopped. The signing key is kept; with ``answers`` the
        player's answers and what was downloaded are forgotten too."""
        self.device.stop(PACKAGE)
        # Without the record of earlier stages (files/stages.json) every stage runs again.
        self.device.shell(f"run-as {PACKAGE} rm -rf files/run files/out files/patch files/stages.json shared_prefs/updates.xml")
        if answers:
            self.device.shell(f"run-as {PACKAGE} rm -rf files/depot files/depot.import files/steam files/unity files/tools "
                              f"shared_prefs/choices.xml shared_prefs/switches.xml")
            self.device.shell(f"rm -rf {EXTERNAL_FILES}/depot")
        self.assertEqual(self.tools(), [], "a tool outlived the app")

    def start(self, **extras) -> None:
        # These tests drive the screens and the engine with the stand-in stage list; the real
        # build has its own class below (RealBuildInTheApp).
        extras.setdefault("pipeline", "standin")
        extras.setdefault("release_url", "-")
        # No test asks a real server: the version check is off unless a test points it at the stand-in.
        extras.setdefault("update_check", "0")
        # The test build offers the browser build (a switch); test 1 checks step 1 without it.
        extras.setdefault("browser", "1")
        # The files stay in private storage, where run-as reads them; test 10 uses Download/K2C_Patcher.
        extras.setdefault("storage_private", "1")
        # The game copy is checked against a list of expected files (CopyCheck): the made-up copy
        # of put_depot_skeleton against a made-up list that matches it, else the app's own list
        # (a test of the made-up Steam passes depot_list=fake-steam).
        extras.setdefault("depot_list", getattr(self, "skeleton_list", None) or "-")
        arguments = "".join(f" --es {key} {value}" for key, value in extras.items() if value is not None)
        out = self.device.shell(f"am start -n {COMPONENT}{arguments}")
        self.assertNotIn("Error", out)
        time.sleep(1.5)

    def put_depot_skeleton(self) -> None:
        """An empty stand-in for the game copy: only the marker file's name, no game data. The next
        start() passes a list of expected files that matches it, so the copy passes the check."""
        self.put_skeleton_list()
        self.device.shell(f"run-as {PACKAGE} sh -c 'mkdir -p files/depot/{os.path.dirname(MARKER)} && echo skeleton > files/depot/{MARKER}'")

    def put_skeleton_list(self) -> None:
        """The list of expected files of the skeleton (its one file holds "skeleton" and a newline)."""
        data = b"skeleton\n"
        listing = {"version": 1, "game_version": APP_GAME_VERSION, "manifest": patcherapp.GAME_MANIFEST, "bytes": len(data),
                   "files": [{"path": MARKER, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}]}
        local = WORK / "skeleton-depot-list.json"
        local.write_text(json.dumps(listing), encoding="utf-8")
        self.skeleton_list = self.put_private(local, "skeleton-depot-list.json")
        local.unlink()

    def put_private(self, local: Path, name: str) -> str:
        """A file into the app's private storage, by the app's own user: a folder under Android/data
        that adb makes is closed to the app on some system images."""
        temp = f"/data/local/tmp/{name}"
        self.device.adb("push", str(local), temp)
        self.device.shell(f"chmod 644 {temp}")
        self.device.shell(f"run-as {PACKAGE} sh -c 'mkdir -p files && cp {temp} files/{name}'")
        self.device.shell(f"rm -f {temp}")
        return f"/data/user/0/{PACKAGE}/files/{name}"

    def shot(self, name: str) -> None:
        self.device.screenshot(REPORT / name)

    def text_of(self, id: str, hold: bool = False, timeout: float = 25) -> str:
        return self.screen.wait(timeout, hold, id=id)["text"]

    def wait_text(self, id: str, contains: str, timeout: float = 40, hold: bool = False) -> str:
        """The text of a tagged line once it holds ``contains`` (answers come from worker threads)."""
        deadline = time.monotonic() + timeout
        text = ""
        while time.monotonic() < deadline:
            node = self.screen.find(self.screen.dump(hold), id=id)
            text = node["text"] if node else ""
            if contains in text:
                return text
            time.sleep(1)
        self.fail(f"{id} never said {contains!r}; it says {text!r}")

    def wait_enabled(self, id: str, label: str | None = None, timeout: float = 40) -> None:
        """Wait until a button can be pressed (and says ``label``): what enables it (the copy's state,
        the plan) comes from worker threads, and a tap on a disabled button does nothing."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            node = self.screen.find(self.screen.dump(), id=id)
            if node is not None and node["enabled"] and (label is None or self.label_of(id) == label):
                return
            time.sleep(1)
        self.fail(f"{id} never became enabled" + (f" with {label!r}" if label else ""))

    def label_of(self, id: str, hold: bool = False) -> str:
        """What a button says: Compose gives the button the id and its text to a node inside it."""
        button = self.screen.wait(25, hold, id=id)
        left, top, right, bottom = button["box"]
        for node in self.screen.dump(hold):
            box = node["box"]
            if node["text"] and box[0] >= left and box[1] >= top and box[2] <= right and box[3] <= bottom:
                return node["text"]
        return button["text"]

    def absent(self, **query) -> bool:
        return self.screen.find(self.screen.dump(), **query) is None

    def type_into(self, id: str, text: str, clear: bool = False) -> None:
        self.screen.tap_on(id=id)
        if clear:
            self.device.shell("input keyevent KEYCODE_MOVE_END; input keyevent " + " ".join(["KEYCODE_DEL"] * 48))
        self.device.shell(f"input text {text}")
        self.screen.hide_keyboard()

    def steam_files(self) -> list[str]:
        return self.device.shell(f"run-as {PACKAGE} ls files/steam 2>/dev/null").split()

    def choices(self) -> str:
        return self.device.shell(f"run-as {PACKAGE} cat shared_prefs/choices.xml shared_prefs/switches.xml 2>/dev/null")

    # ---- the tests, in order ----

    def test_1_the_five_steps_by_touch(self):
        screen = self.screen
        self.fresh(answers=True)
        self.start(fake_speed=3, steam_fake=1, browser="0")
        self.assertEqual(self.text_of("screen_title"), "K2C Port Patcher")
        if self.game_installed:
            # The game on the device counts as built: the card says so and offers Build again.
            self.assertEqual(self.text_of("home_state"), "Up to date")
            self.assertTrue(self.text_of("home_installed").startswith("Installed "))
            self.shot("1-home.png")
            screen.tap_on(id="button_build_again")
        else:
            self.assertEqual(self.text_of("home_state"), "Not built yet")
            self.shot("1-home.png")
            screen.tap_on(id="button_primary")

        # Step 1: what to build.
        self.assertEqual(self.text_of("screen_title"), "What do you want to build?")
        self.assertEqual(self.text_of("step_counter"), "Step 1 of 5")
        for choice in ("radio_android", "radio_web", "radio_both"):
            self.assertIsNotNone(screen.wait(id=choice))
        # A build that does not offer the browser build shows it, not selectable, with one line.
        # The build made for these tests offers it (patcherapp.build, browser=True by default), so
        # then the line is absent and Android is chosen by touch.
        if self.build.get("browser"):
            for choice in ("radio_web", "radio_both"):
                self.assertTrue(self.absent(id=f"{choice}_off"), choice)
            screen.tap_on(id="radio_android")
        else:
            for choice in ("radio_web", "radio_both"):
                self.assertEqual(self.text_of(f"{choice}_off"), "Not in this version yet.")
            screen.tap_on(id="radio_web")                # not selectable: Android stays chosen
        self.assertRegex(self.text_of("storage_line"), r"^Needs about \d+ GB free\. You have [\d.]+ GB\.$")
        self.shot("2-target.png")
        screen.tap_on(id="button_primary")
        self.assertIn('<string name="target">android</string>', self.choices())

        # Step 2: a sign-in that Steam refuses (the made-up Steam of the test build; made-up values only).
        self.assertEqual(self.text_of("screen_title"), "Sign in to Steam")
        self.assertEqual(self.text_of("step_counter"), "Step 2 of 5")
        self.assertEqual(self.text_of("password_line"), "Your password goes to Steam only and is not saved.")
        self.type_into("field_account", "wrong_made_up_player")
        self.type_into("field_password", "not-a-real-password")
        screen.tap_on(id="button_primary")
        self.assertIn("did not accept the account name or the password", self.wait_text("status_line", "did not accept"))
        self.assertEqual(self.text_of("field_password").replace("Password", ""), "", "the password field was not emptied")
        self.assertNotIn("session.bin", self.steam_files())
        self.shot("3-sign-in-refused.png")

        # The other step 2: the player brings the files. A copy that is not the expected one is
        # refused first and can be used after a warning; a copy on the device never turns DLC on.
        screen.tap_on(id="button_manual")
        self.assertEqual(self.text_of("screen_title"), "Download it yourself")
        self.assertEqual(self.text_of("cmd_depot"), f"download_depot {patcherapp.GAME_APP} {patcherapp.GAME_DEPOT} {patcherapp.GAME_MANIFEST}")
        self.assertEqual(self.text_of("cmd_console"), "steam://open/console")
        self.assertIsNotNone(screen.wait(id="copy_cmd_depot"))
        self.assertIsNotNone(screen.wait(id="button_zip"))
        self.assertIsNotNone(screen.wait(id="button_folder"))
        self.assertTrue(self.absent(id="button_primary"), "Next is offered without a game copy")
        self.assertTrue(self.absent(id="dlc_line"))
        self.shot("4-download-it-yourself.png")
        with tempfile.TemporaryDirectory() as folder:
            copy = Path(folder) / "test-copy.zip"
            with zipfile.ZipFile(copy, "w") as archive:      # made-up bytes under the game's file names
                archive.writestr(f"depot_{patcherapp.GAME_DEPOT}/{MARKER}", b"not the game's code")
                archive.writestr(f"depot_{patcherapp.GAME_DEPOT}/KingdomTwoCrowns.app/Contents/Info.plist", b"not the game's list")
                archive.writestr(f"depot_{patcherapp.GAME_DEPOT}/readme.txt", b"beside the game")
            private = self.put_private(copy, "test-copy.zip")
        self.start(import_zip=private)
        result = self.wait_text("import_result", "files differ")
        self.assertRegex(result, r"^2 files differ from version \d+\.\d+\.\d+ and \d{3} are missing\. "
                                 r"The build may fail, or the game may not work\.$")
        self.assertTrue(self.absent(id="button_primary"), "Next is offered for a copy that did not pass")
        self.assertNotIn("Assembly-CSharp", self.device.shell(f"run-as {PACKAGE} ls -R files/depot 2>&1"))
        screen.tap_on(id="button_show_files")
        self.assertIsNotNone(screen.wait(text="differs: Contents/Info.plist"))
        self.shot("5-copy-refused.png")
        screen.tap_on(id="button_use_anyway")
        self.assertIsNotNone(screen.wait(text="Build with files that did not pass the check?"))
        self.shot("6-use-anyway-warning.png")
        screen.tap_on(id="dialog_dismiss")
        self.assertNotIn("Assembly-CSharp", self.device.shell(f"run-as {PACKAGE} ls -R files/depot 2>&1"))
        screen.tap_on(id="button_use_anyway")
        screen.tap_on(id="dialog_confirm")
        self.assertEqual(self.text_of("import_bypassed"), "The check was bypassed.")
        self.assertEqual(self.text_of("dlc_line"), "DLC ownership can't be verified this way. You won't be able to access DLC "
                                                  "content. To play with your DLC, go back and sign in with Steam.")
        self.assertIn("Assembly-CSharp.dll", self.device.shell(f"run-as {PACKAGE} ls -R files/depot"))
        self.assertNotIn("readme.txt", self.device.shell(f"run-as {PACKAGE} ls -R files/depot"))
        # The player's word is kept with this copy (CopyCheck.ANYWAY), not as a setting.
        self.assertIn(".k2c-use-anyway.json", self.device.shell(f"run-as {PACKAGE} ls -a files/depot"))
        screen.tap_on(id="button_primary")

        # Step 3: nothing is asked of Unity before the box is ticked.
        self.assertEqual(self.text_of("screen_title"), "Download")
        self.assertEqual(self.text_of("step_counter"), "Step 3 of 5")
        self.assertTrue(screen.wait(id="unity_what")["text"].endswith("These files come from Unity under Unity's terms."))
        self.assertIsNotNone(screen.wait(id="link_unity_terms"))
        self.assertIsNotNone(screen.wait(id="row_game"))
        self.shot("7-download.png")
        screen.tap_on(id="button_primary")
        time.sleep(2)
        self.assertIsNone(self.state(), "the download started without the player's agreement")
        self.assertNotIn('name="unity_consent" value="true"', self.choices())
        screen.tap_on(id="unity_consent")
        self.assertIn('name="unity_consent" value="true"', self.choices())
        screen.tap_on(id="button_primary")
        prepared = self.wait_state("the download step done", lambda s: s["status"] == "done", 90)
        self.assertEqual((prepared["kind"], list(prepared["stages"])), ("prepare", ["source", "tools", "unity"]))
        self.assertTrue(prepared["unity_consent"])
        self.assertEqual(self.wait_text("row_unity_state", "Done"), "Done")
        self.assertEqual(self.device.shell(f"run-as {PACKAGE} ls files/out 2>/dev/null").strip(), "", "the download step built something")
        self.shot("8-downloaded.png")
        screen.tap_on(id="button_primary")

        # Step 4: the server. The default is the project's public one; the check asks /healthz
        # (here: of a stand-in on the test PC, never the public server).
        self.assertEqual(self.text_of("screen_title"), "Server")
        self.assertEqual(self.text_of("step_counter"), "Step 4 of 5")
        self.assertIn("k2c.911bob.dev", self.text_of("field_server"))
        assert_public_hosts_only(self, screen.texts())
        self.type_into("field_server", "127.0.0.1:9", clear=True)
        screen.tap_on(id="button_check")
        self.assertEqual(self.wait_text("server_answer", "No answer"), "No answer from this address.")
        self.assertIsNotNone(screen.wait(id="server_warning"))
        self.shot("9-server-no-answer.png")
        self.type_into("field_server", self.stub.address, clear=True)
        screen.tap_on(id="button_check")
        self.assertEqual(self.wait_text("server_answer", "Reachable"), "Reachable, version 9.9.9-test.")
        self.assertEqual(self.stub.count("/healthz"), 1)
        self.shot("10-server-reachable.png")
        screen.tap_on(id="button_primary")

        # Step 5: the estimate, the warning on a phone with little memory, the start.
        self.assertEqual(self.text_of("screen_title"), "Build")
        self.assertEqual(self.text_of("step_counter"), "Step 5 of 5")
        # The time is told only once this phone is measured: the sample compiles run first (here the
        # stand-in's, which take its seconds times fake_speed), then the figure with its uncertainty.
        line = self.text_of("estimate_line")
        if "Measuring" in line:
            self.assertEqual(line, "This turns the game's code into an app for this phone. Measuring this phone…")
            self.assertEqual(self.label_of("button_primary"), "Start building")
            self.shot("11a-measuring.png")
            self.report["checks"]["measuring_seen"] = True
        line = self.wait_text("estimate_line", "It takes", timeout=60)
        self.assertRegex(line, r"^This turns the game's code into an app for this phone\. It takes "
                               r"(about \d+ to \d+ minutes|about \d+(\.5)? to \d+(\.5)? hours|about \d+ minutes?|under a minute) "
                               r"on this device\.$")
        measured = self.state()
        self.assertEqual((measured["kind"], measured["status"], list(measured["stages"])), ("measure", "done", ["tools", "calibrate"]))
        self.assertEqual(measured["stages"]["calibrate"]["runs"], 1)
        self.assertTrue(measured["stages"]["tools"]["skipped"], "the tools the download step unpacked were unpacked again")
        self.assertAlmostEqual(measured["speed_factor"], 3, delta=1.0)        # the stand-in at fake_speed 3
        self.report["checks"]["estimate_before_the_build"] = line
        device_line = self.text_of("device_line")
        cores = int(re.search(r"(\d+) cores", device_line).group(1))
        expected = patcherapp.device_class(self.ram_gib, cores)
        self.report["checks"]["device_line"] = device_line
        self.shot("11-build-before.png")
        screen.tap_on(id="button_primary")
        if expected["warn"]:
            self.assertEqual(self.text_of("dialog_title"), "This phone has little memory")
            self.assertIn("It can take several hours.", screen.texts())
            self.shot("12-little-memory.png")
            screen.tap_on(id="dialog_dismiss")
            time.sleep(1.5)
            self.assertEqual(self.state()["kind"], "measure", "cancelling the warning started a build")
            screen.tap_on(id="button_primary")
            screen.tap_on(id="dialog_confirm")
            self.report["checks"]["little_memory_warning"] = "shown; Cancel starts nothing, Continue starts the build"
        else:
            self.report["checks"]["little_memory_warning"] = f"not expected on a {expected['title']} device"
        state = self.wait_state("building", lambda s: s["status"] == "running" and s["kind"] == "build", 20)
        self.assertEqual((state["device_class"], state["jobs"], state["target"], state["source"]),
                         (expected["id"], expected["jobs"], "android", "local"))
        # What the download step fetched and step 5 measured is not done again.
        self.assertEqual([stage for stage, value in state["stages"].items() if value["skipped"]],
                         ["source", "tools", "unity", "calibrate"])
        self.assertAlmostEqual(state["speed_factor"], measured["speed_factor"])
        self.assertIn(f"ws://127.0.0.1:{self.stub.port}", self.choices())
        self.assertEqual(self.text_of("screen_title", hold=True), "Build")
        self.assertIsNotNone(screen.wait(hold=True, id="overall_ring"))

    def kill_and_wait(self, stage: str, resumes: int) -> tuple[dict, dict]:
        """Kill the app's process while ``stage`` runs; Android must start the service again by
        itself, and the run must go on with one tool. Returns the state before and after."""
        before = self.state()
        self.assertEqual(before["current"], stage)
        pid = self.device.pid(PACKAGE)
        self.device.shell(f"run-as {PACKAGE} kill -9 {pid}")
        after = self.wait_state(f"taken up again in {stage} by itself",
                                lambda s: s["resumes"] >= resumes and s["status"] == "running" and s["child_pid"] > 0
                                and s["child_pid"] != before["child_pid"], 60)
        self.assertNotEqual(self.device.pid(PACKAGE), pid)
        time.sleep(1.5)
        self.assertEqual(len(self.tools()), 1, f"{stage}: the tool of the dead process was left running beside the new one")
        return before, after

    def test_2_progress_panel_kill_resume_and_result(self):
        screen = self.screen
        self.fresh()
        self.put_depot_skeleton()
        # Long stages: the convert stand-in (cpp) takes 20 s, the compile 62 s.
        self.start(auto=1, target="android", fake_speed=2.5)

        # Kill in the stage that stands for convert (not resumable: it starts again from the beginning).
        self.wait_state("convert under way", lambda s: s["current"] == "cpp" and s["child_pid"] > 0
                        and s["stages"]["cpp"]["status"] == "running", 120)
        time.sleep(4)
        _, after = self.kill_and_wait("cpp", 1)
        self.assertEqual(after["current"], "cpp")
        for stage in ("source", "tools", "unity", "calibrate", "patch"):
            self.assertEqual((after["stages"][stage]["status"], after["stages"][stage]["runs"]), ("done", 1), stage)
        self.assertEqual((after["stages"]["cpp"]["runs"], after["stages"]["cpp"]["resumed_from"]), (2, 0))
        # Opened again, the app shows home, whose card says the build is going on and leads to it.
        self.start()
        self.assertEqual(self.text_of("screen_title", hold=True), "K2C Port Patcher")
        self.assertRegex(self.wait_text("home_state", "Building", hold=True), r"^Building, \d+%$")
        screen.tap_on(hold=True, id="home_card")
        self.assertIn("resumed 1×", self.wait_text("time_text", "resumed", hold=True))
        # The convert stand-in may have ended on the way through home: then the compile is shown.
        self.assertIn(self.text_of("stage_line", hold=True), ("Turn the game's code into C++", "Compile for this phone"))
        self.shot("15b-resumed-in-convert.png")
        # The arrow leads home: its card says the build is going on and leads back to it.
        screen.tap_on(hold=True, id="button_back")
        self.assertRegex(self.wait_text("home_state", "Building", hold=True), r"^Building, \d+%$")
        self.shot("15a-home-building.png")
        screen.tap_on(hold=True, id="home_card")
        self.assertIsNotNone(screen.wait(hold=True, id="overall_ring"))
        # System Back does what the arrow does: home, with the build going on.
        self.device.shell("input keyevent KEYCODE_BACK")
        self.assertRegex(self.wait_text("home_state", "Building", hold=True), r"^Building, \d+%$")
        self.assertEqual(self.state()["status"], "running")
        screen.tap_on(hold=True, id="home_card")
        self.assertIsNotNone(screen.wait(hold=True, id="overall_ring"))

        self.wait_state("compile under way", lambda s: s["current"] == "compile" and s["stages"]["compile"]["done"] >= 200, 120)
        nodes = screen.dump(hold=True)
        by_id = {node["id"]: node for node in nodes if node["id"]}
        # The lower half of the panel is below the fold on a phone-sized screen.
        screen.swipe_up()
        by_id.update({node["id"]: node for node in screen.dump(hold=True) if node["id"] and node["id"] not in by_id})
        self.assertRegex(by_id["overall_text"]["text"], r"^\d+%$")
        self.assertRegex(by_id["overall_ring"]["desc"], r"^overall \d+%$")
        self.assertRegex(by_id["left_text"]["text"], r"^(about .+ left|under a minute left|estimating)$")
        # The stage, its step and share in pills, the item with its counter (each one line, whatever it says).
        self.assertEqual(by_id["stage_line"]["text"], "Compile for this phone")
        self.assertRegex(by_id["stage_count"]["text"], r"^\d+ / \d+$")
        self.assertRegex(by_id["stage_percent"]["text"], r"^\d+%$")
        self.assertEqual(by_id["item_text"]["text"], "compiling")
        self.assertRegex(by_id["item_count"]["text"], r"^[\d,]+ / 937$")
        self.assertRegex(by_id["time_text"]["text"], r"^Elapsed \d:\d\d:\d\d · resumed 1× · last report \d+ s ago$")
        # The technical panel: memory now and at its peak, processor, storage written (cards); free memory, jobs,
        # heat, free storage and the item rate (the details card). Every size in one form (k2c Sizes).
        size = r"[\d,]+(\.\d)? (KB|MB|GB)"
        self.assertRegex(by_id["panel_memory"]["text"], rf"^{size}$")
        self.assertRegex(by_id["panel_peak"]["text"], rf"^peak {size}$")
        self.assertRegex(by_id["panel_cpu"]["text"], r"^\d+%$")
        self.assertRegex(by_id["panel_cores"]["text"], r"^of \d+ cores$")
        self.assertRegex(by_id["panel_storage"]["text"], rf"^{size}$")
        self.assertRegex(by_id["panel_free_memory"]["text"], rf"^{size}$")
        self.assertRegex(by_id["panel_jobs"]["text"], r"^\d+ of \d+ running$")
        self.assertTrue(by_id["panel_heat"]["text"])
        self.assertRegex(by_id["panel_free_storage"]["text"], rf"^{size}$")
        self.assertRegex(by_id["panel_item"]["text"], r"^[\d.]+$")
        self.shot("13-building.png")
        self.report["checks"]["progress_screen"] = {key: by_id[key]["text"] for key in
                                                    ("overall_text", "stage_line", "item_count", "panel_memory",
                                                     "panel_peak", "panel_cpu", "panel_item")}
        number, unit = re.match(r"^peak ([\d,.]+) (KB|MB|GB)$", by_id["panel_peak"]["text"]).groups()
        peak = float(number.replace(",", "")) * {"KB": 1 / 1024, "MB": 1, "GB": 1024}[unit]
        self.assertGreaterEqual(peak, 100, "the panel does not see the tool's memory")

        # Details: every stage with its state, and the log.
        screen.tap_on(hold=True, id="button_details")
        self.assertEqual(self.text_of("screen_title", hold=True), "Details")
        nodes = screen.dump(hold=True)
        self.assertIsNotNone(screen.find(nodes, desc="stage cpp done"))
        self.assertIsNotNone(screen.find(nodes, desc="stage compile running"))
        self.assertTrue(any(n["text"].startswith("Took 0:00:") and "started 2 times" in n["text"] for n in nodes))
        # The later stages and the log are below: wait() scrolls them into view.
        self.assertIsNotNone(screen.wait(hold=True, desc="stage sign pending"))
        screen.wait(hold=True, id="log_text")
        self.assertIn("compiling", self.wait_text("log_text", "compiling", hold=True))
        self.shot("14-details.png")
        self.device.shell("input keyevent KEYCODE_BACK")

        # Kill in the compile stage (resumable: it goes on from the item it had reached).
        before, after = self.kill_and_wait("compile", 2)
        compile_stage = after["stages"]["compile"]
        self.assertEqual(compile_stage["runs"], 2)
        self.assertGreaterEqual(compile_stage["resumed_from"], before["stages"]["compile"]["done"] - 25)
        self.assertGreater(compile_stage["resumed_from"], 0)
        self.assertEqual(after["stages"]["cpp"]["runs"], 2, "a finished stage ran again")
        self.start()
        self.assertRegex(self.wait_text("home_state", "Building", hold=True), r"^Building, \d+%$")
        screen.tap_on(hold=True, id="home_card")
        self.assertIn("resumed 2×", self.wait_text("time_text", "resumed 2", hold=True))
        self.shot("15-resumed-in-compile.png")
        self.report["checks"]["kill_and_resume"] = {
            "convert": "killed 4 s in, started again from the start by itself",
            "compile_killed_at_item": before["stages"]["compile"]["done"], "compile_resumed_from": compile_stage["resumed_from"],
            "service_restarted_by_android": True}

        done = self.wait_state("done", lambda s: s["status"] == "done", 180)
        self.assertTrue(all(stage["status"] == "done" for stage in done["stages"].values()))
        self.assertGreaterEqual(done["stages"]["cpp"]["peak_kb"], 250_000, "the tool's peak memory was not measured")
        self.assertEqual(done["stages"]["compile"]["done"], 937)
        self.assertEqual(self.text_of("screen_title"), "Result")
        self.assertEqual(self.text_of("result_line"), "Your game is ready.")
        self.shot("16-result.png")
        for button in ("button_install", "button_share_log", "button_home", "button_export_key", "button_import_key"):
            self.assertIsNotNone(screen.wait(id=button), button)
        self.assertRegex(self.text_of("key_print"), r"^SHA-256 ([0-9A-F]{2}:){31}[0-9A-F]{2}$")
        self.assertIn("Updates must be signed with the same key", screen.texts())
        size = self.device.shell(f"run-as {PACKAGE} stat -c %s files/out/k2c-port.apk").strip()
        self.assertEqual(size, str(2 * 1024 * 1024))
        self.assertEqual(self.device.shell(f"run-as {PACKAGE} ls files/run").split(), ["logs", "state.json"], "the work folder was kept")
        self.report["checks"]["stage_times_ms"] = {key: value["ms"] for key, value in done["stages"].items()}
        self.report["checks"]["stage_peak_kb"] = {key: value["peak_kb"] for key, value in done["stages"].items()}

        # Home tells what is built, and offers it again.
        screen.tap_on(id="button_home")
        self.assertEqual(self.text_of("screen_title"), "K2C Port Patcher")
        self.assertIsNotNone(screen.wait(id="button_build_again"))
        self.assertIsNotNone(screen.wait(id="button_result"))
        self.shot("17-home-built.png")

    def test_3_a_failed_stage_shows_its_log_and_trying_again_goes_on(self):
        screen = self.screen
        self.fresh()
        self.put_depot_skeleton()
        self.start(auto=1, target="android", fake_speed=0.3, fail_stage="compile", fail_at=400)
        failed = self.wait_state("failed", lambda s: s["status"] == "failed", 90)
        self.assertEqual((failed["stages"]["compile"]["status"], failed["stages"]["compile"]["exit"]), ("failed", 3))
        self.assertEqual(self.tools(), [])
        # The reason in words, without the exit code, and the log one tap away (Details or Share).
        self.assertEqual(self.wait_text("error_text", "log", hold=True), "The log has the details.")
        self.assertTrue(any(n["text"].startswith("Stopped at: ") for n in self.screen.dump(hold=True)))
        self.assertNotIn("exit code", self.screen.texts(hold=True))
        self.assertIsNotNone(screen.wait(hold=True, id="button_view_log"))
        self.assertIsNotNone(screen.wait(hold=True, id="button_share_log"))
        self.assertEqual(self.label_of("button_primary", hold=True), "Try again")
        self.assertEqual(self.text_of("left_text", hold=True), "stopped")
        self.shot("18-failed.png")
        screen.tap_on(hold=True, id="button_view_log")
        self.assertIsNotNone(screen.wait(hold=True, desc="stage compile failed"))
        screen.wait(hold=True, id="log_text")          # below the stage list: scrolled into view
        self.assertIn("failed on purpose at item 400", self.wait_text("log_text", "on purpose", hold=True))
        self.assertIsNotNone(screen.wait(id="button_copy_log"))
        self.assertIsNotNone(screen.wait(id="button_export_log"))
        self.shot("19-failed-log.png")
        self.device.shell("input keyevent KEYCODE_BACK")
        time.sleep(1)
        screen.tap_on(hold=True, id="button_primary")
        done = self.wait_state("done after trying again", lambda s: s["status"] == "done", 120)
        compile_stage = done["stages"]["compile"]
        self.assertEqual(compile_stage["runs"], 2)
        self.assertTrue(350 <= compile_stage["resumed_from"] <= 400, compile_stage)
        self.assertEqual(done["stages"]["cpp"]["runs"], 1)
        self.report["checks"]["failure_and_retry"] = {"resumed_from": compile_stage["resumed_from"]}

    def test_3a_the_app_opens_on_home_and_an_unfinished_run_waits_for_resume_or_start_over(self):
        """Opening the app never jumps into a run or takes one up by itself: a failed build and a
        build the app was force-stopped in both wait on the home card with Resume and Start over;
        Start over warns first. With Unity's parts deleted, step 5 sends the player to step 3."""
        screen = self.screen
        self.fresh()
        self.put_depot_skeleton()
        self.start(auto=1, target="android", fake_speed=0.3, fail_stage="compile", fail_at=400)
        self.wait_state("failed", lambda s: s["status"] == "failed", 90)
        self.device.stop(PACKAGE)
        self.start()
        self.assertEqual(self.text_of("screen_title"), "K2C Port Patcher")
        self.assertEqual(self.text_of("home_state"), "The build stopped")
        self.assertEqual(self.label_of("button_resume"), "Resume")
        self.shot("18a-home-build-stopped.png")
        screen.tap_on(id="button_start_over")
        self.assertEqual(self.text_of("dialog_title"), "Start over?")
        self.assertIn("This deletes the unfinished build and what it made so far. Your downloads stay.", screen.texts())
        screen.tap_on(id="dialog_dismiss")
        time.sleep(1)
        self.assertEqual(self.state()["status"], "failed", "Cancel in the Start over dialog changed the run")
        screen.tap_on(id="button_resume")
        self.assertEqual(self.text_of("screen_title"), "Build")
        done = self.wait_state("done after Resume", lambda s: s["status"] == "done", 120)
        self.assertEqual(done["stages"]["compile"]["runs"], 2)

        # Force-stopped while it builds: Android does not start the service again, and the app
        # does not either; the card says the build is paused until the player chooses.
        self.fresh()
        self.put_depot_skeleton()
        self.start(auto=1, target="android", fake_speed=2)
        self.wait_state("compile under way", lambda s: s["current"] == "compile" and s["stages"]["compile"]["done"] > 0, 120)
        self.device.stop(PACKAGE)
        self.start()
        self.assertEqual(self.text_of("screen_title"), "K2C Port Patcher")
        self.assertEqual(self.wait_text("home_state", "paused"), "The build is paused")
        time.sleep(4)
        paused = self.state()
        self.assertEqual((paused["status"], paused["resumes"]), ("running", 0), "the app took the run up by itself")
        self.assertEqual(self.tools(), [])
        self.shot("18b-home-build-paused.png")
        screen.tap_on(id="button_start_over")
        screen.tap_on(id="dialog_confirm")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and self.state() is not None:
            time.sleep(0.5)
        self.assertIsNone(self.state(), "Start over kept the run")
        self.assertEqual(self.text_of("screen_title"), "What do you want to build?")
        self.assertIn("Assembly-CSharp.dll", self.device.shell(f"run-as {PACKAGE} ls -R files/depot"), "the game copy was deleted")

        # Downloads happen in step 3 only: with Unity's parts gone, step 5 says so and leads there.
        self.device.stop(PACKAGE)
        self.device.shell(f"run-as {PACKAGE} rm -rf files/unity")
        self.start(screen="build", source="local")
        self.assertEqual(self.wait_text("downloads_missing", "missing"), "Some downloads for this build are missing. Step 3 fetches them.")
        self.assertEqual(self.label_of("button_primary"), "Go to step 3")
        time.sleep(2)
        self.assertIsNone(self.state(), "step 5 started a run although its downloads are missing")
        self.shot("18c-build-downloads-missing.png")
        screen.tap_on(id="button_primary")
        self.assertEqual(self.text_of("screen_title"), "Download")
        self.assertEqual(self.label_of("button_primary"), "Download")
        self.report["checks"]["home_resume_start_over"] = ("failed and force-stopped builds wait on home with Resume and Start over; "
                                                           "Start over warns; step 5 sends missing downloads to step 3")

    def test_4_stop_and_start_over_removes_the_run_and_keeps_the_answers(self):
        screen = self.screen
        self.fresh()
        self.put_depot_skeleton()
        self.start(auto=1, target="both", fake_speed=2)
        self.wait_state("compile under way", lambda s: s["current"] == "compile" and s["stages"]["compile"]["done"] > 0, 90)
        screen.tap_on(hold=True, id="button_stop")
        self.assertEqual(self.text_of("dialog_title", hold=True), "Stop the build?")
        self.shot("20-stop-dialog.png")
        screen.tap_on(hold=True, id="dialog_dismiss")
        time.sleep(1)
        self.assertEqual(self.state()["status"], "running", "Keep building stopped the build")
        screen.tap_on(hold=True, id="button_stop")
        screen.tap_on(hold=True, id="dialog_confirm")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and (self.state() is not None or self.tools()):
            time.sleep(0.5)
        self.assertIsNone(self.state(), "the run's state was kept")
        self.assertEqual(self.tools(), [])
        self.assertEqual(self.device.shell(f"run-as {PACKAGE} ls files").split().count("out"), 0)
        self.assertIn("Assembly-CSharp.dll", self.device.shell(f"run-as {PACKAGE} ls -R files/depot"), "the game copy was deleted")
        self.assertEqual(self.text_of("screen_title"), "What do you want to build?")       # step 1, with the answer kept
        self.assertIn('name="target">both<', self.choices())
        self.report["checks"]["stop_and_start_over"] = "state, results and tool gone; the game copy and the answers kept; back at step 1"

    def test_4b_with_both_targets_one_half_failing_leaves_the_other_ready(self):
        """Target "both": the browser half fails, the APK is finished all the same and offered
        (build screen, home card, Result), and Try again runs only the browser half; then the
        other order: the Android half fails and the browser half goes on to its file."""
        screen = self.screen
        self.fresh()
        self.put_depot_skeleton()
        self.start(auto=1, target="both", fake_speed=0.3, fail_stage="web_cpp", fail_at=5)
        failed = self.wait_state("failed", lambda s: s["status"] == "failed", 180)
        stages = failed["stages"]
        self.assertEqual(stages["web_cpp"]["status"], "failed")
        self.assertTrue(all(stages[s]["status"] == "done" for s in ("cpp", "compile", "link", "data", "package", "sign")), stages)
        self.assertTrue(all(stages[s]["status"] == "pending" for s in ("web_compile", "web_link", "web_bundle")), stages)
        self.assertIn("k2c-port.apk", self.device.shell(f"run-as {PACKAGE} ls files/out"))
        self.assertEqual(self.wait_text("half_ready", "Android", hold=True),
                         "The Android game is finished and can be installed. Only the browser build stopped.")
        self.assertEqual(self.label_of("button_primary", hold=True), "Try the browser build again")
        self.shot("20b-both-half-ready.png")
        screen.tap_on(hold=True, id="button_half_result")
        self.assertEqual(self.text_of("screen_title", hold=True), "Result")
        self.assertIsNotNone(screen.wait(hold=True, id="button_install"))
        self.start(screen="home")
        self.assertEqual(self.text_of("home_state", hold=True), "Ready to install")
        self.assertEqual(self.text_of("home_half", hold=True), "The browser build stopped.")
        screen.tap_on(hold=True, id="button_show_build")
        # Try again: the switch that made it fail is cleared first, as a player's second try would find it.
        self.start(fail_stage="-")
        screen.tap_on(hold=True, id="button_primary")
        done = self.wait_state("done", lambda s: s["status"] == "done", 180)
        self.assertEqual(done["stages"]["sign"]["runs"], 1)
        self.assertEqual(done["stages"]["web_cpp"]["runs"], 2)

        # The other order: the Android half fails early, the browser half still makes its file.
        self.fresh()
        self.put_depot_skeleton()
        self.start(auto=1, target="both", fake_speed=0.3, fail_stage="cpp", fail_at=5)
        failed = self.wait_state("failed", lambda s: s["status"] == "failed", 180)
        self.assertEqual(failed["stages"]["cpp"]["status"], "failed")
        self.assertEqual(failed["stages"]["web_bundle"]["status"], "done")
        self.assertEqual(failed["stages"]["sign"]["status"], "pending")
        self.assertEqual(self.wait_text("half_ready", "browser", hold=True), "The browser file is finished. Only the Android build stopped.")
        self.assertEqual(self.label_of("button_primary", hold=True), "Try the Android build again")
        self.start(screen="home", fail_stage="-")
        self.assertEqual(self.text_of("home_state", hold=True), "Browser file ready")

    def test_5_the_browser_build_is_saved_through_the_file_picker(self):
        screen = self.screen
        self.fresh()
        self.put_depot_skeleton()
        self.device.shell(f"rm -f {BUNDLE}")
        self.start(auto=1, target="web", fake_speed=0.15)
        done = self.wait_state("done", lambda s: s["status"] == "done", 120)
        self.assertEqual(list(done["stages"]), ["source", "tools", "unity", "calibrate", "patch", "web_cpp", "web_compile",
                                                "web_link", "web_data", "web_bundle"])
        self.assertEqual(self.text_of("screen_title"), "Result")
        self.assertEqual(self.text_of("result_bundle_line"), "Your browser build is ready.")
        self.assertTrue(self.absent(id="button_install"))
        screen.tap_on(id="button_save_bundle")
        self.documentsui()
        self.shot("21-save-picker.png")
        self.save_in_picker()
        deadline = time.monotonic() + 30
        size = ""
        while time.monotonic() < deadline:
            size = self.device.shell(f"stat -c %s {BUNDLE} 2>/dev/null").strip()
            if size == str(3 * 1024 * 1024):
                break
            time.sleep(1)
        self.assertEqual(size, str(3 * 1024 * 1024), "the browser build did not arrive in Download")
        self.assertEqual(self.wait_text("status_line", "saved"), "The browser build is saved.")
        self.shot("22-bundle-saved.png")
        self.report["checks"]["bundle_saved_to"] = BUNDLE

    def test_6_sign_in_with_a_guard_code_and_download_from_the_made_up_steam(self):
        """The whole Steam path of the app against the made-up Steam of the test build: the form,
        the Steam Guard step, what is kept, the summary of owned DLC, and the download step
        fetching the (made-up) depot. Nobody is contacted."""
        screen = self.screen
        self.fresh(answers=True)
        self.start(screen="signin", steam_fake=1, depot_list="fake-steam")
        self.assertEqual(self.text_of("screen_title"), "Sign in to Steam")
        self.type_into("field_account", "guard_made_up_player")
        self.type_into("field_password", "not-a-real-password")
        screen.tap_on(id="button_primary")
        self.assertIn("Steam Guard code", self.wait_text("status_line", "Steam Guard code"))
        self.assertIsNotNone(screen.wait(id="guard_line"))
        self.assertNotIn("session.bin", self.steam_files(), "something was kept before the code")
        self.type_into("field_guard", "11111")
        screen.tap_on(id="button_primary")
        self.assertIn("did not accept that code", self.wait_text("status_line", "did not accept"))
        self.shot("23-steam-guard.png")
        self.type_into("field_guard", "24680")
        screen.tap_on(id="button_primary")
        summary = self.text_of("steam_summary", timeout=40)
        self.assertIn("owns Kingdom Two Crowns and 2 of 6 DLC: Norse Lands, Pharaoh Lands", summary)
        self.assertIn("session.bin", self.steam_files())
        owned = json.loads(self.device.shell(f"run-as {PACKAGE} cat files/steam/owned.json"))
        self.assertEqual((owned["game"], owned["dlc"]), (True, [1708680, 4742120]))
        # What is kept is sealed: neither the name nor the token can be read from the file, and no log has them.
        kept = self.device.shell(f"run-as {PACKAGE} sh -c 'cat files/steam/session.bin | od -c | head -40; cat files/steam/steam.log 2>/dev/null; cat shared_prefs/*.xml 2>/dev/null'")
        for secret in ("guard_made_up_player", "not-a-real-password", "fake-refresh-token", "24680"):
            self.assertNotIn(secret, kept.replace("   ", "").replace("\n", ""))
        self.shot("24-steam-signed-in.png")
        screen.tap_on(id="button_primary")

        # Step 3 downloads the game copy (made up here) and the owned DLC's files.
        self.assertEqual(self.text_of("screen_title"), "Download")
        self.assertIsNotNone(screen.wait(text="Your game from Steam"))
        screen.tap_on(id="unity_consent")
        screen.tap_on(id="button_primary")
        done = self.wait_state("the download step done", lambda s: s["status"] == "done", 120)
        self.assertEqual((done["kind"], done["source"]), ("prepare", "steam"))
        # Downloaded, then checked in full against the list (here the made-up Steam's own).
        self.assertEqual(done["stages"]["source"]["text"], "checking the game files")
        self.assertIn(".k2c-checked.json", self.device.shell(f"run-as {PACKAGE} ls -a files/depot"))
        data = "files/depot/KingdomTwoCrowns.app/Contents/Resources/Data"
        self.assertEqual(self.device.shell(f"run-as {PACKAGE} stat -c %s files/depot/{MARKER}").strip(), "300000")
        self.assertIn("part0.assets", self.device.shell(f"run-as {PACKAGE} ls {data}/dlc1708680"))
        self.assertNotIn("dlc988810", self.device.shell(f"run-as {PACKAGE} ls {data}"))
        log = self.device.shell(f"run-as {PACKAGE} cat files/run/logs/source.log")
        self.assertRegex(log, r"2 depot\(s\), \d+ MB in all")
        self.assertEqual(self.wait_text("row_game_state", "Done"), "Done")
        self.shot("25-steam-downloaded.png")
        self.report["checks"]["steam_made_up"] = "guard code wrong then right, token sealed, DLC summary, depot and owned DLC depot downloaded by step 3"

        # Sign out: the kept sign-in is gone.
        self.fresh()
        self.start(screen="signin")
        # Signing out is asked first: "Stay signed in" keeps it, "Sign out" ends it.
        screen.tap_on(id="button_sign_out")
        self.assertEqual(self.text_of("dialog_title"), "Sign out of Steam?")
        screen.tap_on(id="dialog_dismiss")
        self.assertIsNotNone(screen.wait(id="steam_summary"))
        self.assertIn("session.bin", self.steam_files())
        screen.tap_on(id="button_sign_out")
        screen.tap_on(id="dialog_confirm")
        screen.wait(timeout=30, id="field_account")
        self.assertNotIn("session.bin", self.steam_files())
        self.device.shell(f"run-as {PACKAGE} rm -rf files/depot")
        self.start(steam_fake=0)

    def sign_in_made_up(self, account: str) -> None:
        """Step 2 with the made-up Steam: ``account`` chooses what it does (FakeSteamBackend)."""
        self.start(screen="signin", steam_fake=1, depot_list="fake-steam")
        self.type_into("field_account", account, clear=True)  # the last account name stays after a sign-out
        self.type_into("field_password", "not-a-real-password")
        self.screen.tap_on(id="button_primary")

    def sign_in_notification(self, timeout: float = 10) -> bool:
        """The sign-in's notification is up (the service posts it a moment after the screen changes)."""
        deadline = time.monotonic() + timeout
        while True:
            if "Steam sign-in is open" in self.device.shell("dumpsys notification --noredact"):
                return True
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.5)

    def test_6c_a_dlc_bought_after_the_sign_in_shows_in_step_2_and_on_the_home_card(self):
        """The account buys a DLC after the sign-in (made-up Steam, "buyer"): opening step 2 again
        asks Steam and shows it; the home card names the DLC of the last build and says in one line
        that a build again adds the new one. Then Steam out of reach ("flaky"): what was known stays,
        and the screen says so."""
        screen = self.screen
        self.fresh(answers=True)
        self.sign_in_made_up("buyer_made_up_player")
        self.assertIn("owns Kingdom Two Crowns and none of its DLC", self.wait_text("steam_summary", "owns", timeout=40))
        # The last build was made with no DLC (its report as a build from Steam writes it), from the
        # game and patch this app builds, so that only the DLC is new.
        local = WORK / "dlc-report.json"
        local.write_text(json.dumps({"game_version": APP_GAME_VERSION, "port_version": PORT_VERSION, "owned_dlc": []}),
                         encoding="utf-8")
        self.device.adb("push", str(local), "/data/local/tmp/k2c-port.json")
        self.device.shell("chmod 644 /data/local/tmp/k2c-port.json")
        self.device.shell(f"run-as {PACKAGE} sh -c 'mkdir -p files/out && cp /data/local/tmp/k2c-port.json files/out/k2c-port.json'")
        self.device.shell("rm -f /data/local/tmp/k2c-port.json")
        local.unlink()
        self.start(screen="home", source="steam")
        self.assertEqual(self.text_of("home_dlc"), "No DLC in this build.")
        self.assertTrue(self.absent(id="home_dlc_change"))
        # Step 2 again: Steam is asked, and the DLC bought meanwhile is there.
        self.start(screen="signin")
        self.assertEqual(self.wait_text("steam_summary", "Norse", timeout=40),
                         "Signed in. This account owns Kingdom Two Crowns and 1 of 6 DLC: Norse Lands. The build will have exactly these.")
        self.assertEqual(self.label_of("button_recheck"), "Check again")
        self.shot("26a-dlc-bought.png")
        self.start(screen="home")
        self.assertEqual(self.wait_text("home_dlc_change", "Norse"), "Your account now owns Norse Lands. Build again to add it.")
        self.assertEqual(self.text_of("home_state"), "DLC changed")
        self.shot("26b-home-dlc-changed.png")
        # Steam out of reach on the next look: the last known list stays, with one line that says so.
        self.start(screen="signin")
        screen.tap_on(id="button_sign_out")
        screen.tap_on(id="dialog_confirm")
        screen.wait(25, id="field_account")  # signed out: the form is back
        self.sign_in_made_up("flaky_made_up_player")
        self.wait_text("steam_summary", "2 of 6 DLC", timeout=40)
        self.start(screen="home")
        self.start(screen="signin")
        self.assertEqual(self.wait_text("steam_note", "reached", timeout=40),
                         "Steam could not be reached. This is what the account owned at the last check.")
        self.assertIn("2 of 6 DLC", self.text_of("steam_summary"))
        self.shot("26c-steam-out-of-reach.png")
        screen.tap_on(id="button_sign_out")
        screen.tap_on(id="dialog_confirm")
        self.device.shell(f"run-as {PACKAGE} rm -f files/out/k2c-port.json")

    def test_6a_a_sign_in_waits_while_the_player_is_away_and_says_so_when_android_closed_the_app(self):
        """Leaving the app for the Steam app (here: the settings) and coming back keeps the sign-in
        that waits for the approval; Android closing the app meanwhile is said on the next start,
        with the form ready for a new try."""
        screen = self.screen
        self.fresh(answers=True)
        self.sign_in_made_up("slowapprove_made_up_player")
        self.assertEqual(self.wait_text("guard_line", "Approve"), "Approve the sign-in in your Steam app, or type the code it shows.")
        self.assertTrue(self.absent(id="field_password"), "the form is open while Steam waits")
        self.assertTrue(self.sign_in_notification(), "no notification holds the sign-in open")
        self.shot("23a-waiting-for-approval.png")
        self.device.shell("input keyevent KEYCODE_HOME")
        self.device.shell("am start -a android.settings.SETTINGS")
        time.sleep(6)
        self.device.shell(f"monkey -p {PACKAGE} -c android.intent.category.LAUNCHER 1")
        self.assertEqual(self.text_of("screen_title"), "Sign in to Steam")
        self.assertIsNotNone(screen.wait(id="guard_line"), "coming back lost the sign-in")
        # The made-up Steam approves a minute after the start: signed in without a tap.
        self.assertIn("owns Kingdom Two Crowns", self.text_of("steam_summary", timeout=120))
        self.assertIn("session.bin", self.steam_files())
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and self.sign_in_notification(timeout=0):
            time.sleep(1)
        self.assertFalse(self.sign_in_notification(timeout=0), "the notification outlived the sign-in")

        # Cancel: Steam's request is let go and the form is back.
        self.fresh(answers=True)
        self.sign_in_made_up("slowapprove_made_up_player")
        self.wait_text("guard_line", "Approve")
        screen.tap_on(id="button_cancel_signin")
        self.assertIsNotNone(screen.wait(id="field_password"))
        self.assertTrue(self.absent(id="status_line"))

        # Android closes the app while Steam waits: the next start says so, plainly, on the home
        # screen (the app always opens there), and its link opens step 2, which says it too.
        self.fresh(answers=True)
        self.sign_in_made_up("slowapprove_made_up_player")
        self.wait_text("guard_line", "Approve")
        pid = self.device.pid(PACKAGE)
        self.device.shell(f"run-as {PACKAGE} kill -9 {pid}")
        time.sleep(2)
        self.start()
        self.assertEqual(self.text_of("screen_title"), "K2C Port Patcher")
        self.assertTrue(self.text_of("home_signin_lost").startswith("Android closed the patcher while you were away"))
        screen.tap_on(id="button_signin_again")
        self.assertEqual(self.text_of("screen_title"), "Sign in to Steam")
        self.assertEqual(self.wait_text("status_line", "closed"), "Android closed the patcher while you were away, so the "
                                                                   "sign-in was lost. Sign in again; Steam sends a new request.")
        self.assertIsNotNone(screen.wait(text="The sign-in was interrupted"))
        self.assertIsNotNone(screen.wait(id="field_password"))
        self.assertNotIn("session.bin", self.steam_files())
        self.shot("23b-sign-in-lost.png")
        # Said once: the start after that is an ordinary one.
        self.device.stop(PACKAGE)
        self.start(screen="signin")
        self.assertIsNotNone(screen.wait(id="field_password"))
        self.assertTrue(self.absent(id="status_line"))
        self.report["checks"]["sign_in_away_and_lost"] = "kept while away; approved without a tap; cancel; loss said once"
        self.start(steam_fake=0)

    def test_6b_a_download_that_stops_says_why_keeps_what_it_has_and_retry_goes_on(self):
        screen = self.screen
        # The network goes for 4 tries after 20 pieces: the run stops, says what is there, and Retry
        # fetches only the rest. A double tap on Download starts one download.
        self.fresh(answers=True)
        self.sign_in_made_up("cut_made_up_player")
        self.text_of("steam_summary", timeout=40)
        screen.tap_on(id="button_primary")
        self.assertEqual(self.text_of("screen_title"), "Download")
        screen.tap_on(id="unity_consent")
        left, top, right, bottom = screen.wait(id="button_primary")["box"]
        x, y = (left + right) // 2, (top + bottom) // 2
        self.device.shell(f"input tap {x} {y}; input tap {x} {y}")
        failed = self.wait_state("the download stopped", lambda s: s["status"] == "failed", 120)
        self.assertEqual(failed["stages"]["source"]["runs"], 1)
        self.assertEqual(self.wait_text("error_text", "network"),
                         "The network is unreachable. Tried 4 times. What was fetched is kept; Retry goes on from there.")
        self.assertTrue(any(n["text"].startswith("Stopped at: ") for n in screen.dump()))
        self.assertRegex(self.text_of("row_game_progress"), r"^[\d.,]+ / [\d.,]+ (KB|MB|GB) already here$")
        self.assertEqual(self.label_of("button_primary"), "Retry")
        self.assertIsNotNone(screen.wait(id="button_view_log"))
        self.assertIsNotNone(screen.wait(id="button_share_log"))
        self.shot("25a-download-stopped.png")
        screen.tap_on(id="button_primary")
        done = self.wait_state("the download done after Retry", lambda s: s["status"] == "done", 120)
        self.assertEqual(done["stages"]["source"]["runs"], 2)
        self.assertEqual(self.wait_text("row_game_state", "Done"), "Done")

        # An error inside the app (the library refusing an argument) is not blamed on the connection.
        self.fresh(answers=True)
        self.sign_in_made_up("broken_made_up_player")
        self.text_of("steam_summary", timeout=40)
        screen.tap_on(id="button_primary")
        screen.tap_on(id="unity_consent")
        screen.tap_on(id="button_primary")
        self.wait_state("the download stopped", lambda s: s["status"] == "failed", 120)
        error = self.wait_text("error_text", "inside")
        self.assertEqual(error, "The download stopped on an error inside the app. Share the log. What was fetched is kept.")
        self.assertNotIn("connection", error)
        self.assertIn("IllegalArgumentException", self.device.shell(f"run-as {PACKAGE} cat files/run/logs/source.log"))
        self.shot("25b-download-app-error.png")
        self.report["checks"]["download_stopped"] = "reason, what is kept, log buttons; Retry fetched the rest; app error named as such"
        self.fresh(answers=True)
        self.start(steam_fake=0)

    @unittest.skipUnless(os.environ.get("K2C_PATCHER_STEAM_PROBE") == "1",
                         "asks the real Steam (anonymously); the suite contacts no outside server unless "
                         "K2C_PATCHER_STEAM_PROBE=1 says so")
    def test_7_the_real_steam_answers_without_an_account(self):
        """The Steam library on this device against the real Steam, signed in as nobody: the
        connection, the game's public facts, and that the files are refused without an account."""
        self.fresh()
        self.device.shell(f"run-as {PACKAGE} rm -f files/steam/probe.json files/steam/fake")
        self.start(steam_probe=1)
        deadline = time.monotonic() + 240
        probe = None
        while probe is None and time.monotonic() < deadline:
            try:
                probe = json.loads(self.device.shell(f"run-as {PACKAGE} cat files/steam/probe.json 2>/dev/null"))
            except ValueError:
                time.sleep(3)
        self.assertIsNotNone(probe, "the probe did not finish")
        if not probe.get("ok") and "could not be reached" in probe.get("error", ""):
            self.skipTest("Steam could not be reached from this device")
        self.assertTrue(probe.get("ok"), probe)
        self.assertEqual(probe["os"], "macos")
        self.assertIn(701162, probe["depots"])
        self.assertIn("public", probe["branches"])
        self.assertRegex(probe["manifest"], r"^\d{10,}$")
        self.assertGreater(probe["size"], 2_000_000_000)
        self.assertFalse(probe["anonymous_got_manifest"])
        self.report["checks"]["steam_anonymous"] = {key: probe[key] for key in ("ms", "manifest", "size", "depots", "branches")}

    def test_8_a_new_patch_is_noticed_fetched_and_used_only_if_its_signature_verifies(self):
        """The version check and patch bundles against the stand-in server on this PC: the notice,
        once a day with the ETag, a bundle whose signature is another key's refused, the right
        one unpacked and used by the next build."""
        screen = self.screen
        stub = self.stub
        files = {"parts/mod/plan.json": b"{}", "k2c/__init__.py": b"", "k2c/phonebuild.py": b"# a patch made by the test\n"}
        game = self.build["game_version"]
        newer = "9.0.1"
        data = patchbundle.pack(files, newer, [game], "0.1.0", 1, "Fixes the thing the test made up.")
        name = patchbundle.bundle_name(game, newer)
        with tempfile.TemporaryDirectory() as folder:
            other_private, _ = patchbundle.keygen(Path(folder) / "other")
            forged = patchbundle.sign(data, other_private)
        good = patchbundle.sign(data, self.private_key)
        stub.files[name] = data
        stub.files[name + ".sig"] = forged.encode("ascii")          # the detached signature lies beside the bundle
        stub.files["release.json"] = release_file(game, newer, f"{stub.address}/{name}", data, "9.9.0",
                                                  f"{stub.address}/patcher", "Fixes the thing the test made up.")
        release = f"{stub.address}/release.json"

        self.fresh(answers=True)
        self.put_depot_skeleton()
        self.start(auto=1, target="android", fake_speed=0.1)              # something is built: home has a state to tell
        self.wait_state("done", lambda s: s["status"] == "done", 120)
        self.device.stop(PACKAGE)
        asked = stub.count("/release.json")
        self.start(update_check=1, server=stub.address, release_url=release, fake_speed=0.1, screen="home")
        self.assertEqual(self.wait_text("home_state", "available"), f"Patch {newer} available")
        self.assertEqual(self.text_of("home_patch"), f"Patch {newer} is available.")
        self.assertEqual(self.text_of("home_notes"), "Fixes the thing the test made up.")
        self.assertIsNotNone(screen.wait(id="button_update"))
        self.assertEqual(self.text_of("home_patcher_update"), f"Patcher 9.9.0 is available. You have {patcherapp.VERSION_NAME}.")
        self.assertEqual(stub.count("/release.json"), asked + 1)
        self.shot("26-home-patch-available.png")
        # Opened again the same day: nobody is asked.
        self.device.stop(PACKAGE)
        self.start(update_check=1, server=stub.address, release_url=release, fake_speed=0.1, screen="home")
        self.wait_text("home_state", "available")
        self.assertEqual(stub.count("/release.json"), asked + 1, "the check asked twice in a day")

        # Step 5 offers the patch. A bundle signed with another key is refused and nothing is kept.
        self.start(update_check=1, server=stub.address, release_url=release, fake_speed=0.1, screen="build")
        self.assertEqual(self.text_of("patch_offer"), f"Patch {newer} is available. You have {self.build['patch_version']}.")
        self.assertEqual(self.label_of("button_primary"), "Update and build")
        self.shot("27-build-patch-offer.png")
        screen.tap_on(id="button_primary")
        if self.ram_gib <= 4.5:
            screen.tap_on(id="dialog_confirm")
        self.assertEqual(self.wait_text("status_line", "signature"), "The patch's signature does not verify.")
        self.assertEqual(self.device.shell(f"run-as {PACKAGE} ls files/patch 2>/dev/null").split(), [])
        self.assertEqual(self.state()["status"], "done", "a build started with a patch that was refused")
        self.shot("28-patch-refused.png")

        # Advanced: the check can be asked for now (the ETag makes an unchanged file cost nothing),
        # and switched off (then nobody is asked).
        self.start(update_check=1, server=stub.address, release_url=release, screen="advanced")
        self.assertEqual(self.text_of("screen_title"), "Advanced")
        self.assertIn(release, self.text_of("release_addresses"))
        screen.tap_on(id="button_check_now")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and stub.count("/release.json") < asked + 2:
            time.sleep(0.5)
        self.assertEqual(stub.count("/release.json"), asked + 2)
        self.assertRegex(stub.asked[-1][1] or "", r'^"[0-9a-f]{16}"$', "the stored ETag was not sent")
        stub.files[name + ".sig"] = good.encode("ascii")
        stub.files["release.json"] = release_file(game, newer, f"{stub.address}/{name}", data, patcherapp.VERSION_NAME, "",
                                                  "Fixes the thing the test made up.")
        screen.tap_on(id="button_check_now")
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline and stub.count("/release.json") < asked + 3:
            time.sleep(0.5)
        self.assertEqual(stub.count("/release.json"), asked + 3)
        self.shot("29-advanced.png")

        # The right bundle: fetched, checked, unpacked, and the build that follows uses it.
        self.start(update_check=1, server=stub.address, release_url=release, fake_speed=0.1, screen="build")
        self.assertEqual(self.label_of("button_primary"), "Update and build")
        screen.tap_on(id="button_primary")
        if self.ram_gib <= 4.5:
            screen.tap_on(id="dialog_confirm")
        self.wait_state("a build with the patch", lambda s: s["kind"] == "build" and s["status"] == "running", 40)
        # The signed bundle and its signature stay beside the files: the app checks them again at each start (PatchOverlay).
        self.assertEqual(sorted(self.device.shell(f"run-as {PACKAGE} ls files/patch/current").split()),
                         ["bundle.sig", "bundle.zip", "k2c", "parts", "patch.json"])
        manifest = json.loads(self.device.shell(f"run-as {PACKAGE} cat files/patch/current/patch.json"))
        self.assertEqual(manifest["patch_version"], newer)
        self.assertEqual(self.device.shell(f"run-as {PACKAGE} cat files/patch/current/k2c/phonebuild.py").strip(), "# a patch made by the test")
        self.assertEqual(stub.count(f"/{name}"), 2)
        self.wait_state("done", lambda s: s["status"] == "done", 120)

        # With the check switched off nobody is asked, whatever the day.
        self.start(update_check=1, server=stub.address, release_url=release, screen="advanced")
        self.assertIn(f"Patch in use: {newer}", self.text_of("patch_line"))
        screen.tap_on(id="switch_updates")
        self.assertIn('name="update_check" value="false"', self.choices())
        self.device.stop(PACKAGE)
        self.device.shell(f"run-as {PACKAGE} rm -f shared_prefs/updates.xml")          # as if the day were over
        before = stub.count("/release.json")
        self.start(update_check=None, server=stub.address, release_url=release, screen="home")
        if not self.game_installed:         # an installed older game would be "behind" the patch in use
            self.assertEqual(self.text_of("home_state"), "Up to date")
        self.assertTrue(self.absent(id="home_notes"), "a notice from the check although it is switched off")
        time.sleep(4)
        self.assertEqual(stub.count("/release.json"), before, "the check asked although it is switched off")
        self.report["checks"]["patch_update"] = {"offered": newer, "forged_refused": True, "bundle_bytes": len(data),
                                                 "release_requests": stub.count("/release.json") - asked}

    def test_9_every_screen_in_light_and_dark(self):
        """Screenshots for the report: every screen, in the light and the dark theme."""
        self.fresh(answers=True)
        self.put_depot_skeleton()
        self.start(auto=1, target="android", fake_speed=0.1, steam_fake=1)
        self.wait_state("done", lambda s: s["status"] == "done", 120)
        taken = []
        for theme, night in (("light", "no"), ("dark", "yes")):
            self.device.shell(f"cmd uimode night {night}")
            time.sleep(1.5)
            for name in ("home", "target", "signin", "manual", "download", "server", "build", "result", "details", "advanced", "about"):
                self.start(screen=name, hold_still=6)
                self.assertTrue(self.text_of("screen_title", timeout=20))
                time.sleep(0.6)
                self.shot(f"screen-{name}-{theme}.png")
                taken.append(f"screen-{name}-{theme}.png")
        # The build while it runs, in both themes.
        self.fresh()
        self.start(auto=1, target="android", fake_speed=6)
        # At six times the stand-in's durations the stages before the compile take about two minutes.
        self.wait_state("compile under way", lambda s: s["current"] == "compile" and s["stages"]["compile"]["done"] >= 100, 300)
        for theme, night in (("dark", "yes"), ("light", "no")):
            self.device.shell(f"cmd uimode night {night}")
            time.sleep(1.5)
            self.start(screen="build", hold_still=6)
            self.assertIsNotNone(self.screen.wait(hold=True, id="panel"))
            self.shot(f"screen-building-{theme}.png")
            taken.append(f"screen-building-{theme}.png")
        self.device.stop(PACKAGE)
        for name in taken:
            self.assertGreater((REPORT / name).stat().st_size, 10_000, name)
        self.report["checks"]["screenshots"] = taken

    # ---- the system's pickers ----

    def documentsui(self, timeout: float = 25) -> list[dict]:
        """The screen once Android's file picker is in front."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            nodes = self.screen.dump()
            if any("documentsui" in node["package"] for node in nodes):
                return nodes
            time.sleep(1)
        self.fail("Android's file picker did not open")

    def pick_document(self, name: str) -> None:
        """Pick a file in Downloads with Android's own "open" picker."""
        nodes = self.documentsui()
        if self.screen.find(nodes, text=name) is None:
            self.screen.tap_on(desc="Show roots")
            self.screen.tap_on(text="Downloads")
        self.screen.tap_on(text=name)

    def to_device_root(self) -> None:
        """Show the top of the device's storage in Android's picker, wherever it opened: the path
        bar names the device when the picker is inside its storage; else the list of roots does."""
        model = self.device.prop("ro.product.model")
        nodes = self.documentsui()
        here = next((node for node in nodes if node["text"] == model and "documentsui" in node["package"]), None)
        if here is None:
            self.screen.tap_on(desc="Show roots")
            nodes = self.screen.dump()
            titles = [node for node in nodes if node["id"] == "title" and "documentsui" in node["package"]]
            here = next((node for node in titles if node["text"] == model), None) or next(
                node for node in titles if node["text"] not in ("Recent", "Downloads", "Open from", "Images", "Videos",
                                                                "Audio", "Documents"))
        self.screen.tap(here)
        time.sleep(1)

    def pick_folder(self, path: list[str]) -> None:
        """Pick a folder with Android's own tree picker: from the device's storage down ``path``,
        then "Use this folder" and Android's question whether the app may read it."""
        self.to_device_root()
        for folder in path:
            self.screen.tap_on(text=folder)
        self.screen.tap_on(text="USE THIS FOLDER")
        try:
            self.screen.tap_on(timeout=8, text="ALLOW")         # Android asks whether the app may read the folder
        except AssertionError:
            pass                                                # not asked again for a folder allowed before

    def save_in_picker(self) -> None:
        """Press Save in Android's "save as" picker, in Downloads (the picker opens in the folder
        it was last used in, so it is sent to Downloads first)."""
        self.to_device_root()
        self.screen.tap_on(text="Download")
        time.sleep(1)
        deadline = time.monotonic() + 25
        while time.monotonic() < deadline:
            save = next((n for n in self.screen.dump() if n["text"].lower() == "save" and "documentsui" in n["package"]), None)
            if save is not None:
                self.screen.tap(save)
                return
            time.sleep(1)
        self.fail("Android's file picker did not open with a Save button")

    def wait_file(self, path: str, minimum: int = 1, timeout: float = 30) -> int:
        deadline = time.monotonic() + timeout
        size = 0
        while time.monotonic() < deadline:
            text = self.device.shell(f"stat -c %s {path} 2>/dev/null").strip()
            size = int(text) if text.isdigit() else 0
            if size >= minimum:
                return size
            time.sleep(1)
        self.fail(f"{path} did not arrive ({size} bytes)")

    # ---- the later tests ----

    def test_9a_an_update_runs_only_the_stages_whose_inputs_changed(self):
        """Build, change only the patch, Update: the game copy, Unity's parts, the tools and the
        measurement are left as they are, everything built from the patch runs. Then Unity's
        parts are deleted: that stage runs again, the others are still left out."""
        screen, stub = self.screen, self.stub
        self.fresh(answers=True)
        self.put_depot_skeleton()
        self.start(auto=1, target="android", fake_speed=0.2)
        first = self.wait_state("the first build done", lambda s: s["status"] == "done" and s["kind"] == "build", 120)
        self.assertEqual([stage for stage, value in first["stages"].items() if value["skipped"] or value["runs"] != 1], [])

        game = self.build["game_version"]
        newer = "9.0.2"
        files = {"parts/mod/plan.json": b"{}", "k2c/__init__.py": b"", "k2c/phonebuild.py": b"# only the patch changes\n"}
        data = patchbundle.pack(files, newer, [game], "0.1.0", 1, "Only the patch changes.")
        name = patchbundle.bundle_name(game, newer)
        stub.files[name] = data
        stub.files[name + ".sig"] = patchbundle.sign(data, self.private_key).encode("ascii")
        stub.files["release.json"] = release_file(game, newer, f"{stub.address}/{name}", data, patcherapp.VERSION_NAME, "",
                                                  "Only the patch changes.")
        release = f"{stub.address}/release.json"
        self.device.stop(PACKAGE)
        self.device.shell(f"run-as {PACKAGE} rm -f shared_prefs/updates.xml")
        self.start(update_check=1, server=stub.address, release_url=release, fake_speed=0.2, screen="home")
        self.assertEqual(self.wait_text("home_state", "available"), f"Patch {newer} available")
        self.shot("30-home-update.png")
        screen.tap_on(id="button_update")
        # This device was measured by the first build: the figure is told at once, for the stages that will run.
        line = self.wait_text("estimate_line", "It takes", timeout=20)
        self.assertEqual(self.label_of("button_primary"), "Update and build")
        self.shot("31-update-before.png")
        screen.tap_on(id="button_primary")
        if self.ram_gib <= 4.5:
            screen.tap_on(id="dialog_confirm")
        update = self.wait_state("the update built", lambda s: s["status"] == "done" and s["kind"] == "build"
                                 and s["started_at_ms"] != first["started_at_ms"], 120)
        left_out = [stage for stage, value in update["stages"].items() if value["skipped"]]
        self.assertEqual(left_out, ["source", "tools", "unity", "calibrate"])
        for stage, value in update["stages"].items():
            self.assertEqual(value["runs"], 0 if stage in left_out else 1, stage)
        self.assertIn("not run; nothing it reads has changed",
                      self.device.shell(f"run-as {PACKAGE} cat files/run/logs/unity.log"))
        self.assertEqual(json.loads(self.device.shell(f"run-as {PACKAGE} cat files/patch/current/patch.json"))["patch_version"], newer)
        self.start(screen="details", hold_still=6)
        nodes = self.screen.dump(hold=True)
        for stage in left_out:
            self.assertIsNotNone(self.screen.find(nodes, desc=f"stage {stage} skipped"), stage)
        self.assertIsNotNone(self.screen.find(nodes, text="Not run: unchanged since the last build."))
        self.shot("32-details-after-update.png")

        # Unity's parts are gone: that stage runs again; what does not need it is still left out.
        self.device.stop(PACKAGE)
        self.device.shell(f"run-as {PACKAGE} rm -rf files/unity")
        self.start(auto=1, target="android", fake_speed=0.2, update_check=0)
        again = self.wait_state("the build after Unity's parts were deleted", lambda s: s["status"] == "done"
                                and s["kind"] == "build" and s["started_at_ms"] != update["started_at_ms"], 120)
        self.assertEqual([stage for stage, value in again["stages"].items() if value["skipped"]], ["source", "tools", "calibrate"])
        self.assertEqual(again["stages"]["unity"]["runs"], 1)
        self.report["checks"]["update_runs_only_what_changed"] = {
            "estimate_line": line, "left_out_by_the_update": left_out,
            "ran": [stage for stage in update["stages"] if stage not in left_out],
            "update_ms": update["active_ms"], "first_build_ms": first["active_ms"],
            "left_out_after_unity_deleted": [s for s, v in again["stages"].items() if v["skipped"]]}

    def test_9b_a_copy_is_brought_through_the_systems_pickers(self):
        """"Choose zip" and "Choose folder" through Android's own pickers, with a small made-up copy
        and a list of expected files that matches it (the test build's switch ``depot_list``)."""
        screen = self.screen
        self.fresh(answers=True)
        game = self.build["game_version"]
        app = "KingdomTwoCrowns.app/Contents"
        copy = {f"{app}/Info.plist": b"made-up list, not the game's\n",
                f"{app}/Resources/Data/Managed/Assembly-CSharp.dll": b"made-up code, not the game's\n",
                f"{app}/Resources/Data/globalgamemanagers": b"made-up data\n" * 64}
        listing = {"game_version": game, "manifest": patcherapp.GAME_MANIFEST, "bytes": sum(map(len, copy.values())),
                   "files": [{"path": path, "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
                             for path, data in copy.items()]}
        download = "/sdcard/Download"
        self.device.shell(f"rm -rf {download}/k2c-test-depot.zip {download}/k2c-test-other.zip {download}/k2c-test-folder")
        with tempfile.TemporaryDirectory() as folder:
            here = Path(folder)
            (here / "list.json").write_text(json.dumps(listing), encoding="utf-8")
            with zipfile.ZipFile(here / "k2c-test-depot.zip", "w", zipfile.ZIP_DEFLATED) as archive:
                for path, data in copy.items():
                    archive.writestr(f"depot_{patcherapp.GAME_DEPOT}/{path}", data)
            with zipfile.ZipFile(here / "k2c-test-other.zip", "w") as archive:
                archive.writestr("holiday/photo-list.txt", b"not a game at all")
            tree = here / "k2c-test-folder" / f"depot_{patcherapp.GAME_DEPOT}"
            for path, data in copy.items():
                if path.endswith("globalgamemanagers"):
                    continue                                                    # missing
                (tree / path).parent.mkdir(parents=True, exist_ok=True)
                (tree / path).write_bytes(b"changed\n" if path.endswith("Info.plist") else data)
            depot_list = self.put_private(here / "list.json", "test-depot-list.json")
            for name in ("k2c-test-depot.zip", "k2c-test-other.zip"):
                self.device.adb("push", str(here / name), f"{download}/{name}")
            self.device.adb("push", str(here / "k2c-test-folder"), f"{download}/")
        self.start(screen="manual", depot_list=depot_list)
        self.assertEqual(self.text_of("screen_title"), "Download it yourself")

        # Something else entirely: refused, no way past it but another copy.
        screen.tap_on(id="button_zip")
        self.pick_document("k2c-test-other.zip")
        self.assertEqual(self.wait_text("import_result", "not the Mac"), "This is not the Mac version of Kingdom Two Crowns.")
        self.assertTrue(self.absent(id="button_use_anyway"))
        self.assertTrue(self.absent(id="button_primary"), "Next is offered for something that is not the game")
        self.shot("33-picker-not-the-game.png")

        # Choose again opens the same picker: the right copy, read from the picked document as a stream.
        screen.tap_on(id="button_choose_again")
        self.pick_document("k2c-test-depot.zip")
        self.assertEqual(self.wait_text("import_result", "All files match"), f"This is Kingdom Two Crowns {game}. All files match.")
        self.assertEqual(self.text_of("dlc_line"), "DLC ownership can't be verified this way. You won't be able to access DLC "
                                                  "content. To play with your DLC, go back and sign in with Steam.")
        self.assertIsNotNone(screen.wait(id="button_primary"))
        self.assertEqual(self.device.shell(f"run-as {PACKAGE} cat files/depot/{app}/Info.plist").strip(), "made-up list, not the game's")
        # The import hashed every file: the record of the check is written, so step 3 does not hash again.
        listed = self.device.shell(f"run-as {PACKAGE} ls -a files/depot")
        self.assertIn(".k2c-checked.json", listed)
        self.assertNotIn(".k2c-use-anyway.json", listed)
        self.shot("34-picker-zip-matches.png")

        # A folder, copied file by file: one file differs and one is missing.
        screen.tap_on(id="button_folder")
        self.pick_folder(["Download", "k2c-test-folder", f"depot_{patcherapp.GAME_DEPOT}"])
        self.assertEqual(self.wait_text("import_result", "differs"),
                         f"1 file differs from version {game} and 1 is missing. The build may fail, or the game may not work.")
        screen.tap_on(id="button_show_files")
        self.assertIsNotNone(screen.wait(text="differs: Contents/Info.plist"))
        self.assertIsNotNone(screen.wait(text="missing: Contents/Resources/Data/globalgamemanagers"))
        self.assertIsNotNone(screen.wait(id="button_choose_again"))
        self.shot("35-picker-folder-differs.png")
        # Use anyway asks once more; Cancel keeps the copy that passed.
        screen.tap_on(id="button_use_anyway")
        self.assertIsNotNone(screen.wait(text="Build with files that did not pass the check?"))
        self.shot("36-picker-use-anyway.png")
        screen.tap_on(id="dialog_dismiss")
        self.assertEqual(self.device.shell(f"run-as {PACKAGE} cat files/depot/{app}/Info.plist").strip(), "made-up list, not the game's")
        screen.tap_on(id="button_use_anyway")
        screen.tap_on(id="dialog_confirm")
        self.assertEqual(self.text_of("import_bypassed"), "The check was bypassed.")
        self.assertIsNotNone(screen.wait(id="dlc_line"))
        self.assertEqual(self.device.shell(f"run-as {PACKAGE} cat files/depot/{app}/Info.plist").strip(), "changed")
        listed = self.device.shell(f"run-as {PACKAGE} ls -a files/depot")
        self.assertIn(".k2c-use-anyway.json", listed)
        self.assertNotIn(".k2c-checked.json", listed)
        self.shot("37-picker-bypassed.png")
        self.device.shell(f"rm -rf {download}/k2c-test-depot.zip {download}/k2c-test-other.zip {download}/k2c-test-folder")
        self.device.shell(f"run-as {PACKAGE} rm -f files/test-depot-list.json")
        self.start(depot_list="-", screen="home")
        self.report["checks"]["pickers"] = "zip (not the game, Choose again, all match), folder (1 differs, 1 missing, Use anyway twice)"

    def test_9d_a_copy_of_another_version_stops_step_3_until_it_is_deleted_or_used_anyway(self):
        """The skeleton against the app's own list of expected files (another version, as far as the
        check can tell): step 3 stops at it and says why; "Build with it anyway" warns, keeps the
        word for this copy and goes on; "Delete the old copy" deletes it and opens step 2."""
        screen = self.screen
        self.fresh(answers=True)
        self.device.shell(f"run-as {PACKAGE} sh -c 'mkdir -p files/depot/{os.path.dirname(MARKER)} && echo skeleton > files/depot/{MARKER}'")
        self.start(screen="download", depot_list="-")
        self.assertEqual(self.text_of("screen_title"), "Download")
        screen.tap_on(id="unity_consent")
        self.wait_enabled("button_primary")
        screen.tap_on(id="button_primary")
        failed = self.wait_state("the copy stopped the download step", lambda s: s["status"] == "failed", 90)
        self.assertEqual((failed["stages"]["source"]["status"], failed["stages"]["source"]["exit"]), ("failed", 7))
        self.assertRegex(self.wait_text("error_text", "this patcher builds"),
                         r"^The game copy on this phone is another version; this patcher builds \d+\.\d+\.\d+\. "
                         r"1 file differs and \d+ are missing\.$")
        self.assertTrue(self.label_of("button_delete_old_copy").startswith("Delete the old copy ("))
        self.assertEqual(self.label_of("button_primary"), "Back to step 2")
        self.shot("38-copy-of-another-version.png")
        # Build with it anyway: asked first; Cancel changes nothing.
        screen.tap_on(id="button_build_anyway")
        self.assertEqual(self.text_of("dialog_title"), "Build with a copy that did not pass the check?")
        self.assertIn("will refuse to play with it", self.text_of("dialog_text"))
        self.shot("39-build-anyway-warning.png")
        screen.tap_on(id="dialog_dismiss")
        self.assertNotIn(".k2c-use-anyway.json", self.device.shell(f"run-as {PACKAGE} ls -a files/depot"))
        screen.tap_on(id="button_build_anyway")
        screen.tap_on(id="dialog_confirm")
        done = self.wait_state("the download step done with the copy", lambda s: s["status"] == "done", 120)
        self.assertEqual(done["stages"]["source"]["runs"], 2)
        self.assertIn(".k2c-use-anyway.json", self.device.shell(f"run-as {PACKAGE} ls -a files/depot"))
        self.assertIn("WARNING", self.device.shell(f"run-as {PACKAGE} cat files/run/logs/source.log"))
        # Another copy in its place needs a new yes: the word is for the copy it was given for.
        self.device.shell(f"run-as {PACKAGE} sh -c 'echo skeleton2 > files/depot/{MARKER}'")
        self.start(screen="download", depot_list="-")
        # Coming back to the app, step 3 sees the new copy: not Done, Download again.
        self.wait_enabled("button_primary", "Download")
        screen.tap_on(id="button_primary")
        self.wait_state("the new copy stopped the download step", lambda s: s["status"] == "failed", 90)
        # Delete the old copy: asked first, then the copy goes and step 2 opens.
        screen.tap_on(id="button_delete_old_copy")
        self.assertEqual(self.text_of("dialog_title"), "Delete the old copy?")
        screen.tap_on(id="dialog_confirm")
        self.assertEqual(self.wait_text("screen_title", "yourself"), "Download it yourself")
        self.assertNotIn("Assembly", self.device.shell(f"run-as {PACKAGE} ls -R files/depot 2>/dev/null"))
        self.report["checks"]["copy_of_another_version"] = "stopped with its reason, used anyway after the warning, a new copy asked again, deleted"

    def test_9c_logs_keys_the_build_menu_and_about(self):
        """Share log, Export log, the key's export and import dialogs, About, and "Delete
        downloads too" from the build screen's menu."""
        screen = self.screen
        log_file, key_file = "/sdcard/Download/k2c-patcher-log.txt", "/sdcard/Download/k2c-signing-key.p12"
        self.fresh()
        self.put_depot_skeleton()
        self.device.shell(f"rm -f {log_file} {key_file}")
        self.start(auto=1, target="android", fake_speed=0.1)
        self.wait_state("done", lambda s: s["status"] == "done", 120)
        self.assertEqual(self.text_of("screen_title"), "Result")

        # Share log: Android's share sheet.
        screen.tap_on(id="button_share_log")
        deadline = time.monotonic() + 20
        sheet = []
        while time.monotonic() < deadline and not sheet:
            sheet = [n for n in screen.dump() if n["package"] and n["package"] != PACKAGE and n["package"] != "com.android.systemui"]
            time.sleep(0 if sheet else 1)
        self.assertTrue(sheet, "the share sheet did not open")
        self.shot("38-share-log.png")
        self.device.shell("input keyevent KEYCODE_BACK")
        time.sleep(1)

        # Export log: Android's "save as"; the whole log lands in Download.
        screen.tap_on(id="button_export_log")
        self.save_in_picker()
        self.wait_file(log_file, 200)
        self.assertIn("== state ==", self.device.shell(f"cat {log_file}"))
        self.assertEqual(self.wait_text("status_line", "saved"), "The log is saved.")

        # The signing key: export with a password, then import (a wrong password first).
        fingerprint = self.text_of("key_print")
        screen.tap_on(id="button_export_key")
        self.assertIsNotNone(screen.wait(text="Password for the exported key"))
        self.type_into("field_key_password", "made-up-pass-1")
        self.shot("39-export-key-dialog.png")
        screen.tap_on(id="dialog_confirm")
        self.save_in_picker()
        self.assertGreater(self.wait_file(key_file, 1000), 1000)
        self.assertEqual(self.wait_text("status_line", "exported"), "The signing key is exported. Keep the file and its password.")
        screen.tap_on(id="button_import_key")
        self.pick_document("k2c-signing-key.p12")
        self.assertIsNotNone(screen.wait(text="Password of the key file"))
        self.type_into("field_key_password", "not-the-password")
        screen.tap_on(id="dialog_confirm")
        self.assertEqual(self.wait_text("status_line", "could not"),
                         "The key could not be imported. Check the password, and that the file is a key exported by this app.")
        screen.tap_on(id="button_import_key")
        self.pick_document("k2c-signing-key.p12")
        self.assertIsNotNone(screen.wait(text="Password of the key file"))
        self.shot("40-import-key-dialog.png")
        self.type_into("field_key_password", "made-up-pass-1")
        screen.tap_on(id="dialog_confirm")
        self.assertEqual(self.wait_text("status_line", "imported"), "The signing key is imported.")
        self.assertEqual(self.text_of("key_print"), fingerprint)
        self.device.shell(f"rm -f {log_file} {key_file}")

        # About: the credit, here and in the notices.
        self.start(screen="about")
        self.assertEqual(self.text_of("credit_morphe"), "Inspired by the Morphe manager. No code of theirs is included.")
        self.assertIsNotNone(screen.wait(id="link_morphe"))
        screen.tap_on(id="button_licences")
        # The notices are one text taller than the screen, so they are never wholly on it: read the
        # node as it is shown (text_of waits for a node that fits on the screen).
        self.assertIn("Inspired by the Morphe manager", self.wait_text("licences_text", "Inspired by the Morphe manager"))
        self.shot("41-about.png")

        # "Delete downloads too" from the build screen's menu: the build stops, the copy and Unity's parts go.
        self.fresh()
        self.put_depot_skeleton()
        self.start(auto=1, target="android", fake_speed=3)
        self.wait_state("compile under way", lambda s: s["current"] == "compile" and s["stages"]["compile"]["done"] > 0, 120)
        screen.tap_on(hold=True, id="button_menu")
        screen.tap_on(id="menu_delete_downloads")
        self.assertEqual(self.text_of("dialog_title", hold=True), "Stop the build and delete downloads?")
        self.shot("42-delete-downloads-too.png")
        screen.tap_on(hold=True, id="dialog_dismiss")
        time.sleep(1)
        self.assertEqual(self.state()["status"], "running", "Keep building stopped the build")
        screen.tap_on(hold=True, id="button_menu")
        screen.tap_on(id="menu_delete_downloads")
        screen.tap_on(hold=True, id="dialog_confirm")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and (self.state() is not None or self.tools()
                                               or "Assembly" in self.device.shell(f"run-as {PACKAGE} ls -R files/depot 2>/dev/null")):
            time.sleep(0.5)
        self.assertIsNone(self.state())
        self.assertEqual(self.tools(), [])
        self.assertNotIn("Assembly", self.device.shell(f"run-as {PACKAGE} ls -R files/depot 2>/dev/null"))
        self.assertEqual(self.device.shell(f"run-as {PACKAGE} ls files/unity 2>/dev/null").strip(), "")
        self.assertEqual(self.text_of("screen_title"), "What do you want to build?")
        self.report["checks"]["logs_keys_menu_about"] = "share sheet, log saved, key exported and imported (wrong password refused), credit, downloads deleted from the menu"

    # ---- Download/K2C_Patcher ----

    def shared(self, path: str = "") -> str:
        """What adb's shell sees in the public folder (it sees every file there, the app's or not)."""
        return self.device.shell(f"ls -R {SHARED}/{path} 2>/dev/null")

    def app_sees(self, path: str) -> bool:
        """Whether the app itself can read a file in the public folder."""
        return self.app_can(f"test -r '{SHARED}/{path}'")

    def app_can(self, command: str) -> bool:
        """Whether a shell command ends well in the app's own process. run-as is no good for shared
        storage: it runs in another view of it. The app's service runs the command (DebugTool)."""
        name = "sees"
        spec = WORK / f"{name}.json"
        spec.write_text(json.dumps({"steps": [{"id": "see", "argv": ["/system/bin/sh", "-c", command]}]}), encoding="utf-8")
        self.put_private(spec, f"{name}.json")
        spec.unlink()
        self.device.shell(f"run-as {PACKAGE} sh -c 'mkdir -p files/debug && mv files/{name}.json files/debug/'")
        self.device.shell(f"rm -f {EXTERNAL_FILES}/debug/{name}.result.json")
        self.device.shell(f"am start-foreground-service -n {PACKAGE}/.PatchService -a {PACKAGE}.action.DEBUG_TOOL --es spec {name}")
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            time.sleep(1)
            try:
                report = json.loads(self.device.shell(f"cat {EXTERNAL_FILES}/debug/{name}.result.json 2>/dev/null"))
            except ValueError:
                continue
            if report.get("finished"):
                step = report["steps"][0]
                self.assertNotIn("error", step, step)
                return step["exit"] == 0
        self.fail("the app's check of a shared file did not finish")

    def test_10_big_files_go_to_download_k2c_patcher_and_each_can_be_deleted(self):
        """The storage screen lists the game copy and the built APK in Download/K2C_Patcher with
        their sizes and deletes each after saying what that costs; a build puts its APK there under
        its version."""
        screen = self.screen
        self.fresh(answers=True)
        self.device.shell(f"rm -rf {SHARED}")
        self.device.shell(f"run-as {PACKAGE} rm -f shared_prefs/storage.xml")
        # A game copy (the skeleton) and a built APK in the public folder, written by the app's own
        # process: on Android 11 and later it reads only the files it made there.
        apk = "k2c-port-2.5.3-0.2.0.apk"
        self.put_skeleton_list()
        self.assertTrue(self.app_can(f"mkdir -p '{SHARED}/game/{os.path.dirname(MARKER)}' "
                                     f"&& echo skeleton > '{SHARED}/game/{MARKER}' "
                                     f"&& head -c 3145728 /dev/zero > '{SHARED}/{apk}'"),
                        "the app cannot write to Download/K2C_Patcher")
        self.assertIn("Assembly-CSharp.dll", self.shared("game"))
        self.assertIn(apk, self.shared())
        self.assertTrue(self.app_sees(f"game/{MARKER}"), "the app cannot read the game copy it made")
        # The storage screen: each part, where it is, its size.
        self.start(screen="storage", storage_private="-")
        self.assertEqual(self.text_of("storage_where"),
                         "The game files and the built game are in Download/K2C_Patcher, where a file manager shows them.")
        self.assertEqual(self.text_of("storage_game_where"), "Download/K2C_Patcher/game")
        self.assertEqual(self.text_of("storage_apk_where"), f"Download/K2C_Patcher/{apk}")
        self.assertEqual(self.text_of("storage_apk_size"), "3 MB")
        self.shot("50-storage.png")
        screen.tap_on(id="button_delete_apk")
        self.assertEqual(self.text_of("dialog_text"), "Delete to free 3 MB. The installed game keeps working. "
                         "To install it again or on another phone, you will have to build it again.")
        self.shot("51-storage-delete-apk.png")
        screen.tap_on(id="dialog_dismiss")
        self.assertIn(apk, self.shared(), "Keep deleted the APK")
        screen.tap_on(id="button_delete_apk")
        screen.tap_on(id="dialog_confirm")
        self.assertEqual(self.wait_text("status_line", "deleted"), "Built game (APK) deleted. 3 MB freed.")
        self.assertNotIn("k2c-port-", self.shared())
        self.assertTrue(self.absent(id="storage_apk"))
        # A build: its APK goes to the public folder under its version, and the result says where.
        self.start(auto=1, target="android", fake_speed=0.3, storage_private="-")
        self.wait_state("done", lambda s: s["status"] == "done", 180)
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and "k2c-port-" not in self.shared():
            time.sleep(1)
        self.assertRegex(self.shared(), r"k2c-port-[^\s]+\.apk")
        self.assertIn(".nomedia", self.device.shell(f"ls -a {SHARED}"))
        self.assertEqual(self.device.shell(f"run-as {PACKAGE} ls files/out/k2c-port.apk 2>/dev/null").strip(), "")
        self.start(screen="result", storage_private="-")
        self.assertRegex(self.text_of("result_apk_where"), r"^Saved as Download/K2C_Patcher/k2c-port-.+\.apk\.$")
        self.assertIsNotNone(screen.wait(id="button_install"))
        self.shot("52-result-where.png")
        # The game files: deleting them says what it costs, and the next build needs them again.
        self.start(screen="storage", storage_private="-")
        screen.tap_on(id="button_delete_game")
        self.assertIn("you will have to bring your copy again.", self.text_of("dialog_text"))
        screen.tap_on(id="dialog_confirm")
        self.wait_text("status_line", "Game files deleted")
        self.assertNotIn("Assembly", self.shared())
        self.report["checks"]["storage"] = "listed, APK and game deleted, a build's APK in the public folder"

    def test_10a_game_files_an_earlier_install_made_cannot_be_read_and_the_app_says_so(self):
        """Files in Download/K2C_Patcher that this install did not make (an earlier install, or here
        adb's shell) cannot be read by the app on Android 11 and later. The app says so, and offers
        all files access or a new download into a folder beside them."""
        screen = self.screen
        self.fresh(answers=True)
        self.device.shell(f"rm -rf {SHARED}")
        self.device.shell(f"run-as {PACKAGE} rm -f shared_prefs/storage.xml")
        self.device.shell(f"mkdir -p {SHARED}/game/{os.path.dirname(MARKER)} && echo not-mine > {SHARED}/game/{MARKER}")
        self.start(screen="home", storage_private="-")
        self.assertFalse(self.app_sees(f"game/{MARKER}"), "the app reads a file it did not make")
        self.assertFalse(self.app_can(f"echo mine > '{SHARED}/game/{MARKER}'"), "the app replaced a file it did not make")
        self.assertEqual(self.text_of("storage_hidden"),
                         "This app cannot read the game files in Download/K2C_Patcher: an earlier install of it made them. "
                         "Allow all files access to use them, or download them again into a new folder.")
        self.shot("53-files-of-an-earlier-install.png")
        # All files access (granted here as the settings switch would): the files are the app's to read.
        self.device.shell(f"appops set {PACKAGE} MANAGE_EXTERNAL_STORAGE allow")
        try:
            self.device.stop(PACKAGE)
            self.start(screen="home", storage_private="-")
            self.assertTrue(self.app_sees(f"game/{MARKER}"))
            self.assertTrue(self.absent(id="storage_hidden"))
        finally:
            self.device.shell(f"appops set {PACKAGE} MANAGE_EXTERNAL_STORAGE default")
        self.device.stop(PACKAGE)
        self.start(screen="home", storage_private="-")
        screen.tap_on(id="button_download_again")
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and not self.absent(id="storage_hidden"):
            time.sleep(0.5)
        self.assertTrue(self.absent(id="storage_hidden"))
        self.assertIn("game-2", self.device.shell(f"run-as {PACKAGE} cat shared_prefs/storage.xml"))
        self.device.shell(f"rm -rf {SHARED}")
        self.report["checks"]["storage_hidden"] = "files the app did not make: said, all files access reads them, a new folder otherwise"


def pick_tools():
    """The second class needs the tool bundle for the device's ABI (python -m k2c.patcherbundle build)."""
    if DEVICE is None:
        return None, REASON
    if os.environ.get("K2C_PATCHER_TOOLS") != "1":
        return None, "set K2C_PATCHER_TOOLS=1 too to run the build tools inside the app (a 100 MB install)"
    abi = DEVICE.prop("ro.product.cpu.abi")
    if patcherapp.bundle_files(patcherapp.BUNDLE_DIR, abi) is None:
        return None, f"no tool bundle for {abi} in {patcherapp.BUNDLE_DIR} (python -m k2c.patcherbundle build --abi {abi})"
    return abi, ""


TOOLS_ABI, TOOLS_REASON = pick_tools()
EXTERNAL = f"/sdcard/Android/data/{PACKAGE}/files"
SMALL_LIBRARY = """
#include <android/log.h>
#include <jni.h>
#include <string>
static std::string greeting() { return std::string("linked on the device ") + std::to_string(40 + 2); }
extern "C" JNIEXPORT jint JNI_OnLoad(JavaVM *, void *) {
    __android_log_print(ANDROID_LOG_INFO, "K2CSmallLib", "%s", greeting().c_str());
    return JNI_VERSION_1_6;
}
"""


@unittest.skipIf(TOOLS_ABI is None, TOOLS_REASON)
class ToolsInsideTheApp(unittest.TestCase):
    """The build tools inside the app's sandbox, started by the app's service (docs/patchers/phone-patcher-bundle.md).

    No screen is used: steps are handed to the test build's service as a spec file (DebugTool.java),
    and a run of the stage list ``pipeline-phonebuild-test.json`` is started the same way. No game
    file and no file of Unity's is needed: the tools work on a small source written here, and the
    stage type is run against the stand-in ``k2c.phonebuild`` of the tool bundle.
    """

    @classmethod
    def setUpClass(cls):
        cls.device = DEVICE
        cls.apk = WORK / f"k2c-patcher-tools-test-{TOOLS_ABI}.apk"
        cls.build = patcherapp.build(cls.apk, WORK, abis=(TOOLS_ABI,), debuggable=True, say=lambda *_: None,
                                     bundle=patcherapp.BUNDLE_DIR, update_check=False, browser=True)
        cls.device.install(cls.apk, PACKAGE, timeout=900)
        cls.device.shell(f"pm clear {PACKAGE}")
        cls.device.shell(f"pm grant {PACKAGE} android.permission.POST_NOTIFICATIONS")
        cls.triple = patcherapp.ABIS[TOOLS_ABI] + "25"

    @classmethod
    def tearDownClass(cls):
        cls.device.stop(PACKAGE)
        cls.device.shell(f"pm clear {PACKAGE}")         # the unpacked tools, the run, the test's switches
        cls.device.shell(f"rm -rf {EXTERNAL}/debug {EXTERNAL}/depot")
        cls.apk.unlink(missing_ok=True)

    def run_steps(self, name: str, steps: list[dict], timeout: float = 600) -> dict[str, dict]:
        """Hand the steps to the app's service; returns each step's outcome by its id."""
        spec = WORK / f"{name}.json"
        spec.write_text(json.dumps({"steps": steps}), encoding="utf-8")
        # Into the app's private files/debug: a folder adb's shell makes in the external files
        # folder can be closed to the app (the app makes that one itself, for the results).
        self.device.shell(f"rm -f {EXTERNAL}/debug/{name}.*")
        self.device.adb("push", str(spec), f"/data/local/tmp/{name}.json")
        self.device.shell(f"chmod 644 /data/local/tmp/{name}.json && run-as {PACKAGE} sh -c "
                          f"'mkdir -p files/debug && cat /data/local/tmp/{name}.json > files/debug/{name}.json' "
                          f"&& rm -f /data/local/tmp/{name}.json")
        spec.unlink()
        out = self.device.shell(f"am start-foreground-service -n {PACKAGE}/.PatchService "
                                f"-a {PACKAGE}.action.DEBUG_TOOL --es spec {name}")
        self.assertNotIn("Error", out)
        deadline = time.monotonic() + timeout
        report = {}
        while time.monotonic() < deadline:
            time.sleep(1.5)
            try:
                report = json.loads(self.device.shell(f"cat {EXTERNAL}/debug/{name}.result.json 2>/dev/null"))
            except ValueError:
                continue
            if report.get("finished"):
                break
        self.assertTrue(report.get("finished"), f"{name} did not finish: {json.dumps(report)[:1200]}")
        self.assertNotIn("error", report, report.get("error"))
        return {step["id"]: step for step in report["steps"]}

    def assert_ran(self, outcome: dict, exit_code: int = 0) -> None:
        self.assertNotIn("error", outcome, outcome)
        self.assertEqual(outcome.get("exit"), exit_code, json.dumps(outcome)[:1500])

    def test_1_every_tool_starts_inside_the_app(self):
        done = self.run_steps("starts", [
            {"id": "unpack", "unpack": True},
            {"id": "clang", "tool": "clang++", "args": ["--version"]},
            {"id": "lld", "tool": "ld.lld", "args": ["--version"]},
            {"id": "python", "tool": "python", "args": ["-c", "import lz4.block, texture2ddecoder, UnityPy, k2c.zipwriter, "
                                                              "k2c.nativebuild, sys; print(sys.platform, sys.version_info[:2])"]},
            {"id": "glslang", "tool": "glslangValidator", "args": ["--version"]},
            {"id": "dotnet", "tool": "phonepatch", "args": []},
            {"id": "dotnet-by-name", "argv": ["${tools}/dotnet/phonepatch/k2c-phonepatch"]},
            {"id": "keygen", "tool": "keygen", "args": ["new", "${work}/key.p12"], "env": {"K2C_KS_PASS": "password1"}},
        ], timeout=900)
        self.assertEqual(done["unpack"].get("bundle"), self.build["tools"][TOOLS_ABI]["id"])
        for name in ("clang", "lld", "python", "glslang", "keygen"):
            self.assert_ran(done[name])
        self.assertIn("clang version", done["clang"]["tail"])
        self.assertIn("/files/tools/tc/bin", done["clang"]["tail"], "the driver must take the link's folder for its own")
        self.assertIn("LLD", done["lld"]["tail"])
        self.assertIn("android (3, 14)", done["python"]["tail"])
        self.assertIn("Glslang Version", done["glslang"]["tail"])
        for name in ("dotnet", "dotnet-by-name"):               # the patch tool's usage line: .NET started
            self.assert_ran(done[name], 2)
            self.assertIn("usage: k2c-phonepatch", done[name]["tail"])
        self.assertIn("certificate SHA-256", done["keygen"]["tail"])

    def test_2_compile_link_and_load_a_library(self):
        source = SMALL_LIBRARY.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')
        out = "${files}/tooltest"
        link = ["-shared", "-fPIC", "-O2", "-std=c++17", "-fuse-ld=lld", "-nostdlib++", "-l:libc++_static.a",
                "-l:libc++abi.a", "-Wl,-z,max-page-size=16384"]
        self.device.clear_log()
        done = self.run_steps("library", [
            {"id": "source", "tool": "python",
             "args": ["-c", f"import os\nos.makedirs('{out}', exist_ok=True)\nopen('{out}/small.cpp', 'w').write(\"{source}\")"]},
            {"id": "compile", "tool": "clang++",
             "args": ["-target", self.triple, "-fPIC", "-O2", "-std=c++17", "-c", "-o", f"{out}/small.o", f"{out}/small.cpp"]},
            {"id": "link", "tool": "clang++",
             "args": ["-target", self.triple, *link, "-o", f"{out}/libk2csmall.so", f"{out}/small.o", "-llog"]},
            {"id": "cross", "tool": "clang++",
             "args": ["-target", "aarch64-linux-android25" if TOOLS_ABI == "x86_64" else "x86_64-linux-android25", *link,
                      "-o", f"{out}/libk2csmall-other.so", f"{out}/small.cpp", "-llog"]},
            {"id": "strip", "tool": "llvm-objcopy", "args": ["--strip-all", f"{out}/libk2csmall.so", f"{out}/stripped.so"]},
            {"id": "load", "load": f"{out}/libk2csmall.so"},
            {"id": "wrong-way", "argv": ["${tools}/tc/bin/clang++", "--sysroot=${tools}/ndk/sysroot", "-target", self.triple,
                                         *link, "-o", f"{out}/b.so", f"{out}/small.cpp", "-llog"],
             "env": {"LD_LIBRARY_PATH": "${tools}/tc/lib"}},
        ])
        for name in ("source", "compile", "link", "cross", "strip"):
            self.assert_ran(done[name])
        self.assertTrue(done["load"].get("loaded"), done["load"])
        self.assertFalse(done["load"]["writable"], "the library must be read-only when it is loaded")
        self.assertTrue(any("linked on the device 42" in line for line in self.device.log()),
                        "the loaded library's own start code did not run")
        # Without -no-canonical-prefixes the driver looks beside the real program and finds no linker.
        self.assertNotEqual(done["wrong-way"].get("exit"), 0)

    def test_3_sign_an_apk_with_the_java_tools(self):
        payload = patcherapp.build_payload(WORK / "tools-payload.apk", WORK)
        self.device.shell(f"mkdir -p {EXTERNAL}/debug")
        self.device.adb("push", str(payload), f"{EXTERNAL}/debug/payload.apk")
        payload.unlink()
        out = "${files}/tooltest"
        password = {"K2C_KS_PASS": "password1"}
        done = self.run_steps("sign", [
            {"id": "folder", "argv": ["/system/bin/sh", "-c", f"mkdir -p {out} && rm -f {out}/sign.p12 {out}/signed.apk"]},
            {"id": "keygen", "tool": "keygen", "args": ["new", f"{out}/sign.p12"], "env": password},
            {"id": "sign", "tool": "apksigner", "env": password,
             "args": ["sign", "--ks", f"{out}/sign.p12", "--ks-type", "PKCS12", "--ks-key-alias", "k2c",
                      "--ks-pass", "env:K2C_KS_PASS", "--key-pass", "env:K2C_KS_PASS", "--v1-signing-enabled", "false",
                      "--v2-signing-enabled", "true", "--v3-signing-enabled", "true", "--v4-signing-enabled", "false",
                      "--out", f"{out}/signed.apk", "${ext}/debug/payload.apk"]},
            {"id": "verify", "tool": "apksigner", "args": ["verify", "--verbose", f"{out}/signed.apk"]},
        ])
        for name in ("keygen", "sign", "verify"):
            self.assert_ran(done[name])
        # The payload's lowest Android version is 9, where the v3 scheme is enough: apksigner leaves v2 out.
        self.assertIn("Verifies", done["verify"]["tail"])
        self.assertIn("Verified using v3 scheme (APK Signature Scheme v3): true", done["verify"]["tail"])
        for name in ("keygen", "sign"):
            self.assertNotIn("password1", json.dumps(done[name]["argv"]), "the password must not be an argument")

    def test_4_the_stage_type_runs_the_build_module_and_resumes(self):
        """``@phonebuild:<stage>``: the stand-in build module under the bundled Python, a kill in the
        middle of the compile stage, and the real module reading the settings the app wrote."""
        self.device.stop(PACKAGE)
        self.device.shell(f"run-as {PACKAGE} rm -rf files/run files/out")
        folder = f"{EXTERNAL}/depot/{os.path.dirname(MARKER)}"
        self.device.shell(f"mkdir -p {folder} && echo skeleton > {EXTERNAL}/depot/{MARKER}")
        out = self.device.shell(
            f"am start-foreground-service -n {PACKAGE}/.PatchService -a {PACKAGE}.action.START --es target android "
            "--es source local --es pipeline phonebuild-test --es phonebuild_fake 1 "
            "--es relay wss://relay.example.org --ed fake_speed 12")
        self.assertNotIn("Error", out)

        def state() -> dict:
            try:
                return json.loads(self.device.shell(f"run-as {PACKAGE} cat files/run/state.json 2>/dev/null"))
            except ValueError:
                return {}

        killed = False
        deadline = time.monotonic() + 300
        current = {}
        while time.monotonic() < deadline:
            time.sleep(1.2)
            current = state()
            compiling = current.get("stages", {}).get("compile", {})
            if not killed and compiling.get("status") == "running" and compiling.get("done", 0) >= 10:
                self.device.shell(f"run-as {PACKAGE} kill -9 {self.device.pid(PACKAGE)}")
                killed = True
            if current.get("status") in ("done", "failed"):
                break
        self.assertTrue(killed, "the compile stage was never seen running")
        self.assertEqual(current.get("status"), "done", json.dumps(current)[:1500])
        self.assertEqual(list(current["stages"]), ["source", "tools", "patch", "convert", "compile", "package"])
        self.assertEqual(current["stages"]["compile"]["runs"], 2)
        self.assertGreaterEqual(current["stages"]["compile"]["resumed_from"], 10)
        self.assertEqual(current["stages"]["patch"]["runs"], 1, "a finished stage must not run again")
        config = json.loads(self.device.shell(f"run-as {PACKAGE} cat files/run/phonebuild.json"))
        self.assertEqual((config["dlc"], config["relay"], config["abi"], config["generics"]),
                         ([], "wss://relay.example.org", TOOLS_ABI, "full"))         # a copy put on the device: the base game
        self.assertNotIn("password", json.dumps(config).replace("key_password_env", ""))
        log = self.device.shell(f"run-as {PACKAGE} cat files/run/logs/compile.log")
        self.assertIn("-m, k2c.phonebuild, stage, compile, --config", log)
        self.assertIn("attempt 2, from item", log)
        done = self.run_steps("config", [{"id": "real", "tool": "python", "args": [
            "-c", "from pathlib import Path\nfrom k2c import phonebuild\n"
                  "c = phonebuild.Config.load(Path('${files}/run/phonebuild.json'))\n"
                  "print('accepted', c.abi, c.jobs, c.dlc, [s['id'] for s in phonebuild.plan()][:2])"]}])
        if "No module named" in done["real"].get("tail", "") or "cannot import name" in done["real"].get("tail", ""):
            self.skipTest("the bundle's k2c has no phonebuild module yet")
        self.assert_ran(done["real"])
        self.assertIn(f"accepted {TOOLS_ABI}", done["real"]["tail"])

    def test_5_the_browser_stage_type_runs_its_module_and_resumes(self):
        """``@phoneweb:<stage>``: the stand-in browser module under the bundled Python, given the
        same settings file, a kill in the middle of its compile, its figures in ``work/web/stages``,
        ``game.k2cweb`` in the results; and the real module working out its configuration from the
        settings the app wrote (``k2c.phoneweb.from_app``)."""
        self.device.stop(PACKAGE)
        self.device.shell(f"run-as {PACKAGE} rm -rf files/run files/out")
        self.device.shell(f"rm -f {SHARED}/game.k2cweb")
        folder = f"{EXTERNAL}/depot/{os.path.dirname(MARKER)}"
        self.device.shell(f"mkdir -p {folder} && echo skeleton > {EXTERNAL}/depot/{MARKER}")
        out = self.device.shell(
            f"am start-foreground-service -n {PACKAGE}/.PatchService -a {PACKAGE}.action.START --es target web "
            "--es source local --es pipeline phonebuild-test --es phonebuild_fake 1 "
            "--es relay wss://relay.example.org --ed fake_speed 12")
        self.assertNotIn("Error", out)

        def state() -> dict:
            try:
                return json.loads(self.device.shell(f"run-as {PACKAGE} cat files/run/state.json 2>/dev/null"))
            except ValueError:
                return {}

        killed, current = False, {}
        deadline = time.monotonic() + 300
        while time.monotonic() < deadline:
            time.sleep(1.2)
            current = state()
            compiling = current.get("stages", {}).get("web-compile", {})
            if not killed and compiling.get("status") == "running" and compiling.get("done", 0) >= 10:
                self.device.shell(f"run-as {PACKAGE} kill -9 {self.device.pid(PACKAGE)}")
                killed = True
            if current.get("status") in ("done", "failed"):
                break
        self.assertTrue(killed, "the browser compile stage was never seen running")
        self.assertEqual(current.get("status"), "done", json.dumps(current)[:1500])
        self.assertEqual(list(current["stages"]), ["source", "tools", "web-patch", "web-compile", "web-bundle"])
        self.assertEqual(current["stages"]["web-compile"]["runs"], 2)
        self.assertGreaterEqual(current["stages"]["web-compile"]["resumed_from"], 10)
        self.assertEqual(current["stages"]["web-patch"]["runs"], 1, "a finished stage must not run again")
        log = self.device.shell(f"run-as {PACKAGE} cat files/run/logs/web-compile.log")
        self.assertIn("-m, k2c.phoneweb, stage, compile, --config", log)
        self.assertNotIn("K2C_KS_PASS", log)
        # A finished build moves the file to Download/K2C_Patcher (Shared.publish); it stays in
        # files/out only where the public folder cannot be used.
        listing = (self.device.shell(f"run-as {PACKAGE} ls -l files/out")
                   + self.device.shell(f"ls -l {SHARED}/game.k2cweb 2>/dev/null"))
        self.assertIn("game.k2cweb", listing)
        done = self.run_steps("webconfig", [{"id": "real", "tool": "python", "args": [
            "-c", "from pathlib import Path\nfrom k2c import phoneweb\n"
                  "c = phoneweb.Config.load(Path('${files}/run/phonebuild.json'))\n"
                  "print('accepted', c.app['abi'], c.work.name, c.bundle_path.name, c.vorbis_library.parent.name, "
                  "c.relay, list(c.dlc), sorted(c.tools)[:3])"]}])
        if "No module named" in done["real"].get("tail", "") or "cannot import name" in done["real"].get("tail", ""):
            self.skipTest("the bundle's k2c has no phoneweb module with the app's settings yet")
        self.assert_ran(done["real"])
        self.assertIn(f"accepted {TOOLS_ABI} web game.k2cweb {TOOLS_ABI} wss://relay.example.org []", done["real"]["tail"])


def real_build_reason() -> str:
    if TOOLS_ABI is None:
        return TOOLS_REASON
    if os.environ.get("K2C_PATCHER_REAL") != "1":
        return ("set K2C_PATCHER_REAL=1 too to build the real game inside the app: it needs the game's macOS copy and "
                "Unity's parts in the app's storage (files/depot, files/unity) and takes a quarter of an hour or more")
    return ""


@unittest.skipIf(bool(real_build_reason()), real_build_reason())
class RealBuildInTheApp(unittest.TestCase):
    """The real stage list (``pipeline.json``) inside the app, from the game copy to the signed APK.

    Needs what the patcher may not carry, put into the app's own storage beforehand (the test does
    not clear the app's data): ``files/depot`` (the game's macOS copy) and ``files/unity`` (Unity's
    parts as ``k2c.unityfetch`` lays them out; with K2C_PATCHER_UNITY_FETCH=1 they are fetched from
    Unity instead, which is what a player's device does). The build is of the base game: a copy put
    into the app's storage enables no DLC (rule 2 of ``CONTRIBUTING.md``: no fixed DLC list is passed to a
    build).
    Installing the result and playing it is done by hand (phone-patcher-app.md) (docs/patchers/phone-patcher-app.md).
    """

    @classmethod
    def setUpClass(cls):
        cls.device = DEVICE
        cls.apk = WORK / f"k2c-patcher-tools-test-{TOOLS_ABI}.apk"
        patcherapp.build(cls.apk, WORK, abis=(TOOLS_ABI,), debuggable=True, say=lambda *_: None,
                         bundle=patcherapp.BUNDLE_DIR, update_check=False)
        cls.device.install(cls.apk, PACKAGE, timeout=900)
        cls.device.shell(f"pm grant {PACKAGE} android.permission.POST_NOTIFICATIONS")
        cls.apk.unlink(missing_ok=True)

    def state(self) -> dict:
        try:
            return json.loads(self.device.shell(f"run-as {PACKAGE} cat files/run/state.json 2>/dev/null"))
        except ValueError:
            return {}

    def test_the_whole_build_runs_inside_the_app(self):
        have = self.device.shell(f"run-as {PACKAGE} sh -c 'ls files/depot/{MARKER} 2>/dev/null; ls -d files/unity/Editor 2>/dev/null'")
        if MARKER not in have:
            self.skipTest(f"no game copy in the app's storage (files/depot/{MARKER})")
        fetch = os.environ.get("K2C_PATCHER_UNITY_FETCH") == "1"
        if "files/unity/Editor" not in have and not fetch:
            self.skipTest("Unity's parts are not in the app's storage (files/unity); K2C_PATCHER_UNITY_FETCH=1 fetches them")
        self.device.stop(PACKAGE)
        expected = patcherapp.device_class(
            int(re.search(r"MemTotal:\s+(\d+)", self.device.shell("cat /proc/meminfo")).group(1)) / 1048576,
            int(self.device.shell("nproc").strip()))
        out = self.device.shell(
            f"am start-foreground-service -n {PACKAGE}/.PatchService -a {PACKAGE}.action.START --es target android "
            f"--es source local --es pipeline - --es phonebuild_fake 0 "
            f"--es unity_consent {'1' if fetch else '0'}")
        self.assertNotIn("Error", out)
        deadline = time.monotonic() + float(os.environ.get("K2C_PATCHER_REAL_MINUTES", "120")) * 60
        current: dict = {}
        while time.monotonic() < deadline:
            time.sleep(5)
            current = self.state()
            if current.get("status") in ("done", "failed"):
                break
        log = ""
        if current.get("status") != "done":
            log = self.device.shell(f"run-as {PACKAGE} sh -c 'tail -n 30 files/run/logs/{current.get('current')}.log'")
        self.assertEqual(current.get("status"), "done", f"{current.get('error')}\n{log}")
        stages = [stage["id"] for stage in patcherapp.stages_for(patcherapp.load_pipeline(), "android")]
        self.assertEqual(list(current["stages"]), stages)
        self.assertTrue(all(stage["status"] == "done" for stage in current["stages"].values()))
        self.assertEqual((current["device_class"], current["jobs"]), (expected["id"], expected["jobs"]))
        self.assertGreater(current["speed_factor"], 0, "the calibration stage measured nothing")
        report = json.loads(self.device.shell(f"run-as {PACKAGE} cat files/out/k2c-port.json"))
        self.assertEqual(report["abi"], TOOLS_ABI)
        self.assertTrue(any("v2 scheme" in line for line in report["signature_schemes"]), report["signature_schemes"])
        self.assertTrue(any("v3 scheme" in line for line in report["signature_schemes"]), report["signature_schemes"])
        listing = self.device.shell(f"run-as {PACKAGE} ls -l files/out")
        self.assertIn("k2c-port.apk", listing)
        self.assertNotIn("work", self.device.shell(f"run-as {PACKAGE} ls files/run"), "the work folder is removed after a build")
        estimate = self.device.shell(f"run-as {PACKAGE} cat files/run/logs/estimate.csv").splitlines()
        self.assertGreater(len(estimate), 5)
        self.assertEqual(estimate[0].split(",")[:3], ["active_ms", "overall", "left_ms"])


if __name__ == "__main__":
    unittest.main()
