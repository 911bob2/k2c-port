# What the game needs from the relay

Written so that the game and the relay could change at the same time (2026-12-08). It lists every wire detail the mod relies on after the account link is gone. The
relay's own record of its changes is `docs/services/relay-protocol-changes.md`; where the two
disagree, that file and `services/relay/PROTOCOL.md` win and this one is corrected.

Everything here is optional on the wire: a new game still plays through an old relay, and an old
game through a new relay. The table at the end says what each pairing shows.

## 1. Handshake: two new optional fields

```json
{"op":"host","proto":1,"app":"k2c","net":"2.5.0/p3/m1","max_peers":3,"patch":"0.1.0","key":"..."}
{"op":"join","proto":1,"app":"k2c","net":"2.5.0/p3/m1","code":"K7MP3Q","patch":"0.1.0","key":"..."}
```

| Field | Sent | Form | Relay does |
|---|---|---|---|
| `patch` | always by a new game | 1 to 32 characters, printable ASCII (0x21 to 0x7E), for example `0.1.0` or `0.1.1-dev`. The game drops other characters before sending and sends `unknown` when nothing is left | keeps the host's value with the room; never refuses on it. A value that is missing, empty or malformed counts as absent, not as an error |
| `key` | only when the player's server address has a user part (`KEY@host`, `wss://KEY@host`) | the user part, unescaped (a server's key is 16 to 128 printable ASCII characters without space, `@`, `/`, `:`, `?`, `#`, `%`, `\`; the game sends what the player typed and leaves the judging to the server) | an open server ignores it; a closed one compares it and answers `key_required` when it is missing or wrong |

`net` keeps its meaning and its form (`<game version>/p<game protocol>/m<mod network version>`);
the relay still refuses a joiner whose `net` differs from the host's. The `m` number is the patch's
protocol version (`k2c/version.py` `PROTOCOL_VERSION`, `Session.ModNetVersion`).

The game connects to the address WITHOUT the user part, so the key is never sent as HTTP basic
credentials and never appears in a URL the relay or a proxy logs. No `Authorization` header is
sent any more.

## 2. A refused join says more

Joiner, on `net_mismatch` (close 4000 as today):

```json
{"op":"error","code":"net_mismatch","message":"...","host_net":"2.5.0/p3/m1","host_patch":"0.1.0"}
```

Host, at the same moment (a new op; older games ignore unknown ops):

```json
{"op":"join_refused","code":"net_mismatch","net":"2.5.0/p3/m2","patch":"0.2.0"}
```

- `host_net`, `host_patch`, and `net`, `patch` in `join_refused`, are optional strings of at most
  32 printable ASCII characters. The game reads them with the same check and treats anything else
  as absent.
- `join_refused` is sent to the host only, for `net_mismatch` only (not for a wrong code, a full
  room or a rate limit), and at most a few times a minute per room: it becomes a notification on
  the host's screen, so the relay rate-limits it (one per 10 seconds per room, as built); the game
  also shows at most one such notice in 10 seconds.
- The host's `patch` must not be sent to a joiner who is refused for another reason than
  `net_mismatch`.

## 3. Closed servers

- New error code `key_required` (in an `error` object before close 4000, or as the close reason
  of 4000). The game maps it to its own identifier `key_required` and shows: "This server needs a
  key. Type it in front of the address: KEY@HOST."
- An HTTP 401 or 403 on the upgrade is shown as "the server refused the connection" (`forbidden`);
  the game no longer has an account concept, so the relay should not use 401 for anything the
  player can fix.

## 4. Health

The game itself does not call `/healthz`. The patchers do (their server step), and read:

```json
{"status":"ok","service":"k2c-relay","version":"1.0.0","protocol":1,"open":true}
```

`service` fixed, `protocol` the relay wire protocol (the `proto` of the handshake), `open` false
when a key is set. Other members are ignored.

## 5. The release file

The game's patch notice (docs/port/patch-notice.md) asks `https://<host of the server address>/release.json`
(`http://` for a `ws://` server) only as its second address, when the built-in release address
is empty or gives no usable answer. A relay with a web
root may serve that file; a 404 is silent. The game sends a plain GET with `If-None-Match` and no
other header of its own, at most once in 24 hours. For the browser build the answer needs
`Access-Control-Allow-Origin: *` (or the play page's origin) and should expose `ETag`
(`Access-Control-Expose-Headers: ETag`); without that the browser build still works but asks for
the whole file each day.

The form the game reads (the patchers' fuller form is in `docs/patchers/patcher-versions.md`;
unknown members are ignored):

```json
{
  "patcher": {"version": "1.0.2", "page": "https://..."},
  "games": {
    "2.5.0": {"patch": "0.1.1", "protocol": 1, "note": "..."}
  }
}
```

## 6. What each pairing shows

| Game | Relay | Version mismatch at join | Key |
|---|---|---|---|
| new | new | joiner: who has to update, with the other side's patch; host: a two-line notification | works |
| new | old | joiner: the old line ("That game runs another version of the port"); host: nothing | an old relay has no keys; a `key` field is ignored |
| old | new | joiner: the old line (extra fields ignored); host: nothing (`join_refused` is an unknown op) | an old game cannot send a key and gets `key_required`, which it shows as a protocol error |

## 7. What the test relay must keep doing

`k2c/relaydev.py` starts the relay from source for the rig tests (`python -m k2c test multiplayer`).
It must keep working in open mode with no configuration, on loopback, without TLS. For the rig test
of the version refusal the game side starts two instances whose `m` numbers differ
(`K2C_NET_VERSION`, test instances only: automation on, not in a browser;
`tests/integration/test_multiplayer_versions.py`) and expects the fields of section 2 when the relay
has them, the old behaviour when it has not.

## 8. Game frames the relay carries unread (names and the network overlay)

Two additions ride in the opaque payload of binary frames (`services/relay/PROTOCOL.md` section 4).
The relay never reads them and needs no change. They are listed here so that a relay-side size or
rate rule never catches them by surprise.

| Frame | Layout | Size | How often |
|---|---|---|---|
| HELLO (0x10), sent again on a rename | `[0x10][u8 mod net version][UTF-8 name]`, unchanged | at most 66 bytes | at most once a second per peer, only when the player changes their name |
| INFO (0x19), new | `[0x19][u8 version 1][u8 platform][ASCII patch version]` | at most 35 bytes | once per peer per session (the host's after its first HELLO to that peer; a joiner's once, in answer) |

Neither frame changes `net` or the `m` number: an older game skips both. A joiner sends INFO only
after the host sent one, so an older host never gets it. Details: `docs/port/player-names.md`
("On the wire"), `docs/port/network-overlay.md`.

## State

- 2026-12-08, night: the game side is built as written here and tested against the relay of
  `docs/services/relay-protocol-changes.md` (its "implemented" state): `tests/unit/net` live
  test "a join refused for its version tells both sides" (host and joiner with `patch`, then a
  joiner without it) and `tests/integration/test_multiplayer_versions.py` (two rig instances).
  The two documents agree on every field, the 10 s `join_refused` interval and the `patch`
  character set (0x21 to 0x7E).
