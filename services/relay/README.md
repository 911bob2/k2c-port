<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# K2C Port relay

A small rendezvous-and-relay service for the co-op of K2C Port. One player **hosts** and gets a
short join code (`K7M-P3Q`); up to two friends **join** with it. Every player keeps a single
outbound WebSocket to the relay, which forwards opaque binary datagrams between the host and each
client (star topology). This works behind NAT, CGNAT and mobile carriers because nobody needs an
open port except the relay.

- Public: anyone may host or join, protected by limits, without an account; optionally closed with
  one shared key. Plain HTTP + WebSocket on one port (8080), meant to sit behind a TLS-terminating
  reverse proxy.
- Rooms live in memory only and disappear on restart; nothing is written to disk.
- Optional accounts for cloud saves (`K2C_RELAY_DATA`, off by default): one SQLite file, the
  account pages' API and the Users page's; never needed by the relay itself
  ([docs/services/accounts.md](../../docs/services/accounts.md)).
- Can serve a static folder beside the relay: the public site and `release.json`.
- Operator reference (every option, the limits and why, logs): [docs/services/relay.md](../../docs/services/relay.md).
- Running your own: [docs/services/self-hosting.md](../../docs/services/self-hosting.md).
- Wire protocol: [PROTOCOL.md](PROTOCOL.md).

Licensed AGPL-3.0-or-later, like the rest of the repository.

## Layout

```
cmd/relay              the service (also: -healthcheck, -version, the account commands)
cmd/relayctl           test client: host/join, send/echo numbered frames, JSON events
buildtest              checks that the image's build context keeps private folders out
internal/accounts      the optional accounts and cloud saves: the /api/v1/ API, sessions, admin
internal/config        environment-variable configuration and its checks
internal/joincode      join-code generation and normalisation
internal/password      argon2id password hashes and the password rules
internal/ratelimit     token buckets (also the byte buckets of the shaping)
internal/relay         HTTP server, rooms, peers, routing, limits (and the integration tests)
internal/savearchive   checks of an uploaded .k2csave and its summary
internal/store         the accounts' SQLite store (modernc.org/sqlite, no cgo)
internal/web           the optional web root: a read-only static folder
proxytest              nginx set up like an Nginx Proxy Manager proxy host (backend-proxy suite)
```

Dependencies: the standard library and
[`github.com/coder/websocket`](https://github.com/coder/websocket) (ISC). It was chosen because it
is small, has no transitive dependencies, is context-aware, allows concurrent writes, pings and
close from several goroutines (which the per-peer writer and pinger rely on), implements the close
handshake properly, and is maintained (the continuation of `nhooyr.io/websocket`).

The optional accounts add `golang.org/x/crypto` (argon2id, BSD-3-Clause) and
[`modernc.org/sqlite`](https://gitlab.com/cznic/sqlite) (BSD-3-Clause, SQLite translated to Go, so
the binary stays static without cgo) with their own dependencies; the full list with licences is
`apps/site/design/licences.json`, and the image carries every licence file under `/licences`.

## Run locally

Requires Go 1.26 or newer.

```sh
cd services/relay
K2C_RELAY_TRUST_PROXY=0 go run ./cmd/relay      # listens on :8080; the proxy setting is required
curl http://127.0.0.1:8080/healthz
(cd ../.. && python -m k2c sitebuild services/relay/web)                        # the web root, once
K2C_RELAY_TRUST_PROXY=0 K2C_RELAY_WEB_ROOT=web go run ./cmd/relay              # with the site and the Play page
```

From Python, the tests start one with `k2c.relaydev.LocalRelay` (`python -m k2c.relaydev`).

Tests:

```sh
go vet ./...
go test ./...                          # unit + integration tests (about 20 s: the shaping tests run for seconds)
go test -race ./...                    # needs cgo (gcc); always run in the Docker test stage
K2C_SOAK_SECONDS=30 go test ./internal/relay -run TestSoak -v   # soak: 50 rooms, no loss/reorder
python -m k2c test backend             # the same through the pipeline
python -m k2c test backend-docker      # the image and the container (Docker)
python -m k2c test backend-proxy       # behind nginx set up like NPM (Docker)
```

Soak knobs: `K2C_SOAK_ROOMS` (50), `K2C_SOAK_RATE` frames/s per stream (200),
`K2C_SOAK_SIZE` payload bytes (256).

## Docker image

```sh
python -m k2c.sitefonts                # from the repository root, once: the site's fonts
cd services/relay
docker compose up -d --build
```

The build context is the **repository root**, because the image carries the public web root
(`/web`): the site from `apps/site/` and the game's loader page from `port/web-shell/page/` at
`/play/game/`, put together by `k2c/sitebuild.py` in the image's first stage. The root
`.dockerignore` leaves everything out and then lets in only `services/relay/`, `apps/site/`,
`port/web-shell/page/`, the three files of `k2c/` that `sitebuild` needs and `LICENSE`. The game files, `work/`, `analysis/`,
`tools/` and the port's builds never reach the build (`buildtest/` and the `backend-docker` suite
check this). The fonts are fetched into `apps/site/fonts/` and are not committed.

The image build runs `go vet` and `go test -race` in a test stage; the image is only produced when
they pass. The final image is `scratch` with two static binaries (`/relay`, `/relayctl`), the site
in `/web` and the licences in `/licences`. It runs as UID 65532 with a read-only root file system,
no capabilities and `no-new-privileges`, and has no volume. Its `HEALTHCHECK` calls
`/relay -healthcheck`, which reads only `K2C_RELAY_ADDR` and wants `"status":"ok"` from a
`k2c-relay` service. Set the version shown in `/healthz` with
`K2C_RELAY_VERSION=1.0.0 docker compose build`, the host port with `K2C_RELAY_HOST_PORT=9000`.

## relayctl (test client)

```
relayctl host [flags]            open a room; prints the join code in a "hosted" control event
relayctl join -code CODE [flags] join a room
```

| Flag | Default | Meaning |
| --- | --- | --- |
| `-url` | `ws://127.0.0.1:8080/v1/ws` | Relay WebSocket URL (`wss://...` through the proxy). `ws://KEY@host/...` sends KEY as the key and connects without it |
| `-key` | | The server's key, sent in the handshake (closed servers) |
| `-patch` | | Patch version to announce (`patch`); such a client is told the other side's on `net_mismatch` |
| `-host` | | `Host` header to send, when it differs from the address |
| `-app`, `-net` | `k2c`, `relayctl` | Handshake tags (must match between host and joiners) |
| `-code` | | Join code (join only) |
| `-max-peers` | `3` | Room size (host only) |
| `-send N` | `0` | Send N numbered frames to each peer (host: to every client that joins; client: to the host) |
| `-size B` | `32` | Test payload size (min 5) |
| `-interval D` | `0` | Pause between frames |
| `-echo` | off | Echo every received data frame back to its sender |
| `-expect N` | `0` | Data frames (total) to receive before done |
| `-peers N` | `0` | Clients that must join before done (host only) |
| `-timeout D` | `30s` | Give up (exit 1) after this; `0` = never |
| `-quiet` | off | No per-frame events |

Output is one JSON object per line, each with an `event` field:
`connected`, `control` (`msg` holds the relay's JSON verbatim, e.g.
`{"event":"control","msg":{"op":"hosted","code":"K7MP3Q",...}}`), `data`
(`from`, `kind` data/echo, `seq`, `len`, `ok`), `send_done`, `closed`
(`code`, `reason`), `timeout`, `error`, and a final `summary`
(`ok`, `sent`, `echoes`, `received`, `out_of_order`, `corrupt`).

**Done and exit status:** with any of `-send`, `-expect`, `-peers` given,
relayctl closes normally and exits **0** once all its own frames were echoed
back, at least `-expect` data frames arrived and (host) `-peers` clients
joined. It exits **1** on timeout, error or an early close. Without goals it
runs until the connection ends (exit 0) or the timeout (exit 1).

Test frames carry a kind byte, a big-endian sequence number and a pattern,
so loss, corruption and reordering are detected per sender.

Example: host echoes and sends 50 frames to each of two clients and expects
their 2 x 100 frames; each client sends 100 frames, echoes the host's and
expects 50. Give every side an `-expect`, otherwise it may close as soon as
its own frames are echoed, before echoing the last frames of the others:

```sh
relayctl host -echo -send 50 -peers 2 -expect 200 -quiet > host.jsonl &
# read the code from host.jsonl: {"event":"control","msg":{"op":"hosted","code":"..."}}
relayctl join -code K7MP3Q -echo -send 100 -expect 50 -quiet
relayctl join -code K7MP3Q -echo -send 100 -expect 50 -quiet
```

Inside the container image the client is available as `/relayctl`.
