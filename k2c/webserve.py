# SPDX-License-Identifier: AGPL-3.0-or-later
"""Static HTTP server for the browser build of the game (``python -m k2c web serve``).

Why not ``python -m http.server``: a Unity WebGL build needs things it does not do. The
``.wasm`` file must be served as ``application/wasm`` for streaming compilation; the build's
files are usually precompressed (``.br``/``.gz``) and must go out with ``Content-Encoding``
and the type of the uncompressed name; audio and video elements need byte ranges; a test that
reloads the page wants revalidation (``ETag``) rather than stale caches; and threads or
``SharedArrayBuffer`` need cross-origin isolation headers. This module does those on the
standard library (``ThreadingHTTPServer``), for the owner's own copy of the game:

    with serve(Path("dist/web"), port=0) as server:
        print(server.url)

Rules, in order: only ``GET`` and ``HEAD``; paths with ``..`` or outside the root are refused;
a directory serves its ``index.html``. For ``name``, a client that accepts ``br`` gets
``name.br`` when it exists, else one that accepts ``gzip`` gets ``name.gz``, else ``name``
itself; a file present only in compressed form gives 406 to a client that accepts neither. A
request for ``name.br``/``name.gz`` itself (how Unity's loader asks for compressed builds) is
served with ``Content-Encoding`` and the type of ``name`` when the client accepts that encoding.
Byte ranges apply to unencoded responses only. ``Cache-Control`` is ``no-cache`` (revalidate
with the ``ETag``) except for content-hashed names, which are immutable for a year.
"""
from __future__ import annotations

import argparse
import email.utils
import ipaddress
import mimetypes
import os
import re
import socket
import sys
import threading
import time
from dataclasses import dataclass
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Callable
from urllib.parse import unquote, urlsplit

MIME_TYPES = {
    ".wasm": "application/wasm",
    ".js": "text/javascript; charset=utf-8",
    ".mjs": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".htm": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".txt": "text/plain; charset=utf-8",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".gif": "image/gif",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".ogg": "audio/ogg",
    ".opus": "audio/ogg",
    ".mp3": "audio/mpeg",
    ".m4a": "audio/mp4",
    ".mp4": "video/mp4",
    ".webm": "video/webm",
    ".wav": "audio/wav",
    ".data": "application/octet-stream",
    ".bin": "application/octet-stream",
    ".pack": "application/octet-stream",
    ".unityweb": "application/octet-stream",
    ".xml": "application/xml; charset=utf-8",
    ".webmanifest": "application/manifest+json; charset=utf-8",
    ".br": "application/octet-stream",
    ".gz": "application/gzip",
}
ENCODINGS = (("br", ".br"), ("gzip", ".gz"))
#: A content hash in a name: after a dot or a dash, or as the whole stem (the audio clips' files).
IMMUTABLE_NAME = re.compile(r"(?:^|[.-])[0-9a-f]{16,}\.")
IMMUTABLE_CACHE = "public, max-age=31536000, immutable"
_CHUNK = 256 * 1024


def content_type(name: str) -> str:
    suffix = os.path.splitext(name)[1].lower()
    if suffix in MIME_TYPES:
        return MIME_TYPES[suffix]
    guessed, _ = mimetypes.guess_type(name)
    return guessed or "application/octet-stream"


def is_immutable(parts: list[str]) -> bool:
    """True for a path whose name (or a directory on it) carries a content hash, or under ``immutable/``."""
    return any(part == "immutable" for part in parts[:-1]) or any(IMMUTABLE_NAME.search(part) for part in parts)


def accepted_encodings(header: str | None) -> set[str]:
    """Codings the ``Accept-Encoding`` header allows (``q=0`` excludes; ``*`` stands for any other)."""
    allowed: set[str] = set()
    refused: set[str] = set()
    star = False
    for item in (header or "").split(","):
        name, _, params = item.strip().partition(";")
        name = name.strip().lower()
        if not name:
            continue
        q = 1.0
        for param in params.split(";"):
            key, _, value = param.strip().partition("=")
            if key.strip().lower() == "q":
                try:
                    q = float(value)
                except ValueError:
                    q = 0.0
        if name == "*":
            star = q > 0
        elif q > 0:
            allowed.add(name)
        else:
            refused.add(name)
    if star:
        allowed |= {coding for coding, _ in ENCODINGS if coding not in refused}
    return allowed


def parse_range(header: str, size: int) -> tuple[int, int] | None | str:
    """``(first, last)`` for a single ``bytes=`` range; None to ignore the header; ``"unsatisfiable"``."""
    unit, _, spec = header.partition("=")
    if unit.strip().lower() != "bytes" or "," in spec:
        return None
    first_text, dash, last_text = spec.strip().partition("-")
    if not dash:
        return None
    try:
        if first_text == "":
            suffix = int(last_text)
            if suffix < 0:
                return None
            if suffix == 0 or size == 0:
                return "unsatisfiable"
            return max(0, size - suffix), size - 1
        first = int(first_text)
        last = int(last_text) if last_text else None
    except ValueError:
        return None
    if first < 0 or (last is not None and last < first):
        return None
    if first >= size:
        return "unsatisfiable"
    if last is None:
        last = size - 1
    return first, min(last, size - 1)


@dataclass
class _Representation:
    path: Path
    encoding: str | None
    size: int
    mtime_ns: int

    @property
    def etag(self) -> str:
        tag = f"{self.size:x}-{self.mtime_ns:x}"
        return f'"{tag}-{self.encoding}"' if self.encoding else f'"{tag}"'


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "k2c-webserve"
    sys_version = ""
    server: "_Server"

    # ---- plumbing --------------------------------------------------------------------------

    def log_message(self, format: str, *args) -> None:
        if self.server.log is not None:
            self.server.log(f"{self.address_string()} {format % args}")

    def end_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        if self.server.cross_origin_isolation:
            self.send_header("Cross-Origin-Opener-Policy", "same-origin")
            self.send_header("Cross-Origin-Embedder-Policy", "require-corp")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        super().end_headers()

    def _plain(self, status: int, text: str = "", headers: dict[str, str] | None = None) -> None:
        body = (text or HTTPStatus(status).phrase).encode("utf-8") + b"\n"
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for name, value in (headers or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _not_allowed(self) -> None:
        self._plain(405, "only GET and HEAD are served", {"Allow": "GET, HEAD"})

    do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_TRACE = do_CONNECT = _not_allowed

    def do_GET(self) -> None:
        self._serve()

    def do_HEAD(self) -> None:
        self._serve()

    # ---- resolving -------------------------------------------------------------------------

    def _target(self) -> tuple[Path, list[str]] | int:
        raw = urlsplit(self.path).path
        if not raw.startswith("/"):
            return 400
        try:
            decoded = unquote(raw, errors="strict")
        except UnicodeDecodeError:
            return 400
        if "\x00" in decoded or "\\" in decoded:
            return 400
        parts = [part for part in decoded.split("/") if part not in ("", ".")]
        if any(part == ".." or ":" in part for part in parts):
            return 403
        root = self.server.root
        target = root.joinpath(*parts)
        try:
            resolved = target.resolve()
        except OSError:
            return 404
        if resolved != root and not resolved.is_relative_to(root):
            return 403
        return target, parts

    def _choose(self, target: Path, parts: list[str]) -> tuple[_Representation | None, str, int]:
        """The file to send, the name its type comes from, or an error status."""
        accepted = accepted_encodings(self.headers.get("Accept-Encoding"))
        name = parts[-1] if parts else ""
        for coding, suffix in ENCODINGS:
            if name.endswith(suffix) and target.is_file():
                inner = name[: -len(suffix)]
                if coding in accepted:
                    return self._stat(target, coding), inner, 0
                return self._stat(target, None), name, 0
        compressed = []
        for coding, suffix in ENCODINGS:
            candidate = target.with_name(target.name + suffix)
            if candidate.is_file():
                compressed.append(coding)
                if coding in accepted:
                    return self._stat(candidate, coding), name, 0
        if target.is_file():
            return self._stat(target, None), name, 0
        return None, name, 406 if compressed else 404

    @staticmethod
    def _stat(path: Path, encoding: str | None) -> _Representation:
        info = path.stat()
        return _Representation(path, encoding, info.st_size, info.st_mtime_ns)

    # ---- serving ---------------------------------------------------------------------------

    def _serve(self) -> None:
        if urlsplit(self.path).path == "/api/v1/config":
            # The site's pages ask a server whether it keeps accounts (docs/services/accounts.md);
            # this one keeps none, and says so instead of answering 404.
            body = b'{"accounts":false}\n'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)
            return
        resolved = self._target()
        if isinstance(resolved, int):
            return self._plain(resolved)
        target, parts = resolved
        if target.is_dir():
            if not urlsplit(self.path).path.endswith("/"):
                split = urlsplit(self.path)
                location = split.path + "/" + (f"?{split.query}" if split.query else "")
                return self._plain(301, "moved", {"Location": location})
            target = target / "index.html"
            parts = parts + ["index.html"]
        try:
            rep, type_name, status = self._choose(target, parts)
        except OSError:
            return self._plain(404)
        if rep is None:
            return self._plain(status, "this file exists only compressed, in an encoding the client does not accept"
                               if status == 406 else "")
        cache = IMMUTABLE_CACHE if is_immutable(parts) else "no-cache"
        common = {
            "ETag": rep.etag,
            "Cache-Control": cache,
            "Vary": "Accept-Encoding",
            "Last-Modified": email.utils.formatdate(rep.mtime_ns / 1e9, usegmt=True),
        }
        if self._not_modified(rep.etag):
            self.send_response(304)
            for header, value in common.items():
                self.send_header(header, value)
            self.end_headers()
            return
        first, last, status = 0, rep.size - 1, 200
        range_header = self.headers.get("Range")
        if rep.encoding is None and range_header and self._if_range_matches(rep.etag):
            parsed = parse_range(range_header, rep.size)
            if parsed == "unsatisfiable":
                return self._plain(416, "range not satisfiable", {"Content-Range": f"bytes */{rep.size}",
                                                                   "Accept-Ranges": "bytes"})
            if parsed is not None:
                first, last = parsed
                status = 206
        try:
            handle = rep.path.open("rb")
        except OSError:
            return self._plain(404)
        with handle:
            length = max(0, last - first + 1)
            self.send_response(status)
            self.send_header("Content-Type", content_type(type_name))
            self.send_header("Content-Length", str(length))
            if rep.encoding:
                self.send_header("Content-Encoding", rep.encoding)
            else:
                self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range", f"bytes {first}-{last}/{rep.size}")
            for header, value in common.items():
                self.send_header(header, value)
            self.end_headers()
            if self.command == "HEAD":
                return
            handle.seek(first)
            remaining = length
            try:
                while remaining > 0:
                    chunk = handle.read(min(_CHUNK, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (ConnectionError, TimeoutError):
                self.close_connection = True

    def _not_modified(self, etag: str) -> bool:
        header = self.headers.get("If-None-Match")
        if not header:
            return False
        tags = [tag.strip().removeprefix("W/") for tag in header.split(",")]
        return "*" in tags or etag in tags

    def _if_range_matches(self, etag: str) -> bool:
        header = self.headers.get("If-Range")
        return header is None or header.strip() == etag

    def handle_one_request(self) -> None:
        try:
            super().handle_one_request()
        except (ConnectionError, TimeoutError):
            self.close_connection = True


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, address: tuple[str, int], root: Path, cross_origin_isolation: bool,
                 log: Callable[[str], None] | None):
        self.address_family = socket.AF_INET6 if ":" in address[0] else socket.AF_INET
        self.root = root
        self.cross_origin_isolation = cross_origin_isolation
        self.log = log
        super().__init__(address, _Handler)

    def handle_error(self, request, client_address) -> None:
        if self.log is not None:
            self.log(f"{client_address}: error while serving: {sys.exc_info()[1]!r}")


class WebServer:
    """A running server: ``url``, ``port``, ``close()``; also a context manager."""

    def __init__(self, httpd: _Server, host: str):
        self._httpd = httpd
        self.host = host
        self.port: int = httpd.server_address[1]
        self.root: Path = httpd.root
        self._thread = threading.Thread(target=httpd.serve_forever, kwargs={"poll_interval": 0.05},
                                        name="k2c-webserve", daemon=True)
        self._thread.start()

    @property
    def url(self) -> str:
        host = {"0.0.0.0": "127.0.0.1", "": "127.0.0.1", "::": "::1"}.get(self.host, self.host)
        host = f"[{host}]" if ":" in host else host
        return f"http://{host}:{self.port}/"

    def close(self) -> None:
        self._httpd.shutdown()
        self._httpd.server_close()
        self._thread.join(5)

    def __enter__(self) -> "WebServer":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


def serve(root: Path, host: str = "127.0.0.1", port: int = 8000, *, cross_origin_isolation: bool = False,
          log: Callable[[str], None] | None = None) -> WebServer:
    """Serves ``root`` from a background thread. ``port`` 0 picks a free port; ``log`` gets one line per request."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise FileNotFoundError(f"not a directory: {root}")
    return WebServer(_Server((host, port), root, cross_origin_isolation, log), host)


def is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m k2c web serve",
                                     description="Serve the browser build of the game over HTTP.")
    parser.add_argument("--root", default="dist/web", help="folder to serve (default: dist/web)")
    parser.add_argument("--host", default="127.0.0.1", help="address to bind (default: 127.0.0.1, loopback only)")
    parser.add_argument("--port", type=int, default=8000, help="port (default: 8000; 0 picks a free one)")
    parser.add_argument("--isolate", action="store_true",
                        help="send cross-origin isolation headers (COOP/COEP/CORP), needed for SharedArrayBuffer")
    parser.add_argument("--quiet", action="store_true", help="do not print one line per request")
    args = parser.parse_args(argv)
    root = Path(args.root)
    if not root.is_dir():
        print(f"error: {root} is not a folder (build the browser version first)", file=sys.stderr)
        return 1
    try:
        server = serve(root, args.host, args.port, cross_origin_isolation=args.isolate,
                       log=None if args.quiet else (lambda line: print(line, flush=True)))
    except OSError as error:
        print(f"error: cannot listen on {args.host}:{args.port}: {error}", file=sys.stderr)
        return 1
    if not is_loopback(args.host):
        print(f"Note: bound to {args.host}, so the game files are reachable from the local network; "
              "they are meant for the owner's own devices only.")
    print(f"Serving {server.root} at {server.url}" + (" (cross-origin isolated)" if args.isolate else "")
          + "; Ctrl+C stops.", flush=True)
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        pass
    finally:
        server.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
