# SPDX-License-Identifier: AGPL-3.0-or-later
"""The NAT emulator (k2c/natlab.py) alone, with hand-made UDP and STUN packets."""
import json
import os
import socket
import time
import unittest

from k2c import natlab

# Each test class uses its own address block, so a socket a failed test leaves behind cannot
# disturb the next one.
_BLOCK = iter(range(200, 256))


class Peer:
    """A fake peer: one UDP socket on its side's private address."""

    def __init__(self, lab: natlab.NatLab, side: str):
        self.lab = lab
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.bind((lab.sides[side].private_ip, 0))
        self.sock.settimeout(0.05)
        self.address = self.sock.getsockname()

    def stun(self, timeout: float = 2.0) -> tuple[str, int]:
        transaction = os.urandom(12)
        self.sock.sendto(natlab.binding_request(transaction), self.lab.stun_address)
        packet, source = self.recv(timeout)
        self.lab_test.assertEqual(source, self.lab.stun_address)
        parsed = natlab.parse_binding_success(packet)
        self.lab_test.assertIsNotNone(parsed, "a Binding Success Response")
        self.lab_test.assertEqual(parsed[0], transaction)
        return parsed[1]

    def send(self, data: bytes, destination: tuple[str, int]) -> None:
        self.sock.sendto(data, destination)

    def recv(self, timeout: float = 1.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                data, source = self.sock.recvfrom(65535)
                return data, source[:2]
            except socket.timeout:
                continue
            except ConnectionResetError:
                continue
        return None, None

    def nothing(self, wait: float = 0.3) -> bool:
        return self.recv(wait)[0] is None

    def close(self):
        self.sock.close()


class LabCase(unittest.TestCase):
    sides = {"a": "full-cone", "b": "full-cone"}
    options: dict = {}

    def setUp(self):
        self.lab = natlab.NatLab(self.sides, block=next(_BLOCK), seed=1, **self.options).start()
        self.peers = []

    def tearDown(self):
        for peer in self.peers:
            peer.close()
        self.lab.stop()

    def peer(self, side: str) -> Peer:
        peer = Peer(self.lab, side)
        peer.lab_test = self
        self.peers.append(peer)
        return peer

    def make(self, a: str, b: str):
        """Restart the lab with the given NAT types; returns the two peers and their STUN mappings."""
        self.lab.stop()
        self.lab = natlab.NatLab({"a": a, "b": b}, block=next(_BLOCK), seed=1).start()
        pa, pb = self.peer("a"), self.peer("b")
        return pa, pb, pa.stun(), pb.stun()


class Stun(LabCase):
    def test_binding_request_is_answered_with_the_public_mapping(self):
        a = self.peer("a")
        mapped = a.stun()
        self.assertEqual(mapped[0], self.lab.sides["a"].public_ip)
        self.assertNotEqual(mapped, a.address)
        self.assertEqual(a.stun(), mapped, "the same mapping the second time")
        self.assertEqual(self.lab.counters["stun_requests"], 2)

    def test_other_packets_to_the_server_get_no_answer(self):
        a = self.peer("a")
        a.send(b"\x01\x01" + b"\x00" * 18, self.lab.stun_address)           # a response, not a request
        a.send(natlab.binding_request(b"x" * 12) + b"\x00", self.lab.stun_address)  # bad length
        self.assertTrue(a.nothing())
        self.assertEqual(self.lab.counters["stun_other"], 2)

    def test_response_round_trip(self):
        request = natlab.binding_request(b"0123456789ab")
        self.assertTrue(natlab.is_binding_request(request))
        response = natlab.binding_success(request, ("127.20.0.1", 54321))
        self.assertEqual(natlab.parse_binding_success(response), (b"0123456789ab", ("127.20.0.1", 54321)))
        self.assertFalse(natlab.is_binding_request(response))

    def test_unknown_source_is_dropped(self):
        stray = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        stray.bind(("127.0.0.1", 0))
        stray.settimeout(0.3)
        try:
            stray.sendto(natlab.binding_request(b"y" * 12), self.lab.stun_address)
            with self.assertRaises((socket.timeout, ConnectionResetError)):
                stray.recvfrom(100)
        finally:
            stray.close()
        self.assertEqual(self.lab.counters["stray"], 1)


class Mapping(LabCase):
    def test_endpoint_independent_mapping_keeps_one_port(self):
        a, b, ma, mb = self.make("full-cone", "full-cone")
        a.send(b"hello", mb)
        data, source = b.recv()
        self.assertEqual(data, b"hello")
        self.assertEqual(source, ma, "the receiver sees the sender's STUN mapping")

    def test_symmetric_mapping_has_a_port_per_destination(self):
        a, b, ma, mb = self.make("symmetric", "full-cone")
        a.send(b"one", mb)
        data, source = b.recv()
        self.assertEqual(data, b"one")
        self.assertEqual(source[0], ma[0], "same public address")
        self.assertNotEqual(source[1], ma[1], "another port than the one toward the STUN server")
        a.send(b"two", mb)
        self.assertEqual(b.recv(), (b"two", source), "the same destination keeps its mapping")

    def test_address_dependent_mapping(self):
        # b: a new port per destination but no filtering, so that b has two ports on one address.
        a, b, ma, mb = self.make("address/endpoint", "port/endpoint")
        a.send(b"x", mb)                     # a new destination address for a: a new mapping
        data, first = b.recv()
        self.assertEqual(data, b"x")
        self.assertNotEqual(first, ma)
        b.send(b"open", first)               # b answers from a second port on the same address
        data, b_second = a.recv()
        self.assertEqual(data, b"open")
        self.assertEqual(b_second[0], mb[0])
        self.assertNotEqual(b_second, mb)
        a.send(b"y", b_second)               # same address, other port: a keeps its mapping
        self.assertEqual(b.recv(), (b"y", first))

    def test_nat_type_changed_at_run_time(self):
        a, b, ma, mb = self.make("full-cone", "full-cone")
        self.lab.set_nat("a", "symmetric")
        self.assertEqual(self.lab.status()["sides"]["a"]["mappings"], [])
        b.send(b"to the old mapping", ma)     # forgotten: nothing there any more
        self.assertTrue(a.nothing())
        new = a.stun()
        self.assertNotEqual(new, ma)
        a.send(b"x", mb)
        _, toward_b = b.recv()
        self.assertNotEqual(toward_b, new, "symmetric now: another port toward b")
        with self.assertRaises(natlab.NatLabError):
            self.lab.set_nat("c", "full-cone")
        with self.assertRaises(natlab.NatLabError):
            self.lab.set_nat("a", "cone")
        self.assertTrue(self.lab.handle({"op": "nat", "side": "b", "type": "port-restricted"})["ok"])
        self.assertEqual(self.lab.sides["b"].filtering, "port")

    def test_hairpin_is_dropped(self):
        a = self.peer("a")
        mapped = a.stun()
        a.send(b"to myself", mapped)
        self.assertTrue(a.nothing())
        self.assertEqual(self.lab.counters["hairpin"], 1)

    def test_mapping_limit(self):
        self.lab.stop()
        self.lab = natlab.NatLab({"a": "symmetric", "b": "full-cone"}, block=next(_BLOCK), max_mappings=2).start()
        a, b = self.peer("a"), self.peer("b")
        a.stun()                             # mapping 1
        mb = b.stun()
        a.send(b"1", mb)                     # mapping 2
        self.assertEqual(b.recv()[0], b"1")
        b2 = self.peer("b")
        mb2 = b2.stun()
        a.send(b"2", mb2)                    # a third destination: refused
        self.assertTrue(b2.nothing())
        self.assertEqual(self.lab.sides["a"].refused, 1)
        self.assertEqual(len(self.lab.status()["sides"]["a"]["mappings"]), 2)

    def test_mapping_timeout(self):
        self.lab.stop()
        self.lab = natlab.NatLab({"a": "full-cone", "b": "full-cone"}, block=next(_BLOCK), mapping_timeout=0.3).start()
        a = self.peer("a")
        first = a.stun()
        time.sleep(1.2)
        self.assertEqual(self.lab.sides["a"].expired, 1)
        second = a.stun()
        self.assertNotEqual(first, second, "a new mapping after the old one expired")


class Filtering(LabCase):
    def test_full_cone_admits_anyone(self):
        a, b, ma, mb = self.make("full-cone", "full-cone")
        b.send(b"unasked", ma)               # a has sent nothing to b
        self.assertEqual(a.recv(), (b"unasked", mb))

    def test_address_restricted(self):
        a, b, ma, mb = self.make("address-restricted", "symmetric")
        b.send(b"before", ma)                # from b's mapping toward a (not mb)
        self.assertTrue(a.nothing(), "a has not sent to b's address yet")
        a.send(b"punch", mb)                 # to b's address (b filters it: mb only talked to the server)
        self.assertTrue(b.nothing())
        b.send(b"after", ma)                 # the same address, another port than a sent to: admitted
        data, source = a.recv()
        self.assertEqual(data, b"after")
        self.assertEqual(source[0], mb[0])
        self.assertNotEqual(source, mb)
        self.assertEqual(self.lab.links[("b", "a")].filtered, 1)
        self.assertEqual(self.lab.links[("a", "b")].filtered, 1)

    def test_port_restricted(self):
        a, b, ma, mb = self.make("port-restricted", "symmetric")
        a.send(b"punch", mb)
        self.assertTrue(b.nothing())
        b.send(b"other port", ma)            # b's mapping toward a is not mb: filtered
        self.assertTrue(a.nothing())
        self.assertEqual(self.lab.links[("b", "a")].filtered, 1)
        # From the very endpoint a sent to, it passes.
        c, cb, mc, mcb = self.make("port-restricted", "full-cone")
        c.send(b"punch", mcb)
        self.assertEqual(cb.recv()[0], b"punch")
        cb.send(b"same port", mc)
        self.assertEqual(c.recv(), (b"same port", mcb))

    def test_symmetric_filters_by_address_and_port(self):
        a, b, ma, mb = self.make("symmetric", "full-cone")
        b.send(b"to the stun mapping", ma)   # a sent only to the STUN server from ma
        self.assertTrue(a.nothing())
        a.send(b"punch", mb)
        _, a_toward_b = b.recv()
        b.send(b"reply", a_toward_b)
        self.assertEqual(a.recv(), (b"reply", mb))


class Faults(LabCase):
    def setUp(self):
        super().setUp()
        self.a, self.b = self.peer("a"), self.peer("b")
        self.ma, self.mb = self.a.stun(), self.b.stun()

    def burst(self, count: int, sender: Peer, receiver: Peer, destination, wait: float = 1.0) -> list:
        for index in range(count):
            sender.send(index.to_bytes(4, "big"), destination)
        got = []
        deadline = time.monotonic() + wait
        while time.monotonic() < deadline:
            data, _ = receiver.recv(0.1)
            if data is not None:
                got.append(int.from_bytes(data, "big"))
                if len(got) == count:
                    break
        return got

    def test_loss(self):
        self.lab.set_link("a", "b", loss=1.0)
        self.assertEqual(self.burst(20, self.a, self.b, self.mb, 0.5), [])
        self.lab.set_link("a", "b", loss=0.5)
        got = self.burst(400, self.a, self.b, self.mb)
        self.assertTrue(120 < len(got) < 280, f"about half of 400 arrived: {len(got)}")
        link = self.lab.links[("a", "b")]
        self.assertEqual(link.lost + link.delivered, 420)
        self.assertEqual(self.burst(10, self.b, self.a, self.ma), list(range(10)), "the other direction is untouched")

    def test_delay_and_jitter_keep_order(self):
        self.lab.set_link("a", "b", delay_ms=150, jitter_ms=50)
        start = time.monotonic()
        self.a.send(b"\x00\x00\x00\x00", self.mb)
        data, _ = self.b.recv(2.0)
        elapsed = time.monotonic() - start
        self.assertIsNotNone(data)
        self.assertGreaterEqual(elapsed, 0.095)
        self.assertLess(elapsed, 0.6)
        got = self.burst(100, self.a, self.b, self.mb, 3.0)
        self.assertEqual(got, list(range(100)), "jitter does not reorder")
        start = time.monotonic()
        self.b.send(b"back", self.ma)
        self.a.recv(1.0)
        self.assertLess(time.monotonic() - start, 0.09, "b>a has no delay")

    def test_blackhole_and_restore(self):
        self.assertEqual(self.burst(5, self.a, self.b, self.mb), list(range(5)))
        self.lab.set_link("a", "b", blackhole=True)
        self.assertEqual(self.burst(5, self.a, self.b, self.mb, 0.4), [])
        self.assertEqual(self.burst(5, self.b, self.a, self.ma), list(range(5)), "one direction only")
        self.lab.set_link("a", "b", blackhole=False)
        self.assertEqual(self.burst(5, self.a, self.b, self.mb), list(range(5)))
        self.lab.set_link("a", "b", blackhole=True, both=True)
        self.assertEqual(self.burst(3, self.b, self.a, self.ma, 0.4), [])
        self.assertEqual(self.lab.links[("a", "b")].blackholed, 5)
        self.assertEqual(self.lab.links[("b", "a")].blackholed, 3)

    def test_blackhole_takes_packets_in_flight(self):
        self.lab.set_link("a", "b", delay_ms=300)
        self.a.send(b"in flight", self.mb)
        time.sleep(0.05)
        self.lab.set_link("a", "b", blackhole=True)
        self.assertTrue(self.b.nothing(0.6))

    def test_queue_bound(self):
        self.lab.stop()
        self.lab = natlab.NatLab({"a": "full-cone", "b": "full-cone"}, block=next(_BLOCK), queue_packets=10).start()
        a, b = self.peer("a"), self.peer("b")
        a.stun()
        mb = b.stun()
        self.lab.set_link("a", "b", delay_ms=200)
        got = self.burst(30, a, b, mb, 1.5)
        self.assertEqual(got, list(range(10)))
        self.assertEqual(self.lab.links[("a", "b")].queue_full, 20)

    def test_a_peer_that_went_away_does_not_stop_the_emulator(self):
        self.b.close()
        self.peers.remove(self.b)
        for _ in range(3):
            self.a.send(b"to nobody", self.mb)   # delivered to a closed port: Windows answers with ICMP
        time.sleep(0.2)
        self.assertEqual(self.a.stun(), self.ma)
        b2 = self.peer("b")
        mb2 = b2.stun()
        self.a.send(b"still here", mb2)
        self.assertEqual(b2.recv()[0], b"still here")
        self.assertTrue(self.lab.running)

    def test_bad_conditions_are_refused(self):
        for kwargs in ({"loss": 1.5}, {"delay_ms": -1}, {"jitter_ms": 70000}):
            with self.assertRaises(natlab.NatLabError):
                self.lab.set_link("a", "b", **kwargs)
        with self.assertRaises(natlab.NatLabError):
            self.lab.set_link("a", "c", loss=0.1)
        with self.assertRaises(natlab.NatLabError):
            self.lab.set_link("a", "a", loss=0.1)


class ControlChannel(unittest.TestCase):
    def test_requests(self):
        with natlab.NatLab({"a": "port-restricted", "b": "symmetric"}, block=next(_BLOCK),
                           control=("127.0.0.1", 0)).start() as lab, natlab.Control(lab.control_address) as control:
            info = control.call("info")
            self.assertEqual(info["sides"]["b"]["nat"], "symmetric")
            self.assertEqual(info["sides"]["a"]["bind"], lab.sides["a"].private_ip)
            self.assertEqual(info["stun"], lab.stun_url)
            self.assertEqual(control.call("link", **{"from": "a", "to": "b", "loss": 0.25, "both": True})["changed"],
                             ["a>b", "b>a"])
            status = control.call("status")
            self.assertEqual(status["links"]["b>a"]["loss"], 0.25)
            control.call("link", **{"from": "*", "to": "*", "blackhole": True})
            self.assertTrue(lab.links[("a", "b")].blackhole and lab.links[("b", "a")].blackhole)
            control.call("reset")
            self.assertEqual(lab.links[("a", "b")].conditions(), {"loss": 0.0, "delay_ms": 0.0, "jitter_ms": 0.0,
                                                                  "blackhole": False})
            for bad in ({"op": "link", "from": "a", "to": "b", "loss": 2}, {"op": "nope"},
                        {"op": "link", "from": "a", "to": "b", "colour": 1}):
                with self.assertRaises(natlab.NatLabError):
                    control.call(bad.pop("op"), **bad)
            self.assertFalse(lab.handle(b"not json")["ok"])
            self.assertFalse(lab.handle(b"[1]")["ok"])
            control.call("stop")
            deadline = time.monotonic() + 3
            while lab.running and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertFalse(lab.running)

    def test_too_many_clients(self):
        with natlab.NatLab({"a": "full-cone"}, block=next(_BLOCK), control=("127.0.0.1", 0)).start() as lab:
            clients = [natlab.Control(lab.control_address) for _ in range(natlab.MAX_CONTROL_CLIENTS)]
            try:
                for client in clients:
                    client.call("info")
                extra = natlab.Control(lab.control_address, timeout=2)
                with self.assertRaises((natlab.NatLabError, OSError)):
                    extra.call("info")
                extra.close()
            finally:
                for client in clients:
                    client.close()


class Life(unittest.TestCase):
    def test_stop_releases_every_port(self):
        block = next(_BLOCK)
        lab = natlab.NatLab({"a": "symmetric", "b": "symmetric"}, block=block, control=("127.0.0.1", 0)).start()
        a = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        a.bind((lab.sides["a"].private_ip, 0))
        try:
            for index in range(3):
                a.sendto(natlab.binding_request(bytes([index]) * 12), lab.stun_address)
            time.sleep(0.2)
            ports = [m["public"] for m in lab.status()["sides"]["a"]["mappings"]]
            self.assertEqual(len(ports), 1)
            stun, control = lab.stun_address, lab.control_address
            lab.stop()
            self.assertFalse(lab.running)
            for address in [stun] + [natlab._address(port) for port in ports]:
                probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                probe.bind(address)                            # free again
                probe.close()
            probe = socket.create_server(control)
            probe.close()
        finally:
            a.close()

    def test_configuration_is_checked(self):
        for sides in ({}, {"A": "full-cone"}, {"a": "cone"}, {"a": "port/nothing"},
                      {f"s{i}": "full-cone" for i in range(natlab.MAX_SIDES + 1)}):
            with self.assertRaises(natlab.NatLabError):
                natlab.NatLab(sides)
        self.assertEqual(natlab.nat_behaviour("address/port"), ("address", "port"))

    def test_cli_types_and_serve(self):
        import subprocess
        import sys
        from pathlib import Path
        root = Path(__file__).resolve().parents[2]
        proc = subprocess.Popen([sys.executable, "-m", "k2c", "natlab", "serve", "--side", "a=full-cone",
                                 "--side", "b=symmetric", "--block", str(next(_BLOCK)), "--watch-stdin", "--lifetime", "60"],
                                cwd=root, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            ready = json.loads(proc.stdout.readline())
            self.assertTrue(ready["ready"])
            self.assertTrue(ready["stun"].startswith("stun:127.30."))
            with natlab.Control(ready["control"]) as control:
                self.assertEqual(control.call("status")["sides"]["b"]["nat"], "symmetric")
            proc.stdin.close()                                 # the parent goes away: the emulator ends
            self.assertEqual(proc.wait(10), 0)
            self.assertTrue(json.loads(proc.stdout.readline())["stopped"])
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait(5)
            proc.stdout.close()


class Suite(unittest.TestCase):
    """The pure parts of the nat suite (k2c/suites/nat.py)."""

    def test_theory(self):
        from k2c.suites import nat
        failing = [(a, b) for a in nat.TYPES for b in nat.TYPES if not nat.expected(a, b)]
        self.assertEqual(sorted(failing), [("port-restricted", "symmetric"), ("symmetric", "port-restricted"),
                                           ("symmetric", "symmetric")])

    def test_pair_kinds_and_table(self):
        from k2c.suites import nat
        pair = ("a=candidate:2 1 UDP 1678769919 127.20.1.1 61152 typ srflx raddr 0.0.0.0 rport 0|"
                "a=candidate:1 1 UDP 1846542335 127.20.1.2 61154 typ prflx")
        self.assertEqual(nat._pair_kinds(pair), "srflx|prflx")
        self.assertIsNone(nat._pair_kinds(None))
        records = [{"job": "matrix", "a": "full-cone", "b": "symmetric", "open": True, "open_s": 0.015,
                    "pair_a": "srflx|prflx", "passed": True},
                   {"job": "matrix", "a": "symmetric", "b": "symmetric", "open": False, "passed": False,
                    "a_end": {"closed_s": 39.5}, "b_end": {"closed_s": None}}]
        text = nat.table(records)
        self.assertIn("yes 15 ms srflx|prflx", text)
        self.assertIn("!no (failed 39.5/- s)", text)


if __name__ == "__main__":
    unittest.main()
