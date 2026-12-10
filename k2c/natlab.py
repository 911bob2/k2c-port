# SPDX-License-Identifier: AGPL-3.0-or-later
"""A user-space NAT emulator for the direct path's tests (experiment E5, docs/research/direct-path.md 8.2).

    python -m k2c natlab serve --side a=port-restricted --side b=symmetric [--control 127.0.0.1:0]
    python -m k2c natlab call 127.0.0.1:<port> '{"op": "link", "from": "a", "to": "b", "loss": 0.02}'
    python -m k2c natlab types

Python's standard library only. Everything runs on this machine's loopback network (127.0.0.0/8,
which Windows, Linux and macOS route to the machine itself; Windows lets a program bind any of its
addresses without configuration).

**Addresses.** Every party has an IPv4 address of its own inside 127/8, so "same address" and
"same address and port" are as different here as on the internet:

    side i (0, 1, ...)    private (the peer binds it)   127.10.<block>.<i+1>
                          public (its NAT's address)    127.20.<block>.<i+1>
    the STUN server                                     127.30.<block>.1

``block`` (0-255) lets several emulators run at once without sharing an address. A peer binds its
private address (libdatachannel's ``bindAddress``: its only host candidate) and is given this
emulator as its STUN server; the test removes host candidates from the descriptions, so the only
addresses a peer ever sends to are the emulator's (the STUN server, the other side's public
mappings, and the sources it learns from checks: peer-reflexive candidates are emulator addresses
too). The emulator tells sides apart by the source address of what it receives; a peer must
therefore bind its side's private address, not 127.0.0.1 or every interface.

**Mappings.** Each public mapping is one UDP socket of the emulator, bound to the side's public
address with a port the system chooses. RFC 4787 terms; per side:

    mapping    "endpoint": one public port per private endpoint for every destination
               "address":  one per destination address
               "port":     one per destination address and port ("symmetric")
    filtering  "endpoint": anything that reaches the public port gets in ("full cone")
               "address":  only from addresses this mapping has sent to
               "port":     only from addresses and ports this mapping has sent to

    full-cone           endpoint / endpoint
    address-restricted  endpoint / address
    port-restricted     endpoint / port
    symmetric           port / port

A packet a peer of side X sends to a public port of side Y is "sent" through X's NAT (X's mapping
for that destination is created or refreshed and remembers the destination), crosses the path
X>Y (loss, delay, blackhole), is checked against Y's filtering for the receiving mapping when it
arrives, and is delivered to the private endpoint that owns that mapping **from** X's mapping's
socket, so the receiver sees X's public address and port. A STUN Binding Request to the STUN
server is answered with the sender's mapping toward the server (XOR-MAPPED-ADDRESS only, as our
Go server in services/stun/ does). The STUN server's traffic is not subject to path conditions.

**Paths.** Per ordered pair of sides ("a>b"), changeable at any time (``set_link`` here, or the
control channel): ``loss`` (0..1, independent per packet), ``delay_ms`` and ``jitter_ms`` (each
packet waits delay plus a uniform -jitter..+jitter, but never passes an earlier packet of the same
path: order is kept, unlike netem's default), ``blackhole`` (from now on nothing passes, packets
already in flight included; no error, no ICMP).

**Not modelled** (say so before reading a result as more than it is): hairpinning (a side sending
to its own public address: dropped and counted), port preservation and port ranges, mapping
refresh by inbound packets, ICMP, TCP, IPv6, fragmentation and MTU, bandwidth limits and queueing
delay, two hosts behind one NAT, NAT in NAT (CGN), and the timing of a real kernel. Mappings never
expire unless ``mapping_timeout`` is set (then by outbound idleness only).

**Bounds.** At most 6 sides, ``max_mappings`` mappings (sockets) per side (64), 1024 remembered
destinations per mapping, a delay queue of ``queue_packets`` packets / ``queue_bytes`` bytes in all
(beyond them a packet is dropped and counted), 4 control connections with lines up to 64 KiB.
``stop()`` closes every socket and joins the thread; nothing stays bound.

**Control channel** (TCP on 127.0.0.1, one JSON object per line each way; every reply has "ok"):

    {"op": "info"}                    addresses: STUN server, each side's bind/public address
    {"op": "status"}                  info plus mappings, per-path conditions and counters
    {"op": "link", "from": "a", "to": "b", "loss": 0.02, "delay_ms": 80, "jitter_ms": 20,
     "blackhole": true}               change a path (fields left out keep their value;
                                      "both": true also sets b>a; "*" for every side)
    {"op": "nat", "side": "a", "type": "symmetric"}   another NAT type for a side; its mappings are
                                      forgotten (a router restart)
    {"op": "reset"}                   every path back to perfect, counters kept
    {"op": "stop"}                    reply, then shut down
"""
from __future__ import annotations

import argparse
import heapq
import ipaddress
import json
import random
import re
import selectors
import socket
import struct
import sys
import threading
import time
from dataclasses import dataclass, field

MAGIC = 0x2112A442
BINDING_REQUEST = 0x0001
BINDING_SUCCESS = 0x0101
XOR_MAPPED_ADDRESS = 0x0020

BEHAVIOURS = ("endpoint", "address", "port")
TYPES = {
    "full-cone": ("endpoint", "endpoint"),
    "address-restricted": ("endpoint", "address"),
    "port-restricted": ("endpoint", "port"),
    "symmetric": ("port", "port"),
}

MAX_SIDES = 6                       # 6 x 64 mapping sockets stay under select()'s 512 on Windows
MAX_DESTINATIONS = 1024
MAX_CONTROL_CLIENTS = 4
MAX_CONTROL_LINE = 64 * 1024
MAX_DATAGRAM = 65535
RECEIVE_BUFFER = 4 * 1024 * 1024
BURST = 64                          # datagrams taken from one socket before the others get a turn
_NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,15}$")


class NatLabError(Exception):
    pass


# ---- STUN (the part a STUN server needs) -----------------------------------------------------------

def binding_request(transaction: bytes) -> bytes:
    """A bare Binding Request (for tests)."""
    if len(transaction) != 12:
        raise ValueError("a transaction id has 12 bytes")
    return struct.pack("!HHI", BINDING_REQUEST, 0, MAGIC) + transaction


def is_binding_request(packet: bytes) -> bool:
    if len(packet) < 20 or len(packet) > 1280:
        return False
    kind, length, cookie = struct.unpack_from("!HHI", packet)
    return kind == BINDING_REQUEST and cookie == MAGIC and length % 4 == 0 and 20 + length == len(packet)


def binding_success(request: bytes, mapped: tuple[str, int]) -> bytes:
    """The success response to ``request`` carrying ``mapped`` as XOR-MAPPED-ADDRESS (IPv4)."""
    port = mapped[1] ^ (MAGIC >> 16)
    address = int(ipaddress.IPv4Address(mapped[0])) ^ MAGIC
    attribute = struct.pack("!HHBBHI", XOR_MAPPED_ADDRESS, 8, 0, 1, port, address)
    return struct.pack("!HHI", BINDING_SUCCESS, len(attribute), MAGIC) + request[8:20] + attribute


def parse_binding_success(packet: bytes) -> tuple[bytes, tuple[str, int]] | None:
    """(transaction id, mapped address) of a Binding Success Response with an IPv4
    XOR-MAPPED-ADDRESS, else None."""
    if len(packet) < 20:
        return None
    kind, length, cookie = struct.unpack_from("!HHI", packet)
    if kind != BINDING_SUCCESS or cookie != MAGIC or 20 + length != len(packet):
        return None
    offset = 20
    while offset + 4 <= len(packet):
        attribute, size = struct.unpack_from("!HH", packet, offset)
        value = packet[offset + 4:offset + 4 + size]
        if attribute == XOR_MAPPED_ADDRESS and size == 8 and value[1] == 1:
            port, address = struct.unpack_from("!HI", value, 2)
            return packet[8:20], (str(ipaddress.IPv4Address(address ^ MAGIC)), port ^ (MAGIC >> 16))
        offset += 4 + ((size + 3) & ~3)
    return None


# ---- state -----------------------------------------------------------------------------------------

@dataclass(eq=False)
class Mapping:
    side: "Side"
    private: tuple[str, int]
    sock: socket.socket
    public: tuple[str, int]
    last_out: float
    sent_addresses: set = field(default_factory=set)
    sent_endpoints: set = field(default_factory=set)
    closed: bool = False

    def remember(self, destination: tuple[str, int]) -> None:
        if len(self.sent_endpoints) < MAX_DESTINATIONS:
            self.sent_addresses.add(destination[0])
            self.sent_endpoints.add(destination)

    def admits(self, source: tuple[str, int]) -> bool:
        filtering = self.side.filtering
        if filtering == "endpoint":
            return True
        if filtering == "address":
            return source[0] in self.sent_addresses
        return source in self.sent_endpoints


@dataclass(eq=False)
class Side:
    name: str
    nat: str
    mapping: str
    filtering: str
    private_ip: str
    public_ip: str
    mappings: dict = field(default_factory=dict)
    refused: int = 0                 # packets dropped because max_mappings was reached
    expired: int = 0


@dataclass(eq=False)
class Link:
    loss: float = 0.0
    delay_ms: float = 0.0
    jitter_ms: float = 0.0
    blackhole: bool = False
    last_due: float = 0.0
    packets: int = 0                 # sent into the path
    bytes: int = 0
    lost: int = 0
    blackholed: int = 0
    filtered: int = 0                # arrived, refused by the receiving side's filtering
    delivered: int = 0
    delivered_bytes: int = 0
    queue_full: int = 0

    def conditions(self) -> dict:
        return {"loss": self.loss, "delay_ms": self.delay_ms, "jitter_ms": self.jitter_ms, "blackhole": self.blackhole}

    def counters(self) -> dict:
        return {key: getattr(self, key) for key in ("packets", "bytes", "lost", "blackholed", "filtered", "delivered",
                                                    "delivered_bytes", "queue_full")}


def nat_behaviour(nat: str) -> tuple[str, str]:
    """(mapping, filtering) of a type name, or of "mapping/filtering" in BEHAVIOURS terms."""
    if nat in TYPES:
        return TYPES[nat]
    parts = nat.split("/")
    if len(parts) == 2 and all(part in BEHAVIOURS for part in parts):
        return parts[0], parts[1]
    raise NatLabError(f"unknown NAT type {nat!r}: one of {', '.join(TYPES)} or mapping/filtering "
                      f"with each of {', '.join(BEHAVIOURS)}")


# ---- the emulator ------------------------------------------------------------------------------------

class NatLab:
    """The emulator: ``NatLab({"a": "full-cone", "b": "symmetric"}).start()`` ... ``stop()``,
    or as a context manager. One thread does all the network work; the methods may be called from
    any thread."""

    def __init__(self, sides: dict[str, str], *, block: int = 0, control: tuple[str, int] | None = None,
                 seed: int | None = None, max_mappings: int = 64, mapping_timeout: float = 0.0,
                 queue_packets: int = 16384, queue_bytes: int = 32 * 1024 * 1024):
        if not 1 <= len(sides) <= MAX_SIDES:
            raise NatLabError(f"between 1 and {MAX_SIDES} sides")
        if not 0 <= block <= 255:
            raise NatLabError("block is 0..255")
        if not 1 <= max_mappings <= 256:
            raise NatLabError("max_mappings is 1..256")
        self.sides: dict[str, Side] = {}
        for index, (name, nat) in enumerate(sides.items()):
            if not _NAME.match(name):
                raise NatLabError(f"bad side name {name!r} (lower-case letters, digits, - and _)")
            mapping, filtering = nat_behaviour(nat)
            self.sides[name] = Side(name, nat, mapping, filtering, f"127.10.{block}.{index + 1}",
                                    f"127.20.{block}.{index + 1}")
        self._by_private = {side.private_ip: side for side in self.sides.values()}
        self.links: dict[tuple[str, str], Link] = {(x, y): Link() for x in self.sides for y in self.sides if x != y}
        self.stun_ip = f"127.30.{block}.1"
        self.stun_address: tuple[str, int] | None = None
        self.control_address: tuple[str, int] | None = None
        self._control_bind = control
        self._max_mappings = max_mappings
        self.mapping_timeout = mapping_timeout
        self._queue_packets, self._queue_bytes = queue_packets, queue_bytes
        self._queue: list = []
        self._queued_bytes = 0
        self._sequence = 0
        self._random = random.Random(seed)
        self._lock = threading.RLock()
        self._selector: selectors.BaseSelector | None = None
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()
        self._stun_sock: socket.socket | None = None
        self._control_sock: socket.socket | None = None
        self._clients: dict = {}
        self._retired: list = []         # sockets of forgotten mappings, closed by the loop
        self.counters = {"stray": 0, "hairpin": 0, "stun_requests": 0, "stun_other": 0, "send_errors": 0,
                         "control_requests": 0, "control_refused": 0}
        self._last_sweep = 0.0

    # -- life ------------------------------------------------------------------------------------------

    def start(self) -> "NatLab":
        if self._thread is not None:
            raise NatLabError("already started")
        self._selector = selectors.DefaultSelector()
        try:
            self._stun_sock = self._udp(self.stun_ip)
            self.stun_address = self._stun_sock.getsockname()[:2]
            self._selector.register(self._stun_sock, selectors.EVENT_READ, ("stun", None))
            if self._control_bind is not None:
                self._control_sock = socket.create_server(self._control_bind)
                self._control_sock.setblocking(False)
                self.control_address = self._control_sock.getsockname()[:2]
                self._selector.register(self._control_sock, selectors.EVENT_READ, ("accept", None))
        except OSError as error:
            self._close_all()
            raise NatLabError(f"cannot bind the emulator's sockets: {error}") from error
        self._thread = threading.Thread(target=self._run, name="natlab", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 5.0) -> None:
        self._stopping.set()
        if self._thread is not None and self._thread is not threading.current_thread():
            self._thread.join(timeout)
            if self._thread.is_alive():
                raise NatLabError("the emulator's thread did not end")
        elif self._thread is None:
            self._close_all()

    def __enter__(self) -> "NatLab":
        return self if self._thread is not None else self.start()

    def __exit__(self, *exc) -> None:
        self.stop()

    @property
    def running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # -- what a peer is given ------------------------------------------------------------------------

    @property
    def stun_url(self) -> str:
        if self.stun_address is None:
            raise NatLabError("not started")
        return f"stun:{self.stun_address[0]}:{self.stun_address[1]}"

    def info(self) -> dict:
        return {
            "stun": self.stun_url if self.stun_address else None,
            "control": f"{self.control_address[0]}:{self.control_address[1]}" if self.control_address else None,
            "sides": {side.name: {"nat": side.nat, "mapping": side.mapping, "filtering": side.filtering,
                                  "bind": side.private_ip, "public": side.public_ip,
                                  "stun": self.stun_url if self.stun_address else None}
                      for side in self.sides.values()},
        }

    # -- paths ----------------------------------------------------------------------------------------

    def set_link(self, source: str, target: str, *, loss: float | None = None, delay_ms: float | None = None,
                 jitter_ms: float | None = None, blackhole: bool | None = None, both: bool = False) -> list[str]:
        """Change the conditions of the path source>target (and target>source with ``both``;
        "*" for every side). Returns the paths changed."""
        if loss is not None and not 0.0 <= float(loss) <= 1.0:
            raise NatLabError("loss is 0..1")
        for name, value in (("delay_ms", delay_ms), ("jitter_ms", jitter_ms)):
            if value is not None and not 0.0 <= float(value) <= 60000.0:
                raise NatLabError(f"{name} is 0..60000")
        sources = list(self.sides) if source == "*" else [source]
        targets = list(self.sides) if target == "*" else [target]
        for name in sources + targets:
            if name not in self.sides:
                raise NatLabError(f"unknown side {name!r}")
        pairs = {(x, y) for x in sources for y in targets if x != y}
        if both:
            pairs |= {(y, x) for x, y in pairs}
        if not pairs:
            raise NatLabError("no path between those sides")
        with self._lock:
            for pair in sorted(pairs):
                link = self.links[pair]
                if loss is not None:
                    link.loss = float(loss)
                if delay_ms is not None:
                    link.delay_ms = float(delay_ms)
                if jitter_ms is not None:
                    link.jitter_ms = float(jitter_ms)
                if blackhole is not None:
                    link.blackhole = bool(blackhole)
        return [f"{x}>{y}" for x, y in sorted(pairs)]

    def set_nat(self, name: str, nat: str) -> None:
        """Give a side another NAT type at run time. Its mappings are forgotten (as when a router
        restarts): its peers' next packets get new public ports."""
        mapping, filtering = nat_behaviour(nat)
        with self._lock:
            side = self.sides.get(name)
            if side is None:
                raise NatLabError(f"unknown side {name!r}")
            side.nat, side.mapping, side.filtering = nat, mapping, filtering
            for mapping_ in side.mappings.values():
                mapping_.closed = True
                self._retired.append(mapping_.sock)   # closed by the emulator's thread
            side.mappings.clear()

    def reset_links(self) -> None:
        with self._lock:
            for link in self.links.values():
                link.loss = link.delay_ms = link.jitter_ms = 0.0
                link.blackhole = False

    def status(self) -> dict:
        now = time.monotonic()
        with self._lock:
            result = self.info()
            for side in self.sides.values():
                result["sides"][side.name].update({
                    "refused": side.refused, "expired": side.expired,
                    "mappings": [{"private": f"{m.private[0]}:{m.private[1]}", "public": f"{m.public[0]}:{m.public[1]}",
                                  "sent_to": sorted(f"{a}:{p}" for a, p in m.sent_endpoints)[:32],
                                  "idle_s": round(now - m.last_out, 2)} for m in side.mappings.values()],
                })
            result["links"] = {f"{x}>{y}": dict(link.conditions(), **link.counters()) for (x, y), link in self.links.items()}
            result["queue"] = {"packets": len(self._queue), "bytes": self._queued_bytes}
            result["counters"] = dict(self.counters)
        return result

    # -- the thread ----------------------------------------------------------------------------------

    @staticmethod
    def _udp(address: str) -> socket.socket:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, RECEIVE_BUFFER)
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, RECEIVE_BUFFER)
        except OSError:
            pass
        sock.bind((address, 0))
        sock.setblocking(False)
        return sock

    def _run(self) -> None:
        try:
            while not self._stopping.is_set():
                with self._lock:
                    wait = 0.05
                    if self._queue:
                        wait = min(wait, max(0.0, self._queue[0][0] - time.monotonic()))
                events = self._selector.select(wait)
                with self._lock:
                    for key, _ in events:
                        kind, owner = key.data
                        if kind == "accept":
                            self._accept()
                        elif kind == "client":
                            self._client_readable(key.fileobj)
                        else:
                            self._receive(key.fileobj, owner)
                    now = time.monotonic()
                    self._flush(now)
                    while self._retired:
                        self._close_socket(self._retired.pop())
                    if now - self._last_sweep >= 0.5:
                        self._last_sweep = now
                        self._sweep(now)
        finally:
            with self._lock:
                self._close_all()

    def _close_all(self) -> None:
        socks = [self._stun_sock, self._control_sock] + list(self._clients) + self._retired
        self._retired = []
        for side in self.sides.values():
            socks += [m.sock for m in side.mappings.values()]
            for m in side.mappings.values():
                m.closed = True
            side.mappings.clear()
        for sock in socks:
            if sock is None:
                continue
            try:
                if self._selector is not None:
                    self._selector.unregister(sock)
            except (KeyError, ValueError):
                pass
            sock.close()
        self._clients.clear()
        self._queue.clear()
        self._queued_bytes = 0
        if self._selector is not None:
            self._selector.close()
            self._selector = None

    def _receive(self, sock: socket.socket, mapping: Mapping | None) -> None:
        for _ in range(BURST):
            try:
                data, source = sock.recvfrom(MAX_DATAGRAM)
            except (BlockingIOError, InterruptedError):
                return
            except ConnectionResetError:
                # Windows reports an ICMP "port unreachable" for an earlier send as an error on the
                # next receive; the datagram is lost either way.
                continue
            except OSError:
                return
            source = source[:2]
            if mapping is None:
                self._to_stun(data, source)
            elif not mapping.closed:
                self._to_mapping(data, source, mapping)

    def _sender(self, source: tuple[str, int]) -> Side | None:
        side = self._by_private.get(source[0])
        if side is None:
            self.counters["stray"] += 1
        return side

    def _outbound(self, side: Side, private: tuple[str, int], destination: tuple[str, int]) -> Mapping | None:
        """The side's mapping for private -> destination, created if needed (its NAT's mapping behaviour)."""
        if side.mapping == "endpoint":
            key = (private,)
        elif side.mapping == "address":
            key = (private, destination[0])
        else:
            key = (private, destination)
        mapping = side.mappings.get(key)
        if mapping is None:
            if len(side.mappings) >= self._max_mappings:
                side.refused += 1
                return None
            try:
                sock = self._udp(side.public_ip)
            except OSError:
                side.refused += 1
                return None
            mapping = Mapping(side, private, sock, sock.getsockname()[:2], time.monotonic())
            side.mappings[key] = mapping
            self._selector.register(sock, selectors.EVENT_READ, ("mapping", mapping))
        mapping.last_out = time.monotonic()
        mapping.remember(destination)
        return mapping

    def _to_stun(self, data: bytes, source: tuple[str, int]) -> None:
        side = self._sender(source)
        if side is None:
            return
        mapping = self._outbound(side, source, self.stun_address)
        if mapping is None:
            return
        if not is_binding_request(data):
            self.counters["stun_other"] += 1
            return
        self.counters["stun_requests"] += 1
        self._send(self._stun_sock, binding_success(data, mapping.public), source)

    def _to_mapping(self, data: bytes, source: tuple[str, int], target: Mapping) -> None:
        sender = self._sender(source)
        if sender is None:
            return
        if sender is target.side:
            self.counters["hairpin"] += 1
            return
        mapping = self._outbound(sender, source, target.public)
        if mapping is None:
            return
        link = self.links[(sender.name, target.side.name)]
        link.packets += 1
        link.bytes += len(data)
        if link.blackhole:
            link.blackholed += 1
            return
        if link.loss > 0.0 and self._random.random() < link.loss:
            link.lost += 1
            return
        now = time.monotonic()
        delay = link.delay_ms
        if link.jitter_ms > 0.0:
            delay += self._random.uniform(-link.jitter_ms, link.jitter_ms)
        due = max(now + max(0.0, delay) / 1000.0, link.last_due)
        if due <= now and not self._queue:
            self._deliver(mapping, target, data, link)
            return
        if len(self._queue) >= self._queue_packets or self._queued_bytes + len(data) > self._queue_bytes:
            link.queue_full += 1
            return
        link.last_due = due
        self._sequence += 1
        heapq.heappush(self._queue, (due, self._sequence, mapping, target, data, link))
        self._queued_bytes += len(data)

    def _flush(self, now: float) -> None:
        while self._queue and self._queue[0][0] <= now:
            _, _, mapping, target, data, link = heapq.heappop(self._queue)
            self._queued_bytes -= len(data)
            if link.blackhole:
                link.blackholed += 1
                continue
            self._deliver(mapping, target, data, link)

    def _deliver(self, source: Mapping, target: Mapping, data: bytes, link: Link) -> None:
        if source.closed or target.closed:
            link.filtered += 1
            return
        if not target.admits(source.public):
            link.filtered += 1
            return
        if self._send(source.sock, data, target.private):
            link.delivered += 1
            link.delivered_bytes += len(data)

    def _send(self, sock: socket.socket, data: bytes, destination: tuple[str, int]) -> bool:
        try:
            sock.sendto(data, destination)
            return True
        except OSError:
            self.counters["send_errors"] += 1
            return False

    def _sweep(self, now: float) -> None:
        if self.mapping_timeout <= 0:
            return
        for side in self.sides.values():
            for key, mapping in list(side.mappings.items()):
                if now - mapping.last_out > self.mapping_timeout:
                    del side.mappings[key]
                    mapping.closed = True
                    self._close_socket(mapping.sock)
                    side.expired += 1

    def _close_socket(self, sock: socket.socket) -> None:
        try:
            self._selector.unregister(sock)
        except (KeyError, ValueError):
            pass
        sock.close()

    # -- control channel ----------------------------------------------------------------------------

    def _accept(self) -> None:
        try:
            conn, _ = self._control_sock.accept()
        except OSError:
            return
        if len(self._clients) >= MAX_CONTROL_CLIENTS:
            self.counters["control_refused"] += 1
            conn.close()
            return
        conn.settimeout(2.0)
        self._clients[conn] = bytearray()
        self._selector.register(conn, selectors.EVENT_READ, ("client", None))

    def _drop_client(self, conn: socket.socket) -> None:
        self._clients.pop(conn, None)
        try:
            self._selector.unregister(conn)
        except (KeyError, ValueError):
            pass
        conn.close()

    def _client_readable(self, conn: socket.socket) -> None:
        try:
            chunk = conn.recv(65536)
        except OSError:
            chunk = b""
        if not chunk:
            self._drop_client(conn)
            return
        buffer = self._clients[conn]
        buffer += chunk
        while b"\n" in buffer:
            line, _, rest = bytes(buffer).partition(b"\n")
            buffer[:] = rest
            reply = self.handle(line)
            try:
                conn.sendall(json.dumps(reply).encode("utf-8") + b"\n")
            except OSError:
                self._drop_client(conn)
                return
        if len(buffer) > MAX_CONTROL_LINE:
            self._drop_client(conn)

    def handle(self, line: bytes | str | dict) -> dict:
        """One control request (a JSON line or an object) -> its reply."""
        self.counters["control_requests"] += 1
        try:
            request = line if isinstance(line, dict) else json.loads(line)
            if not isinstance(request, dict):
                raise NatLabError("a request is a JSON object")
            op = request.get("op")
            if op == "info":
                return dict(self.info(), ok=True)
            if op == "status":
                return dict(self.status(), ok=True)
            if op == "link":
                unknown = set(request) - {"op", "from", "to", "loss", "delay_ms", "jitter_ms", "blackhole", "both"}
                if unknown:
                    raise NatLabError(f"unknown fields {sorted(unknown)}")
                changed = self.set_link(str(request.get("from", "")), str(request.get("to", "")),
                                        loss=request.get("loss"), delay_ms=request.get("delay_ms"),
                                        jitter_ms=request.get("jitter_ms"), blackhole=request.get("blackhole"),
                                        both=bool(request.get("both", False)))
                return {"ok": True, "changed": changed}
            if op == "nat":
                self.set_nat(str(request.get("side", "")), str(request.get("type", "")))
                return {"ok": True}
            if op == "reset":
                self.reset_links()
                return {"ok": True}
            if op == "stop":
                self._stopping.set()
                return {"ok": True}
            raise NatLabError(f"unknown op {op!r}: info, status, link, nat, reset, stop")
        except (ValueError, TypeError, NatLabError) as error:
            return {"ok": False, "error": str(error)}


class Control:
    """A client of the control channel."""

    def __init__(self, address: tuple[str, int] | str, timeout: float = 5.0):
        if isinstance(address, str):
            host, _, port = address.rpartition(":")
            address = (host, int(port))
        self._sock = socket.create_connection(address, timeout=timeout)
        self._buffer = b""

    def call(self, op: str, **fields) -> dict:
        self._sock.sendall(json.dumps(dict(fields, op=op)).encode("utf-8") + b"\n")
        while b"\n" not in self._buffer:
            chunk = self._sock.recv(65536)
            if not chunk:
                raise NatLabError("the emulator closed the control channel")
            self._buffer += chunk
        line, _, self._buffer = self._buffer.partition(b"\n")
        reply = json.loads(line)
        if not reply.get("ok"):
            raise NatLabError(reply.get("error", "refused"))
        return reply

    def close(self) -> None:
        self._sock.close()

    def __enter__(self) -> "Control":
        return self

    def __exit__(self, *exc) -> None:
        self.close()


# ---- command line ------------------------------------------------------------------------------------

def _address(text: str) -> tuple[str, int]:
    host, _, port = text.rpartition(":")
    if not host or not port.isdigit():
        raise argparse.ArgumentTypeError("host:port")
    return host, int(port)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="k2c natlab", description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="action", required=True)
    serve = sub.add_parser("serve", help="run an emulator until 'stop', Ctrl-C, --lifetime or (with --watch-stdin) EOF")
    serve.add_argument("--side", action="append", required=True, metavar="NAME=TYPE",
                       help=f"a side and its NAT ({', '.join(TYPES)}, or mapping/filtering); repeatable")
    serve.add_argument("--block", type=int, default=0, help="address block 0-255 (127.10.<block>.x and so on)")
    serve.add_argument("--control", type=_address, default=("127.0.0.1", 0), help="control address (default 127.0.0.1:0)")
    serve.add_argument("--seed", type=int, help="seed for loss and jitter")
    serve.add_argument("--mapping-timeout", type=float, default=0.0, help="expire mappings idle this long (s; 0: never)")
    serve.add_argument("--lifetime", type=float, default=3600.0, help="stop after this many seconds (default 3600)")
    serve.add_argument("--watch-stdin", action="store_true", help="stop when standard input ends (for a parent process)")
    call = sub.add_parser("call", help="send one control request and print the reply")
    call.add_argument("control", type=_address)
    call.add_argument("request", help='a JSON object, e.g. \'{"op": "status"}\'')
    sub.add_parser("types", help="list the NAT types")
    args = parser.parse_args(argv)

    if args.action == "types":
        for name, (mapping, filtering) in TYPES.items():
            print(f"{name:20s} mapping {mapping:8s} filtering {filtering}")
        return 0
    if args.action == "call":
        try:
            request = json.loads(args.request)
            with Control(args.control) as control:
                print(json.dumps(control.call(request.pop("op"), **request), indent=2))
        except (NatLabError, OSError, ValueError, KeyError) as error:
            print(f"error: {error}", file=sys.stderr)
            return 1
        return 0
    sides = {}
    for item in args.side:
        name, _, nat = item.partition("=")
        sides[name] = nat
    try:
        lab = NatLab(sides, block=args.block, control=args.control, seed=args.seed,
                     mapping_timeout=args.mapping_timeout).start()
    except NatLabError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    print(json.dumps(dict(lab.info(), ready=True)), flush=True)
    if args.watch_stdin:
        def watch() -> None:
            for _ in sys.stdin:
                pass
            lab._stopping.set()
        threading.Thread(target=watch, daemon=True).start()
    deadline = time.monotonic() + args.lifetime
    try:
        while lab.running and time.monotonic() < deadline:
            time.sleep(0.2)
    except KeyboardInterrupt:
        pass
    finally:
        lab.stop()
    print(json.dumps({"stopped": True, "counters": lab.counters}), flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
