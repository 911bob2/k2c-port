# SPDX-License-Identifier: AGPL-3.0-or-later
"""Pairing and comparison of host/client state-hash samples (tests/integration/mp_support.py)."""
import unittest

from tests.integration import mp_support as mp


def sample(role, seq, hash_, components, diagnostics=()):
    return {"event": "hash", "role": role, "seq": seq, "hash": hash_,
            "components": list(components), "diagnostics": list(diagnostics)}


class Pairing(unittest.TestCase):
    def test_pairs_by_seq_in_order_and_ignores_unpaired_and_local(self):
        host = [sample("host", 3, "c", []), sample("host", 1, "a", []), sample("host", 2, "b", []),
                {"event": "state"}, sample("local", 4, "x", [])]
        client = [sample("client", 2, "b", []), sample("client", 1, "a", []), sample("client", 9, "z", [])]
        pairs = mp.pair_samples(host, client)
        self.assertEqual([(h["seq"], c["seq"]) for h, c in pairs], [(1, 1), (2, 2)])

    def test_differing_names_the_components(self):
        h = sample("host", 1, "a", ["days=3", "night=0", "pool.Coin#10=4"], ["diag.coins=5"])
        c = sample("client", 1, "b", ["days=4", "night=0"], ["diag.coins=7"])
        self.assertEqual(mp.differing(h, c), {"days": ("3", "4"), "pool.Coin#10": ("4", None)})
        self.assertIn("diag.coins", mp.differing(h, c, everything=True))

    def test_exceptions_filter(self):
        events = [{"event": "log_error", "type": "Error"}, {"event": "log_error", "type": "Exception"}]
        self.assertEqual(len(mp.exceptions(events)), 1)


if __name__ == "__main__":
    unittest.main()
