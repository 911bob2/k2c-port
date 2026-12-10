# SPDX-License-Identifier: AGPL-3.0-or-later
"""The browser tooling against a real Chrome: k2c/cdp.py, k2c/webserve.py and k2c/websocket.py together.

Starts headless Chrome with throw-away profiles (one with the hardware GPU, one with
SwiftShader), serves a small test page with ``webserve``, and checks what the browser build's
tests rely on: script evaluation, console capture, screenshots, WebGL 2 (the renderer string is
printed), a WebSocket from the page to a ``websocket.Server`` both ways, key and touch input
arriving as DOM events, response headers for ``.wasm`` and precompressed files as the page sees
them, and CPU throttling. Runs only with ``K2C_RUN_WEB_BROWSER=1`` and a Chrome on the machine.
"""
import os
import shutil
import tempfile
import time
import unittest
from pathlib import Path

RUN = os.environ.get("K2C_RUN_WEB_BROWSER") == "1"

PAGE = """<!doctype html>
<html><head><meta charset="utf-8"><title>k2c browser test</title>
<style>html, body { margin: 0; width: 100%; height: 100%; background: #284; }</style></head>
<body>
<script>
window.__events = [];
for (const type of ["keydown", "keyup", "touchstart", "touchend", "pointerdown", "click"]) {
  document.addEventListener(type, (e) => {
    window.__events.push({type, key: e.key || null, code: e.code || null,
                          touches: e.changedTouches ? e.changedTouches.length : null});
  }, {passive: true});
}
</script>
</body></html>
"""

WEBGL_PROBE = """(() => {
  const canvas = document.createElement("canvas");
  const gl = canvas.getContext("webgl2");
  if (!gl) return {webgl2: false};
  const info = gl.getExtension("WEBGL_debug_renderer_info");
  return {
    webgl2: true,
    version: gl.getParameter(gl.VERSION),
    vendor: info ? gl.getParameter(info.UNMASKED_VENDOR_WEBGL) : gl.getParameter(gl.VENDOR),
    renderer: info ? gl.getParameter(info.UNMASKED_RENDERER_WEBGL) : gl.getParameter(gl.RENDERER),
  };
})()"""

WASM = b"\0asm\x01\0\0\0"
TEXT = ("Kingdom browser build asset. " * 40).encode()


def brotli_stored(data: bytes) -> bytes:
    """A valid Brotli stream holding ``data`` in uncompressed meta-blocks (RFC 7932, section 9.2).

    The standard library has no Brotli encoder; stored blocks are enough to test serving.
    """
    out = bytearray()
    bits = nbits = 0

    def put(value: int, count: int) -> None:
        nonlocal bits, nbits
        bits |= value << nbits
        nbits += count

    def flush() -> None:
        nonlocal bits, nbits
        out.extend(bits.to_bytes((nbits + 7) // 8, "little"))
        bits = nbits = 0

    put(0, 1)                                   # WBITS = 16
    for start in range(0, len(data), 65536):
        chunk = data[start:start + 65536]
        put(0, 1)                               # ISLAST = 0
        put(0, 2)                               # MNIBBLES = 4
        put(len(chunk) - 1, 16)                 # MLEN - 1
        put(1, 1)                               # ISUNCOMPRESSED
        flush()
        out += chunk
    put(1, 1)                                   # ISLAST
    put(1, 1)                                   # ISLASTEMPTY
    flush()
    return bytes(out)


def _chrome_missing() -> str | None:
    from k2c.androidsdk import ToolError
    from k2c.cdp import find_chrome
    try:
        find_chrome()
    except ToolError as error:
        return str(error)
    return None


@unittest.skipUnless(RUN, "starts Chrome; set K2C_RUN_WEB_BROWSER=1")
class HeadlessChrome(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        missing = _chrome_missing()
        if missing:
            raise unittest.SkipTest(missing)
        from k2c import cdp, webserve
        cls.cdp = cdp
        cls.temp = Path(tempfile.mkdtemp(prefix="k2c-web-browser-"))
        root = cls.temp / "site"
        (root / "Build").mkdir(parents=True)
        (root / "index.html").write_text(PAGE, encoding="utf-8")
        (root / "Build" / "tiny.wasm").write_bytes(WASM)
        (root / "Build" / "asset.txt").write_bytes(TEXT)
        (root / "Build" / "asset.txt.br").write_bytes(brotli_stored(TEXT))
        (root / "Build" / "only.data.br").write_bytes(brotli_stored(TEXT))
        cls.requests: list[str] = []
        cls.server = webserve.serve(root, port=0, log=cls.requests.append)
        cls.browser = None
        try:
            cls.browser = cdp.Browser.launch(profile_dir=cls.temp / "profile-hw", headless=True)
            cls.page = cls.browser.page()
            cls.page.navigate(cls.server.url)
        except BaseException:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        if cls.browser is not None:
            cls.browser.close()
        cls.server.close()
        shutil.rmtree(cls.temp, ignore_errors=True)

    def test_version_and_targets(self):
        version = self.browser.version()
        print(f"\n  browser: {version.get('Browser')}, protocol {version.get('Protocol-Version')}")
        self.assertIn("webSocketDebuggerUrl", version)
        self.assertTrue(any(t["url"].startswith(self.server.url) for t in self.browser.page_targets()))

    def test_evaluate_values_promises_and_errors(self):
        self.assertEqual(self.page.evaluate("6 * 7"), 42)
        self.assertEqual(self.page.evaluate("({a: [1, 'b', null]})"), {"a": [1, "b", None]})
        self.assertIsNone(self.page.evaluate("undefined"))
        self.assertEqual(self.page.evaluate("new Promise(r => setTimeout(() => r('done'), 50))", await_promise=True),
                         "done")
        with self.assertRaisesRegex(self.cdp.JavaScriptError, "boom"):
            self.page.evaluate("(() => { throw new Error('boom'); })()")
        with self.assertRaisesRegex(self.cdp.JavaScriptError, "late"):
            self.page.evaluate("Promise.reject(new Error('late'))", await_promise=True)

    def test_console_is_collected(self):
        self.page.evaluate("console.log('k2c-hello', 42); console.warn('k2c-warn')")
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline:
            texts = {entry["text"]: entry for entry in self.page.console()}
            if "k2c-hello 42" in texts and "k2c-warn" in texts:
                break
            time.sleep(0.05)
        self.assertEqual(texts["k2c-hello 42"]["level"], "log")
        self.assertEqual(texts["k2c-warn"]["level"], "warning")
        self.assertGreater(texts["k2c-hello 42"]["timestamp"], 0)

    def test_screenshot_is_png(self):
        png = self.page.screenshot()
        self.assertEqual(png[:8], b"\x89PNG\r\n\x1a\n")
        self.assertGreater(len(png), 100)

    def test_webgl2_hardware(self):
        info = self.page.evaluate(WEBGL_PROBE)
        print(f"\n  hardware GL (headless, {' '.join(a for a in self.browser.args if 'angle' in a or 'gpu' in a)}): "
              f"{info}")
        self.assertTrue(info["webgl2"], info)
        self.assertNotIn("SwiftShader", info["renderer"], "headless Chrome fell back to software rendering")

    def test_webgl2_software(self):
        browser = self.cdp.Browser.launch(profile_dir=self.temp / "profile-sw", headless=True, software_gl=True)
        try:
            page = browser.page()
            page.navigate(self.server.url)
            info = page.evaluate(WEBGL_PROBE)
        finally:
            browser.close()
        print(f"\n  software GL (headless, SwiftShader flags): {info}")
        self.assertTrue(info["webgl2"], info)
        self.assertIn("SwiftShader", info["renderer"])
        self.assertFalse((self.temp / "profile-sw").exists(), "profile directory was not removed")

    def test_websocket_from_the_page(self):
        from k2c import websocket
        server = websocket.Server()
        self.addCleanup(server.close)
        self.page.evaluate(f"""
            window.__ws = {{messages: [], open: false}};
            const ws = new WebSocket({server.url!r});
            ws.binaryType = "arraybuffer";
            ws.onopen = () => {{
                window.__ws.open = true;
                ws.send("from page");
                ws.send(new Uint8Array([1, 2, 3, 250]));
            }};
            ws.onmessage = (e) => window.__ws.messages.push(
                typeof e.data === "string" ? e.data : Array.from(new Uint8Array(e.data)));
            window.__socket = ws;
        """)
        conn = server.accept(timeout=10)
        self.assertIsNotNone(conn, "the page did not connect")
        self.addCleanup(conn.close, timeout=1)
        self.assertEqual(conn.headers.get("origin"), self.server.url.rstrip("/"))
        self.assertEqual(conn.recv(timeout=5), ("text", "from page"))
        self.assertEqual(conn.recv(timeout=5), ("binary", bytes([1, 2, 3, 250])))
        conn.send_text('{"event":"boot"}')
        conn.send_binary(bytes(range(256)) * 4096)
        messages = self.page.evaluate("""new Promise((resolve) => {
            const check = () => window.__ws.messages.length >= 2 ? resolve(window.__ws.messages.map(
                m => typeof m === "string" ? m : m.length)) : setTimeout(check, 20);
            check();
        })""", await_promise=True, timeout=15)
        self.assertEqual(messages, ['{"event":"boot"}', 256 * 4096])
        self.page.evaluate("window.__socket.close(1000, 'page done')")
        with self.assertRaises(websocket.ConnectionClosed) as closed:
            conn.recv(timeout=5)
        self.assertEqual((closed.exception.code, closed.exception.reason), (1000, "page done"))

    def test_keys_and_touch_arrive_as_dom_events(self):
        self.page.evaluate("window.__events.length = 0")
        self.page.bring_to_front()
        self.page.press("ArrowLeft")
        self.page.press("w")
        self.page.press("Space")
        self.page.set_touch_emulation(True)
        self.page.tap(100, 100)
        self.page.set_touch_emulation(False)
        self.page.mouse_click(50, 50)
        events = self.page.evaluate("window.__events")
        downs = [(e["key"], e["code"]) for e in events if e["type"] == "keydown"]
        self.assertEqual(downs, [("ArrowLeft", "ArrowLeft"), ("w", "KeyW"), (" ", "Space")], events)
        self.assertEqual(len([e for e in events if e["type"] == "keyup"]), 3, events)
        self.assertIn("touchstart", [e["type"] for e in events], events)
        self.assertIn("touchend", [e["type"] for e in events], events)
        self.assertIn("click", [e["type"] for e in events], events)

    def test_wasm_and_precompressed_headers_seen_by_the_page(self):
        result = self.page.evaluate("""(async () => {
            const wasm = await fetch("Build/tiny.wasm", {cache: "no-store"});
            const type = wasm.headers.get("content-type");
            const module = await WebAssembly.compileStreaming(fetch("Build/tiny.wasm", {cache: "no-store"}));
            const asset = await fetch("Build/asset.txt", {cache: "no-store"});
            const direct = await fetch("Build/only.data.br", {cache: "no-store"});
            return {
                wasmType: type, wasmCompiled: module instanceof WebAssembly.Module,
                assetEncoding: asset.headers.get("content-encoding"), assetType: asset.headers.get("content-type"),
                assetVary: asset.headers.get("vary"), assetText: await asset.text(),
                directEncoding: direct.headers.get("content-encoding"), directType: direct.headers.get("content-type"),
                directLength: (await direct.arrayBuffer()).byteLength,
                nosniff: wasm.headers.get("x-content-type-options"),
            };
        })()""", await_promise=True)
        print(f"\n  page saw: wasm {result['wasmType']}, asset.txt encoding {result['assetEncoding']}, "
              f"only.data.br encoding {result['directEncoding']} type {result['directType']}")
        self.assertEqual(result["wasmType"], "application/wasm")
        self.assertTrue(result["wasmCompiled"])
        self.assertEqual(result["nosniff"], "nosniff")
        self.assertEqual(result["assetText"], TEXT.decode())
        self.assertEqual(result["assetVary"], "Accept-Encoding")
        self.assertEqual(result["assetType"], "text/plain; charset=utf-8")
        self.assertEqual(result["assetEncoding"], "br", "Chrome did not accept br from http://127.0.0.1")
        self.assertEqual((result["directEncoding"], result["directLength"]), ("br", len(TEXT)))
        self.assertEqual(result["directType"], "application/octet-stream")

    def test_cpu_throttling_metrics_and_heap(self):
        self.page.set_cpu_throttling(4)
        self.page.set_cpu_throttling(1)
        metrics = self.page.metrics()
        self.assertIn("JSHeapUsedSize", metrics)
        self.assertGreater(self.page.heap_usage()["usedSize"], 0)

    def test_viewport_and_new_tab(self):
        self.page.set_viewport(800, 600)
        self.assertEqual(self.page.evaluate("[innerWidth, innerHeight]"), [800, 600])
        self.page.clear_viewport()
        tab = self.browser.new_page("about:blank")
        try:
            tab.navigate(self.server.url + "?second")
            self.assertEqual(tab.evaluate("location.search"), "?second")
            self.assertGreaterEqual(len(self.browser.page_targets()), 2)
        finally:
            tab.close()

    def test_devtools_origin_rule(self):
        """Without --remote-allow-origins, Chrome takes DevTools clients that send no Origin and refuses others."""
        from k2c import websocket
        target = self.browser.page_targets()[0]
        url = self.browser._ws_url(target)
        with websocket.connect(url, timeout=5) as conn:
            conn.send_text('{"id":1,"method":"Runtime.evaluate","params":{"expression":"1"}}')
            self.assertIn('"id":1', conn.recv(timeout=5)[1])
        with self.assertRaises(websocket.HandshakeError) as refused:
            websocket.connect(url, timeout=5, origin="http://example.test")
        print(f"\n  DevTools with an Origin header: {refused.exception}")


if __name__ == "__main__":
    unittest.main()
