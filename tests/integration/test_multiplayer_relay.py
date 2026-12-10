# SPDX-License-Identifier: AGPL-3.0-or-later
"""The mod's relay client (port/mod/K2C.Mod/Net/RelayClient.cs, compiled into tests/unit/net) against a
real local relay, without the game: host/join handshake, packets up to 1 MiB both ways through
the splitter, ordering, RTT, room_full, room_not_found, net_mismatch, peer_left, a rejoin,
host_left, unreachable. Runs in the multiplayer suite; skips without .NET or Go."""
from __future__ import annotations

import shutil
import subprocess
import unittest

from tests.integration import mp_support as mp
from tests.unit.test_net_framing import ROOT, build_net_tests


@unittest.skipUnless(mp.RUN, mp.SKIP_REASON)
class RelayClientLive(unittest.TestCase):
    def test_relay_client_against_a_local_relay(self):
        if shutil.which("dotnet") is None:
            self.skipTest(".NET SDK not installed")
        from k2c import relaydev
        if shutil.which("go") is None and not relaydev.BINARY.is_file():
            self.skipTest("Go toolchain not installed (needed to build the relay in services/relay/)")
        dll = build_net_tests()
        with relaydev.LocalRelay.start(name="client-live") as relay:
            proc = subprocess.run(["dotnet", str(dll), "live", relay.url], cwd=ROOT, capture_output=True,
                                  text=True, timeout=300)
        output = proc.stdout + proc.stderr
        self.assertEqual(proc.returncode, 0, output[-3000:])
        self.assertIn("summary:", output)
        self.assertNotIn("FAIL", output)


if __name__ == "__main__":
    unittest.main()
