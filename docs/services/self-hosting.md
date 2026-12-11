<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# Running your own relay

The game's online play goes through a relay (`relay.md`). The project runs a public one at
`k2c.911bob.dev`, filled in by the patchers. You can run your own: for your friends only (closed
with a key) or for anyone (open). This page covers a Linux host with Docker and a reverse proxy
that terminates TLS, such as Nginx Proxy Manager (NPM). The relay itself speaks plain HTTP and
WebSocket on one port; it needs no database, no volume and no domain of its own beyond the one
players type. Optional accounts for cloud saves (section 4, last part) add one volume and a second
host name.

What a relay needs: little memory (the compose file caps it at 512 MiB and one CPU; queued data
is capped at half of that), one TCP port behind the proxy, and an `https://`/`wss://` name. A game session sends a few KiB a
second; a join a few MiB at once.

## 1. Start it with Docker Compose

From a checkout of the repository:

```sh
python -m k2c.sitefonts               # once: the site's fonts (only for the baked-in site)
cd services/relay
docker compose up -d --build
docker compose ps                     # STATUS becomes "(healthy)"
curl http://127.0.0.1:8080/healthz
# {"status":"ok","service":"k2c-relay","version":"dev","protocol":1,"open":true,...}
```

`services/relay/docker-compose.yml` is the whole configuration: every setting is written out with
its default and a comment (`relay.md` lists them all). The ones that differ per server are read
from the shell or from a `.env` file beside the compose file (never commit it):

```sh
# .env
K2C_RELAY_VERSION=1.0.0
K2C_RELAY_TRUSTED_PROXIES=*                 # see step 2
K2C_RELAY_ALLOWED_ORIGINS=play.example.org  # only if players use a browser page on another origin
K2C_RELAY_STUN=stun:relay.example.org:3478  # only if you run services/stun/ too
```

The image is built from source: a test stage runs `go vet` and `go test -race`, and the image is
made only when they pass. It is `scratch` with two static binaries (`/relay`, `/relayctl`), the
public site in `/web` and the licences in `/licences`. It runs as UID 65532 with a read-only file
system, no capabilities and `no-new-privileges`; its `HEALTHCHECK` calls `/relay -healthcheck`.

Update: `git pull`, then `docker compose up -d --build`. Rooms in play end (players host again);
nothing else is lost, because nothing is kept (with accounts: the volume keeps them).

## 2. Put the reverse proxy in front

The relay refuses to start until you say whether a proxy stands in front
(`K2C_RELAY_TRUST_PROXY`), because every per-address limit counts the address this yields. The
compose file says `1`. Then `K2C_RELAY_TRUSTED_PROXIES` must name the proxy:

- **NPM directly on the host** (or any proxy outside Docker): keep the compose file's
  `127.0.0.1:8080` port mapping and `K2C_RELAY_TRUSTED_PROXIES=*` (only the host reaches the
  port). Forward to `127.0.0.1:8080`.
- **NPM in Docker on the same host:** use the network variant at the bottom of the compose file:
  remove `ports:`, uncomment both `networks:` blocks and set `name:` to NPM's network
  (`docker network ls`, often `<npm-folder>_default`). Set `K2C_RELAY_TRUSTED_PROXIES` to NPM's
  container name (`docker ps`): other containers on that network also reach port 8080 and must not
  be able to pick their address. NPM forwards to `k2c-relay:8080`.
- **No proxy at all** (a LAN party, a test): `K2C_RELAY_TRUST_PROXY=0` and publish the port
  without `127.0.0.1:`. Players then use `ws://host:8080`.

**NPM proxy host** (Hosts → Proxy Hosts → Add Proxy Host):

| Tab / field | Value |
| --- | --- |
| Details: Domain Names | `relay.example.org` |
| Details: Scheme | `http` |
| Details: Forward Hostname / IP | `127.0.0.1` (NPM on the host) or `k2c-relay` (shared network) |
| Details: Forward Port | `8080` |
| Details: Cache Assets | **off** (caching is what the relay's headers say) |
| Details: Block Common Exploits | on (the relay never reads or produces query strings) |
| Details: **Websockets Support** | **on** (without it the upgrade fails: 400, 404 or 502 instead of 101) |
| SSL: SSL Certificate | a new Let's Encrypt certificate |
| SSL: Force SSL | on |
| SSL: HTTP/2 Support | on or off (WebSocket clients use HTTP/1.1 anyway) |
| SSL: HSTS | on, if the name serves nothing else over plain HTTP |

**Advanced tab → Custom Nginx Configuration:**

```nginx
# Stream in both directions: WebSocket frames at once, large files of the web root (a patcher
# mirror) without a temporary file.
proxy_buffering off;
proxy_request_buffering off;
# Only if you set K2C_RELAY_METRICS=1: /metrics is not authenticated.
location = /metrics { return 404; }
```

**Timeouts.** nginx's stock 60-second read and send timeouts are fine: the relay pings every
connection every 20 s, so an idle player is never cut by the proxy (the `backend-proxy` suite
checks a connection idle for 75 s). Other proxies: allow WebSocket upgrades, and keep the idle
timeout above 30 s. Cloudflare and similar CDNs in front of the proxy: set
`K2C_RELAY_PROXY_HOPS=2` and let the proxy accept connections from the CDN only, or clients can
put any address in `X-Forwarded-For`.

NPM sets `Upgrade`/`Connection`, `Host` and `X-Forwarded-For` (`$proxy_add_x_forwarded_for`),
which is what `K2C_RELAY_TRUST_PROXY=1` with `K2C_RELAY_PROXY_HOPS=1` expects. `X-Real-IP` is
ignored. `services/relay/proxytest/` is a stand-in for exactly this configuration
(`python -m k2c test backend-proxy`).

**Check it through the proxy:**

```sh
curl -sS https://relay.example.org/healthz
curl -i -N --http1.1 -H "Connection: Upgrade" -H "Upgrade: websocket" \
  -H "Sec-WebSocket-Version: 13" -H "Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==" \
  https://relay.example.org/v1/ws
# HTTP/1.1 101 Switching Protocols   (then, after 10 s, a close frame: no handshake was sent)
python -m k2c relaycheck wss://relay.example.org    # the whole check, below
```

`python -m k2c relaycheck` (from a clone of this repository, on any machine outside your network)
checks, in order: the certificate (name, expiry, TLS 1.2+), that port 80 redirects to https,
`/healthz` (a `k2c-relay` of this protocol, open or closed), the first page and `release.json` of
the web root with their headers unchanged by the proxy (no `Cache Assets`), whether the server has
accounts (and that the old account API, no longer supported, does not answer), that `/metrics` is not public, the WebSocket upgrade, a host and two clients
exchanging 80 frames after the host sat idle for 75 s, and the STUN server on UDP 3478. Each step
that fails names the place to fix it: a proxy setting, a server setting, or the network. For a
closed server give the key as `KEY@relay.example.org`, in `K2C_RELAYCHECK_KEY`, or with
`--key-file`; it goes only into the handshake (never when the certificate failed) and is written
nowhere. The report lands in `work/reports/relay-deployment/` (a local or private address goes to
`relay-deployment-local/` instead). The tool does not test the limits from outside: that would lock
your machine out for a while.

`docker compose logs relay` should show `room_created` with your players' masked addresses, not
the proxy's. If every `ip` is the proxy, `K2C_RELAY_TRUSTED_PROXIES` does not name it (look for
`trusted_proxy_resolved` and `trusted_proxy_unresolved`).

## 3. Open or closed

Open (the default): anyone who knows the address may host and join. The limits of `relay.md`
protect the server.

Closed: set a key, 16 to 128 printable ASCII characters without space, `@`, `/`, `:`, `?`, `#`,
`%` and backslash (it travels as the user part of an address). Letters, digits, `-` and `_` are
the safest choice. Prefer a file to an environment variable:

```sh
umask 077; openssl rand -base64 24 | tr '+/' '-_' | tr -d '=' > relay.key
```

and in the compose file, under the relay service:

```yaml
    environment:
      K2C_RELAY_KEY_FILE: /run/secrets/relay.key
    volumes:
      - ./relay.key:/run/secrets/relay.key:ro
```

(or `K2C_RELAY_KEY=...` in `.env`). The relay reads the file's first line at start; restart it
after changing the key. `/healthz` then says `"open":false`, and a game without the key is
refused with `key_required`; every refusal counts as a failed join of that address, so guessing
the key is as slow as guessing codes. The key is never logged.

Give your players the address with the key in front: `KEY@relay.example.org`. Anyone who has it
can play and can pass it on; change it to lock everyone out again.

## 4. The site, the Play page and `release.json`

The image serves the public web root from `/web` (`K2C_RELAY_WEB_ROOT=/web`): the site, the Play
page at `/play/` and the game's loader page at `/play/game/`, so `https://relay.example.org/`
shows the same pages as the project's server and players can play their browser files there. To
serve something else, make a folder and mount it over `/web`:

```sh
# from the repository root
python -m k2c.sitefonts                         # once: the site's fonts (not in git)
python -m k2c sitebuild services/relay/web      # the folder the image holds; change it as you like
```

```yaml
    volumes:
      - ./web:/web:ro          # services/relay/web, beside the compose file (never sent to an image build)
```

`sitebuild` copies `apps/site/` and the loader page (`port/web-shell/page/`) and nothing else: no
game files, no build output. Running it again replaces only a folder it made itself. The folder
may hold anything static. Two cases worth knowing:

- **Only `release.json`.** The game asks `https://<its server>/release.json` when its built-in
  release address does not answer, and the phone patcher uses it for "a new patch is
  available". A folder holding only your own `release.json` points your players at your patches
  (`docs/patchers/patcher-versions.md`, "The release file", has the format;
  `python -m k2c.patchbundle check release.json` checks a file). `/` then answers the relay's
  one-line text.
- **No web root.** Set `K2C_RELAY_WEB_ROOT: ""` in the compose file: every path but the relay's
  own is 404.

How files are served (paths, compression, ranges, caching, and the headers by path: the site's
strict policy, the Play policy for `/play/`, framing from the same origin for `/play/game/` only)
is in `relay.md`, "Web root". `release.json` is readable from any origin and revalidated with its
ETag.

**The Play page on a host name of its own (recommended for a server strangers use).** A browser
file is code, and it runs with the rights of the Play page's origin; on the site's own host it
could reach the site's pages. Give the Play page its own name:

1. DNS: `play.relay.example.org` to the same server.
2. Nginx Proxy Manager: a second proxy host `play.relay.example.org` to the same container and
   port, with the same settings as the first (Websockets on, Cache Assets off, the Advanced
   lines, a certificate of its own). NPM sends `X-Forwarded-Proto`, which the redirect uses.
3. `.env`: `K2C_RELAY_PLAY_HOST=play.relay.example.org` and
   `K2C_RELAY_ALLOWED_ORIGINS=play.relay.example.org`; then `docker compose up -d`.

`https://relay.example.org/play/` then redirects to `https://play.relay.example.org/play/`, and
the Play host serves the Play page, its style sheets, fonts and scripts, but none of the site's
pages: a request for one is sent on to `relay.example.org` (the Play host's name without `play.`;
set `K2C_RELAY_SITE_HOST` if your site's host is named differently). Decide this before players keep browser saves: they belong to the origin, and moving
the Play page later leaves them behind.

If players use a browser player page on another origin than the relay's, list that origin in
`K2C_RELAY_ALLOWED_ORIGINS` (the game itself sends no `Origin` and is always accepted).

**Optional accounts and cloud saves.** Off by default: the server then keeps nothing and the site
says it has no accounts. Players who want their kingdoms on your server can register, and you
manage them on the Users page; nobody needs an account to play, download or use the relay, and no
game file is served to anyone (`accounts.md` has every detail, what is stored included). To switch
them on:

1. The Play page may stay at `/play/` on the same host: the game runs there in a sandboxed frame
   with an opaque origin, and the session cookie is sent with `/api/v1/` only. What that leaves
   open is in `accounts.md`, "The Play page on the same host"; a Play host of its own (above) stays
   optional.
2. `.env`: `K2C_RELAY_ORIGIN=https://relay.example.org` (the site's public origin); optionally
   `K2C_RELAY_REGISTRATION=closed` (only admins create accounts).
3. Start with the accounts file, which adds the data volume (the container stays read-only
   otherwise) and `K2C_RELAY_DATA=/data`:

   ```sh
   docker compose -f docker-compose.yml -f docker-compose.accounts.yml up -d --build
   docker compose -f docker-compose.yml -f docker-compose.accounts.yml exec relay /relay account bootstrap NAME
   ```

   The second line makes the first admin and prints a one-time link to set its password (there
   is no default account or password). Open it within 72 hours.
4. Back up the volume while the server runs:
   `... exec relay /relay backup /data/backup.db`, then copy the file out with `docker cp`.

Proxy settings stay as above; the account API is at `/api/v1/` on the same hosts. The server
writes a log line for account events with the account's name and the address shortened to /24 or
/48; tell your players so (the site says it in the FAQ, under "What does this server keep about me?").

## 5. What players type

In the patcher's **Server** step (phone and PC alike), replace `k2c.911bob.dev` with your
server's name:

| Server | Players type |
| --- | --- |
| open, behind the proxy | `relay.example.org` (or `wss://relay.example.org`) |
| closed | `KEY@relay.example.org` |
| another port, no proxy | `ws://192.168.1.10:8080` |

The **Check** button reads `/healthz`: "Reachable, version X", for a closed server without a key
typed "This server needs a key", and it refuses an address that answers but is not a K2C Port relay
(no `"service":"k2c-relay"`) or speaks another relay protocol. The address is built into the
game without the key: a key is never baked into a build. On a closed server each player types
`KEY@relay.example.org` once in the game's network panel, which keeps it; players can change the
address there later too. A game connects to the address without the key and sends the key
inside its first message only, so it never appears in a proxy's access log.

## 6. Running it well

- **Logs** are JSON on stdout, kept by Docker at most 3 × 10 MB. At the default `info` level
  addresses are masked and join codes and keys never appear; do not use `debug` on a server
  strangers use (`K2C_RELAY_PUBLIC=1`, the compose default, refuses it).
- **Metrics**: `K2C_RELAY_METRICS=1` and scrape port 8080 from inside the host; block `/metrics`
  at the proxy.
- **STUN** for the direct path between players: `services/stun/` (UDP 3478), announced with
  `K2C_RELAY_STUN`. Without it players on different networks still play, over the relay.
- **Limits** for a small private server can stay as they are. For a busy open server, watch
  `k2c_relay_shaped_waits_total` and `k2c_relay_slow_consumer_disconnects_total`; see `relay.md`
  for what each limit does.
- **Every peer of one game uses the same game version and patch.** The relay refuses a joiner
  whose version tag differs from the host's and tells both sides who has to update.
