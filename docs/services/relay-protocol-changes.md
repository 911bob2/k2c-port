# Relay wire changes for the public release

What changes on the wire between the game and the relay when the relay becomes the public,
account-free server (D34). Written before the code, for
whoever works on the client side (`port/mod/K2C.Mod/Net/`); the client side writes what it needs
into `docs/port/relay-client-needs.md`. `services/relay/PROTOCOL.md` is the full protocol; this
page is only the difference, and it is kept current while the relay work is going on.

Status: **implemented as written below** unless a line says otherwise (see "State" at the end).

The protocol version stays **1**. Everything here is additive: a client that sends none of the new
fields gets exactly the frames it got before, with one exception that cannot be avoided (the new
`room_closed` reason `max_age`).

## 1. Nothing is authenticated any more

- The relay has no accounts. An `Authorization` header on the WebSocket upgrade is ignored: it is
  neither needed nor refused, and it is never logged. The upgrade can no longer answer 401 or 403,
  and the error code `unauthorized` is gone.
- The client should stop sending the header (the relay does not care either way).

## 2. Two new optional handshake fields

Both `{"op":"host",…}` and `{"op":"join",…}` may carry:

| Field | Type | Meaning |
|---|---|---|
| `patch` | string, 1 to 32 printable ASCII characters without space (0x21 to 0x7e) | the client's patch version, e.g. `"0.1.0"`. Only passed on to the other side when a join is refused for `net_mismatch` (section 4). A `patch` that is not a string of that shape is treated as absent; it is never an error. |
| `key` | string | the server's shared key, when the server is closed (section 3). An open server ignores it (whatever its type), so a client may always send the key the player typed. On a closed server a `key` that is not a string counts as missing. |

Sending `patch` also tells the relay that the client understands the frames of section 4. A client
that does not send it never receives them.

Example:

```json
{"op":"host","proto":1,"app":"k2c","net":"2.5.0/p3/m1","max_peers":3,"patch":"0.1.0"}
{"op":"join","proto":1,"app":"k2c","net":"2.5.0/p3/m1","code":"ABCDEF","patch":"0.1.0","key":"…"}
```

## 3. Closed servers: the shared key

A self-hoster may set one key (`K2C_RELAY_KEY` or `K2C_RELAY_KEY_FILE`): 16 to 128 printable ASCII
characters without space, `@`, `/`, `:`, `?`, `#`, `%` and `\` (it has to survive as the user part
of an address). The public server sets none.

- With a key set, a `host` or `join` whose `key` is missing or wrong is answered with

  ```json
  {"op":"error","code":"key_required","message":"this server needs a key"}
  ```

  and close code 4000 (reason `key_required`). The same answer for "missing" and "wrong".
- Each such refusal counts as a failed join for the address (the same budget as wrong join codes:
  10 in a burst, then 10 a minute). While the address's budget is empty the answer is the existing
  `rate_limited`, for hosts too, before the key is looked at.
- The check comes after `proto`, `app` and `net` are validated and before anything else.
- **How the player gives the key:** in the server address, as `KEY@host` (also
  `wss://KEY@host/…`). The client takes the user part out of the address, connects to the address
  **without** it (so it is never sent as HTTP credentials) and puts it into the handshake's `key`.
- `GET /healthz` says whether a key is needed (`"open":false`), see section 6.

## 4. `net_mismatch` says who is behind

Only for clients that sent `patch` (section 2).

**To the joiner.** When the join is refused because the room's `net` differs, and the joiner sent
`patch`, the error carries the host's values:

```json
{"op":"error","code":"net_mismatch","message":"the host runs an incompatible game version",
 "host_net":"2.5.0/p3/m1","host_patch":"0.1.0"}
```

`host_net` is always there in that case; `host_patch` only when the host sent `patch`. A joiner
that did not send `patch` gets the error exactly as before, without the two fields.

**To the host.** When the host sent `patch`, it is told that somebody could not join:

```json
{"op":"join_refused","code":"net_mismatch","net":"2.5.1/p3/m1","patch":"0.2.0"}
```

`net` is the joiner's tag; `patch` is the joiner's and is absent when the joiner sent none. `code`
is always `net_mismatch` for now; treat other values as "somebody could not join" without detail.
The host receives at most one `join_refused` every 10 seconds per room (further ones in that time
are not sent; 10 s is what `docs/port/relay-client-needs.md` asked for), and each refused join costs the joiner one failed-join token as before. A host that
did not send `patch` never receives this op.

Nothing else about joining changes: `app_mismatch`, `room_full`, `room_not_found` are as before and
the host hears nothing about them.

## 5. Rooms end after 24 hours

A room is closed when it is older than `K2C_RELAY_ROOM_MAX_AGE` (24 h on the public server; 0
switches it off), whatever its activity:

```json
{"op":"room_closed","reason":"max_age"}
```

followed by close code 4001 with reason `max_age`, the same shape as `idle_timeout`. Every member
gets it, old clients included: a client that does not know the reason should show its generic
"the game was closed by the server" line. Suggested text: "The server ends games after 24 hours.
Host again to keep playing."

## 6. `GET /healthz`

Three new members; the old ones stay. Always public, `Cache-Control: no-store`,
`Access-Control-Allow-Origin: *`.

```json
{"status":"ok","service":"k2c-relay","version":"1.0.0","protocol":1,"open":true,
 "uptime_s":3600,"rooms":4,"peers":10}
```

- `service` is always `k2c-relay`: how a patcher tells a K2C Port server from any other address that
  answers 200.
- `protocol` is the relay protocol version (1), not the game's.
- `open` is `false` when the server needs a key.
- While shutting down: HTTP 503 with `"status":"shutting_down"`, as before.

## 7. Limits a client can run into

No new frames; existing answers, new causes.

| What | Answer | Default |
|---|---|---|
| Too many rooms created from one address in a short time | `host` → `{"op":"error","code":"rate_limited"}`, close 4000 (the existing code; before, only "8 live rooms per address" produced it) | 10 in a burst, then 30 an hour |
| A connection sends faster than the byte rate | nothing is dropped and nothing is sent: the relay reads that connection more slowly (TCP slows the sender). One wait lasts at most one full frame at the rate: about 62 ms per connection, at most 0.5 s when all 16 connections of one address flood at once, never more than a quarter of the pong timeout. A pong that arrives late behind the connection's own frames does not end it. | 1 MiB/s after a 16 MiB burst per connection; 2 MiB/s after 32 MiB per address |
| The whole server holds too many undelivered bytes | the receiver that is not reading is disconnected, as a slow receiver always was (no frame, the connection just ends) | 256 MiB |

## 8. What did not change

`hosted`, `joined`, `peer_joined`, `peer_left`, `kicked`, `locked`, `pong`, the binary frame
layout, `lock`, `kick`, `ping`, the 6-character join code, `max_peers` 2 or 3, the idle timeout,
the STUN list in `ice`, close codes 4000, 4001, 1001, 1009.

## 9. Test tool

`relayctl` loses `-token` and gains `-key KEY` and `-patch VERSION`, which fill the two handshake
fields; a server address given as `KEY@host` works too.

## State

- 2026-12-08, first version, written before the relay code.
- 2026-12-08, later that night: **implemented and tested** in `services/relay` (Go tests
  `key_test.go`, `netmismatch_test.go`, `maxage_test.go`, `hostrate_test.go`, `shaping_test.go`,
  `queuecap_test.go`, `health_test.go`, `removed_test.go`). Changes from the first version: the
  `join_refused` interval is 10 s (was 5 s), as the client side asked; `patch` excludes the space
  (0x21-0x7e), as the client sends it; a `key` of another JSON type is "no key", never
  `bad_request`; the shaping bound in section 7 is stated as built. `services/relay/PROTOCOL.md`
  now holds all of it (3.1, 3.3, 3.4, 6.5, 6.6, 8, 9, 11).
