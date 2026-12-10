# SPDX-License-Identifier: AGPL-3.0-or-later
"""The static server for the browser build (k2c/webserve.py), through http.client on loopback."""
import contextlib
import gzip
import http.client
import io
import tempfile
import unittest
from pathlib import Path

from k2c import webserve

INDEX = b"<!doctype html><title>game</title>"
SCRIPT = b"console.log('loader');\n" * 20


class ServerCase(unittest.TestCase):
    isolate = False

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        (base / "secret.txt").write_text("outside the root")
        root = base / "web"
        (root / "Build").mkdir(parents=True)
        (root / "sub").mkdir()
        (root / "immutable").mkdir()
        (root / "index.html").write_bytes(INDEX)
        (root / "sub" / "index.html").write_bytes(b"sub index")
        (root / "Build" / "game.js").write_bytes(SCRIPT)
        (root / "Build" / "game.js.gz").write_bytes(gzip.compress(SCRIPT))
        (root / "Build" / "game.js.br").write_bytes(b"pretend-brotli")
        (root / "Build" / "only.wasm.br").write_bytes(b"compressed-wasm")
        (root / "Build" / "plain.wasm").write_bytes(b"\0asm\1\0\0\0")
        (root / "Build" / "direct.data.br").write_bytes(b"brotli-bytes")
        (root / "media.ogg").write_bytes(bytes(range(100)))
        (root / "app.0123456789abcdef.js").write_bytes(b"hashed")
        (root / "sub" / "fedcba9876543210.ogg").write_bytes(b"OggS clip")
        (root / "sub" / "fedcba98.ogg").write_bytes(b"OggS short name")
        (root / "immutable" / "atlas.png").write_bytes(b"\x89PNG")
        for suffix in (".mjs", ".json", ".css", ".png", ".svg", ".ico", ".m4a", ".mp4", ".mp3", ".webm", ".opus",
                       ".data", ".bin", ".pack", ".txt"):
            (root / f"file{suffix}").write_bytes(b"x")
        self.root = root
        self.lines: list[str] = []
        self.server = webserve.serve(root, port=0, cross_origin_isolation=self.isolate, log=self.lines.append)
        self.addCleanup(self.server.close)

    def request(self, path: str, headers: dict | None = None, method: str = "GET",
                accept_encoding: str | None = None) -> tuple[http.client.HTTPResponse, bytes]:
        conn = http.client.HTTPConnection("127.0.0.1", self.server.port, timeout=5)
        self.addCleanup(conn.close)
        conn.putrequest(method, path, skip_accept_encoding=True)
        if accept_encoding is not None:
            conn.putheader("Accept-Encoding", accept_encoding)
        for name, value in (headers or {}).items():
            conn.putheader(name, value)
        conn.endheaders()
        response = conn.getresponse()
        return response, response.read()


class BasicTests(ServerCase):
    def test_index_and_directory_redirect(self):
        response, body = self.request("/")
        self.assertEqual((response.status, body), (200, INDEX))
        self.assertEqual(response.getheader("Content-Type"), "text/html; charset=utf-8")
        response, _ = self.request("/sub?x=1")
        self.assertEqual(response.status, 301)
        self.assertEqual(response.getheader("Location"), "/sub/?x=1")
        self.assertEqual(self.request("/sub/")[1], b"sub index")
        self.assertEqual(self.request("/missing.js")[0].status, 404)

    def test_the_site_learns_there_are_no_accounts(self):
        response, body = self.request("/api/v1/config")
        self.assertEqual((response.status, body), (200, b'{"accounts":false}\n'))
        self.assertEqual(response.getheader("Content-Type"), "application/json")
        self.assertEqual(response.getheader("Cache-Control"), "no-store")
        self.assertEqual(self.request("/api/v1/me")[0].status, 404)

    def test_mime_types(self):
        expected = {".mjs": "text/javascript", ".json": "application/json", ".css": "text/css", ".png": "image/png",
                    ".svg": "image/svg+xml", ".ico": "image/x-icon", ".m4a": "audio/mp4", ".mp4": "video/mp4",
                    ".mp3": "audio/mpeg", ".webm": "video/webm", ".opus": "audio/ogg",
                    ".data": "application/octet-stream", ".bin": "application/octet-stream",
                    ".pack": "application/octet-stream", ".txt": "text/plain"}
        for suffix, mime in expected.items():
            response, _ = self.request(f"/file{suffix}")
            self.assertEqual(response.getheader("Content-Type").split(";")[0], mime, suffix)
        self.assertEqual(self.request("/Build/plain.wasm")[0].getheader("Content-Type"), "application/wasm")
        self.assertEqual(self.request("/media.ogg")[0].getheader("Content-Type"), "audio/ogg")
        self.assertEqual(self.request("/Build/game.js")[0].getheader("Content-Type"), "text/javascript; charset=utf-8")

    def test_traversal_is_refused(self):
        for path in ("/../secret.txt", "/%2e%2e/secret.txt", "/sub/..%2f..%2fsecret.txt", "/sub/%5c..%5csecret.txt",
                     "/C:/Windows/win.ini", "/%00"):
            response, body = self.request(path)
            self.assertIn(response.status, (400, 403, 404), path)
            self.assertNotIn(b"outside", body)

    def test_only_get_and_head(self):
        response, _ = self.request("/", method="POST")
        self.assertEqual(response.status, 405)
        self.assertEqual(response.getheader("Allow"), "GET, HEAD")
        response, body = self.request("/", method="HEAD")
        self.assertEqual((response.status, body), (200, b""))
        self.assertEqual(response.getheader("Content-Length"), str(len(INDEX)))

    def test_nosniff_everywhere(self):
        for path in ("/", "/missing", "/../x"):
            self.assertEqual(self.request(path)[0].getheader("X-Content-Type-Options"), "nosniff", path)

    def test_no_isolation_headers_by_default(self):
        response, _ = self.request("/")
        self.assertIsNone(response.getheader("Cross-Origin-Opener-Policy"))
        self.assertIsNone(response.getheader("Cross-Origin-Embedder-Policy"))

    def test_requests_are_logged_through_the_callback(self):
        self.request("/")
        self.assertTrue(any('"GET / HTTP/1.1" 200' in line for line in self.lines), self.lines)


class EncodingTests(ServerCase):
    def test_brotli_preferred_then_gzip_then_identity(self):
        response, body = self.request("/Build/game.js", accept_encoding="gzip, deflate, br")
        self.assertEqual((response.getheader("Content-Encoding"), body), ("br", b"pretend-brotli"))
        self.assertEqual(response.getheader("Content-Type"), "text/javascript; charset=utf-8")
        response, body = self.request("/Build/game.js", accept_encoding="gzip")
        self.assertEqual(response.getheader("Content-Encoding"), "gzip")
        self.assertEqual(gzip.decompress(body), SCRIPT)
        response, body = self.request("/Build/game.js", accept_encoding="br;q=0, gzip;q=0.5")
        self.assertEqual(response.getheader("Content-Encoding"), "gzip")
        response, body = self.request("/Build/game.js")
        self.assertIsNone(response.getheader("Content-Encoding"))
        self.assertEqual(body, SCRIPT)
        for encoding in ("br", "gzip", None):
            response, _ = self.request("/Build/game.js", accept_encoding=encoding)
            self.assertEqual(response.getheader("Vary"), "Accept-Encoding")

    def test_file_present_only_compressed(self):
        response, body = self.request("/Build/only.wasm", accept_encoding="br")
        self.assertEqual((response.status, body), (200, b"compressed-wasm"))
        self.assertEqual(response.getheader("Content-Type"), "application/wasm")
        self.assertEqual(response.getheader("Content-Encoding"), "br")
        self.assertEqual(self.request("/Build/only.wasm", accept_encoding="gzip")[0].status, 406)
        self.assertEqual(self.request("/Build/only.wasm")[0].status, 406)

    def test_direct_request_for_a_compressed_name(self):
        response, body = self.request("/Build/direct.data.br", accept_encoding="br")
        self.assertEqual(response.getheader("Content-Encoding"), "br")
        self.assertEqual(response.getheader("Content-Type"), "application/octet-stream")
        response, body = self.request("/Build/only.wasm.br", accept_encoding="gzip, br")
        self.assertEqual(response.getheader("Content-Type"), "application/wasm")
        response, body = self.request("/Build/only.wasm.br")
        self.assertIsNone(response.getheader("Content-Encoding"))
        self.assertEqual((response.getheader("Content-Type"), body), ("application/octet-stream", b"compressed-wasm"))

    def test_accept_encoding_parsing(self):
        self.assertEqual(webserve.accepted_encodings("gzip, deflate, br, zstd"), {"gzip", "deflate", "br", "zstd"})
        self.assertEqual(webserve.accepted_encodings("*;q=0.1, gzip;q=0"), {"br"})
        self.assertEqual(webserve.accepted_encodings("identity"), {"identity"})
        self.assertEqual(webserve.accepted_encodings(None), set())


class RangeTests(ServerCase):
    def test_ranges(self):
        data = bytes(range(100))
        cases = {"bytes=0-9": (0, 9), "bytes=90-": (90, 99), "bytes=-5": (95, 99), "bytes=95-500": (95, 99)}
        for spec, (first, last) in cases.items():
            response, body = self.request("/media.ogg", {"Range": spec})
            self.assertEqual(response.status, 206, spec)
            self.assertEqual(response.getheader("Content-Range"), f"bytes {first}-{last}/100")
            self.assertEqual(body, data[first:last + 1])
            self.assertEqual(response.getheader("Accept-Ranges"), "bytes")

    def test_unsatisfiable_and_ignored_ranges(self):
        response, _ = self.request("/media.ogg", {"Range": "bytes=100-"})
        self.assertEqual(response.status, 416)
        self.assertEqual(response.getheader("Content-Range"), "bytes */100")
        self.assertEqual(self.request("/media.ogg", {"Range": "bytes=-0"})[0].status, 416)
        for spec in ("bytes=5-2", "items=0-1", "bytes=0-1,5-6", "bytes=x-"):
            response, body = self.request("/media.ogg", {"Range": spec})
            self.assertEqual((response.status, len(body)), (200, 100), spec)

    def test_no_ranges_on_encoded_responses(self):
        response, body = self.request("/Build/game.js", {"Range": "bytes=0-1"}, accept_encoding="br")
        self.assertEqual((response.status, body), (200, b"pretend-brotli"))
        self.assertIsNone(response.getheader("Accept-Ranges"))

    def test_if_range_with_a_stale_etag_sends_everything(self):
        response, body = self.request("/media.ogg", {"Range": "bytes=0-1", "If-Range": '"stale"'})
        self.assertEqual((response.status, len(body)), (200, 100))


class CachingTests(ServerCase):
    def test_etag_revalidation(self):
        response, _ = self.request("/Build/game.js")
        etag = response.getheader("ETag")
        self.assertTrue(etag.startswith('"'))
        self.assertEqual(response.getheader("Cache-Control"), "no-cache")
        response, body = self.request("/Build/game.js", {"If-None-Match": etag})
        self.assertEqual((response.status, body), (304, b""))
        self.assertEqual(response.getheader("ETag"), etag)
        self.assertEqual(self.request("/Build/game.js", {"If-None-Match": '"other"'})[0].status, 200)
        encoded, _ = self.request("/Build/game.js", accept_encoding="br")
        self.assertNotEqual(encoded.getheader("ETag"), etag)

    def test_hashed_and_immutable_names(self):
        self.assertEqual(self.request("/app.0123456789abcdef.js")[0].getheader("Cache-Control"),
                         "public, max-age=31536000, immutable")
        self.assertEqual(self.request("/immutable/atlas.png")[0].getheader("Cache-Control"),
                         "public, max-age=31536000, immutable")
        self.assertEqual(self.request("/sub/fedcba9876543210.ogg")[0].getheader("Cache-Control"),
                         "public, max-age=31536000, immutable", "a name that is a hash, as the audio clips' files are")
        self.assertEqual(self.request("/sub/fedcba98.ogg")[0].getheader("Cache-Control"), "no-cache")
        self.assertEqual(self.request("/Build/plain.wasm")[0].getheader("Cache-Control"), "no-cache")


class IsolationTests(ServerCase):
    isolate = True

    def test_isolation_headers(self):
        for path in ("/", "/Build/plain.wasm", "/missing"):
            response, _ = self.request(path)
            self.assertEqual(response.getheader("Cross-Origin-Opener-Policy"), "same-origin")
            self.assertEqual(response.getheader("Cross-Origin-Embedder-Policy"), "require-corp")
            self.assertEqual(response.getheader("Cross-Origin-Resource-Policy"), "same-origin")


class MainTests(unittest.TestCase):
    def test_missing_root(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            self.assertEqual(webserve.main(["--root", "no/such/folder/here"]), 1)
        self.assertIn("not a folder", stderr.getvalue())

    def test_loopback_detection(self):
        self.assertTrue(webserve.is_loopback("127.0.0.1"))
        self.assertTrue(webserve.is_loopback("::1"))
        self.assertTrue(webserve.is_loopback("localhost"))
        self.assertFalse(webserve.is_loopback("0.0.0.0"))
        self.assertFalse(webserve.is_loopback("192.168.1.20"))


if __name__ == "__main__":
    unittest.main()
