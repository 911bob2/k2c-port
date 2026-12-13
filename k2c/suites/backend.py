# SPDX-License-Identifier: AGPL-3.0-or-later
"""Backend suites: the relay's own Go tests, and the relay running in Docker.

``backend``         go vet + go test in ``services/relay/``.
``backend-docker``  checks that the image's build context (the repository root) admits nothing but
                    ``services/relay/``, ``apps/site/``, ``port/web-shell/page/``, the three files of ``k2c/`` that
                    ``k2c/sitebuild.py`` needs and ``LICENSE``, fetches the site's fonts, builds the image (which runs
                    the tests with the race detector), starts it with ``docker compose`` as the public server, waits for
                    the health check, runs one host plus two joining clients through it, reads the baked-in web root
                    (the site, the Play page and the game's loader page, each with its policy),
                    checks the container is read-only without volumes, and that a second relay in the container with a key refuses handshakes without it.
``backend-proxy``   the same exchange with every client going through an nginx reverse proxy configured like a
                    Nginx Proxy Manager proxy host, plus an idle connection that must outlive the proxy's read
                    timeout; and through the proxy: the per-address connection cap counting the client's own
                    address (not the proxy's), a page and ``release.json`` of the web root with their headers and
                    revalidation, and a large file of the web root whole and in byte ranges, by checksum.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import time
import urllib.request
from pathlib import Path

from .. import layout
from ..testing import FAIL, PASS, ROOT, SKIP, _run, register

BACKEND = layout.RELAY
# One compose project per run: two runs at the same time (say, two checkouts) must not stop each other's containers.
PROJECT = f"k2c-relay-test-{os.getpid()}"
#: Folders of the checkout that hold private files and must never reach an image.
PRIVATE = ("game", "work", "analysis", "tools", "port/mod/bin")
#: A key for the closed-server check (test value; never a real server's).
TEST_KEY = "suite-test-key-0123456789"


def suite_backend() -> tuple[str, str]:
    if shutil.which("go") is None:
        return SKIP, "Go toolchain not installed"
    code, output = _run(["go", "vet", "./..."], cwd=BACKEND, timeout=600)
    if code != 0:
        return FAIL, "go vet: " + (output.strip().splitlines() or ["failed"])[-1]
    code, output = _run(["go", "test", "-count=1", "./..."], cwd=BACKEND, timeout=1200)
    packages = re.findall(r"^ok\s+(\S+)", output, flags=re.M)
    if code != 0:
        failing = re.findall(r"^(?:FAIL|---\s+FAIL:)\s+(\S+)", output, flags=re.M)
        return FAIL, f"go test failing: {', '.join(dict.fromkeys(failing)) or 'see output'}"
    return PASS, f"go vet clean, go test ok in {len(packages)} packages"


def _compose_failure(output: str) -> str:
    """The telling lines of a failed "docker compose up": a failing test or the build's error, not its last line."""
    lines = [line.strip() for line in output.strip().splitlines() if line.strip()]
    telling = [line for line in lines if re.search(r"--- FAIL:|_test\.go:\d+:|^ERROR|error:|Error response", line)]
    return " | ".join(dict.fromkeys(telling[-4:] if telling else lines[-1:]))[:600] or "failed"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _events(text: str) -> list[dict]:
    events = []
    for line in text.splitlines():
        try:
            events.append(json.loads(line))
        except ValueError:
            pass
    return events


def _docker_ready() -> str | None:
    if shutil.which("docker") is None:
        return "Docker not installed"
    if _run(["docker", "info"], timeout=60)[0] != 0:
        return "Docker daemon not running"
    return None


def _build_context_leaks() -> str | None:
    """Build a throwaway context with the root .dockerignore and files in the private folders, and
    let Docker itself export what it admits. Returns what is wrong, or None."""
    with tempfile.TemporaryDirectory(prefix="k2c-context-") as tmp:
        context, out = Path(tmp) / "context", Path(tmp) / "out"
        context.mkdir()
        shutil.copy(ROOT / ".dockerignore", context / ".dockerignore")
        must_stay_out = [f"{folder}/private.bin" for folder in PRIVATE] + [
            "k2c/x.py", ".env", "services/relay/web/index.html", "services/relay/relay.key",
            "services/relay/proxytest/files/web/big.bin", "services/relay/k2c.db"]
        must_stay_out += ["k2c/webgame.py", "port/web-shell/lib/k2c_ws.jslib", "apps/site/play/game/code/k2c.wasm.gz"]
        must_go_in = ["services/relay/go.mod", "services/relay/internal/x.go", "apps/site/index.html",
                      "apps/site/release.json", "apps/site/fonts/a.ttf", "port/web-shell/page/index.html",
                      "k2c/__init__.py", "k2c/layout.py", "k2c/sitebuild.py", "LICENSE"]
        for name in must_stay_out + must_go_in:
            path = context / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
        dockerfile = Path(tmp) / "Dockerfile"
        dockerfile.write_text("FROM scratch\nCOPY . /\n")
        code, output = _run(["docker", "build", "-q", "-f", str(dockerfile), "--output", f"type=local,dest={out}", str(context)],
                            timeout=600)
        if code != 0:
            return "could not build the context probe: " + (output.strip().splitlines() or ["failed"])[-1]
        got = {path.relative_to(out).as_posix() for path in out.rglob("*") if path.is_file()}
        leaked = sorted(set(must_stay_out) & got)
        missing = sorted(set(must_go_in) - got)
        if leaked:
            return f".dockerignore lets {', '.join(leaked)} into the build context"
        if missing:
            return f".dockerignore leaves {', '.join(missing)} out of the build context"
    return None


def _fonts() -> str:
    """Fetch the site's fonts before the image is built (they are not in git)."""
    from .. import sitefonts
    try:
        sitefonts.fetch(say=lambda *args, **kwargs: None)
    except Exception as error:  # noqa: BLE001 - reported, the image builds without them
        return f"fonts not fetched ({error})"
    return "fonts present" if not sitefonts.missing() else "fonts incomplete"


def _get(port: int, path: str, headers: dict | None = None, sink=None) -> tuple[int, http.client.HTTPMessage, bytes]:
    """One HTTP request to the local port."""
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=120)
    try:
        connection.request("GET", path, headers=headers or {})
        response = connection.getresponse()
        if sink is None:
            return response.status, response.headers, response.read()
        while chunk := response.read(1 << 20):
            sink(chunk)
        return response.status, response.headers, b""
    finally:
        connection.close()


def _health(port: int) -> dict:
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/healthz", timeout=10) as response:
        return json.loads(response.read())


def _health_problem(health: dict) -> str | None:
    want = {"status": "ok", "service": "k2c-relay", "protocol": 1, "open": True}
    wrong = {k: health.get(k) for k, v in want.items() if health.get(k) != v}
    return f"/healthz {wrong} in {health}" if wrong else None


def _relay_exchange(compose: list[str], cwd: Path, env: dict, url: str, idle_seconds: int = 0) -> tuple[str | None, int]:
    """One host and two joining clients, all run by relayctl inside the server's container. Returns
    an error or None, and the number of frames received."""
    relayctl = compose + ["exec", "-T", "relay", "/relayctl"]
    target = ["-url", url, "-patch", "0.0.0-test"]
    host = subprocess.Popen(relayctl + ["host", *target, "-echo", "-send", "20", "-peers", "2", "-expect", "40",
                                        "-timeout", "180s", "-quiet"],
                            cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    join_code, head = None, []
    for line in host.stdout:
        head.append(line)
        for event in _events(line):
            if (event.get("msg") or {}).get("op") == "hosted":
                join_code = event["msg"]["code"]
        if join_code or len(head) > 50:
            break
    if not join_code:
        host.kill()
        return "the host got no join code: " + " ".join(head)[-300:], 0
    if idle_seconds:
        time.sleep(idle_seconds)
        if host.poll() is not None:
            return f"the idle host connection was dropped within {idle_seconds} s: {host.stdout.read()[-200:]}", 0
    joins = [subprocess.Popen(relayctl + ["join", *target, "-code", join_code, "-echo", "-send", "20", "-expect", "20", "-quiet"],
                              cwd=cwd, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
             for _ in range(2)]
    outputs = ["".join(head) + host.communicate(timeout=120)[0]] + [j.communicate(timeout=120)[0] for j in joins]
    received = 0
    for name, process, text in zip(("host", "join1", "join2"), [host] + joins, outputs):
        summary = next((e for e in reversed(_events(text)) if e.get("event") == "summary"), None)
        if process.returncode != 0 or not summary or not summary.get("ok"):
            return f"{name} failed (exit {process.returncode}): {text.strip().splitlines()[-1][:300]}", 0
        if summary.get("out_of_order") or summary.get("corrupt"):
            return f"{name}: frames out of order or corrupt", 0
        received += summary.get("received", 0)
    return None, received


def _first_op(text: str, op: str) -> dict | None:
    for event in _events(text):
        msg = event.get("msg") or {}
        if msg.get("op") == op:
            return msg
    return None


def suite_backend_docker() -> tuple[str, str]:
    if (reason := _docker_ready()) is not None:
        return SKIP, reason
    leak = _build_context_leaks()
    if leak:
        return FAIL, leak
    fonts = _fonts()
    port = _free_port()
    # The port is published on 127.0.0.1 only, so any peer may be the proxy (the compose default "*").
    env = {k: v for k, v in os.environ.items() if not k.startswith("K2C_RELAY_")}
    env.update(K2C_RELAY_HOST_PORT=str(port), K2C_RELAY_VERSION="test")
    compose = ["docker", "compose", "-p", PROJECT]

    def run(args: list[str], timeout: int = 1800) -> tuple[int, str]:
        proc = subprocess.run(compose + args, cwd=BACKEND, env=env, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout + proc.stderr

    try:
        code, output = run(["up", "-d", "--build", "--wait"])
        if code != 0:
            return FAIL, "docker compose up: " + _compose_failure(output)
        code, output = run(["ps", "--format", "{{.Status}}"])
        status = output.strip()
        if "healthy" not in status:
            return FAIL, f"container not healthy: {status}"
        health = _health(port)
        if problem := _health_problem(health):
            return FAIL, problem

        error, received = _relay_exchange(compose, BACKEND, env, "ws://127.0.0.1:8080/v1/ws")
        if error:
            return FAIL, error

        # The web root baked into the image: the public site's first page and release.json.
        status_code, headers, body = _get(port, "/")
        if status_code != 200 or not headers.get("Content-Type", "").startswith("text/html") or \
                "frame-ancestors 'none'" not in headers.get("Content-Security-Policy", ""):
            return FAIL, f"/ from the image: {status_code} {headers.get('Content-Type')} CSP {headers.get('Content-Security-Policy')!r}"
        status_code, headers, body = _get(port, "/release.json")
        if status_code != 200 or headers.get("Access-Control-Allow-Origin") != "*" or not headers.get("ETag"):
            return FAIL, f"/release.json from the image: {status_code} {dict(headers)}"
        json.loads(body)
        if fonts == "fonts present":
            status_code, headers, _ = _get(port, "/fonts/Jacquard24-Regular.ttf")
            if status_code != 200 or headers.get("Content-Type") != "font/ttf":
                return FAIL, f"a font from the image: {status_code} {headers.get('Content-Type')}"
        # The Play page and the game's loader page (k2c/sitebuild.py), each with its policy. Only the
        # game page, in its sandboxed frame, compiles WebAssembly; the Play page runs no game code.
        for page, frame, ancestors, wasm in (("/play/", "DENY", "frame-ancestors 'none'", False),
                                             ("/play/game/", "SAMEORIGIN", "frame-ancestors 'self'", True)):
            status_code, headers, body = _get(port, page)
            csp = headers.get("Content-Security-Policy", "")
            if (status_code != 200 or headers.get("X-Frame-Options") != frame or ancestors not in csp
                    or ("'wasm-unsafe-eval'" in csp) != wasm):
                return FAIL, f"{page} from the image: {status_code} X-Frame-Options {headers.get('X-Frame-Options')} CSP {csp!r}"
        status_code, headers, _ = _get(port, "/play/game/k2c-loader.js")
        if status_code != 200 or not headers.get("Content-Type", "").startswith("text/javascript"):
            return FAIL, f"the loader from the image: {status_code} {headers.get('Content-Type')}"
        for gone in ("/api/v1/me", "/play/x.wasm", "/play/game/code/k2c.wasm", "/download/k2c.apk"):
            status_code, _, _ = _get(port, gone)
            if status_code != 404:
                return FAIL, f"{gone} answered {status_code}, not 404"

        # Read-only, nothing mounted, no data folder.
        code, container = run(["ps", "-q", "relay"])
        inspect = subprocess.run(["docker", "inspect", "-f", "{{.HostConfig.ReadonlyRootfs}} {{len .Mounts}}",
                                  container.strip()], capture_output=True, text=True, timeout=60).stdout.split()
        if inspect != ["true", "0"]:
            return FAIL, f"the container is not read-only without mounts: {inspect}"

        # A closed server: a second relay in the same container, with a key.
        code, output = run(["exec", "-d", "-e", "K2C_RELAY_ADDR=127.0.0.1:8081", "-e", f"K2C_RELAY_KEY={TEST_KEY}",
                            "-e", "K2C_RELAY_WEB_ROOT=", "relay", "/relay"])
        if code != 0:
            return FAIL, f"starting the closed relay: {output.strip()[-300:]}"
        relayctl = ["exec", "-T", "relay", "/relayctl", "host", "-timeout", "3s"]
        closed_health = ""
        for _ in range(30):
            code, closed_health = run(["exec", "-T", "-e", "K2C_RELAY_ADDR=127.0.0.1:8081", "relay", "/relay", "-healthcheck"])
            if code == 0:
                break
            time.sleep(0.5)
        else:
            return FAIL, f"the closed relay did not become healthy: {closed_health.strip()[-200:]}"
        _, output = run(relayctl + ["-url", "ws://127.0.0.1:8081/v1/ws"])
        refusal = _first_op(output, "error")
        if not refusal or refusal.get("code") != "key_required":
            return FAIL, f"a host without the key was not refused with key_required: {output.strip()[-300:]}"
        _, output = run(relayctl + ["-url", f"ws://{TEST_KEY}@127.0.0.1:8081/v1/ws"])
        if not _first_op(output, "hosted"):
            return FAIL, f"a host with the key (KEY@host) was refused: {output.strip()[-300:]}"
        logs = run(["logs", "--no-log-prefix", "relay"])[1]
        if TEST_KEY in logs:
            return FAIL, "the key reached the log"
        return PASS, (f"build context holds services/relay/, apps/site/, port/web-shell/page/, k2c/sitebuild.py and "
                      f"LICENSE only; {fonts}; image built (tests with "
                      f"race detector), container {status.lower()}, /healthz ok (service, protocol 1, open, version "
                      f"{health.get('version')}), host + 2 clients exchanged {received} frames; web root serves /, "
                      f"/play/ and /play/game/ with their policies and release.json, private paths 404; read-only "
                      f"without mounts; "
                      f"closed relay: key_required without the key, KEY@host accepted, key not logged")
    finally:
        # The image is this run's own (k2c-relay:test); the build cache stays for the next run.
        run(["down", "-v", "--remove-orphans", "--rmi", "all"], timeout=300)


def suite_backend_proxy() -> tuple[str, str]:
    """The relay behind an nginx reverse proxy set up like a Nginx Proxy Manager proxy host."""
    if (reason := _docker_ready()) is not None:
        return SKIP, reason
    from .. import websocket
    folder = BACKEND / "proxytest"
    web = folder / "files" / "web"
    port = _free_port()
    # The relay trusts the proxy by its container name, unique per run like the project.
    env = dict(os.environ, K2C_PROXYTEST_PORT=str(port), K2C_PROXYTEST_NGINX=PROJECT + "-nginx")
    compose = ["docker", "compose", "-p", PROJECT + "-proxy"]

    def run(args: list[str], timeout: int = 1800) -> tuple[int, str]:
        proc = subprocess.run(compose + args, cwd=folder, env=env, capture_output=True, text=True, timeout=timeout)
        return proc.returncode, proc.stdout + proc.stderr

    def address(service: str) -> str:
        code, container = run(["ps", "-q", service])
        out = subprocess.run(["docker", "inspect", "-f", "{{range .NetworkSettings.Networks}}{{.IPAddress}}{{end}}",
                              container.strip()], capture_output=True, text=True, timeout=60).stdout
        return out.strip()

    # The web root: a page, release.json and a large file (a patcher mirror's size), made here and removed afterwards.
    shutil.rmtree(folder / "files", ignore_errors=True)
    web.mkdir(parents=True)
    (web / "index.html").write_text("<!doctype html><title>K2C</title>")
    (web / "release.json").write_text(json.dumps({"patcher": {"version": "1.0.0"}, "games": {}}))
    big_size = 64 * 1024 * 1024
    big = web / "big.bin"
    whole = hashlib.sha256()
    with open(big, "wb") as out:
        for _ in range(big_size // (1 << 20)):
            chunk = os.urandom(1 << 20)
            whole.update(chunk)
            out.write(chunk)
    sockets: list = []
    try:
        code, output = run(["up", "-d", "--build", "--wait"])
        if code != 0:
            return FAIL, "docker compose up: " + _compose_failure(output)
        # "up --wait" returns when the proxy container runs, which can be a moment before nginx
        # listens: ask until it answers.
        health, last_error = None, None
        for _ in range(30):
            try:
                health = _health(port)
                break
            except (OSError, http.client.HTTPException, ValueError) as error:
                last_error = error
                time.sleep(1)
        if health is None:
            return FAIL, f"/healthz through the proxy did not answer within 30 s: {last_error}"
        if problem := _health_problem(health):
            return FAIL, f"through the proxy: {problem}"
        # The relay started before the proxy's container existed, so its name did not resolve and nobody was
        # trusted; it looks again every few seconds while a name fails.
        logs = ""
        for _ in range(40):
            logs = run(["logs", "--no-log-prefix", "relay"])[1]
            if '"msg":"trusted_proxy_resolved"' in logs:
                break
            time.sleep(1)
        else:
            return FAIL, "the relay never resolved the proxy's container name: " + " | ".join(logs.split())[-500:]

        # Every relay client connects to the proxy, never to the server directly.
        idle_seconds = 75           # longer than nginx's stock 60 s read timeout
        error, received = _relay_exchange(compose, folder, env, "ws://proxy/v1/ws", idle_seconds)
        if error:
            relay_log = " | ".join(run(["logs", "--no-log-prefix", "--tail", "6", "relay"])[1].split())
            return FAIL, f"through the proxy: {error} relay log: {relay_log[-700:]}"

        # The page and release.json through the proxy, with their headers.
        status, headers, _ = _get(port, "/?from=http://elsewhere.example/")
        expected = {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer",
                    "Cross-Origin-Opener-Policy": "same-origin", "Cache-Control": "public, no-cache"}
        wrong = {k: headers.get(k) for k, v in expected.items() if headers.get(k) != v}
        csp = headers.get("Content-Security-Policy", "")
        if status != 200 or wrong or "default-src 'none'" not in csp or "frame-ancestors 'none'" not in csp:
            return FAIL, f"the page through the proxy: {status} {wrong} CSP {csp!r}"
        status, headers, body = _get(port, "/release.json")
        etag = headers.get("ETag", "")
        if status != 200 or headers.get("Access-Control-Allow-Origin") != "*" or not etag or \
                headers.get("Access-Control-Expose-Headers") != "ETag":
            return FAIL, f"release.json through the proxy: {status} {dict(headers)}"
        status, _, _ = _get(port, "/release.json", {"If-None-Match": etag})
        if status != 304:
            return FAIL, f"release.json revalidated through the proxy: {status}, not 304"

        # The large file whole and a range, compared by checksum.
        started = time.monotonic()
        digest, size = hashlib.sha256(), [0]

        def sink(chunk: bytes) -> None:
            digest.update(chunk)
            size[0] += len(chunk)

        status, headers, _ = _get(port, "/big.bin", sink=sink)
        seconds = time.monotonic() - started
        if status != 200 or size[0] != big_size or digest.hexdigest() != whole.hexdigest():
            return FAIL, f"the large file through the proxy: {status}, {size[0]} bytes, checksum " \
                         f"{'ok' if digest.hexdigest() == whole.hexdigest() else 'differs'}"
        first, last = 16 * 1024 * 1024, 48 * 1024 * 1024 - 1
        status, headers, part = _get(port, "/big.bin", {"Range": f"bytes={first}-{last}", "If-Range": headers.get("ETag", "")})
        with open(big, "rb") as source:
            source.seek(first)
            expected_part = source.read(last - first + 1)
        if status != 206 or headers.get("Content-Range") != f"bytes {first}-{last}/{big_size}" or \
                hashlib.sha256(part).digest() != hashlib.sha256(expected_part).digest():
            return FAIL, f"a range of the large file through the proxy: {status} {headers.get('Content-Range')}"

        # The per-address connection cap (4 in the test compose file) counts the client's own address:
        # four connections from this machine are let in, a fifth is refused, while a client elsewhere
        # (inside the relay's container, also through the proxy) is still let in. One of them sends an
        # Authorization header, as an old game might: it is ignored and never logged.
        token = "an-old-device-token-for-the-suite"
        for i in range(4):
            sockets.append(websocket.connect(f"ws://127.0.0.1:{port}/v1/ws", timeout=10,
                                             headers={"Authorization": f"Bearer {token}"} if i == 0 else None))
        try:
            sockets.append(websocket.connect(f"ws://127.0.0.1:{port}/v1/ws", timeout=10))
            return FAIL, "a fifth connection from one address was let in (the cap counts the proxy, or nothing)"
        except websocket.HandshakeError as error:
            if "429" not in str(error):
                return FAIL, f"the fifth connection from one address: {error}"
        _, output = run(["exec", "-T", "relay", "/relayctl", "host", "-url", "ws://proxy/v1/ws", "-timeout", "3s"])
        if not _first_op(output, "hosted"):
            return FAIL, f"a client at another address was refused while this one was at its cap: {output.strip()[-300:]}"
        for conn in sockets:
            conn.close()
        sockets.clear()

        # The relay must see the clients' own address (from X-Forwarded-For), not the proxy's.
        proxy_ip, client_ip = address("proxy"), address("relay")
        code, logs = run(["logs", "--no-log-prefix", "relay"])
        seen = set(re.findall(r'"ip_full":"([^"]+)"', logs))
        if not seen:
            return FAIL, "the relay logged no client addresses"
        if proxy_ip in seen or client_ip not in seen:
            return FAIL, f"the relay saw addresses {sorted(seen)}; expected the client {client_ip}, not the proxy {proxy_ip}"
        if token in logs:
            return FAIL, "an Authorization header reached the server log"
        return PASS, (f"behind nginx set up like a Nginx Proxy Manager proxy host, trusted by its container name: host + 2 clients exchanged "
                      f"{received} frames, a connection idle for {idle_seconds} s survived the 60 s proxy timeout, client "
                      f"address forwarded; per-address cap counts the client (5th refused 429, another address let in); "
                      f"page headers and release.json (CORS, ETag, 304) through the proxy; {big_size >> 20} MiB file in "
                      f"{seconds:.1f} s and a range, checksums equal; Authorization ignored and not logged")
    finally:
        for conn in sockets:
            try:
                conn.close()
            except OSError:
                pass
        run(["down", "-v", "--remove-orphans"], timeout=300)
        # Only the relay's image is this run's; nginx's image may be shared with other projects.
        _run(["docker", "image", "rm", "k2c-relay:proxytest"], timeout=120)
        shutil.rmtree(folder / "files", ignore_errors=True)


register("backend", suite_backend)
register("backend-docker", suite_backend_docker)
register("backend-proxy", suite_backend_proxy)
