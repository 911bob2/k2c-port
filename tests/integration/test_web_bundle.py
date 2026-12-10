# SPDX-License-Identifier: AGPL-3.0-or-later
"""The play page and the browser file in headless Chrome (apps/site/play, k2c/webbundle.py,
docs/port/browser-bundle.md).

The site is assembled the way the server will hold it (apps/site, with port/web-shell/page as
play/game/) under work/public/play/, and served on loopback with the Content-Security-Policy
headers the doc names. Files are picked through the DevTools protocol's file-input call
(DOM.setFileInputFiles), as a player's file chooser would hand them over.

* PageLogic: the page's reader and the game frame against bundles written by k2c.webbundle from a
  made-up build (no game files): what the page says for good, cut-short, foreign, newer and
  damaged files; the answers the game frame gets for its files (gzip entries decompressed,
  ranges, types, 404s); the frame's opaque origin. Needs Chrome; runs with K2C_RUN_WEB=1 or when
  K2C_BUNDLE_BUILD is set.
* RealBuild: K2C_BUNDLE_BUILD=<a browser build folder, dist/web>. The build is packed (or
  K2C_BUNDLE_FILE names a .k2cweb made from it), and the game runs from the picked file to its
  running state with no console errors and no policy violations, in a frame with an opaque
  origin, and its sound clips come from the file; then from the copy kept on this computer; and a cut-short and a
  damaged file are refused with their lines. The same build served as plain files is the
  baseline for time to the running state and peak memory. Screenshots and numbers go to
  work/public/play/proof/. One Chrome at a time (the game takes 1 to 2 GB).
"""
from __future__ import annotations

import gzip
import hashlib
import json
import os
import random
import shutil
import tempfile
import threading
import time
import unittest
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from k2c import layout
from k2c import webbundle

ROOT = Path(__file__).resolve().parents[2]
WORK = ROOT / "work" / "public" / "play"
PROOF = WORK / "proof"
BUILD = os.environ.get("K2C_BUNDLE_BUILD")
BUNDLE_FILE = os.environ.get("K2C_BUNDLE_FILE")
RUN_LOGIC = os.environ.get("K2C_RUN_WEB") == "1" or bool(BUILD)
#: Timing runs of each kind (plain files, picked file); the median is reported.
RUNS = max(1, int(os.environ.get("K2C_BUNDLE_RUNS") or 1))

#: The headers the relay sends for /play/ and for /play/game/ (services/relay/internal/web, PlayCSP and
#: GameCSP; docs/port/browser-bundle.md): the Play page runs no game code and is framed by nobody; the
#: game page is sandboxed (an opaque origin), runs the game from blob: URLs and is framed by its own
#: origin only.
PLAY_CSP = ("default-src 'none'; script-src 'self'; worker-src 'self'; frame-src 'self'; "
            "connect-src 'self'; img-src 'self' data:; style-src 'self'; font-src 'self'; "
            "base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
GAME_CSP = ("sandbox allow-scripts allow-pointer-lock allow-orientation-lock; "
            "default-src 'none'; script-src 'self' blob: 'wasm-unsafe-eval'; worker-src blob:; "
            "connect-src 'self' blob: wss: https:; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self'; "
            "font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'")
SITE_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:; "
            "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'")
VIOLATIONS = """
window.__k2cViolations = [];
document.addEventListener('securitypolicyviolation', function (event) {
  window.__k2cViolations.push(event.effectiveDirective + ' ' + event.blockedURI + ' ' + location.pathname);
  try { top.__k2cViolations.push(event.effectiveDirective + ' ' + event.blockedURI + ' ' + location.pathname); } catch (e) {}
});
"""


def chrome_problem() -> str | None:
    from k2c import cdp
    from k2c.androidsdk import ToolError
    try:
        cdp.find_chrome()
    except ToolError as error:
        return str(error).splitlines()[0]
    return None


def assemble(dest: Path) -> Path:
    """The site as the server holds it: apps/site, and the game page at play/game/."""
    site = dest / "site"
    if site.exists():
        shutil.rmtree(site)
    shutil.copytree(layout.SITE, site)
    shutil.copytree(layout.WEB_SHELL / "page", site / "play" / "game")
    return site


class Site:
    """apps/site on loopback with the policies as headers (k2c.webserve's handler, plus the CSP)."""

    def __init__(self, root: Path):
        from k2c import webserve

        class Handler(webserve._Handler):
            def end_headers(self):
                path = urlsplit(self.path).path
                self.send_header("Content-Security-Policy", GAME_CSP if path.startswith("/play/game/")
                                 else PLAY_CSP if path.startswith("/play/") else SITE_CSP)
                super().end_headers()

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.httpd.root = Path(root).resolve()
        self.httpd.cross_origin_isolation = False
        self.httpd.log = None
        self.httpd.daemon_threads = True
        self.thread = threading.Thread(target=self.httpd.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        self.thread.start()
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}/"

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Chrome:
    """One headless Chrome with a profile of its own (deleted on close), and its page."""

    def __init__(self, name: str, software_gl: bool = False):
        from k2c import cdp
        self.profile = WORK / f"profile-{name}"
        shutil.rmtree(self.profile, ignore_errors=True)
        self.browser = cdp.Browser.launch(profile_dir=self.profile, headless=True, window=(1280, 720),
                                          software_gl=software_gl)
        self.page = self.browser.page()
        self.page.add_init_script(VIOLATIONS)
        self.page.call("DOM.enable")

    def run(self, expression: str, timeout: float = 60.0):
        return self.page.evaluate(expression, await_promise=True, timeout=timeout)

    def wait(self, expression: str, timeout: float = 60.0, what: str = ""):
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                last = self.page.evaluate(expression)
            except Exception as error:          # a frame that is not there yet, a page that navigates
                last = repr(error)
            if last is True or (last and not isinstance(last, str)):
                return last
            time.sleep(0.2)
        raise AssertionError(f"{what or expression} did not come true within {timeout:.0f}s (last: {last!r})")

    def game(self):
        """The DevTools connection of the game frame (play/game/ in the Play page). The frame has an
        opaque origin, so the Play page cannot reach into it; Chrome runs it as a target of its own
        (an out-of-process frame), which is attached here. None while there is no frame."""
        targets = [t for t in self.browser.targets() if t.get("type") == "iframe" and "/play/game/" in t.get("url", "")]
        if not targets:
            self._game = None
            return None
        target = targets[-1]
        if getattr(self, "_game", None) is None or self._game_id != target["id"] or self._game.closed:
            self._game = self.browser.attach(target)
            self._game_id = target["id"]
            self._game.call("Runtime.enable")
        return self._game

    def frame(self, expression: str, timeout: float = 60.0):
        """Evaluates `expression` in the game frame (promises awaited)."""
        game = self.game()
        if game is None:
            raise AssertionError("there is no game frame")
        return game.evaluate(expression, await_promise=True, timeout=timeout)

    def frame_wait(self, expression: str, timeout: float = 60.0, what: str = ""):
        """Waits until `expression`, evaluated in the game frame, is true (or a non-string value)."""
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                last = self.frame(expression, timeout=10)
            except Exception as error:      # no frame yet, a frame that reloads
                self._game = None
                last = repr(error)
            if last is True or (last and not isinstance(last, str)):
                return last
            time.sleep(0.25)
        raise AssertionError(f"{what or expression} did not come true in the game frame within {timeout:.0f}s (last: {last!r})")

    def frame_errors(self) -> list[str]:
        game = self.game()
        if game is None:
            return []
        return [f"{e.get('source')}: {e.get('text')} {e.get('url') or ''}".strip() for e in game.console()
                if e.get("level") == "error" or e.get("source") == "exception"]

    def pick(self, path: Path) -> None:
        self.run("k2cPlay.lines = []; k2cPlay.failed = false")
        root = self.page.call("DOM.getDocument", {"depth": 0})["root"]["nodeId"]
        node = self.page.call("DOM.querySelector", {"nodeId": root, "selector": "#play-file"})["nodeId"]
        self.page.call("DOM.setFileInputFiles", {"files": [str(path)], "nodeId": node})

    def picked(self, timeout: float = 60.0) -> dict:
        """After a pick: {phase, lines, failed, what} once the page has said something."""
        self.wait("k2cPlay.phase === 'chosen' || (k2cPlay.phase === 'start' && k2cPlay.lines.length > 0)",
                  timeout, "the page's verdict on the file")
        return self.run("({phase: k2cPlay.phase, lines: k2cPlay.lines, failed: k2cPlay.failed, "
                        "what: document.getElementById('play-what').textContent, "
                        "detail: Array.from(document.querySelectorAll('#play-status .quiet')).map(p => p.textContent)})")

    def errors(self) -> list[str]:
        lines = []
        for entry in self.page.console():
            if entry.get("level") == "error" or entry.get("source") == "exception":
                lines.append(f"{entry.get('source')}: {entry.get('text')} {entry.get('url') or ''}".strip())
        return lines

    def violations(self) -> list[str]:
        return self.run("window.__k2cViolations || []") or []

    def shot(self, name: str) -> Path:
        PROOF.mkdir(parents=True, exist_ok=True)
        path = PROOF / f"{name}.png"
        path.write_bytes(self.page.screenshot())
        return path

    def close(self):
        try:
            self.browser.close(delete_profile=True)
        finally:
            shutil.rmtree(self.profile, ignore_errors=True)


class Peak:
    """Peak private memory of a Chrome (all its processes, and the tab: renderer + GPU), sampled."""

    def __init__(self, pid: int, every: float = 1.0):
        from k2c import webbench
        self.sample = lambda: webbench.chrome_memory(pid)
        self.total = 0.0
        self.tab = 0.0
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._loop, args=(every,), daemon=True)
        self.thread.start()

    def _loop(self, every):
        while not self.stopped.is_set():
            numbers = self.sample()
            self.tab = max(self.tab, numbers.get("tab_mib", 0.0))
            self.total = max(self.total, sum(v for k, v in numbers.items() if k != "tab_mib"))
            self.stopped.wait(every)

    def stop(self) -> dict:
        self.stopped.set()
        self.thread.join(90)
        return {"peak_total_mib": round(self.total), "peak_tab_mib": round(self.tab)}


def wait_still(chrome: Chrome, timeout: float = 180.0) -> float:
    """Waits until two screenshots two seconds apart are the same (the title screen has settled)."""
    started = time.monotonic()
    last = chrome.page.screenshot()
    while time.monotonic() - started < timeout:
        time.sleep(2.0)
        shot = chrome.page.screenshot()
        if shot == last:
            return round(time.monotonic() - started, 1)
        last = shot
    return -1.0


def write_proof(name: str, data: dict) -> None:
    PROOF.mkdir(parents=True, exist_ok=True)
    path = PROOF / "numbers.json"
    numbers = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    numbers[name] = data
    path.write_text(json.dumps(numbers, indent=2), encoding="utf-8")


# -- the page's logic, on made-up bundles ------------------------------------------------------------

@unittest.skipUnless(RUN_LOGIC, "runs the play page in Chrome; set K2C_RUN_WEB=1 (or K2C_BUNDLE_BUILD)")
class PageLogic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        problem = chrome_problem()
        if problem:
            raise unittest.SkipTest(problem)
        from tests.unit.test_webbundle import make_build
        cls.temp = tempfile.TemporaryDirectory(dir=WORK if WORK.is_dir() else None)
        base = Path(cls.temp.name)
        build = base / "web"
        cls.served = make_build(build, random.Random(11))
        original = webbundle.GZ_MIN
        webbundle.GZ_MIN = 1000
        try:
            cls.good = base / "good.k2cweb"
            cls.manifest = webbundle.make(build, cls.good, progress=None)
            cls.zip64 = base / "zip64.k2cweb"
            webbundle.make(build, cls.zip64, progress=None, zip64_limit=0)
        finally:
            webbundle.GZ_MIN = original
        data = cls.good.read_bytes()
        cls.cut = base / "cut.k2cweb"
        cls.cut.write_bytes(data[:len(data) * 2 // 3])
        cls.damaged = base / "damaged.k2cweb"
        with zipfile.ZipFile(cls.good) as archive:
            info = archive.getinfo("audio/03/0000000000000003.ogg")
        flipped = bytearray(data)
        flipped[info.header_offset + 30 + len(info.filename) + 20] ^= 0xFF
        cls.damaged.write_bytes(bytes(flipped))
        cls.foreign = base / "photos.k2cweb"
        with zipfile.ZipFile(cls.foreign, "w") as archive:
            archive.writestr("readme.txt", "not a game")
        cls.noise = base / "noise.k2cweb"
        cls.noise.write_bytes(random.Random(3).randbytes(5000))
        manifest = dict(cls.manifest, bundle=webbundle.FORMAT + 1)
        cls.newer = base / "newer.k2cweb"
        with zipfile.ZipFile(cls.good) as source, zipfile.ZipFile(cls.newer, "w") as target:
            target.writestr(webbundle.MANIFEST, json.dumps(manifest))
            for name in source.namelist()[1:]:
                target.writestr(name, source.read(name))
        cls.site_root = assemble(base)
        cls.site = Site(cls.site_root)
        cls.chrome = Chrome("logic")
        cls.chrome.page.navigate(cls.site.url + "play/")
        cls.chrome.wait("!!window.k2cPlay && document.readyState === 'complete'", 30, "the Play page")

    @classmethod
    def tearDownClass(cls):
        cls.chrome.close()
        cls.site.close()
        cls.temp.cleanup()

    def test_pure_functions(self):
        result = self.chrome.run("""(() => {
          const B = K2CBundle;
          return {
            ranges: [B.parseRange('bytes=2-9', 100), B.parseRange('bytes=-5', 100), B.parseRange('bytes=90-', 100),
                     B.parseRange('bytes=100-', 100), B.parseRange('bytes=5-200', 100), B.parseRange('bytes=1-2,4-5', 100),
                     B.parseRange(null, 100), B.parseRange('bytes=-0', 100)],
            types: ['a/k.wasm', 'k.framework.js', 'x.json', 'audio/aa/x.ogg', 'data/p.000.bin'].map(B.contentType),
            lookup: [B.lookup({'a.js': 1, 'b.wasm.gz': 1, 'k2c-bundle.json': 1}, 'a.js'),
                     B.lookup({'a.js': 1, 'b.wasm.gz': 1}, 'b.wasm'), B.lookup({'k2c-bundle.json': 1}, 'k2c-bundle.json')],
            crc: B.crc32(new TextEncoder().encode('123456789')),
            line: B.versionLine({game_version: '2.5.0', patch_version: '0.1.0', protocol: 1,
                                 server: 'wss://k2c.911bob.dev/v1/ws'}, 1658345078),
            manifestChecks: [B.checkManifest({format: 'k2c-browser-bundle', bundle: 1, build_format: 1, entries: [], file_bytes: 1}).length,
                             B.checkManifest({format: 'zip'})[0].kind,
                             B.checkManifest({format: 'k2c-browser-bundle', bundle: 2, build_format: 1, entries: [], file_bytes: 1})[0].kind,
                             B.checkManifest({format: 'k2c-browser-bundle', bundle: 1, build_format: 2, entries: [], file_bytes: 1})[0].kind],
          };
        })()""")
        self.assertEqual(result["ranges"], [{"start": 2, "end": 10}, {"start": 95, "end": 100}, {"start": 90, "end": 100},
                                            "unsatisfiable", {"start": 5, "end": 100}, None, None, "unsatisfiable"])
        self.assertEqual(result["types"], ["application/wasm", "text/javascript; charset=utf-8",
                                           "application/json; charset=utf-8", "audio/ogg", "application/octet-stream"])
        self.assertEqual(result["lookup"], [{"name": "a.js", "gzip": False}, {"name": "b.wasm.gz", "gzip": True}, None])
        self.assertEqual(result["crc"], 0xCBF43926)
        self.assertEqual(result["line"], "Kingdom Two Crowns 2.5.0, patch 0.1.0, protocol 1, server k2c.911bob.dev, 1.66 GB")
        self.assertEqual(result["manifestChecks"], [0, "not-bundle", "newer", "newer"])

    def test_a_good_file_and_its_zip64_twin(self):
        for path in (self.good, self.zip64):
            with self.subTest(file=path.name):
                self.chrome.pick(path)
                verdict = self.chrome.picked()
                self.assertEqual(verdict["phase"], "chosen", verdict)
                self.assertEqual(verdict["what"], "Kingdom Two Crowns 2.5.0, patch 0.1.0, protocol "
                                 f"{self.manifest['protocol']}, server relay.example.org")
                entries = self.chrome.run("Object.keys(k2cPlay.bundle.entries).length")
                self.assertEqual(entries, len(self.manifest["entries"]) + 1)

    def test_files_the_page_refuses(self):
        cases = [
            (self.cut, "The file is incomplete: it has"),
            (self.foreign, "This is not a K2C Port browser file."),
            (self.noise, "This is not a K2C Port browser file."),
            (self.newer, "This browser file was made by a newer patcher than this page knows."),
        ]
        for path, line in cases:
            with self.subTest(file=path.name):
                self.chrome.pick(path)
                verdict = self.chrome.picked()
                self.assertEqual(verdict["phase"], "start")
                self.assertTrue(verdict["failed"])
                self.assertTrue(verdict["lines"][0].startswith(line), verdict)

    def test_a_damaged_part_is_found_by_the_check(self):
        self.chrome.pick(self.damaged)
        self.assertEqual(self.chrome.picked()["phase"], "chosen", "the structure is whole; only a part's bytes differ")
        self.chrome.run("k2cPlay.lines = []; document.getElementById('play-check').click()")
        self.chrome.wait("k2cPlay.phase === 'chosen' && k2cPlay.lines.length > 0", 60, "the check")
        lines = self.chrome.run("k2cPlay.lines")
        self.assertTrue(lines[0].startswith("The file is damaged: 1 part differs from what the patcher wrote."), lines)
        self.chrome.pick(self.good)
        self.chrome.picked()
        self.chrome.run("k2cPlay.lines = []; document.getElementById('play-check').click()")
        self.chrome.wait("k2cPlay.phase === 'chosen' && k2cPlay.lines.length > 0", 60, "the check")
        self.assertEqual(self.chrome.run("k2cPlay.lines"), ["Every part of the file is as the patcher wrote it."])

    def test_the_game_frame_gets_its_files_from_the_picked_file(self):
        chrome = self.chrome
        chrome.pick(self.good)
        self.assertEqual(chrome.picked()["phase"], "chosen")
        chrome.run("document.getElementById('play-start').click()")
        try:
            chrome.frame_wait("!!(window.k2cHost && k2cHost.active)", 30, "the game page in its frame")
            fetches = """(async () => {
              const digest = async (response) => {
                const bytes = await response.arrayBuffer();
                return Array.from(new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)), b => b.toString(16).padStart(2, '0')).join('');
              };
              const get = async (path, init) => {
                let response;
                try { response = await fetch(path, init); } catch (e) { return {status: e.name}; }
                const body = response.status === 200 || response.status === 206 ? await digest(response.clone()) : await response.text();
                return {status: response.status, type: response.headers.get('Content-Type'),
                        length: response.headers.get('Content-Length'), range: response.headers.get('Content-Range'),
                        body: body};
              };
              return {
                build: await get('k2c-build.json?' + Date.now()),
                wasm: await get('code/k2c.0123456789abcdef.wasm'),
                part: await get('data/pack.fedcba9876543210.001.bin'),
                clip: await get('audio/02/0000000000000002.ogg'),
                ranged: await get('audio/02/0000000000000002.ogg', {headers: {Range: 'bytes=4-11'}}),
                beyond: await get('audio/02/0000000000000002.ogg', {headers: {Range: 'bytes=9999-'}}),
                head: await get('audio/02/0000000000000002.ogg', {method: 'HEAD'}),
                missing: await get('audio/ff/nothing.ogg'),
                manifest: await get('k2c-bundle.json'),
              };
            })()"""
            sha = lambda data: hashlib.sha256(data).hexdigest()
            clip = self.served["audio/02/0000000000000002.ogg"]
            result = chrome.frame(fetches)
            self.assertEqual(result["build"]["body"], sha(self.served["k2c-build.json"]))
            self.assertEqual(result["build"]["type"], "application/json; charset=utf-8")
            self.assertEqual(result["wasm"]["type"], "application/wasm")
            self.assertEqual(result["wasm"]["body"], sha(self.served["code/k2c.0123456789abcdef.wasm"]), "decompressed")
            self.assertEqual(result["part"]["body"], sha(self.served["data/pack.fedcba9876543210.001.bin"]))
            self.assertEqual((result["clip"]["status"], result["clip"]["type"], result["clip"]["length"]),
                             (200, "audio/ogg", str(len(clip))))
            self.assertEqual(result["clip"]["body"], sha(clip))
            self.assertEqual((result["ranged"]["status"], result["ranged"]["range"], result["ranged"]["length"]),
                             (206, f"bytes 4-11/{len(clip)}", "8"))
            self.assertEqual(result["ranged"]["body"], sha(clip[4:12]))
            self.assertEqual(result["beyond"]["status"], 416)
            self.assertEqual((result["head"]["status"], result["head"]["length"]), (200, str(len(clip))))
            self.assertEqual(result["missing"]["status"], 404)
            # Not one of the game's files: asked of the server from the frame's opaque origin, which the
            # server does not answer readably (no CORS), so the manifest stays the Play page's.
            self.assertEqual(result["manifest"]["status"], "TypeError", "the manifest is the page's, not the game's")
            # The frame is an origin of its own: none of the Play page's storage, cookie or document.
            reach = chrome.frame("""(() => {
              const tries = {};
              const t = (name, fn) => { try { fn(); tries[name] = 'reached'; } catch (e) { tries[name] = e.name; } };
              t('localStorage', () => localStorage.length);
              t('cookie', () => document.cookie);
              t('parent', () => parent.document.title);
              return {origin: self.origin, tries};
            })()""")
            self.assertEqual(reach, {"origin": "null", "tries": {"localStorage": "SecurityError", "cookie": "SecurityError",
                                                                 "parent": "SecurityError"}})
            # A request outside the game's files and the protocol's types is refused by the Play page.
            self.assertGreaterEqual(chrome.run("k2cPlay.stage.counts.file"), 9)
        finally:
            chrome.page.navigate(self.site.url + "play/")
            chrome.wait("!!window.k2cPlay && document.readyState === 'complete'", 30)

    def test_the_game_page_alone_leads_to_the_play_page(self):
        chrome = self.chrome
        chrome.page.navigate(self.site.url + "play/game/", wait="none")
        chrome.wait("location.pathname === '/play/' && !!window.k2cPlay && document.readyState === 'complete'", 30,
                    "back on the Play page")

    def test_the_policy_in_the_page_matches_the_doc(self):
        # The policies themselves are held equal to the relay's by tests/unit/test_sitebuild.py.
        doc = " ".join((ROOT / "docs" / "port" / "browser-bundle.md").read_text(encoding="utf-8").split())
        self.assertIn(PLAY_CSP, doc)
        self.assertIn(GAME_CSP, doc)
        self.assertEqual(self.chrome.violations(), [])


# -- the real game ------------------------------------------------------------------------------------

@unittest.skipUnless(BUILD, "set K2C_BUNDLE_BUILD to a browser build folder (dist/web) to play it from a browser file")
class RealBuild(unittest.TestCase):
    """In order: plain files (baseline), the picked file (and its sound clips), keep and remove,
    damaged files. Each step starts and closes its own Chrome."""

    @classmethod
    def setUpClass(cls):
        problem = chrome_problem()
        if problem:
            raise unittest.SkipTest(problem)
        cls.build = Path(BUILD)
        WORK.mkdir(parents=True, exist_ok=True)
        cls.made = None
        if BUNDLE_FILE:
            cls.bundle = Path(BUNDLE_FILE)
        else:
            cls.bundle = cls.made = WORK / "test.k2cweb"
            started = time.monotonic()
            webbundle.make(cls.build, cls.bundle, progress=None)
            write_proof("make", {"seconds": round(time.monotonic() - started, 1), "bytes": cls.bundle.stat().st_size})
        with open(cls.bundle, "rb") as handle:
            cls.compressed = webbundle.read_manifest(handle, cls.bundle.stat().st_size).get("compressed", "gzip")
        cls.site_root = assemble(WORK)
        cls.site = Site(cls.site_root)

    @classmethod
    def tearDownClass(cls):
        cls.site.close()
        shutil.rmtree(cls.site_root, ignore_errors=True)
        if cls.made is not None and os.environ.get("K2C_BUNDLE_KEEP") != "1":
            cls.made.unlink(missing_ok=True)

    def start_game(self, chrome: Chrome, timeout: float = 600) -> dict:
        """Presses the game's Play once it is ready; returns the loader's numbers once it runs."""
        chrome.frame_wait("!!(window.k2c && ['ready','failed'].includes(k2c.state))", timeout, "the game is ready")
        self.assertEqual(chrome.frame("k2c.state"), "ready", chrome.frame("String(k2c.error)"))
        self.assertEqual(chrome.frame("self.origin"), "null", "the game runs in an opaque origin")
        ready_at = time.monotonic()
        chrome.frame("document.getElementById('k2c-play').click()")
        chrome.frame_wait("k2c.state === 'running' || k2c.state === 'failed'", timeout, "the game runs")
        self.assertEqual(chrome.frame("k2c.state"), "running", chrome.frame("String(k2c.error)"))
        numbers = chrome.frame("k2c.numbers()")
        numbers["ready_to_running_s"] = round(time.monotonic() - ready_at, 1)
        return numbers

    def assert_clean(self, chrome: Chrome):
        self.assertEqual(chrome.violations(), [])
        errors = [line for line in chrome.errors() + chrome.frame_errors() if "favicon" not in line]
        self.assertEqual(errors, [])

    def plain_run(self, url: str) -> dict:
        chrome = Chrome("plain")
        peak = Peak(chrome.browser.process.pid)
        try:
            started = time.monotonic()
            chrome.page.navigate(url)
            chrome.wait("!!(window.k2c && ['ready','failed'].includes(k2c.state))", 600, "the game is ready")
            ready_at = time.monotonic()
            chrome.run("document.getElementById('k2c-play').click()")
            chrome.wait("k2c.state === 'running' || k2c.state === 'failed'", 600, "the game runs")
            running = time.monotonic() - started
            self.assertEqual(chrome.run("k2c.state"), "running", chrome.run("k2c.error"))
            numbers = chrome.run("k2c.numbers()")
            time.sleep(5)
            return {"to_running_s": round(running, 1), "ready_s": round(ready_at - started, 1),
                    "marks": numbers["marks"], **peak.stop(), "textures": numbers["textures"]}
        finally:
            peak.stop()
            chrome.close()

    def bundle_run(self, clips: bool) -> dict:
        chrome = Chrome("bundle")
        peak = Peak(chrome.browser.process.pid)
        try:
            chrome.page.navigate(self.site.url + "play/")
            chrome.wait("!!window.k2cPlay && document.readyState === 'complete'", 30, "the page is ready")
            started = time.monotonic()
            chrome.pick(self.bundle)
            verdict = chrome.picked()
            self.assertEqual(verdict["phase"], "chosen", verdict)
            chosen = time.monotonic() - started
            chrome.shot("bundle-picked")
            chrome.run("document.getElementById('play-start').click()")
            numbers = self.start_game(chrome)
            running = time.monotonic() - started
            time.sleep(5)
            self.assert_clean(chrome)
            result = {"to_running_s": round(running, 1), "pick_to_chosen_s": round(chosen, 2),
                      "what": verdict["what"], "marks": numbers["marks"], **peak.stop(),
                      "textures": numbers["textures"], "audio": chrome.frame("k2c.numbers().audio")}
            if clips:
                result["clips"] = self.sound_clips(chrome)
            return result
        finally:
            peak.stop()
            chrome.close()

    def sound_clips(self, chrome: Chrome) -> dict:
        """Sound clips the game loads while it runs come from the picked file through the Play page."""
        asked = chrome.run("k2cPlay.stage.counts.file")
        clips = chrome.frame("k2c.module.k2cAudio.clips.slice(0, 40).map(c => c.file)")
        fetched = chrome.frame(f"""Promise.all({json.dumps(clips)}.map(f =>
            fetch('audio/' + f).then(r => r.ok ? r.arrayBuffer().then(b => b.byteLength) : -r.status)))""")
        self.assertTrue(all(size > 0 for size in fetched), fetched)
        self.assertGreaterEqual(chrome.run("k2cPlay.stage.counts.file") - asked, len(clips))
        # A long clip the way the audio library streams it: a media element given its address plays
        # it from a blob: URL of the picked file's entry, made in the frame.
        streamed = chrome.frame("""(async () => {
          const list = k2c.module.k2cAudio, limit = typeof list.decodeLimit === 'number' ? list.decodeLimit : 15;
          const clip = list.clips.find(c => c.seconds > limit);
          if (!clip) return 'no long clip';
          const element = new Audio();
          element.muted = true;
          element.src = (list.base || '') + clip.file;
          await element.play();
          await new Promise((resolve) => setTimeout(resolve, 500));
          const out = {blob: element.currentSrc.startsWith('blob:'), playing: !element.paused && element.currentTime > 0};
          element.pause();
          return out;
        })()""")
        self.assertEqual(streamed, {"blob": True, "playing": True})
        time.sleep(3)
        self.assertEqual(chrome.frame("k2c.state"), "running")
        self.assert_clean(chrome)
        audio = chrome.frame("k2c.numbers().audio")
        self.assertEqual(audio["failed"], 0, audio)
        return {"clips_fetched": len(fetched), "audio": audio}

    @staticmethod
    def summary(runs: list[dict]) -> dict:
        middle = lambda key: sorted(run[key] for run in runs)[len(runs) // 2]
        return {"median_to_running_s": middle("to_running_s"), "median_peak_total_mib": middle("peak_total_mib"),
                "median_peak_tab_mib": middle("peak_tab_mib"), "runs": runs}

    def test_1_plain_files_baseline(self):
        from k2c import webserve
        server = webserve.serve(self.build, port=0)
        try:
            write_proof("plain", self.summary([self.plain_run(server.url) for _ in range(RUNS)]))
        finally:
            server.close()

    def test_2_from_the_picked_file(self):
        runs = [self.bundle_run(clips=number == RUNS - 1) for number in range(RUNS)]
        write_proof(f"bundle-{self.compressed}", self.summary(runs))

    def test_5_first_screen_in_software_gl(self):
        """Screenshots of the game need software GL: with the GPU, headless Chrome captures a black
        canvas (as tests/integration/test_web_textures.py found)."""
        chrome = Chrome("screen", software_gl=True)
        try:
            chrome.page.navigate(self.site.url + "play/")
            chrome.wait("!!window.k2cPlay && document.readyState === 'complete'", 30, "the page is ready")
            chrome.pick(self.bundle)
            self.assertEqual(chrome.picked()["phase"], "chosen")
            chrome.run("document.getElementById('play-start').click()")
            self.start_game(chrome)
            still = wait_still(chrome)
            chrome.shot("first-screen")
            clips = self.sound_clips(chrome)
            write_proof("screen", {"still_after_s": still, "clips": clips})
        finally:
            chrome.close()

    def test_3_keep_on_this_computer_then_remove(self):
        chrome = Chrome("keep")
        try:
            chrome.page.navigate(self.site.url + "play/")
            chrome.wait("!!window.k2cPlay && document.readyState === 'complete'", 30, "the page is ready")
            chrome.pick(self.bundle)
            self.assertEqual(chrome.picked()["phase"], "chosen")
            self.assertFalse(chrome.run("document.getElementById('play-keep').hidden"), "the page offers to keep it")
            started = time.monotonic()
            chrome.run("k2cPlay.lines = []; document.getElementById('play-keep').click()")
            chrome.wait("k2cPlay.phase === 'chosen' && k2cPlay.lines.length > 0", 900, "the copy")
            kept_s = time.monotonic() - started
            lines = chrome.run("k2cPlay.lines")
            self.assertEqual(lines, ["The file is kept on this computer. Next time, play it from Kept on this computer."])
            # A new visit: the kept copy is offered without picking anything.
            chrome.page.navigate(self.site.url + "play/")
            chrome.wait("!!window.k2cPlay && !document.getElementById('play-kept').hidden", 30,
                        "the kept copy is offered")
            line = chrome.run("document.getElementById('play-kept-line').textContent")
            started = time.monotonic()
            chrome.run("document.getElementById('play-kept-start').click()")
            numbers = self.start_game(chrome)
            running = time.monotonic() - started
            time.sleep(3)
            self.assert_clean(chrome)
            write_proof("keep", {"copy_and_check_s": round(kept_s, 1), "kept_line": line,
                                 "to_running_s": round(running, 1), "marks": numbers["marks"]})
            # Remove: the dialog, then the copy is gone.
            chrome.page.navigate(self.site.url + "play/")
            chrome.wait("!document.getElementById('play-kept').hidden", 30)
            chrome.run("document.getElementById('play-kept-remove').click()")
            self.assertTrue(chrome.run("document.getElementById('play-remove-dialog').open"))
            chrome.run("k2cPlay.lines = []; document.getElementById('play-remove-yes').click()")
            chrome.wait("k2cPlay.lines.length > 0", 30)
            self.assertEqual(chrome.run("k2cPlay.lines"), ["The kept file is removed. Your kingdoms stay."])
            self.assertTrue(chrome.run("document.getElementById('play-kept').hidden"))
            left = chrome.run("""(async () => { const root = await navigator.storage.getDirectory();
                const dir = await root.getDirectoryHandle('bundles'); const names = [];
                for await (const name of dir.keys()) names.push(name); return names; })()""")
            self.assertEqual(left, [])
        finally:
            chrome.close()

    def test_4_damaged_and_foreign_files(self):
        chrome = Chrome("damaged")
        try:
            chrome.page.navigate(self.site.url + "play/")
            chrome.wait("!!window.k2cPlay && document.readyState === 'complete'", 30, "the page is ready")
            # A file that is not a bundle: the build's own wasm.
            other = next((self.build / "code").glob("*.wasm.gz"))
            chrome.pick(other)
            foreign = chrome.picked()
            self.assertEqual(foreign["lines"][0], "This is not a K2C Port browser file. Pick the file that ends in .k2cweb.")
            chrome.shot("refused-foreign")
            # A copy cut short and one with a changed byte, made in the page from the real file
            # (blobs: nothing is written to disk).
            chrome.pick(self.bundle)
            self.assertEqual(chrome.picked()["phase"], "chosen")
            chrome.run("""(() => {
              const file = k2cPlay.bundle.file;
              window.__cut = new File([file.slice(0, Math.floor(file.size * 0.6))], 'cut.k2cweb');
              const name = Object.keys(k2cPlay.bundle.entries).find(n => n.endsWith('.wasm.gz'));
              const entry = k2cPlay.bundle.entries[name];
              const at = entry.offset + 4096;
              window.__damaged = new File([file.slice(0, at), new Uint8Array([0x55, 0xAA, 0x55]), file.slice(at + 3)], 'damaged.k2cweb');
            })()""")
            chrome.run("""k2cPlay.lines = []; (() => { const dt = new DataTransfer(); dt.items.add(window.__cut);
                const input = document.getElementById('play-file'); input.files = dt.files;
                input.dispatchEvent(new Event('change')); })()""")
            verdict = chrome.picked()
            self.assertEqual(verdict["phase"], "start")
            self.assertTrue(verdict["lines"][0].startswith("The file is incomplete: it has"), verdict)
            self.assertTrue(verdict["lines"][0].endswith("Copy it again."), verdict)
            chrome.shot("refused-cut")
            cut_line = verdict["lines"][0]
            chrome.run("""k2cPlay.lines = []; (() => { const dt = new DataTransfer(); dt.items.add(window.__damaged);
                const input = document.getElementById('play-file'); input.files = dt.files;
                input.dispatchEvent(new Event('change')); })()""")
            self.assertEqual(chrome.picked()["phase"], "chosen")
            started = time.monotonic()
            chrome.run("k2cPlay.lines = []; document.getElementById('play-check').click()")
            chrome.wait("k2cPlay.phase === 'chosen' && k2cPlay.lines.length > 0", 300, "the check")
            check_s = round(time.monotonic() - started, 1)
            damaged = chrome.run("k2cPlay.lines")
            self.assertTrue(damaged[0].startswith("The file is damaged: 1 part differs from what the patcher wrote."), damaged)
            chrome.shot("refused-damaged")
            write_proof("refusals", {"foreign": foreign["lines"], "cut": cut_line, "damaged": damaged,
                                     "check_s": check_s})
        finally:
            chrome.close()


if __name__ == "__main__":
    unittest.main()
