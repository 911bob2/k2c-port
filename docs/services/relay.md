<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# The K2C Port relay

The relay is the small server that lets players of K2C Port play together online. One player
**hosts** and gets a six-letter join code; up to two friends **join** with it. Every player keeps
one outgoing WebSocket to the relay, which forwards the game's datagrams between the host and each
client. Nobody needs an open port, so it works behind home routers, carrier-grade NAT and mobile
networks. The game may also find a direct path between players (STUN); the relay is the path that
always works.

The relay is **public**: anyone may host or join, with or without an account. It is protected by
limits (below), not by sign-in. A server may also keep optional accounts for cloud saves
(`accounts.md`, D39); they never gate the relay. The project runs one at `k2c.911bob.dev`; anyone may run their own
(`self-hosting.md`), open to all or closed with one shared key.

- Code: `services/relay/` (Go, one static binary, AGPL-3.0-or-later). Developer notes:
  `services/relay/README.md`.
- Wire protocol: `services/relay/PROTOCOL.md`. What changed for the public release:
  `relay-protocol-changes.md`.
- Running one: `self-hosting.md`.

## What it does and does not keep

- Rooms live in memory and disappear on restart. Without accounts nothing is written to disk: no
  database, no volume; the container runs with a read-only file system.
- With accounts (`K2C_RELAY_DATA`, `accounts.md`) the same program keeps accounts and cloud saves
  in one SQLite file in that folder, the container's only writable place. Rooms still live in
  memory only.
- It never reads the game's data: binary frames are forwarded as they are.
- The relay connection keeps no account, name, password, token, cookie or save. An
  `Authorization` header that an older game still sends is ignored and never logged.
- What it logs is in "Logs" below.

## Endpoints

| Path | What |
| --- | --- |
| `GET /v1/ws` | the WebSocket of the game (PROTOCOL.md) |
| `GET /healthz` | JSON health, always public: `{"status":"ok","service":"k2c-relay","version":"1.0.0","protocol":1,"open":true,"uptime_s":…,"rooms":…,"peers":…}`; `Cache-Control: no-store`, `Access-Control-Allow-Origin: *`; 503 `shutting_down` while stopping |
| `GET /metrics` | Prometheus text, only with `K2C_RELAY_METRICS=1`, unauthenticated: block it at the proxy |
| `/api/v1/…` | the account API (`accounts.md`); without accounts `GET /api/v1/config` answers `{"accounts":false}` and every other `/api/` path 404 |
| everything else | files of the web root (below), or 404 without one; `/` is one plain-text line without a web root or without `index.html` in it |

The patchers read `/healthz` in their server step: `service` tells a K2C Port relay from any other
address that answers, `protocol` is the relay protocol their games speak, `open` false means
"this server needs a key".

## Configuration

Only environment variables. Durations use Go syntax (`30s`, `10m`, `24h`) or a bare number of
seconds. A rate or burst of `0` switches that limiter off. The server refuses to start, naming
every problem at once, when a value is malformed or out of range.

### Server

| Variable | Default | Meaning |
| --- | --- | --- |
| `K2C_RELAY_ADDR` | `:8080` | Listen address (plain HTTP; TLS is the proxy's job) |
| `K2C_RELAY_PUBLIC` | `0` (compose file: `1`) | States that this is a server for everyone; it then refuses `K2C_RELAY_LOG_LEVEL=debug` |
| `K2C_RELAY_TRUST_PROXY` | **required** | `1`: the server sits behind a reverse proxy and takes the client's address from `X-Forwarded-For`, from the proxies below only. `0`: clients connect directly. There is no default: whose address every limit counts depends on it |
| `K2C_RELAY_TRUSTED_PROXIES` | empty; **required** with `TRUST_PROXY=1` | Which TCP peers are the proxy: comma-separated addresses, CIDR ranges and host names (such as NPM's container name), looked up at start and every 30 s (every 5 s while one does not resolve; a name that does not resolve trusts nobody). `*` trusts every peer: only when the port is reachable by the proxy alone (published on 127.0.0.1). `X-Real-IP` is never read |
| `K2C_RELAY_PROXY_HOPS` | `1` | Trusted proxies appending to `X-Forwarded-For`; the client is the n-th entry from the right. With 2 or more, the outer proxy must not be reachable directly |
| `K2C_RELAY_IPV6_PREFIX` | `64` | IPv6 clients count per prefix of this length for every per-address limit (32-128) |
| `K2C_RELAY_KEY` | empty (open) | A closed server: every `host` and `join` must carry this key (below) |
| `K2C_RELAY_KEY_FILE` | empty | The same from a file's first line (a Docker secret); not together with `K2C_RELAY_KEY` |
| `K2C_RELAY_WEB_ROOT` | empty (image: `/web`) | A folder served read-only on every path the relay does not own (below) |
| `K2C_RELAY_WEB_CSP` | empty | Replaces the `Content-Security-Policy` of the site's files (not of `/play/`) |
| `K2C_RELAY_PLAY_HOST` | empty | A host name of its own for the Play page (`play.example.org`, optionally `:port`): `/play/` is served there only, other hosts redirect `/play/` to it, and the site's pages are not served there (below). Empty: `/play/` on every host |
| `K2C_RELAY_SITE_HOST` | empty | With a Play host: where that host sends requests for the site's pages, so the Play page's menu works. Empty: the Play host's name without a leading `play.` (`play.example.org` gives `example.org`); a Play host named otherwise answers them 404 |
| `K2C_RELAY_ALLOWED_ORIGINS` | empty | Host patterns (`play.example.org`, `*.example.org`, `*`) whose browser `Origin` may open `/v1/ws`; same-host origins and clients without `Origin` (the game) are always accepted. List the origin of the browser player page your players use |
| `K2C_RELAY_STUN` | empty | At most two `stun:host[:port]` servers announced to both sides of a room for the direct path (`services/stun/` is the natural choice). Empty: none, never a third party's |
| `K2C_RELAY_METRICS` | `0` | `1`: serve `/metrics` |
| `K2C_RELAY_LOG_LEVEL` | `info` | `debug`, `info`, `warn`, `error`; `debug` logs whole addresses and join codes |
| `K2C_RELAY_DATA` | empty (off) | Optional accounts and cloud saves: the data folder. Their other settings (`K2C_RELAY_ORIGIN`, `K2C_RELAY_REGISTRATION`, the save limits) are in `accounts.md` |

### Limits

| Variable | Default | What happens beyond it |
| --- | --- | --- |
| `K2C_RELAY_MAX_CONNS` | `4000` | HTTP 503 before the upgrade |
| `K2C_RELAY_MAX_CONNS_PER_IP` | `16` | HTTP 429 |
| `K2C_RELAY_CONN_RATE_PER_MIN` / `_CONN_BURST` | `60` / `20` | new connections per address; HTTP 429, `Retry-After: 5` |
| `K2C_RELAY_MAX_ROOMS` | `1000` | `server_full` |
| `K2C_RELAY_MAX_ROOMS_PER_IP` | `8` | live rooms hosted by one address; `rate_limited` |
| `K2C_RELAY_HOST_RATE_PER_HOUR` / `_HOST_BURST` | `30` / `10` | rooms created per address; `rate_limited` |
| `K2C_RELAY_JOIN_FAIL_PER_MIN` / `_JOIN_FAIL_BURST` | `10` / `10` | failed joins and wrong keys per address; `rate_limited` |
| `K2C_RELAY_JOIN_FAIL_GLOBAL_PER_SEC` / `_GLOBAL_BURST` | `10` / `100` | the same over all addresses (only addresses that failed recently are refused while it is empty) |
| `K2C_RELAY_IDLE_TTL` | `10m` | a room without any frame is closed, `idle_timeout` |
| `K2C_RELAY_ROOM_MAX_AGE` | `24h` | a room is closed at this age whatever its traffic, `max_age`; `0` = never |
| `K2C_RELAY_MAX_PAYLOAD` | `65536` | bytes per datagram; `payload_too_large`, close 1009 |
| `K2C_RELAY_SEND_QUEUE` / `_SEND_QUEUE_BYTES` | `1024` / `1048576` | frames and bytes waiting for one receiver; the receiver is dropped as a slow consumer |
| `K2C_RELAY_MAX_QUEUED_BYTES` | `268435456` (256 MiB) | bytes waiting for all receivers together; a receiver that already has frames waiting is dropped (`server_queue`). `0` = no cap; otherwise at least `SEND_QUEUE_BYTES` |
| `K2C_RELAY_CONN_BYTES_PER_SEC` / `_CONN_BYTES_BURST` | `1048576` / `16777216` | bytes one connection may send per second after its burst; it is read more slowly, nothing is dropped |
| `K2C_RELAY_IP_BYTES_PER_SEC` / `_IP_BYTES_BURST` | `2097152` / `33554432` | the same for all connections of one address together |
| `K2C_RELAY_HANDSHAKE_TIMEOUT` | `10s` | first frame deadline; `bad_request` |
| `K2C_RELAY_PING_INTERVAL` / `_PONG_TIMEOUT` | `20s` / `15s` | WebSocket pings; a peer without pong and without frames since the ping is dropped |
| `K2C_RELAY_WRITE_TIMEOUT` | `10s` | one write to a receiver; it is dropped |
| `K2C_RELAY_SHUTDOWN_TIMEOUT` | `10s` | graceful stop on SIGTERM |

Fixed in the protocol: 6-character join codes of 26 symbols (308,915,776 codes), 2 or 3 peers per
room, 255 joins per room over its life, 4,096 bytes per control message.

The server refuses a byte rate that could hold a reader too long (section "Byte rates"): each
`*_BYTES_PER_SEC` must let one full frame (for the address rate: one per connection the address
may hold) through within a quarter of `K2C_RELAY_PONG_TIMEOUT`, and each burst must be at least one
full frame. At the defaults the least allowed rates are about 17 KiB/s per connection and 273 KiB/s
per address.

## Why these limits

**Per address, with room for carrier-grade NAT.** Many phones can share one IPv4 address, so the
per-address numbers (16 connections, 8 live rooms) leave room for a few households behind one
address. An "address" is the IPv4 address or the IPv6 /64.

**Rooms created per address (30 an hour, burst 10).** Hosting costs a join code and a log line.
Without this, an address could open and close rooms as fast as its connection rate allows (60 a
minute). Ten in a row covers a player who re-hosts after trouble; 30 an hour is more than anyone
plays. It is charged only when a room would otherwise be made, so a refusal for "8 live rooms"
costs nothing.

**Failed joins and wrong keys (10, then 10 a minute per address; 100, then 10 a second over all).**
These slow code and key guessing. Successful joins cost nothing. With the correct code space each
address gets about one guess every 6 s once its burst is spent; 1,000 addresses make about 10,000
guesses a minute. With 100 live rooms a guess hits some room with probability 100 / 3.09e8, so such
an attacker expects one hit in about five hours, into a random stranger's room, where it becomes the
second player or the watcher. Hosts can lock and kick (PROTOCOL.md 6.3, 6.4). While the global
budget is spent, an address without recent failures still gets its attempt, so an attacker cannot
lock everyone out.

**Rooms end after 24 hours.** Bounds what one room can hold on to. A host who plays longer hosts
again.

**Byte rates (1 MiB/s per connection after 16 MiB, 2 MiB/s per address after 32 MiB).** Normal
play sends a few KiB a second; a join sends the island in 512,000-byte chunks plus the catch-up, a
few MiB at once. The bursts cover a join without any wait; 1 MiB/s is hundreds of times normal play
and still makes the relay useless as a bulk tunnel; the address rate stops one address multiplying
that by 16 connections. These are estimates: measure one real join's bytes with
`K2C_RELAY_METRICS=1` (`k2c_relay_bytes_forwarded_total`) and set each burst to twice that if a
join ever waits.

**256 MiB queued over the whole server.** Without it the worst case is 4,000 connections × 1 MiB
of queue = 4 GiB against a 512 MiB container. Receivers that keep up have empty queues and are
never the ones dropped.

### Byte rates and pings

Shaping is the change with the most risk for co-op: the relay must slow a sender without dropping
or reordering anything, and without missing the pongs of the connection it slows.

- After each frame, the frame's size is charged to the connection's and the address's buckets
  (both may go below zero). When one is overdrawn, the reader waits until it is back at zero
  before reading the next frame. The frame itself has already been forwarded; TCP slows the
  sender while the relay does not read.
- One wait is at most one full frame at the rate: about 62 ms per connection at the defaults, and
  at most 16 × 64 KiB / 2 MiB/s = 0.5 s when all 16 connections of one address flood at once
  (each waits behind at most one frame of every other). Configuration that would allow more than a
  quarter of the pong timeout is refused, and every wait is also clamped there (3.75 s at the
  defaults). A test floods one address from 8 connections and checks that no wait exceeds what
  the configuration promises and none reaches the clamp.
- A wait ends at once when the connection is closed.
- A pong travels behind the frames a connection sent before it, so on a slowed connection it may
  come late. A peer whose frames keep arriving after the ping went out is alive; only a peer with
  neither pong nor frames is dropped. A test shapes a connection for 40 ping intervals and checks
  it is not dropped, and that one that sends nothing still is.

## The key (closed servers)

`K2C_RELAY_KEY` (or `K2C_RELAY_KEY_FILE`): 16 to 128 printable ASCII characters without space,
`@`, `/`, `:`, `?`, `#`, `%` and backslash. Players write the server address as `KEY@host`; the
game and the patchers take the key out of the address, connect without it and send it in the
handshake (so it never appears in a URL a proxy logs and never as HTTP credentials).

- A handshake without the right key gets `key_required` and close 4000, and counts as a failed
  join of its address. While the address's budget is spent it gets `rate_limited` before the key
  is looked at.
- `/healthz` says `"open":false`.
- The key is compared through its SHA-256 digest in constant time and never logged.
- An open server ignores a key a client sends anyway.

A key keeps strangers out of a private server; it is not a per-player secret. Change it to
revoke it (everyone then needs the new one).

## Web root

With `K2C_RELAY_WEB_ROOT` the relay serves one folder, read-only, on every path it does not own
(`/v1/ws`, `/healthz`, and `/metrics` when on). The folder is what `python -m k2c sitebuild
<folder>` writes (`k2c/sitebuild.py`): the site (`apps/site/`, with the Play page at `/play/`)
and the game's loader page (`port/web-shell/page/`) at `/play/game/`; no game files, no build
output. The image is built with the same command and holds it at `/web`; a self-hoster may mount
their own folder over it, or a folder holding only `release.json`, so the version check of their
players' games points at their own patches.

- GET and HEAD only (405 otherwise; an OPTIONS preflight for `/release.json` is answered).
- Files are opened through `os.Root`, so nothing outside the folder is reachable, symbolic links
  included. Names with a segment starting with a dot (`..`, hidden files), empty segments,
  backslashes, colons and NUL are refused with 404.
- `/` and `/dir/` are `index.html`; `/x` is `x.html` when no file `x` exists; `/dir` redirects to
  `/dir/`. Query strings are dropped before anything else: nothing reads one, and no redirect can
  hand one back (proxies' "Block Common Exploits" refuses some).
- `N.br` / `N.gz` beside `N` are sent to clients that accept them (`Vary: Accept-Encoding`).
- Byte ranges and `If-Range` (`http.ServeContent`), for large files such as a patcher mirror; each
  write has its own one-minute deadline, so a slow phone may take as long as it needs while a
  client that stops reading is dropped.
- Types by extension, among them `application/wasm` for `.wasm` (streaming compilation needs it)
  and `text/javascript; charset=utf-8` for `.js` and `.mjs`; unknown extensions are
  `application/octet-stream`, and `nosniff` keeps browsers from guessing.
- Caching: names carrying a hash of 16+ hex digits (`app.0123456789abcdef.js`) are
  `public, max-age=31536000, immutable`; everything else, `release.json` and pages included, is
  `public, no-cache` with a strong ETag (`If-None-Match` → 304). Errors and redirects are
  `no-store`.
- Every file: `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
  `Cross-Origin-Opener-Policy: same-origin`, a `Permissions-Policy` without camera, microphone,
  geolocation, payment and USB, and the headers of its path below. HSTS is the proxy's job.

### Headers by path

| Path | `Content-Security-Policy` | `X-Frame-Options` | `Cross-Origin-Resource-Policy` | CORS |
|---|---|---|---|---|
| everything outside `/play/` (the site's pages, style sheets, fonts, scripts) | the site's policy (`K2C_RELAY_WEB_CSP` replaces it) | `DENY` | `same-origin` | none |
| `/release.json` (and any `release.json` outside `/play/`) | the site's policy | `DENY` | `cross-origin` | `Access-Control-Allow-Origin: *`, `Access-Control-Expose-Headers: ETag` |
| `/play/` and below, except `/play/game/` (the Play page and its worker) | the Play policy, `frame-ancestors 'none'` | `DENY` | `same-origin` | none |
| `/play/game/` and below (the game's loader page, in the Play page's sandboxed frame) | the game policy: a `sandbox` first, `frame-ancestors 'self'` | `SAMEORIGIN` | `cross-origin` (the frame's origin is opaque) | none |

The site's policy (`SiteCSP` in `services/relay/internal/web/web.go`; the pages carry the same in
a meta element, without `frame-ancestors`):

```
default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self' data:;
connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'
```

The Play policy for `/play/` (`PlayCSP`; why each part is there: `docs/port/browser-bundle.md`,
"Content-Security-Policy"):

```
default-src 'none'; script-src 'self'; worker-src 'self'; frame-src 'self';
connect-src 'self'; img-src 'self' data:; style-src 'self'; font-src 'self';
base-uri 'none'; form-action 'none'; frame-ancestors 'none'
```

and for `/play/game/` (`GameCSP`), a sandbox that gives the game page an opaque origin wherever it
is opened, what the game needs, and framed by its own origin only:

```
sandbox allow-scripts allow-pointer-lock allow-orientation-lock;
default-src 'none'; script-src 'self' blob: 'wasm-unsafe-eval'; worker-src blob:;
connect-src 'self' blob: wss: https:; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self';
font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'
```

`release.json` is readable from any origin because the game in a browser build (in the Play
page's frame its origin is opaque) and the Play page on another host name ask for it; `Access-Control-Expose-Headers: ETag` lets them send it back in
`If-None-Match`, so an unchanged file costs a 304.

### A separate Play host

A browser file's code runs in a sandboxed frame with an opaque origin
(`docs/port/browser-bundle.md`, "Security"), on the site's host too. `K2C_RELAY_PLAY_HOST=play.example.org`
(a second proxy host to the same container) is optional: it moves the Play page to an origin of
its own, so the address bar tells it from the site:

| Request | Answer |
|---|---|
| any other host, `/play/…` | `301` to `<scheme>://<Play host>/play/…` (`no-store`; the scheme is the proxy's `X-Forwarded-Proto`, else the connection's) |
| the Play host, `/` | `301` to `/play/` |
| the Play host, `/play/…` | the Play page and the game page, with the headers above |
| the Play host, a page of the site (a folder, `.html`, or a name without an extension) | `301` to the same path on the site's host (`K2C_RELAY_SITE_HOST`, else the Play host without `play.`); `404` when neither gives one |
| the Play host, other files outside `/play/` (style sheets, fonts, scripts, `release.json`) | served: the Play page loads them |
| any host, `/v1/ws`, `/healthz`, `/metrics` | the relay |
| the Play host, `/api/v1/…` (with accounts) | only what a cloud-save token needs (`accounts.md`); the rest 404 |

The host is compared without its port unless the setting names one. Add the Play host to
`K2C_RELAY_ALLOWED_ORIGINS`, so games started from it may open `/v1/ws`. Saves live per origin:
choose before the first release, because moving the Play page later leaves the browser saves
behind on the old origin. The Play page's menu links relatively (`../get.html`); on the Play host
those requests are redirected to the site's host, so the page itself is never served there.

### Browser clients

A browser's WebSocket handshake carries the page's `Origin`. The relay accepts it when it is the
relay's own host, matches `K2C_RELAY_ALLOWED_ORIGINS` (`docs/port/multiplayer.md`, "Hosting the
page and the relay"), or is missing (the game outside a browser). The game on the Play page runs in
a sandboxed frame whose origin is opaque, so its handshake says `Origin: null`. When the web root
holds the Play page (`play/index.html`) the relay accepts `null` as it accepts a missing `Origin`;
without a Play page it refuses `null` like any other foreign origin. A page that says `null` is
no more than a client that says nothing, which the relay accepts anyway: the relay's own limits
(rooms, rates, sizes; "Why these limits") apply to both, and no account, cookie or key rides on
the connection.

## Logs

One JSON object per line on stdout (`time`, `level`, `msg` = event, fields). Events: `listening`
(with the settings that matter, `open` and `public`, never the key), `room_created` (app, net tag,
patch version, size), `peer_joined`, `join_failed` (error code), `join_rate_limited`,
`host_rate_limited`, `key_refused` (`op`, whether a key was sent), `peer_left`, `room_closed`
(reason, age), `slow_consumer` (cause `queue_bytes`, `queue_frames`, `write_timeout` or
`server_queue`), `ping_timeout`, `frame_too_large`, `conn_rejected`, `shutdown_begin`,
`shutdown_complete`, `trusted_proxy_resolved`, `trusted_proxy_unresolved`.

- At `info` (the default, and the only level a public server accepts) client addresses are
  masked to their /24 (IPv4) or /48 (IPv6); rooms and connections are internal numbers.
- Join codes, keys, `Authorization` headers and payloads are never logged. `debug` adds the
  whole address and the join code and must not be used on a public server
  (`K2C_RELAY_PUBLIC=1` refuses it).
- Nothing is written to disk by the server. The compose file keeps at most 3 × 10 MB of logs
  (Docker's `json-file` driver), days at the expected event rate.
- Rate-limiter state holds whole address keys in memory only, and drops a key once its bucket
  has refilled: about a minute after the last failed join, 20 minutes after the last room
  created, seconds after the last byte.

## Metrics

Off by default. With `K2C_RELAY_METRICS=1`, `/metrics` serves Prometheus text: rooms, peers,
connections, `k2c_relay_queued_bytes`, the largest queue seen, connections accepted and refused,
joins by result (including `key_required`), rooms closed by reason (including `max_age`), frames
and bytes forwarded, slow consumers, ping timeouts, `k2c_relay_hosts_rate_limited_total`,
`k2c_relay_key_refused_total`, `k2c_relay_shaped_waits_total`,
`k2c_relay_shaped_wait_seconds_total`, `k2c_relay_shaped_wait_max_seconds` and
`k2c_relay_join_refused_notices_total`. It is unauthenticated: block `/metrics` at the proxy.

## What the design does not handle

- **Guessed codes.** See "Why these limits": a determined attacker with many addresses can land
  in a random room every few hours. Hosts should lock a full room.
- **A trusted proxy that lies.** With `*`, or a proxy that forwards a client's own
  `X-Forwarded-For` unchecked, clients can choose the address every limit counts. Publish the
  port to the proxy alone.
- **Volume attacks** beyond the limits above belong to the network in front (the proxy, a CDN).
- **The key** is shared by every player of a closed server; anyone who has it can pass it on.
