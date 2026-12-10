<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# K2C Port relay protocol, version 1

This document specifies the wire protocol between game clients and the K2C Port
relay. It is meant to be enough to write a client (for example in C# with
`System.Net.WebSockets.ClientWebSocket`) without reading the server code.

## 1. Model

- A **room** has one **host** and up to two **clients** (three peers in total,
  or two when the host asks for `max_peers: 2`).
- Every peer holds **one WebSocket** to the relay. Nobody connects to anybody
  else directly.
- Topology is a **star**: a client can send only to the host; the host can
  send to any client. Clients never see each other's traffic.
- Peer ids are small integers. The host is always **0**. Clients get
  **1, 2, 3, ...** in join order. An id is **never reused** within one room,
  so after client 1 leaves, the next joiner gets the next unused id (at most
  255 joins per room over its lifetime).
- The relay does not interpret game data. It only routes binary frames.

## 2. Transport

| Item | Value |
| --- | --- |
| Endpoint | `GET /v1/ws`, upgraded to WebSocket (RFC 6455) |
| URL in production | `wss://<relay-host>/v1/ws` (TLS terminated by the reverse proxy) |
| URL locally | `ws://127.0.0.1:8080/v1/ws` |
| Subprotocol | none |
| Compression | none (permessage-deflate is not negotiated) |
| Control messages | **text** frames containing one JSON object (UTF-8) |
| Game data | **binary** frames |
| `Origin` header | Do not send one (non-browser clients). Browsers must be same-host or allowed by the operator. |

Other HTTP endpoints: `GET /healthz` (JSON health, section 11), `GET /` (one
plain-text identification line), `GET /metrics` (Prometheus text, if enabled).
With a web root (`K2C_RELAY_WEB_ROOT`, `docs/services/relay.md`) every other
path, `/` included, is a file of that folder, for example `/release.json`.

The relay asks for no account, also on a server with the optional accounts for
cloud saves (docs/services/accounts.md). An `Authorization` header on the upgrade
is ignored (neither needed nor refused, never logged). A closed server asks for its key in
the handshake instead (section 3.4).

### 2.1 Refusals before the upgrade

The relay may refuse the HTTP upgrade request itself. The client then sees an
HTTP response instead of `101 Switching Protocols`:

| HTTP status | Meaning | Client action |
| --- | --- | --- |
| 429 Too Many Requests (`Retry-After: 5`) | Too many connections from this IP (rate or concurrency) | Wait at least `Retry-After` seconds |
| 503 Service Unavailable | Relay at its connection limit, or shutting down | Retry later with backoff |
| 403 Forbidden | `Origin` header present and not allowed | Do not send `Origin` |

The relay never answers 401. A client that gets one (from an older relay or
from something in front of it) should show it as "the server refused the
connection".

## 3. Handshake

The **first frame** from the client must be a JSON text frame and must
arrive within **10 seconds** of the upgrade. Otherwise the relay sends
`error`/`bad_request` and closes (section 7).

All JSON objects may contain extra fields; unknown fields are ignored.

### 3.1 Host a room

```json
{"op":"host","proto":1,"app":"k2c","net":"1.2.0-a","max_peers":3}
```

| Field | Type | Rules |
| --- | --- | --- |
| `op` | string | `"host"` |
| `proto` | integer | required; must be `1` |
| `app` | string | required; 1-32 printable ASCII characters (0x20-0x7E). Identifies the application. |
| `net` | string | required; 1-32 printable ASCII characters. The game's network-compatibility tag; joiners must present the same value. |
| `max_peers` | integer | optional, default `3`; `2` or `3`, host included |
| `patch` | string | optional; the client's patch version, 1-32 printable ASCII characters without space (0x21-0x7E). Anything else counts as absent, never as an error. A client that sends it understands the frames of section 3.3 (`host_net`, `host_patch`) and 6.6 (`join_refused`). |
| `key` | string | optional; the server's key on a closed server (section 3.4). An open server ignores it, whatever its type. |

Success reply:

```json
{"op":"hosted","code":"K7MP3Q","peer":0,"max_peers":3}
```

`code` is the join code to show to the player (section 5).

Optional in `hosted` and `joined`: `"ice":{"stun":["stun:stun.example.org:3478"]}`, the STUN
servers of this deployment (`K2C_RELAY_STUN`, at most two, each `stun:` with a host name or IPv4
address and an optional port). Clients use them to find their public address for a direct
connection between players (the game's direct path; the relay is not involved in it and does not
read the frames that negotiate it). Absent when the operator configured none; clients then offer
only their local addresses. Clients that do not know the member ignore it (unknown fields).

### 3.2 Join a room

```json
{"op":"join","proto":1,"app":"k2c","net":"1.2.0-a","code":"k7mp-3q"}
```

`app` and `net` follow the same rules as for `host` and must be **byte-for-byte
equal** to the host's values. `code` is required and is normalised (section 5).
`patch` and `key` are optional, as for `host`.

Success reply to the joiner:

```json
{"op":"joined","peer":2,"host":0,"peers":[0,1,2]}
```

- `peer`: the joiner's own id.
- `host`: always `0`.
- `peers`: ids of everyone currently in the room, **including the host and
  the joiner**, ascending.

At the same time the host receives:

```json
{"op":"peer_joined","peer":2}
```

Other clients are not notified. Ordering guarantee: the joiner receives
`joined` before any binary frame from the host, and the host receives
`peer_joined` before any binary frame from the new client.

### 3.3 Handshake errors

On failure the relay sends one error object and then closes the connection
with close code **4000**, whose reason string equals the error code:

```json
{"op":"error","code":"room_not_found","message":"no room with that code"}
```

`message` is human-readable English for logs; do not parse it.

| `code` | When |
| --- | --- |
| `bad_request` | First frame not text, malformed JSON, unknown `op`, missing/invalid field, `max_peers` not 2-3, handshake timeout |
| `unsupported_proto` | `proto` present but not `1` |
| `key_required` | Closed server only: `key` missing, not a string, or wrong (section 3.4); host and join alike |
| `room_not_found` | No live room with that code, or the code is malformed |
| `room_full` | The room has `max_peers` members, or the host locked it (section 6.3) |
| `app_mismatch` | `app` differs from the host's |
| `net_mismatch` | `net` differs from the host's (incompatible game versions); see below for the extra members |
| `rate_limited` | Too many **failed** joins (or wrong keys) from this address, or globally (section 8); for `host` also: the address already hosts its share of live rooms, or created too many rooms recently |
| `server_full` | The relay has reached its room limit (host only) |
| `payload_too_large` | A frame exceeded the size limit (section 4.3); closed with **1009** instead of 4000 |
| `kicked` | Not a handshake error: the host removed this member (section 6.4) |

The joiner's checks are made in this order: protocol and field validation,
the key (closed servers: failure budget, then the key), failure budget, room
lookup, `app`, `net`, lock/capacity. The host's: field validation, the key,
`max_peers`, room limits, live rooms of the address, room-creation rate.

**`net_mismatch` with details.** When the joiner sent `patch`, the error
carries the host's values:

```json
{"op":"error","code":"net_mismatch","message":"the host runs an incompatible game version",
 "host_net":"2.5.0/p3/m1","host_patch":"0.1.0"}
```

`host_net` is always there in that case; `host_patch` only when the host sent
`patch`. A joiner that sent no `patch` gets the error exactly as before. No
other refusal carries the host's values. The host is told too (section 6.6).

### 3.4 Closed servers: the key

An operator may close a server with one shared key (`K2C_RELAY_KEY`): 16-128
printable ASCII characters without space, `@`, `/`, `:`, `?`, `#`, `%` and
backslash, so that it survives as the user part of an address. Players write
the server address as `KEY@host` (or `wss://KEY@host/...`); the client takes
the user part out, connects to the address **without** it (it is never sent as
HTTP credentials) and puts it into the handshake's `key`.

- A `host` or `join` whose `key` is missing or wrong gets `key_required`
  (close 4000), the same answer for both cases.
- Each such refusal counts as a failed join of the address (section 8). While
  the address's failure budget is empty, a handshake is answered
  `rate_limited` before the key is looked at, for hosts too.
- `GET /healthz` says `"open":false` (section 11).
- The key is compared by its SHA-256 digest in constant time and is never
  logged.

## 4. Game data (binary frames)

### 4.1 Framing

Every binary frame starts with a **one-byte peer id**, followed by the
opaque payload:

```
client -> relay:   [dst: u8][payload ...]
relay  -> client:  [src: u8][payload ...]
```

- On the way in, the first byte is the **destination** peer id.
- On the way out, the relay replaces it with the **source** peer id.
- The payload may be empty (a frame of exactly one byte).
- One WebSocket message = one datagram. The relay never merges, splits or
  modifies payloads.

### 4.2 Routing rules

| Sender | Allowed destinations | Otherwise |
| --- | --- | --- |
| Host (0) | any current client id | dropped silently |
| Client | `0` only | dropped silently |

Frames to an id that is not (or no longer) in the room, to oneself, or from
a client to another client are **dropped silently**. A zero-length binary
frame (no id byte) is also dropped.

**Ordering:** frames from one sender to one receiver are delivered in the
order sent. There is no ordering between different senders.
**Reliability:** delivery is reliable while both connections stay open
(WebSocket over TCP). Frames still queued when a receiver disconnects are
lost.

### 4.3 Size limit

The maximum **payload** is **65536 bytes** by default (operator-configurable
as `K2C_RELAY_MAX_PAYLOAD`), i.e. a frame of at most 65537 bytes including
the id byte. Text frames are limited to **4096 bytes**.

A larger frame is a protocol violation: the relay sends

```json
{"op":"error","code":"payload_too_large","message":"..."}
```

and closes with code **1009** (message too big), reason `payload_too_large`.

## 5. Join codes

- 6 characters from the 26-symbol alphabet
  `23456789ACDEFHJKMNPQRTVWXY`. No two of them look alike: `0 O 1 I L` are not
  used at all, of `8/B`, `5/S`, `2/Z` and `6/G` only the digit is, and `U` is
  left out (`V/U`, accidental words). 26^6 = 308,915,776 codes.
- Generated from a cryptographic RNG; unique among live rooms. A code is freed
  when its room closes and may later be reused for a different room.
- Input is normalised by the relay: ASCII letters are upper-cased, spaces,
  tabs and `-` are removed, and the letters `B S Z G` are read as `8 5 2 6`,
  so a code that was misread still joins. `k7m-p3q`, `K7M P3Q` and `K7MP3Q`
  are equal, and so are `K8M-52Q` and `KBM-SZQ`.
  Clients may display codes as `K7M-P3Q` for readability.
- A client accepts every code this relay makes; one that sends `B S Z G` as
  typed is read correctly.
- A malformed code (wrong length or a character outside the alphabet) yields
  `room_not_found` and counts as a failed join.

## 6. Control messages after the handshake

### 6.1 Application ping

Either side may send:

```json
{"op":"ping","t":12345.5}
```

The relay replies to the sender only:

```json
{"op":"pong","t":12345.5}
```

`t` is optional; if present it must be a JSON number and is echoed back
verbatim (same textual representation). Use it to measure round-trip time.
Application pings count as room activity (section 6.5). A non-numeric `t`
is a `bad_request` (error + close 4000).

### 6.2 Membership events (host only)

```json
{"op":"peer_joined","peer":2}
{"op":"peer_left","peer":2}
```

`peer_left` is sent when a client's connection ends for any reason (normal
close, error, timeout). Frames the client sent before leaving are delivered
to the host before `peer_left`.

### 6.3 Lock (host only)

```json
{"op":"lock","locked":true}
```

Reply: `{"op":"locked","locked":true}`. While locked, joins fail with
`room_full`. `{"op":"lock","locked":false}` re-opens the room. A `lock`
from a client, or without a boolean `locked`, is a `bad_request`.

### 6.4 Kick (host only)

```json
{"op":"kick","peer":2}
```

The host removes client `peer` from the room. The relay at once

1. takes it out of the room: its place is free for the next join, and
   frames it still sends are dropped;
2. sends it `{"op":"error","code":"kicked","message":"removed by the host"}`
   and closes it with **4000**, reason `kicked`;
3. sends the host `{"op":"kicked","peer":2}` followed by
   `{"op":"peer_left","peer":2}`.

Frames the host sent to that member before the `kick` are delivered before
the error. A `peer` that is not (or no longer) a member is ignored without a
reply, since the host may not have seen its `peer_left` yet. A `kick` from a
client, or with `peer` missing, not a number or outside 1-255, is a
`bad_request`.

Compatibility: relays before this addition ignore `kick` (section 6.7), so a
host sees neither `kicked` nor `peer_left` and the member stays. Hosts should
treat `kicked` as the only confirmation and must not depend on it.

### 6.5 Room closure

When the room ends, every remaining member receives

```json
{"op":"room_closed","reason":"host_left"}
```

followed by a close frame:

| `reason` | Cause | Close code |
| --- | --- | --- |
| `host_left` | The host's connection ended | 4001, reason `host_left` |
| `idle_timeout` | No frame (binary or JSON, from any member) for the idle TTL, default **10 minutes** | 4001, reason `idle_timeout` (the host receives it too) |
| `max_age` | The room reached the relay's greatest room age, default **24 hours**, whatever its activity | 4001, reason `max_age` (every member) |
| `shutdown` | The relay is shutting down | 1001, reason `shutdown` |

WebSocket-level pings/pongs do **not** count as activity. A host waiting in a
lobby should send an application `ping` at least every few minutes.

Clients that do not know a `reason` should show a generic "the game was
closed by the server". Suggested text for `max_age`: "The server ends games
after 24 hours. Host again to keep playing."

### 6.6 A refused join, told to the host

When a join is refused with `net_mismatch` and the host sent `patch` in its
own handshake, the host receives

```json
{"op":"join_refused","code":"net_mismatch","net":"2.5.1/p3/m1","patch":"0.2.0"}
```

`net` is the joiner's tag; `patch` is the joiner's and absent when the joiner
sent none. `code` is always `net_mismatch` for now; treat other values as
"somebody could not join" without detail. At most one `join_refused` per room
every **10 seconds**; further refusals in that time are not told. A host that
did not send `patch` never receives this op. Nothing is told for other
refusals (`app_mismatch`, `room_full`, wrong codes, rate limits).

### 6.7 Other messages

- Unknown `op` values after the handshake are **ignored** (forward
  compatibility).
- `host` or `join` after the handshake is a `bad_request`.
- Malformed JSON is a `bad_request`.
- Any `error` from the relay is followed by a close.

## 7. Close codes

| Code | Reason string | Meaning | Preceded by |
| --- | --- | --- | --- |
| 1000 | any | Normal close (initiated by the client) | - |
| 1001 | `shutdown` | Relay shutting down (also sent to connections still in the handshake) | `room_closed` if in a room |
| 1006 | - | Abnormal: no close frame. The relay drops a peer without a close frame when it is a **slow consumer** (section 9) or does not answer WebSocket **pings** | nothing |
| 1009 | `payload_too_large` | Frame exceeded the size limit | `error` |
| 4000 | the error code | Protocol / handshake error | `error` |
| 4001 | `host_left`, `idle_timeout` or `max_age` | Room closed | `room_closed` |

After a relay-initiated close the client should answer the close frame (most
WebSocket libraries do this automatically). The relay waits up to 5 s for the
answer before dropping the TCP connection.

## 8. Limits and rate limiting (defaults; operator-configurable)

| Limit | Default |
| --- | --- |
| First frame deadline | 10 s |
| Max payload per binary frame | 65536 bytes |
| Max text frame | 4096 bytes |
| Room size | 2-3 peers including host |
| Joins per room lifetime | 255 |
| Concurrent connections per address | 16 |
| New connections per address | burst 20, then 60/minute (HTTP 429 beyond) |
| **Failed** joins (and wrong keys) per address | burst 10, then 10/minute (`rate_limited`) |
| **Failed** joins (and wrong keys), all IPs | burst 100, then 10/second (`rate_limited`) |
| Live rooms | 1000 (`server_full`) |
| Live rooms hosted per address | 8 (`rate_limited`) |
| Rooms created per address | burst 10, then 30/hour (`rate_limited`) |
| Room idle TTL | 10 min |
| Room age | 24 h (`room_closed` `max_age`) |
| Inbound bytes per connection | burst 16 MiB, then 1 MiB/s (read more slowly, section 9) |
| Inbound bytes per address | burst 32 MiB, then 2 MiB/s (read more slowly, section 9) |
| Bytes waiting in all send queues of the relay | 256 MiB (slow receivers dropped, section 9) |

An "address" is the client's IPv4 address, or its IPv6 /64 (configurable).

Only failed joins consume join budget; successful joins never do. While an
address's budget is empty every join from it is refused with `rate_limited`,
even with a correct code. While the global budget is empty, joins are refused
only from addresses that failed a join themselves in the last few seconds; an
address without recent failures is let through to the room lookup. Clients
should show the message and let the player retry after a minute.

## 9. Liveness and flow control

- The relay sends a **WebSocket ping** every **20 s** and drops the peer
  (no close frame, 1006) if the pong does not arrive within **15 s**. Every
  standard WebSocket client answers pings automatically, but only while the
  application is reading from the socket; keep a receive loop running at all
  times.
- The relay has **no backpressure**. Each receiver has a send queue of
  **1024 frames or 1 MiB** (whichever is reached first). If a receiver does
  not keep up and its queue overflows, or one write to it takes longer than
  **10 s**, the receiver is dropped (1006). Senders are never blocked.
  Senders should therefore pace their traffic to what the slowest receiver
  can consume. When all queues of the relay together hold more than
  **256 MiB**, a receiver that already has frames waiting is dropped the same
  way; one whose queue is empty still gets its frame.
- **Byte rates.** A connection that sends faster than its byte rate (section
  8) is not cut and loses nothing: the relay reads it more slowly, and TCP
  slows the sender. One wait lasts at most the time one full frame takes at
  the rate (about 62 ms per connection at the defaults; about 0.5 s when all
  16 connections an address may hold flood at once) and never more than a
  quarter of the pong timeout. Pongs travel behind the frames a connection
  sent, so a late pong does not end a connection whose frames keep arriving.
- Clients that want a keep-alive visible to the application (or need to keep
  a room from idling out) use the JSON `ping`.

## 10. Recommended client behaviour

1. Open the WebSocket, send `host` or `join` immediately, wait for
   `hosted`/`joined` or `error` (timeout of ~15 s on the client side).
2. Run one receive loop for the connection's lifetime. Dispatch text frames
   by `op`; dispatch binary frames by their first byte (source id).
3. Send binary frames as `[dst][payload]`. Clients always use `dst = 0`.
4. Treat `room_closed`, any `error`, and any close as the end of the
   session. Reconnecting means hosting or joining again (a new join gets a
   new peer id).
5. Never send an `Origin` header; send at most one frame at a time per
   connection (as required by most WebSocket APIs, including .NET's).

### 10.1 Example session

```
host  -> relay  {"op":"host","proto":1,"app":"k2c","net":"v7"}
relay -> host   {"op":"hosted","code":"K7MP3Q","peer":0,"max_peers":3}
c1    -> relay  {"op":"join","proto":1,"app":"k2c","net":"v7","code":"k7m-p3q"}
relay -> c1     {"op":"joined","peer":1,"host":0,"peers":[0,1]}
relay -> host   {"op":"peer_joined","peer":1}
c1    -> relay  binary 00 AA BB          (to host)
relay -> host   binary 01 AA BB          (from peer 1)
host  -> relay  binary 01 CC             (to peer 1)
relay -> c1     binary 00 CC             (from host)
host closes
relay -> c1     {"op":"room_closed","reason":"host_left"}
relay -> c1     close 4001 "host_left"
```

## 11. Health endpoint

`GET /healthz` returns `200` and

```json
{"status":"ok","service":"k2c-relay","version":"1.0.0","protocol":1,"open":true,
 "uptime_s":3600,"rooms":4,"peers":10}
```

- `service` is always `k2c-relay`: how a patcher tells a K2C Port relay from any
  other address that answers 200.
- `protocol` is this protocol's version (the handshake's `proto`), not the
  game's.
- `open` is `false` when the server needs a key (section 3.4).
- `rooms` counts live rooms, `peers` counts hosts and clients in them.

Always `Cache-Control: no-store` and `Access-Control-Allow-Origin: *`. During
shutdown it returns `503` with `"status":"shutting_down"`.
