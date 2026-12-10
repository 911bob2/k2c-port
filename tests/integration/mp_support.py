# SPDX-License-Identifier: AGPL-3.0-or-later
"""Shared helpers of the multiplayer tests (tests/integration/test_multiplayer*.py)."""
from __future__ import annotations

import os
import shutil
import time

RUN = os.environ.get("K2C_RUN_MULTIPLAYER") == "1"
SKIP_REASON = "boots several game instances; run with `python -m k2c test multiplayer`"
#: The two 15-minute soaks have suites of their own (multiplayer-soak, multiplayer-soak3), so that
#: one of them can be repeated without the rest; the ``multiplayer`` suite sets K2C_MP_SOAK=0.
SOAK = os.environ.get("K2C_MP_SOAK", "1") != "0"
SOAK_SKIP_REASON = "the soak has its own suite: `python -m k2c test multiplayer-soak multiplayer-soak3`"


def prerequisites() -> str | None:
    """None when the rig and a relay can run here, else the reason they cannot."""
    if shutil.which("dotnet") is None:
        return ".NET SDK not installed"
    from k2c import relaydev
    if shutil.which("go") is None and not relaydev.BINARY.is_file():
        return "Go toolchain not installed (needed to build the relay in services/relay/)"
    from k2c.androidsdk import ToolError
    from k2c.steam import find_copy
    from k2c.unity import UnityEditor, data_unity_version
    copy = find_copy()
    if copy is None or copy.macos_managed is None:
        return "the game's macOS depot is not on this machine (Steam: download_depot 701160 701162)"
    try:
        UnityEditor.locate(data_unity_version(copy.macos_data))
    except ToolError as error:
        return f"Unity editor missing: {str(error).splitlines()[0]}"
    return None


_RIG = None


def rig():
    """Builds the rig once per test process (refreshes the mod), then reuses it."""
    global _RIG
    if _RIG is None:
        from k2c import rig as rig_module
        _RIG = rig_module.build_rig("macos")
    return _RIG


def launch(name: str, player: str, env: dict[str, str] | None = None):
    from k2c import rig as rig_module
    return rig_module.launch(rig(), name, automation=True, extra_env={"K2C_PLAYER_NAME": player, **(env or {})})


def components(event: dict) -> dict[str, str]:
    return dict(item.split("=", 1) for item in event.get("components", []))


def all_components(event: dict) -> dict[str, str]:
    return dict(item.split("=", 1) for item in event.get("components", []) + event.get("diagnostics", []))


def pair_samples(host_events: list[dict], client_events: list[dict], role: str = "client") -> list[tuple[dict, dict]]:
    """Host and client (or watcher, with ``role``) hash events with the same seq, in seq order."""
    hosts = {e["seq"]: e for e in host_events if e.get("event") == "hash" and e.get("role") == "host"}
    clients = {e["seq"]: e for e in client_events if e.get("event") == "hash" and e.get("role") == role}
    return [(hosts[seq], clients[seq]) for seq in sorted(set(hosts) & set(clients))]


def watch(game, relay: str, code: str, *, check: bool = True) -> dict:
    """Joins the room as a watcher (automation ``join`` with ``what: watch``). Replies when the
    watcher watches, or waits in the room for the host's player (``state: Waiting``)."""
    return game.request("join", relay=relay, code=code, what="watch", wait=120.0, timeout=420.0, check=check)


def differing(host: dict, client: dict, *, everything: bool = False) -> dict[str, tuple[str | None, str | None]]:
    pick = all_components if everything else components
    a, b = pick(host), pick(client)
    return {name: (a.get(name), b.get(name)) for name in sorted(set(a) | set(b)) if a.get(name) != b.get(name)}


def wait_until(predicate, timeout: float, interval: float = 0.5, what: str = "condition"):
    deadline = time.monotonic() + timeout
    last = None
    while time.monotonic() < deadline:
        last = predicate()
        if last:
            return last
        time.sleep(interval)
    raise AssertionError(f"timed out after {timeout:.0f}s waiting for {what} (last: {last!r})")


def exceptions(events: list[dict]) -> list[dict]:
    return [e for e in events if e.get("event") == "log_error" and e.get("type") == "Exception"]
