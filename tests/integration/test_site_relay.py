# SPDX-License-Identifier: AGPL-3.0-or-later
"""The public web root served by the relay itself, in headless Chrome (k2c/sitebuild.py,
services/relay/internal/web, docs/services/relay.md "Web root").

The relay is built from services/relay/ and started on loopback with the folder
``python -m k2c sitebuild`` writes, so every page gets the headers the server image sends (not a
test server's). Then:

* SiteAndPlay: the site's pages and the Play page load with no console error and no policy
  violation; a browser file made from a made-up build (no game files) is picked, Play puts the
  game's loader page into the sandboxed frame (framing from the same origin is allowed there, and
  only there), whose origin is opaque, and the Play page answers the frame's requests for the
  game's files from the picked file.
* PlayHost: K2C_RELAY_PLAY_HOST=play.localhost:<port>. Chrome follows /play/ from the main host to
  the Play host, the Play page loads clean there, and the site's pages are not served on it.
* RealGame: only with K2C_BUNDLE_BUILD (or K2C_WEB_BUILD) naming a browser build folder (dist/web;
  K2C_BUNDLE_FILE may name a .k2cweb made from it): the real game runs from the picked file on
  the relay's Play page with no console error and no policy violation.

Needs Chrome and Go; runs with K2C_RUN_WEB=1 or when a build is named. Work files go to
work/public/site-relay/ and are removed afterwards.
"""
from __future__ import annotations

import os
import random
import shutil
import socket
import subprocess
import tempfile
import time
import unittest
from pathlib import Path

from k2c import layout, sitebuild, webbundle
from tests.integration.test_web_bundle import Chrome, chrome_problem

ROOT = layout.ROOT
WORK = ROOT / "work" / "public" / "site-relay"
BUILD = os.environ.get("K2C_BUNDLE_BUILD") or os.environ.get("K2C_WEB_BUILD")
BUNDLE_FILE = os.environ.get("K2C_BUNDLE_FILE")
RUN = os.environ.get("K2C_RUN_WEB") == "1" or bool(BUILD)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def get(url: str) -> tuple[int, object, bytes]:
    """One GET without following redirects, always to 127.0.0.1 with the URL's host name as Host
    (Windows does not resolve *.localhost; Chrome does by itself). The headers ignore case."""
    import http.client
    from urllib.parse import urlsplit
    parts = urlsplit(url)
    connection = http.client.HTTPConnection("127.0.0.1", parts.port, timeout=10)
    try:
        connection.request("GET", parts.path or "/", headers={"Host": parts.netloc})
        response = connection.getresponse()
        return response.status, response.headers, response.read()
    finally:
        connection.close()


class Relay:
    """The relay binary with the web root, on loopback."""

    binary: Path | None = None

    @classmethod
    def build(cls, folder: Path) -> Path:
        if cls.binary is None or not cls.binary.is_file():
            go = shutil.which("go")
            if not go:
                raise unittest.SkipTest("Go is not installed")
            cls.binary = folder / ("relay.exe" if os.name == "nt" else "relay")
            subprocess.run([go, "build", "-o", str(cls.binary), "./cmd/relay"], cwd=layout.RELAY, check=True,
                           capture_output=True, timeout=600)
        return cls.binary

    def __init__(self, binary: Path, web: Path, play_host: str = "", port: int | None = None,
                 extra: dict[str, str] | None = None, log: Path | None = None):
        self.port = port or free_port()
        env = {key: value for key, value in os.environ.items() if not key.startswith("K2C_")}
        env.update({"K2C_RELAY_ADDR": f"127.0.0.1:{self.port}", "K2C_RELAY_TRUST_PROXY": "0",
                    "K2C_RELAY_WEB_ROOT": str(web), "K2C_RELAY_PLAY_HOST": play_host, "K2C_RELAY_PUBLIC": "0"})
        env.update(extra or {})
        self.env = env
        # A log file when the run writes many lines (a pipe nobody reads fills up and stops the server).
        self.log = open(log, "wb") if log else None
        self.process = subprocess.Popen([str(binary)], env=env, stdout=self.log or subprocess.PIPE, stderr=subprocess.STDOUT)
        self.url = f"http://localhost:{self.port}/"
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            try:
                if get(f"http://localhost:{self.port}/healthz")[0] == 200:
                    return
            except OSError:
                pass
            time.sleep(0.2)
        self.close()
        raise AssertionError("the relay did not start")

    def close(self):
        self.process.terminate()
        try:
            self.process.wait(10)
        except subprocess.TimeoutExpired:
            self.process.kill()
        if self.process.stdout:
            self.process.stdout.close()
        if self.log:
            self.log.close()


class Base(unittest.TestCase):
    play_host = ""

    @classmethod
    def setUpClass(cls):
        problem = chrome_problem()
        if problem:
            raise unittest.SkipTest(problem)
        WORK.mkdir(parents=True, exist_ok=True)
        cls.temp = tempfile.TemporaryDirectory(dir=WORK)
        base = Path(cls.temp.name)
        cls.web = base / "web"
        sitebuild.assemble(cls.web)
        port = free_port()
        cls.relay = Relay(Relay.build(WORK), cls.web, cls.play_host.format(port=port), port)

    @classmethod
    def tearDownClass(cls):
        cls.relay.close()
        cls.temp.cleanup()

    def assert_clean(self, chrome: Chrome):
        self.assertEqual(chrome.violations(), [])
        self.assertEqual([line for line in chrome.errors() if "favicon" not in line], [])


@unittest.skipUnless(RUN, "runs the relay's web root in Chrome; set K2C_RUN_WEB=1 (or K2C_BUNDLE_BUILD)")
class SiteAndPlay(Base):
    def test_the_sites_pages_load_clean(self):
        chrome = Chrome("relay-site")
        try:
            for page in ("", "get.html", "self-host.html", "licences.html"):
                with self.subTest(page=page or "/"):
                    chrome.page.navigate(self.relay.url + page)
                    chrome.wait("document.readyState === 'complete'", 30)
                    if page == "get.html":
                        chrome.wait("!document.getElementById('android-figures').hidden", 15, "release.json read")
                    self.assert_clean(chrome)
        finally:
            chrome.close()

    def test_the_play_page_and_the_game_frame(self):
        from tests.unit.test_webbundle import make_build
        build, bundle = Path(self.temp.name) / "made-up", Path(self.temp.name) / "made-up.k2cweb"
        served = make_build(build, random.Random(5))
        webbundle.make(build, bundle, progress=None)
        chrome = Chrome("relay-play")
        try:
            chrome.page.navigate(self.relay.url + "play/")
            chrome.wait("!!window.k2cPlay && document.readyState === 'complete'", 30, "the Play page")
            self.assert_clean(chrome)
            chrome.pick(bundle)
            self.assertEqual(chrome.picked()["phase"], "chosen")
            # Play: the game's loader page from the relay in the frame (made-up code does not run; the
            # frame loading at all is what the policies decide).
            chrome.run("document.getElementById('play-start').click()")
            chrome.frame_wait("!!(window.k2c && window.k2cHost && k2cHost.active)", 30, "the game page in the frame")
            self.assertEqual(chrome.frame("self.origin"), "null")
            self.assertEqual(chrome.frame("location.pathname"), "/play/game/")
            answers = chrome.frame("""(async () => {
              const one = async (path) => { const r = await fetch(path);
                return {status: r.status, type: r.headers.get('Content-Type'), length: (await r.arrayBuffer()).byteLength}; };
              return {build: await one('k2c-build.json'), wasm: await one('code/k2c.0123456789abcdef.wasm'),
                      missing: await one('code/none.js')};
            })()""")
            self.assertEqual(answers["build"], {"status": 200, "type": "application/json; charset=utf-8",
                                                "length": len(served["k2c-build.json"])})
            self.assertEqual(answers["wasm"]["type"], "application/wasm")
            self.assertEqual(answers["wasm"]["length"], len(served["code/k2c.0123456789abcdef.wasm"]))
            self.assertEqual(answers["missing"]["status"], 404)
            self.assertGreaterEqual(chrome.run("k2cPlay.stage.counts.file"), 3)
            self.assertEqual(chrome.violations(), [])
            self.assertEqual([line for line in chrome.frame_errors() if "Refused" in line], [])
        finally:
            chrome.close()

    def test_the_headers_chrome_got_are_the_relays(self):
        for path, ancestors, frame in (("play/", "'none'", "DENY"), ("play/game/", "'self'", "SAMEORIGIN"),
                                       ("", "'none'", "DENY")):
            status, headers, _ = get(self.relay.url + path)
            with self.subTest(path=path):
                self.assertEqual(status, 200)
                self.assertTrue(headers["Content-Security-Policy"].endswith(f"frame-ancestors {ancestors}"))
                self.assertEqual(headers["X-Frame-Options"], frame)
                # The game page is sandboxed wherever it is opened.
                self.assertEqual(headers["Content-Security-Policy"].startswith("sandbox allow-scripts "), path == "play/game/")
        status, headers, _ = get(self.relay.url + "release.json")
        self.assertEqual((status, headers.get("Access-Control-Allow-Origin"), headers.get("Access-Control-Expose-Headers")),
                         (200, "*", "ETag"))
        self.assertTrue(headers.get("ETag"))


@unittest.skipUnless(RUN, "runs the relay's web root in Chrome; set K2C_RUN_WEB=1 (or K2C_BUNDLE_BUILD)")
class PlayHost(Base):
    play_host = "play.localhost:{port}"

    def test_play_moves_to_its_own_host_and_the_site_stays_off_it(self):
        port = self.relay.port
        play = f"http://play.localhost:{port}/"
        status, headers, _ = get(f"http://localhost:{port}/play/")
        self.assertEqual((status, headers.get("Location")), (301, play + "play/"))
        # The site's pages are not served on the Play host: its menu links lead to the site's host.
        for path in ("get.html", "get", "index.html", "self-host.html"):
            status, headers, body = get(play + path)
            self.assertEqual((status, headers.get("Location")), (301, f"http://localhost:{port}/{path}"), path)
            self.assertNotIn(b"<title>", body)
        self.assertEqual(get(play + "design/tokens.css")[0], 200)
        chrome = Chrome("relay-playhost")
        try:
            chrome.page.navigate(f"http://localhost:{port}/play/")
            chrome.wait("!!window.k2cPlay && document.readyState === 'complete'", 30, "the Play page")
            self.assertEqual(chrome.run("location.href"), play + "play/")
            self.assert_clean(chrome)
            chrome.page.navigate(f"http://localhost:{port}/")
            chrome.wait("document.readyState === 'complete'", 30)
            self.assertEqual(chrome.run("location.host"), f"localhost:{port}")
            self.assert_clean(chrome)
        finally:
            chrome.close()


@unittest.skipUnless(BUILD, "needs a browser build: set K2C_BUNDLE_BUILD (or K2C_WEB_BUILD) to dist/web")
class RealGame(Base):
    def test_the_game_runs_from_a_picked_file_on_the_relays_play_page(self):
        made = None
        bundle = Path(BUNDLE_FILE) if BUNDLE_FILE else None
        if bundle is None:
            bundle = made = Path(self.temp.name) / "game.k2cweb"
            webbundle.make(Path(BUILD), bundle, progress=None)
        chrome = Chrome("relay-game")
        try:
            chrome.page.navigate(self.relay.url + "play/")
            chrome.wait("!!window.k2cPlay && document.readyState === 'complete'", 30, "the page is ready")
            chrome.pick(bundle)
            self.assertEqual(chrome.picked()["phase"], "chosen")
            chrome.run("document.getElementById('play-start').click()")
            chrome.frame_wait("!!(window.k2c && ['ready','failed'].includes(k2c.state))", 600, "the game is ready")
            self.assertEqual(chrome.frame("k2c.state"), "ready", chrome.frame("String(k2c.error)"))
            chrome.frame("document.getElementById('k2c-play').click()")
            chrome.frame_wait("k2c.state === 'running' || k2c.state === 'failed'", 600, "the game runs")
            self.assertEqual(chrome.frame("k2c.state"), "running", chrome.frame("String(k2c.error)"))
            self.assertEqual(chrome.frame("self.origin"), "null")
            time.sleep(5)
            self.assert_clean(chrome)
            self.assertEqual(chrome.frame_errors(), [])
        finally:
            chrome.close()
            if made is not None:
                made.unlink(missing_ok=True)


def tearDownModule():
    if Relay.binary is not None:
        Relay.binary.unlink(missing_ok=True)
    try:
        WORK.rmdir()
    except OSError:
        pass


if __name__ == "__main__":
    unittest.main()
