# SPDX-License-Identifier: AGPL-3.0-or-later
"""The page's loader in a real Chrome, without the game.

A build folder is made up for the test: the real page (``port/web-shell/page``), a data pack written by
``k2c.webpack``, a WebAssembly module of eight bytes, and in place of the framework script a
stand-in that behaves like Emscripten's start-up as far as the loader can tell (pre-run steps,
run dependencies, the instantiate hook, the player's "initialised" promise) with the port's
real file-system library inside it. That exercises everything the loader does before the
engine takes over: the browser checks, the downloads through ``k2c.webserve`` with compressed
parts, the mount, Play, the settings from the query, and what a broken build looks like.

Runs only with ``K2C_RUN_WEB_BROWSER=1`` and a Chrome on the machine.
"""
import gzip
import hashlib
import importlib.util
import json
import os
import shutil
import tempfile
import time
import unittest
import zipfile
from pathlib import Path

from k2c import layout

RUN = os.environ.get("K2C_RUN_WEB_BROWSER") == "1"
ROOT = Path(__file__).resolve().parents[2]
PROBE = "the engine reads this through the mounted pack"
PROBE_ASTC = "the engine reads the ASTC pack"

FRAMEWORK = """
var unityFramework = function (Module) {
  var HEAPU8 = new Uint8Array(1 << 22);
  var nodes = {};
  var MEMFS = { stream_ops: { llseek: function () {} } };
  // Files written through the page's save screen, kept in localStorage the way the real file
  // system keeps the data folder in IndexedDB: only what was synced survives a reload.
  var stored = JSON.parse(localStorage.getItem('fixture-files') || '{}');
  var FS = {
    mkdirTree: function (path) { nodes[path] = { dir: true }; },
    create: function (path, mode) { return (nodes[path] = { mode: mode, stream_ops: MEMFS.stream_ops }); },
    readdir: function (folder) {
      var names = Object.keys(stored).filter(function (path) {
        return path.lastIndexOf(folder + '/', 0) === 0 && path.indexOf('/', folder.length + 1) < 0;
      }).map(function (path) { return path.slice(folder.length + 1); });
      if (!names.length && !nodes[folder]) throw new Error('no such folder');
      return names;
    },
    readFile: function (path) {
      if (!(path in stored)) throw new Error('no such file');
      return Uint8Array.from(atob(stored[path]), function (c) { return c.charCodeAt(0); });
    },
    writeFile: function (path, data) { stored[path] = btoa(String.fromCharCode.apply(null, data)); },
    unlink: function (path) { delete stored[path]; },
    syncfs: function (populate, done) {
      localStorage.setItem('fixture-files', JSON.stringify(stored));
      setTimeout(done, 0);
    },
    ErrnoError: Error
  };
  function mmapAlloc() { return 65536; }
  var pending = 0, started = false, initialised;
  var whenInitialised = new Promise(function (resolve) { initialised = resolve; });
  Module.fixture = { events: [], nodes: nodes };
  Module.addRunDependency = function (name) { pending++; Module.fixture.events.push('+' + name); };
  Module.removeRunDependency = function (name) {
    pending--;
    Module.fixture.events.push('-' + name);
    if (!pending) main();
  };
  Module.WebPlayer = { WaitForInitialization: function () { return whenInitialised; } };
  /*PRE_JS*/
  Module.addRunDependency('wasm-instantiate');
  Module.instantiateWasm({}, function (instance) {
    Module.fixture.instantiated = instance instanceof WebAssembly.Instance;
    Module.preRun.forEach(function (step) { step(); });
    Module.removeRunDependency('wasm-instantiate');
  });
  function main() {
    if (started) return;
    started = true;
    (Module.postRun || []).forEach(function (step) { step(); });
    var node = nodes['/probe.txt'], target = new Int8Array(HEAPU8.buffer);
    var count = node.stream_ops.read({ node: node }, target, 256, 200, 0);
    Module.fixture.probe = String.fromCharCode.apply(null, HEAPU8.subarray(256, 256 + count));
    var big = nodes['/textures.resS'];
    Module.fixture.bigBytes = big.stream_ops.read({ node: big }, target, 4096, big.usedBytes, 0);
    Module.fixture.config = Module.k2cConfig;
    // The mod's side of the page commands, as port/web-shell/lib/k2c_bridge.jslib describes them.
    var frozen = false;
    Module.k2cPost = function (text) {
      var where = { where: 'menu', day: -1, data_path: '/idbfs/fixture', saves_frozen: frozen };
      if (text === 'save') Module.k2cOnMessage('saved {"result":"skipped","reason":"not in a game","synced":true}');
      else if (text === 'state') Module.k2cOnMessage('state ' + JSON.stringify(where));
      else if (text === 'freeze-saves') { frozen = true; Module.k2cOnMessage('frozen ' + JSON.stringify(where)); }
      else Module.k2cOnMessage('echo ' + text);
    };
    Module.k2cOnMessage('state ' + JSON.stringify({ where: 'menu', day: -1, data_path: '/idbfs/fixture' }));
    initialised();
  }
};
"""


def prerequisites() -> str | None:
    if not RUN:
        return "starts Chrome; run with K2C_RUN_WEB_BROWSER=1 (the web suites do)"
    if importlib.util.find_spec("lz4") is None:
        return "lz4 is not installed in this Python (the k2c test command provides it)"
    from k2c import cdp
    from k2c.androidsdk import ToolError
    try:
        cdp.find_chrome()
    except ToolError as error:
        return str(error).splitlines()[0]
    return None


SKIP = prerequisites()


def make_build(root: Path, *, config: dict | None = None, astc: bool = False) -> dict:
    """A build folder with the real page and stand-ins for everything built from the game; with
    ``astc``, also a second pack (``packs.astc``) whose probe file says so."""
    from k2c import webpack
    shutil.copytree(layout.WEB_SHELL / "page", root, dirs_exist_ok=True)
    code = root / "code"
    code.mkdir()
    (code / "k2c.test.wasm").write_bytes(b"\0asm\x01\0\0\0")
    library = (layout.WEB_SHELL / "lib" / "k2c_fs.jspre").read_text(encoding="utf-8")
    (code / "k2c.test.framework.js").write_text(FRAMEWORK.replace("/*PRE_JS*/", library), encoding="utf-8")
    source = root.parent / (root.name + "-source")
    source.mkdir()
    (source / "probe.txt").write_text(PROBE, encoding="ascii")
    (source / "textures.resS").write_bytes(b"\x20\x40\x60\xff" * (3 << 18))          # 3 MiB of one colour
    pack = webpack.write_pack([("probe.txt", source / "probe.txt"), ("textures.resS", source / "textures.resS")],
                              root / "data", part_limit=1 << 16)
    for part in pack.parts:
        webpack.precompress(part, keep_original=False)
    build = {"format": 1, "game_version": "0.0.0", "port_version": "test", "unity": "test", "product": "Test build",
             "company": "k2c", "framework": "code/k2c.test.framework.js", "wasm": "code/k2c.test.wasm", "wasm_bytes": 8,
             "pack": f"data/{pack.index.name}", "memory": {"initial": 1, "maximum": 2},
             "config": config or {"K2C_RELAY": "ws://127.0.0.1:1/v1/ws"}}
    made = {"pack": pack, "build": build}
    if astc:
        (source / "probe-astc.txt").write_text(PROBE_ASTC, encoding="ascii")
        (source / "textures-astc.resS").write_bytes(b"\x10\x20\x30\x40" * (3 << 16))
        made["astc"] = webpack.write_pack([("probe.txt", source / "probe-astc.txt"),
                                           ("textures.resS", source / "textures-astc.resS")],
                                          root / "data", part_limit=1 << 16, name="pack-astc")
        for part in made["astc"].parts:
            webpack.precompress(part, keep_original=False)
        build["packs"] = {"astc": f"data/{made['astc'].index.name}"}
    (root / "k2c-build.json").write_text(json.dumps(build), encoding="utf-8")
    return made


@unittest.skipIf(SKIP, SKIP)
class LoaderTest(unittest.TestCase):
    def setUp(self):
        from k2c import webserve
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name) / "site"
        self.root.mkdir()
        self.made = make_build(self.root)
        self.requests: list[str] = []
        self.server = webserve.serve(self.root, port=0, log=self.requests.append)
        self.addCleanup(self.server.close)
        self.instances = []
        self.addCleanup(lambda: [instance.kill() for instance in self.instances])

    def launch(self, name: str, **options):
        from k2c import webrun
        instance = webrun.launch(self.server.url, name, with_automation=False,
                                 profiles=Path(self.tmp.name) / "profiles", **options)
        self.instances.append(instance)
        return instance

    def test_loads_mounts_and_starts(self):
        instance = self.launch("auto", settings={"K2C_PLAYER_NAME": "Ann", "ignored": "x"})
        numbers = instance.wait_state("running", timeout=60)
        fixture = instance.evaluate("(({events, probe, bigBytes, instantiated, config}) => "
                                    "({events, probe, bigBytes, instantiated, config}))(window.k2c.module.fixture)")
        self.assertEqual(fixture["probe"], PROBE)
        self.assertEqual(fixture["bigBytes"], 3 << 20)
        self.assertTrue(fixture["instantiated"])
        for event in ("+k2c-pack", "-k2c-pack", "+k2c-play", "-k2c-play"):
            self.assertIn(event, fixture["events"])
        self.assertLess(fixture["events"].index("+k2c-pack"), fixture["events"].index("-wasm-instantiate"),
                        "the pack holds the start until it is mounted")
        self.assertEqual(fixture["config"], {"K2C_RELAY": "ws://127.0.0.1:1/v1/ws", "K2C_AUTOSTART": "1",
                                             "K2C_PLAYER_NAME": "Ann"}, "build defaults plus K2C_ query settings")
        for name in ("script", "code", "pack", "downloaded", "play", "runtime", "running"):
            self.assertIn(name, numbers["marks"])
        self.assertGreaterEqual(numbers["pack"]["bytes"], 3 << 20)
        self.assertEqual(numbers["heap_bytes"], 1 << 22)
        self.assertTrue(instance.evaluate("document.getElementById('k2c-cover').hidden"))
        self.assertFalse(instance.evaluate("document.getElementById('k2c-menu-button').hidden"))
        self.assertEqual(instance.evaluate("document.title"), "Kingdom", "the name the site's pages use, not the build's")
        icon = instance.evaluate("(async () => { const link = document.querySelector('link[rel=icon]');"
                                 " const response = await fetch(link.href); return [link.getAttribute('href'), response.status,"
                                 " response.headers.get('content-type')]; })()", await_promise=True)
        self.assertEqual(icon[:2], ["k2c-icon.svg", 200])
        self.assertIn("svg", icon[2])
        self.assertEqual(instance.evaluate("window.k2c.ask('hello', (text) => text.startsWith('echo'), 5)",
                                           await_promise=True), "echo hello")
        frames = instance.frames(0.5)
        self.assertGreater(len(frames), 5)
        self.assertEqual(instance.fatal_lines(), [])
        sizes = instance.evaluate(
            "performance.getEntriesByType('resource').filter((e) => /pack\\..*\\.bin$/.test(e.name))"
            ".map((e) => [e.encodedBodySize, e.decodedBodySize])")
        self.assertTrue(sizes and all(encoded < decoded for encoded, decoded in sizes if decoded > 4096),
                        f"parts travel compressed: {sizes}")

    def test_waits_for_play(self):
        instance = self.launch("manual", autostart=False)
        instance.wait_state("ready", timeout=60)
        time.sleep(0.5)
        self.assertEqual(instance.state(), "ready", "nothing starts before the gesture")
        self.assertNotIn("-k2c-play", instance.evaluate("window.k2c.module.fixture.events"))
        self.assertFalse(instance.evaluate("document.getElementById('k2c-play-row').hidden"))
        self.assertNotEqual(instance.evaluate("document.activeElement.id"), "k2c-play",
                            "no focus (and no focus ring) on Play before the keyboard is used")
        self.assertTrue(instance.evaluate("document.getElementById('k2c-bar').hidden"))
        box = instance.evaluate("(() => { const r = document.getElementById('k2c-play').getBoundingClientRect();"
                                " return [r.x + r.width / 2, r.y + r.height / 2]; })()")
        instance.page.mouse_click(*box)
        instance.wait_state("running", timeout=30)
        self.assertEqual(instance.evaluate("window.k2c.module.fixture.probe"), PROBE)

    def test_phone_sized_page_caps_the_pixel_ratio(self):
        instance = self.launch("phone", mobile=True, window=(915, 412), device_scale_factor=2.625)
        numbers = instance.wait_state("running", timeout=60)
        info = instance.evaluate("(({mobile, os, browser}) => ({mobile, os, browser}))(window.k2c.module.SystemInfo)")
        self.assertEqual(info, {"mobile": True, "os": "Android", "browser": "Chrome"})
        # 412 x 2.625 = 1081.5 device pixels is over the phone limit of 900: half the device's
        # pixels, so that each buffer pixel covers 2 x 2 device pixels (not 1.2 x 1.2).
        self.assertAlmostEqual(numbers["pixel_ratio"], 2.625 / 2, places=4)
        self.assertEqual(instance.evaluate("getComputedStyle(document.getElementById('k2c-turn')).display"), "none",
                         "no 'turn your phone' sheet on a phone held sideways")
        forced = self.launch("forced", mobile=True, window=(915, 412), device_scale_factor=2.625,
                             settings={"K2C_PIXEL_RATIO": "1"})
        self.assertEqual(forced.wait_state("running", timeout=60)["pixel_ratio"], 1)

    def test_a_missing_part_is_reported(self):
        victim = sorted((self.root / "data").glob("pack.*.bin.gz"))[-1]
        victim.unlink()
        instance = self.launch("broken")
        deadline = time.monotonic() + 30
        while instance.state() != "failed" and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertEqual(instance.state(), "failed")
        self.assertIn(victim.name[:-3], instance.evaluate("window.k2c.error"))
        self.assertFalse(instance.evaluate("document.getElementById('k2c-error').hidden"))
        self.assertFalse(instance.evaluate("document.getElementById('k2c-cover').hidden"))
        shown = instance.evaluate("""(() => {
            const shown = (id) => { const node = document.getElementById(id); return !!node && !node.hidden && node.offsetParent !== null; };
            return { kind: window.k2c.failure, status: document.getElementById('k2c-status').textContent,
                     advice: document.getElementById('k2c-advice').textContent, bar: shown('k2c-bar'),
                     reload: shown('k2c-reload'), details_open: document.getElementById('k2c-details').open,
                     details: document.getElementById('k2c-error').textContent, focused: document.activeElement.id,
                     text: document.getElementById('k2c-cover').innerText };
        })()""")
        self.assertEqual(shown["kind"], "download")
        self.assertEqual(shown["status"], "The game's files could not be downloaded.")
        self.assertIn("reload", shown["advice"].lower())
        self.assertFalse(shown["bar"], "the progress bar goes away")
        self.assertTrue(shown["reload"])
        self.assertNotEqual(shown["focused"], "k2c-reload", "no focus ring before the keyboard is used")
        instance.page.press("Tab")
        self.assertEqual(instance.evaluate("document.activeElement.id"), "k2c-reload", "Tab finds Reload first")
        self.assertFalse(shown["details_open"], "the technical text is folded away")
        self.assertNotIn("HTTP", shown["text"], "no address or status code on the screen itself")
        self.assertEqual(shown["details"].count(victim.name[:-3]), 1, shown["details"])
        # A phone on its side: the taller failure column stays in the sky (the cover scrolls).
        phone = self.launch("broken-phone", mobile=True, window=(915, 412), device_scale_factor=2.625)
        deadline = time.monotonic() + 30
        while phone.state() != "failed" and time.monotonic() < deadline:
            time.sleep(0.2)
        self.assertEqual(phone.state(), "failed")
        gap = phone.evaluate("document.querySelector('#k2c-cover .ground').getBoundingClientRect().top"
                             " - document.querySelector('#k2c-details summary').getBoundingClientRect().bottom")
        self.assertGreaterEqual(gap, 0, "Details stays above the ground line")

    def test_kingdoms_go_out_to_a_file_and_come_back(self):
        import base64
        import io
        from k2c import cdp, saves
        from tests.integration import saves_corpus
        instance = self.launch("saves")
        instance.wait_state("running", timeout=60)
        self.assertEqual(instance.evaluate("window.k2c.saves.list()", await_promise=True), [])
        with self.assertRaises(cdp.JavaScriptError) as nothing:
            instance.evaluate("window.k2c.saves.export()", await_promise=True)
        self.assertIn("no kingdom has been saved", str(nothing.exception))

        def install(files: dict[str, bytes]) -> None:
            packed = io.BytesIO()
            saves.write_archive(files, packed, origin="pc", game_version="2.5.0")
            text = base64.b64encode(packed.getvalue()).decode("ascii")
            origin = instance.evaluate("performance.timeOrigin")
            self.assertEqual(instance.evaluate(f"window.k2c.saves.import('{text}')", await_promise=True), len(files))
            deadline = time.monotonic() + 30                      # the page reloads itself after installing
            while time.monotonic() < deadline:
                try:
                    if instance.evaluate("performance.timeOrigin") != origin:
                        break
                except Exception:
                    pass
                time.sleep(0.1)
            instance.wait_state("running", timeout=60)

        first = {"global-v35": saves_corpus.global_save(marker="first"), "island-v35-c0-l1": gzip.compress(b"{}")}
        install(first)
        listed = instance.evaluate("window.k2c.saves.list()", await_promise=True)
        self.assertEqual({item["name"]: item["sha256"] for item in listed},
                         {name: hashlib.sha256(raw).hexdigest() for name, raw in first.items()})

        exported = instance.evaluate("window.k2c.saves.export()", await_promise=True)
        self.assertEqual((exported["files"], exported["saved"]["result"]), (2, "skipped"))
        manifest, files = saves.read_archive(io.BytesIO(base64.b64decode(exported["archive"])))
        self.assertEqual(files, first)
        self.assertEqual(manifest["origin"], "web")

        second = {"global-v35": saves_corpus.global_save(marker="second")}
        install(second)
        listed = instance.evaluate("window.k2c.saves.list()", await_promise=True)
        self.assertEqual([(item["name"], item["sha256"]) for item in listed],
                         [("global-v35", hashlib.sha256(second["global-v35"]).hexdigest())])
        self.assertEqual(sorted(instance.evaluate("window.k2c.module.k2cFS.readdir('/idbfs/fixture/Release.backup')")),
                         sorted(first), "what was there before is kept beside the new saves")

        damaged = io.BytesIO()
        with zipfile.ZipFile(damaged, "w") as archive:
            archive.writestr(saves.MANIFEST, saves_corpus.manifest(second))
            archive.writestr("Release/global-v35", saves_corpus.global_save(marker="not what the manifest says"))
        text = base64.b64encode(damaged.getvalue()).decode("ascii")
        with self.assertRaises(cdp.JavaScriptError) as refused:
            instance.evaluate(f"window.k2c.saves.import('{text}')", await_promise=True)
        self.assertIn("checksum", str(refused.exception))
        self.assertFalse(instance.evaluate("window.k2c.messages.some((text) => text.startsWith('frozen'))"),
                         "a refused archive does not even stop the game from saving")
        self.assertEqual(instance.evaluate("window.k2c.saves.list()", await_promise=True), listed)

    def test_the_texture_pack_follows_the_browser_and_the_setting(self):
        """The plain pack where WebGL has no ASTC (this PC's GPU through Direct3D), the ASTC pack
        where it has (SwiftShader), ``K2C_TEXTURES`` over both; only the chosen pack is fetched."""
        shutil.rmtree(self.root)
        shutil.rmtree(self.root.parent / (self.root.name + "-source"))
        self.root.mkdir()
        made = make_build(self.root, astc=True)
        plain_index, astc_index = made["pack"].index.name, made["astc"].index.name

        def loaded(name: str, **options) -> tuple[dict, str, list[str]]:
            self.requests.clear()
            instance = self.launch(name, **options)
            numbers = instance.wait_state("running", timeout=120)
            probe = instance.evaluate("window.k2c.module.fixture.probe")
            fetched = [line for line in self.requests if "/data/" in line]
            instance.kill()
            return numbers, probe, fetched

        def only(fetched: list[str], index: str, other: str) -> None:
            self.assertTrue(any(index in line for line in fetched), fetched)
            self.assertFalse(any(other.rsplit(".", 1)[0] in line for line in fetched), f"{other} not fetched: {fetched}")

        hardware = self.launch("probe")
        hardware.wait_state("running", timeout=60)
        has_astc = hardware.evaluate("window.k2c.astc")
        hardware.kill()
        numbers, probe, fetched = loaded("automatic")
        self.assertEqual((numbers["astc"], numbers["textures"]), (has_astc, "astc" if has_astc else "plain"))
        self.assertEqual(probe, PROBE_ASTC if has_astc else PROBE)

        numbers, probe, fetched = loaded("forced-astc", settings={"K2C_TEXTURES": "astc"})
        self.assertEqual((numbers["textures"], probe), ("astc", PROBE_ASTC))
        only(fetched, astc_index, plain_index)
        numbers, probe, fetched = loaded("forced-plain", settings={"K2C_TEXTURES": "plain"})
        self.assertEqual((numbers["textures"], probe), ("plain", PROBE))
        only(fetched, plain_index, astc_index)

        numbers, probe, fetched = loaded("software", software_gl=True)
        self.assertTrue(numbers["astc"], "SwiftShader's WebGL 2 has WEBGL_compressed_texture_astc")
        self.assertEqual((numbers["textures"], probe), ("astc", PROBE_ASTC))
        only(fetched, astc_index, plain_index)
        numbers, probe, _ = loaded("software-plain", software_gl=True, settings={"K2C_TEXTURES": "plain"})
        self.assertEqual((numbers["textures"], probe), ("plain", PROBE))

    def test_a_build_without_an_astc_pack_loads_the_plain_one(self):
        instance = self.launch("no-astc", software_gl=True, settings={"K2C_TEXTURES": "astc"})
        numbers = instance.wait_state("running", timeout=120)
        self.assertEqual(numbers["textures"], "plain")
        self.assertEqual(instance.evaluate("window.k2c.module.fixture.probe"), PROBE)
        self.assertTrue(any("no ASTC data pack" in line for line in instance.evaluate("window.k2c.log")))

    def test_the_page_menu_opens_and_closes(self):
        instance = self.launch("menu")
        instance.wait_state("running", timeout=60)
        self.assertTrue(instance.evaluate("document.getElementById('k2c-menu').hidden"))
        instance.evaluate("document.getElementById('k2c-menu-button').click()")
        self.assertFalse(instance.evaluate("document.getElementById('k2c-menu').hidden"))
        self.assertTrue(instance.evaluate("document.getElementById('k2c-menu').open"))
        instance.evaluate("document.getElementById('k2c-menu-close').click()")
        self.assertTrue(instance.evaluate("document.getElementById('k2c-menu').hidden"))
        self.assertEqual(instance.evaluate("document.activeElement.id"), "k2c-canvas")

    def test_the_page_menu_pauses_the_game_and_keeps_the_keys(self):
        instance = self.launch("menu-keys")
        instance.wait_state("running", timeout=60)
        # The engine's keyboard listeners are added after the page's own (when the game starts).
        instance.evaluate("window.__keys = []; for (const kind of ['keydown', 'keypress', 'keyup'])"
                          " window.addEventListener(kind, (e) => window.__keys.push(kind + ' ' + e.key), true); 0")
        button = instance.evaluate("(() => { const r = document.getElementById('k2c-menu-button').getBoundingClientRect();"
                                   " return [r.left, r.top, r.width, r.height, innerHeight]; })()")
        self.assertLess(button[0], 20, "bottom left")
        self.assertGreater(button[1] + button[3], button[4] - 20, "bottom left")
        hit = instance.evaluate("(() => { const r = document.getElementById('k2c-menu-button').getBoundingClientRect();"
                                " return [document.elementFromPoint(r.left - 5, r.top - 5).id,"
                                " document.elementFromPoint(r.right + 5, r.bottom + 5).id]; })()")
        self.assertEqual(hit, ["k2c-menu-button", "k2c-menu-button"], "a hit area of 44 CSS px")
        instance.page.press("ArrowRight")
        self.assertEqual(instance.evaluate("window.__keys.filter((k) => k.startsWith('keydown'))"), ["keydown ArrowRight"])
        instance.page.mouse_click(button[0] + button[2] / 2, button[1] + button[3] / 2)
        self.assertTrue(instance.evaluate("document.getElementById('k2c-menu').open"))
        self.assertIn("echo pause", instance.evaluate("window.k2c.messages"), "the game is asked to pause")
        instance.evaluate("window.__keys.length = 0")
        for key in ("ArrowRight", "ArrowLeft", "a", "Space"):
            instance.page.press(key)
        self.assertEqual([k for k in instance.evaluate("window.__keys") if not k.startswith("keyup")], [],
                         "no key reaches the game while the menu is open")
        instance.page.press("Escape")
        self.assertFalse(instance.evaluate("document.getElementById('k2c-menu').open"), "Escape closes the menu")
        self.assertNotIn("keydown Escape", instance.evaluate("window.__keys"), "and does not reach the game")
        self.assertEqual(instance.evaluate("document.activeElement.id"), "k2c-canvas")
        instance.page.press("ArrowLeft")
        self.assertIn("keydown ArrowLeft", instance.evaluate("window.__keys"), "keys go to the game again")
        # A click outside the sheet closes it; one on the sheet does not.
        instance.page.mouse_click(button[0] + button[2] / 2, button[1] + button[3] / 2)
        sheet = instance.evaluate("(() => { const r = document.getElementById('k2c-menu').getBoundingClientRect();"
                                  " return [r.left, r.top, r.right, r.bottom]; })()")
        instance.page.mouse_click(sheet[0] + 4, sheet[1] + 4)
        self.assertTrue(instance.evaluate("document.getElementById('k2c-menu').open"))
        instance.page.mouse_click(sheet[0] / 2, 8)
        self.assertFalse(instance.evaluate("document.getElementById('k2c-menu').open"))
        self.assertEqual(instance.evaluate("document.activeElement.id"), "k2c-canvas")

    def test_a_file_is_loaded_only_after_the_pages_own_question(self):
        import base64
        import io
        from k2c import saves
        from tests.integration import saves_corpus
        instance = self.launch("menu-load")
        instance.wait_state("running", timeout=60)
        instance.evaluate("document.getElementById('k2c-menu-button').click()")
        note = "document.getElementById('k2c-menu-note').textContent"
        # Not an archive at all: said plainly.
        instance.evaluate(f"window.k2c.menu.load('notes.txt', '{base64.b64encode(b'not a zip file').decode()}')")
        deadline = time.monotonic() + 10
        while not instance.evaluate(note) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(instance.evaluate(note), "This file is not a Kingdom save (.k2csave).")
        self.assertEqual(instance.evaluate("window.k2c.menu.plainError("
                                           "'global-v35 does not match its checksum; the archive is damaged', 'SaveError')"),
                         "This save file is damaged. Save to a file again where it came from.")
        # A disabled button looks it.
        look = instance.evaluate("""(() => { const b = document.getElementById('k2c-export');
            const before = getComputedStyle(b).opacity; b.disabled = true; const after = getComputedStyle(b).opacity;
            b.disabled = false; return [Number(before), Number(after)]; })()""")
        self.assertLess(look[1], look[0])
        packed = io.BytesIO()
        saves.write_archive({"global-v35": saves_corpus.global_save(marker="menu")}, packed, origin="pc", game_version="2.5.0")
        text = base64.b64encode(packed.getvalue()).decode("ascii")
        question = "document.getElementById('k2c-confirm').open"

        def asked() -> None:
            instance.evaluate(f"window.k2c.menu.load('kingdom.k2csave', '{text}')")
            deadline = time.monotonic() + 10
            while not instance.evaluate(question) and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertTrue(instance.evaluate(question))
            self.assertEqual(instance.evaluate("document.activeElement.id"), "k2c-confirm-no", "the safe answer first")

        asked()
        instance.page.press("Escape")
        self.assertFalse(instance.evaluate(question), "Escape says no")
        self.assertTrue(instance.evaluate("document.getElementById('k2c-menu').open"), "the menu stays")
        asked()
        instance.page.mouse_click(5, 5)
        self.assertFalse(instance.evaluate(question), "a tap outside says no")
        self.assertFalse(instance.evaluate("window.k2c.messages.some((text) => text.startsWith('frozen'))"),
                         "nothing was installed")
        asked()
        origin = instance.evaluate("performance.timeOrigin")
        instance.evaluate("document.getElementById('k2c-confirm-yes').click()")
        deadline = time.monotonic() + 30                      # installed, then the page reloads
        while time.monotonic() < deadline:
            try:
                if instance.evaluate("performance.timeOrigin") != origin:
                    break
            except Exception:
                pass
            time.sleep(0.1)
        instance.wait_state("running", timeout=60)
        listed = instance.evaluate("window.k2c.saves.list()", await_promise=True)
        self.assertEqual([item["name"] for item in listed], ["global-v35"])

    def test_the_cover_says_how_far_the_download_is(self):
        instance = self.launch("words", autostart=False)
        instance.wait_state("ready", timeout=60)
        said = instance.evaluate("[window.k2c.loadingText(0, 0), window.k2c.loadingText(41.4e6, 95e6),"
                                 " window.k2c.loadingText(95e6, 95e6), window.k2c.loadingText(1e5, 4e5)]")
        self.assertEqual(said, ["Loading", "Loading 43%, 41 of 95 MB", "Loading 100%, 95 of 95 MB", "Loading 25%, 0 of 1 MB"])
        ratios = instance.evaluate("[[2.625, 412, 900], [2, 360, 900], [1.25, 768, 1440], [1, 1080, 1440], [2, 1080, 1440],"
                                   " [1.5, 1440, 1440], [3, 412, 900], [2.625, 915, 900]].map((a) => window.k2c.chooseRatio(...a))")
        self.assertEqual(ratios, [1.3125, 2, 1.25, 1, 1, 0.75, 1.5, 0.875])

    def test_a_phone_held_upright_is_asked_to_turn(self):
        instance = self.launch("upright", mobile=True, window=(412, 915), device_scale_factor=2.625)
        numbers = instance.wait_state("running", timeout=60)
        self.assertAlmostEqual(numbers["pixel_ratio"], 2.625 / 2, places=4, msg="the limit applies to the short side")
        sheet = instance.evaluate("""(() => { const node = document.getElementById('k2c-turn');
            const r = node.getBoundingClientRect(); const b = document.getElementById('k2c-menu-button').getBoundingClientRect();
            return { display: getComputedStyle(node).display, box: [r.width, r.height], text: node.innerText,
                     button: document.elementFromPoint(b.left + b.width / 2, b.top + b.height / 2).id }; })()""")
        self.assertEqual(sheet["display"], "flex")
        self.assertEqual(sheet["box"], [412, 915])
        self.assertIn("Turn your phone", sheet["text"])
        self.assertEqual(sheet["button"], "k2c-menu-button", "the menu (and its Full screen) stays reachable")
        deadline = time.monotonic() + 5
        while "echo pause" not in instance.evaluate("window.k2c.messages") and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertIn("echo pause", instance.evaluate("window.k2c.messages"), "the game is asked to pause")


if __name__ == "__main__":
    unittest.main()
