# SPDX-License-Identifier: AGPL-3.0-or-later
"""A local relay (services/relay/) for tests: built once with Go into work/relay/, started on a free port.

    from k2c.relaydev import LocalRelay
    with LocalRelay.start() as relay:
        print(relay.url)        # ws://127.0.0.1:<port>/v1/ws

    python -m k2c.relaydev [--port N]     # run one in the foreground until Ctrl+C
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

from . import layout

ROOT = Path(__file__).resolve().parent.parent
BACKEND = layout.RELAY
OUT = ROOT / "work" / "relay"
BINARY = OUT / ("k2c-relay.exe" if os.name == "nt" else "k2c-relay")

#: Test settings: an open server (no key) reached directly on loopback (no proxy: the setting is
#: required in every mode), generous failed-join budgets (the tests make wrong joins on purpose),
#: room allowance and room-creation rate (every test game hosts from 127.0.0.1, many times a run).
#: The byte-rate shaping keeps the public defaults on purpose: the game's traffic is tested against
#: what players get. A caller may override any of these through ``env``.
TEST_ENV = {
    "K2C_RELAY_TRUST_PROXY": "0",
    "K2C_RELAY_JOIN_FAIL_BURST": "1000",
    "K2C_RELAY_JOIN_FAIL_PER_MIN": "1000",
    "K2C_RELAY_MAX_ROOMS_PER_IP": "100",
    "K2C_RELAY_HOST_RATE_PER_HOUR": "100000",
    "K2C_RELAY_HOST_BURST": "1000",
    "K2C_RELAY_LOG_LEVEL": "info",
}


class RelayUnavailable(RuntimeError):
    """No Go toolchain (and no prebuilt binary), or the relay would not start."""


def _newest_source() -> float:
    newest = 0.0
    for pattern in ("*.go", "go.mod", "go.sum"):
        for path in BACKEND.rglob(pattern):
            newest = max(newest, path.stat().st_mtime)
    return newest


def build() -> Path:
    """Builds services/relay/cmd/relay into work/relay/ when missing or older than its sources."""
    if BINARY.is_file() and BINARY.stat().st_mtime >= _newest_source():
        return BINARY
    if shutil.which("go") is None:
        if BINARY.is_file():
            return BINARY
        raise RelayUnavailable("Go toolchain not installed and no prebuilt relay in work/relay/")
    OUT.mkdir(parents=True, exist_ok=True)
    proc = subprocess.run(["go", "build", "-o", str(BINARY), "./cmd/relay"], cwd=BACKEND,
                          capture_output=True, text=True, timeout=900)
    if proc.returncode != 0:
        raise RelayUnavailable("go build failed: " + (proc.stdout + proc.stderr)[-2000:])
    return BINARY


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


class LocalRelay:
    def __init__(self, process: subprocess.Popen, port: int, log: Path):
        self.process = process
        self.port = port
        self.log = log

    @property
    def url(self) -> str:
        return f"ws://127.0.0.1:{self.port}/v1/ws"

    @classmethod
    def start(cls, port: int | None = None, env: dict[str, str] | None = None, name: str = "relay") -> "LocalRelay":
        binary = build()
        port = port or _free_port()
        OUT.mkdir(parents=True, exist_ok=True)
        log = OUT / f"{name}-{port}.log"
        # Nothing from the caller's shell: a stray K2C_RELAY_KEY would close the server.
        environment = {k: v for k, v in os.environ.items() if not k.startswith("K2C_RELAY_")}
        environment.update(TEST_ENV)
        environment.update(env or {})
        environment["K2C_RELAY_ADDR"] = f"127.0.0.1:{port}"
        flags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        with open(log, "wb") as handle:
            process = subprocess.Popen([str(binary)], cwd=OUT, env=environment, stdin=subprocess.DEVNULL,
                                       stdout=handle, stderr=subprocess.STDOUT, creationflags=flags)
        relay = cls(process, port, log)
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline:
            if process.poll() is not None:
                raise RelayUnavailable(f"the relay exited ({process.returncode}): {relay.read_log()[-1000:]}")
            try:
                if relay.health().get("status") == "ok":
                    return relay
            except OSError:
                pass
            time.sleep(0.1)
        relay.stop()
        raise RelayUnavailable("the relay did not answer /healthz within 30 s")

    def health(self) -> dict:
        with urllib.request.urlopen(f"http://127.0.0.1:{self.port}/healthz", timeout=2) as response:
            return json.loads(response.read())

    def read_log(self) -> str:
        try:
            return self.log.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def stop(self) -> None:
        if self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(10)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(10)

    def __enter__(self) -> "LocalRelay":
        return self

    def __exit__(self, *exc) -> None:
        self.stop()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c relaydev", description="run a local relay for tests")
    parser.add_argument("--port", type=int, default=None)
    args = parser.parse_args(argv)
    try:
        relay = LocalRelay.start(args.port)
    except RelayUnavailable as error:
        print(f"k2c relaydev: {error}", file=sys.stderr)
        return 1
    print(f"relay at {relay.url} (log {relay.log}); Ctrl+C stops it", flush=True)
    try:
        while relay.process.poll() is None:
            time.sleep(0.5)
    except KeyboardInterrupt:
        pass
    relay.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
