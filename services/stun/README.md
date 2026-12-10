<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# STUN server

A STUN server tells a program which address and port its datagrams arrive from. WebRTC needs that
to connect two devices directly when both are behind a router: each asks, learns how it looks from
outside, and tells the other.

This one (`stund`, one Go file set, no dependencies) answers STUN Binding Requests over UDP and does
nothing else:

- It relays no data. It is not a TURN server; when two devices cannot reach each other directly,
  the application needs its own fallback (for this project: the relay in `services/relay/`).
- It has no accounts, no configuration per application and no state between requests. It cannot
  tell which application asked. Any number of applications can use the same one: each lists
  `stun:<host>:3478` among its ICE servers.
- A client asks once or twice when it sets a connection up, so it does not matter how far away the
  server is, and one small instance is enough for thousands of players.

## Run

```
docker compose up -d --build
docker compose exec stun /stund -check
```

The second command prints `127.0.0.1:3478 answers; this machine is seen as 127.0.0.1:<port>`.
From another machine: `go run . -check <host>:3478` in this folder prints the address your network
shows to the outside.

| Variable | Default | Meaning |
|---|---|---|
| `STUN_LISTEN` | `:3478` | UDP address to listen on |
| `STUN_PER_SOURCE` | `5` | answers a second to one source, sustained |
| `STUN_BURST` | `30` | answers to one source at once |
| `STUN_TOTAL` | `2000` | answers a second to all sources together |
| `STUN_STATS_MINUTES` | `60` | minutes between a line of counts in the log (0: none) |

One source is an IPv4 address or an IPv6 /64.

## Why its port is published, and what keeps that safe

Everything else in this project sits behind a reverse proxy. STUN cannot: it is UDP, and its whole
job is to see the client's own address, which a proxy would replace. So UDP 3478 is open to the
internet, and these are the measures for that:

| Risk | Measure |
|---|---|
| A bug in the server is reachable by anyone | The server is about 150 lines that parse a fixed 20-byte header and never read attributes; it is fuzzed in its tests. The container is a scratch image with only the binary, runs as a non-root user with a read-only file system, no capabilities, no new privileges, 64 MB of memory, and is attached to no other service's network. It holds no secrets and no data. |
| Reflection: a request with a forged sender makes the server send its answer to a victim | The answer is 32 bytes (IPv4) or 44 (IPv6) for a request of at least 20, so there is almost nothing to gain. One source gets at most 30 answers at once and 5 a second after that; all sources together 2000 a second (64 kB/s at most). Requests "from" a port below 1024 are not answered, so the answer cannot be aimed at a DNS or NTP service. |
| Two STUN servers made to answer each other for ever | Only requests are answered, never responses, errors or indications. |
| A flood fills the memory | The limiter remembers at most 100,000 sources (about 15 MB) and forgets a source when its allowance is full again. |
| Tracking | No address is ever logged. The log has a line at start and a line of counts an hour. |

What it does not do: IPv6 (see the comment in `compose.yaml`; a device with only IPv6 has no NAT to
look through and offers its own address), STUN over TCP or TLS, and the long-term credentials that
only TURN needs.

## Tests

`go test ./...` here, and the image is only built when `go vet` and `go test -race` pass.
The tests check the answer byte for byte against the layout in RFC 8489, what is not answered, the
limits (with a real flood over the loopback interface), and fuzz the parser.
