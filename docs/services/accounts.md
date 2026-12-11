<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->

# Accounts and cloud saves (optional)

A K2C Port server can keep accounts, for one purpose only: **cloud saves**. Nobody needs an account to
download a patcher, read `release.json`, play in the browser or play online: the relay stays open
to everyone (D34). A player who wants their kingdoms on the server registers; a player who chooses
"Play without an account" keeps everything on their own device and the game, the Play page and the
site make no account request for them. Decision: D39 in `docs/decisions.md`.

The server is the relay's own Go program (`services/relay/`, `internal/accounts`, `internal/store`).
Accounts are **off** unless the server has a data folder (`K2C_RELAY_DATA`); without it the relay
stays stateless and writes nothing, as before. No game file is served to anyone, whatever the role.

## Roles

Two roles:

| Role (API name) | Cloud saves | Users page | Game files |
| --- | --- | --- | --- |
| Admin (`admin`) | yes | yes | none: the server has none |
| External user (`external-user`) | yes | no | none |

Visitors register themselves as external users. Admins create accounts (the form's default role is
external user), and the first admin is made by a command on the server (below).

## What is stored, and nothing else

In one SQLite file in the data folder (`k2c-accounts.db`, mode 0600, WAL, secure delete on):

- **Accounts**: the name, the role, an argon2id hash of the password (64 MiB, 2 passes; never the
  password), disabled or not, when it was made and how (registration, an admin, the command), when
  the password was last set.
- **Session records**: for each signed-in browser, a SHA-256 of the cookie's token, when it was made,
  when it was last used (to the hour), when it ends, and a label such as "Chrome on Windows" taken
  from the User-Agent (the string itself is not kept). For each linked game or Play page: a SHA-256
  of its token, its name (the phone's model, or "Chrome on Windows" for a Play page), when it was
  linked and last used. One-time links and link codes: a SHA-256 of the token and when it ends.
- **Saves**: each account's `.k2csave` archives (the game's own files, D13), at most 10 revisions,
  with their size, SHA-256, what the archive says about itself (game and port version, file list)
  and the kingdoms' summary (slot, day, island, cheated).
- **One setting**: whether registration is open.

No e-mail address, no IP address, no device identifier, no analytics, no tracking of any kind. The
server's log (stdout, kept by Docker at most 3 × 10 MB) records account events (registered, signed
in, failed sign-in, link code used, save uploaded, admin actions) with the account's name and the
client address shortened to /24 (IPv4) or /48 (IPv6), as the relay's own lines do; never a password,
a token, a link, a code or save contents. Deleting an account deletes all of the above that belongs
to it at once (the rows cascade; secure delete overwrites the freed pages).

## Settings

| Variable | Default | Meaning |
| --- | --- | --- |
| `K2C_RELAY_DATA` | empty | The data folder. Empty: accounts off, nothing written. In the image: `/data`, a volume. |
| `K2C_RELAY_WEB_ROOT` | (required with data) | The site's folder (in the image: `/web`, built in); the account pages are part of it. |
| `K2C_RELAY_ORIGIN` | (required with data) | The site's public origin, e.g. `https://k2c.example.org`: requests that change something must come from it, and one-time links are written with it. |
| `K2C_RELAY_PLAY_HOST` | empty | Optional: a host name of its own for the Play page (below). Empty: the Play page stays at `/play/` on the site's host. |
| `K2C_RELAY_REGISTRATION` | `admin` | `admin`: admins open and close registration on the Users page (open at first). `closed`: closed, and the page cannot open it. |
| `K2C_RELAY_SAVE_MAX_BYTES` | 4194304 | The largest save archive taken (1 KiB to 16 MiB; real save sets are about 50 KB). |
| `K2C_RELAY_SAVE_QUOTA_BYTES` | 16777216 | The most one account's kept revisions hold together; past it the oldest revisions go first, never the current one. |
| `K2C_RELAY_SAVE_TOTAL_BYTES` | 4294967296 | The most every account's saves hold together; an upload past it is refused (507, the saves stay on the device). 0: no bound. |
| `K2C_RELAY_MAX_ACCOUNTS` | 5000 | The most accounts the server keeps; registration and Create are refused past it. |
| `K2C_RELAY_HASH_CONCURRENCY` | 2 | Password hashes running at once (each takes 64 MiB while it runs). |
| `K2C_RELAY_DEV` | 0 | Allows an `http://` origin on localhost or a loopback address, for tests and local development only. |

The server refuses to start with a setting of the accounts but no data folder, or with a data
folder but no origin or no web root.

## The session: a cookie for the API only

- The session cookie is `__Secure-k2c`: `Secure`, `HttpOnly`, `SameSite=Strict`, no `Domain` (this
  host only), `Path=/api/v1/` and persistent (`Max-Age` up to the session's end: 30 days after the
  last use, 180 days at most). The browser sends it with API requests only, never with a page, a
  script or a file of `/play/`. The server keeps only a hash of its token.
- The cookie is the session: a new tab, a browser restart and the Play page are signed in as long
  as it lives. **Sign out** ends it on the server and clears it; an admin's "sign out everywhere",
  a password change and a disabled or deleted account end it too, and the next request answers 401.
- CSRF: every request that changes something, and every request a browser page sends with the
  cookie, must come from the site itself. Its `Origin`, when sent, must be the site's, and
  `Sec-Fetch-Site`, when sent, `same-origin` (otherwise 403 `cross_origin`); a change must send an
  `Origin` (403 `origin_required`) and a JSON body (below). A cross-site page never gets the cookie
  sent (`SameSite=Strict`), and a form or a "simple" request cannot send JSON. The site's own pages
  need nothing extra: `fetch` with `credentials: 'same-origin'` does all of it.

## The Play page and cloud saves

On the site's host the Play page uses the site's session. One quiet line above the file picker
says where the kingdoms are kept, with at most one link, so signing in comes before the 1.7 GB
file: a visitor who has not chosen yet, on a server with accounts, sees **Sign in for cloud saves**
(the account page, which comes back to the Play page after signing in or registering). A player
who chose cloud saves and is signed in sees **Cloud saves are on: signed in as ...** and the Play
page syncs with the cookie; signed out, the line says so and offers Sign in again. A player who
chose "Play without an account" makes no request at all; the line says so and links
**Use cloud saves** (`connect.html`). On a server without accounts the line only says the
kingdoms are saved in this browser. `connect.html` says cloud saves are on for a signed-in player
and has nothing to allow.

With a **Play host** of its own (below) the Play page cannot use the site's cookie and gets a token
of its own, which reaches the saves and nothing else:

- **Use cloud saves** on the Play page opens the site's `connect.html`, where the player signs in
  (or registers) and presses **Allow**. The site asks `POST /play-link`, which makes a link code
  (10 minutes, one use) and answers the Play page's address with the code in the fragment
  (`https://play.example.org/play/#link=K7MP-3QXA`), built from the configuration only, so nobody
  can make the site send a code elsewhere. The Play page removes the fragment at once, redeems the
  code and keeps the token in `localStorage`. Without a Play host `POST /play-link` answers 409
  `same_host`.
- With that token the API answers `GET /me` and the saves (list, download, upload, restore);
  everything else answers 403 `device_not_allowed`. The account page lists the Play page as a
  linked device that can be removed, and the server keeps 10 revisions to restore from.

## The Play page on the same host: the game in a sandboxed frame

By default the Play page is `/play/` on the site's own host, the same origin as the account pages.
A browser file the player picks is code (`docs/port/browser-bundle.md`, "Security"), and anyone can
make one. It never runs in the Play page: the Play page reads the file and runs the game page
(`/play/game/`) in an `<iframe sandbox="allow-scripts allow-pointer-lock allow-orientation-lock">`,
without `allow-same-origin`. The browser gives that frame an **opaque origin** (`null`): to the
browser it is another site, though its address is the site's. The Play page is the game's host
(`apps/site/play/k2c-stage.js`): it hands the frame the file's parts, keeps the game's saves in its
own IndexedDB, does the cloud sync and makes the save-export downloads. They talk by `postMessage`
only; the Play page answers its own frame's window alone and checks every message
(`docs/port/browser-bundle.md`, "The game frame").

| Measure | What it stops |
| --- | --- |
| The game runs in a sandboxed frame without `allow-same-origin`, and `/play/game/` carries the same sandbox as a policy header (`sandbox` in `Content-Security-Policy`), also when opened alone | Script of the file reading or changing the Play page, the account pages, the site's `localStorage`, `sessionStorage`, IndexedDB and cookies: every one is another origin's to the frame and throws `SecurityError` (Chrome test `GameFrame`). |
| No `allow-popups`, `allow-top-navigation`, `allow-forms`, `allow-modals` or `allow-same-origin` | Opening a window (an account page to read), moving the Play page's tab elsewhere, submitting a form, `alert` dialogs. |
| `SameSite=Strict`, `HttpOnly`, `Path=/api/v1/` | The frame is cross-site: its requests to the API carry no cookie, and script cannot read the token anyway. |
| The API refuses `Origin: null` and `Sec-Fetch-Site: cross-site` on every browser and cookie endpoint, answers no CORS, and wants JSON for every change | A request from the frame changing anything, or reading an answer, even in a browser that sent the cookie (Go test `TestTheGameFrameCannotUseTheSession`; in Chrome every account endpoint fails with a network error or an opaque answer, and nothing changes). |
| The Play page checks each message: the sender is its own frame, the kind is one of four, the game's file paths only, the save database `/idbfs` only, well-formed records within 256 MB, an export only as a `.k2csave` name up to 64 MiB, after the player used the page, at most one every 5 seconds | Using the Play page as a proxy to anything but the game's own files, saves and one save download. |
| The account pages answer with `Cross-Origin-Opener-Policy: noopener-allow-popups`; every page and every API answer refuses to be framed | An account page opened by the Play page, or framed by anything, staying reachable from it. |
| The Play page's policy has `script-src 'self'`, no inline script, and puts text in with `textContent` only | Content of the file (names, versions) becoming script in the Play page. |

**What remains:**

- **Phishing inside the frame.** The frame fills the Play page under the site's real address. A
  hostile file can draw its own sign-in form there and send what is typed to any host (the game may
  connect to any `https:` and `wss:` host; the policy cannot narrow it). Nothing in the browser
  tells that form from the site's. The account pages are never shown inside the Play page, and the
  Play page says to open only browser files made with the K2C Port patcher. An admin should not open
  browser files from others in the browser they use for the Users page.
- **The game's own saves.** The frame gets the game's save folder, as the game must: a hostile file
  can read the browser's saves and send them away, and overwrite them; the Play page then uploads
  what it wrote. The server keeps 10 revisions to restore from. It cannot reach the account, its
  other devices or the session.
- **A flaw in the Play page's host part.** The Play page reads the file's zip directory and the
  frame's messages. A flaw there could let the file's content act with the site's origin; the code
  evaluates nothing, checks every field and is tested with hostile messages.
- **A flaw in the browser's sandbox or process isolation.** In Chrome the frame ran in a process of
  its own (an out-of-process frame). In Firefox 162 the sandbox itself was checked (headless, the
  real game running in the frame: the same refusals as in Chrome), its process isolation was not;
  Safari was not tested at all.
- **Old browsers without `Sec-Fetch-Site` or `noopener-allow-popups`.** The checks that do not
  depend on them (`Origin`, `SameSite=Strict`, JSON bodies, the sandbox) still hold.

**A Play host of its own** (`K2C_RELAY_PLAY_HOST=play.example.org`, a second proxy host to the same
container) is an optional extra: the Play page then has another origin too, the address bar tells
it from the site, and on the Play host the API answers only what a saves token needs
(`GET /config`, `POST /devices/link`, `DELETE /device`, with a token `GET /me` and the saves);
everything else is 404 there. The game still runs in the sandboxed frame.

## Pages

Static files of the site (`apps/site/`), with the site's style sheet and policy; the API does the
checks.

| Page | What it is for |
| --- | --- |
| `index.html` | No account part and no account request: accounts are reached from the menu's Account entry and from the Play page. |
| `account.html` | Signed out: one panel, **Sign in** by default; the link **Create an account** turns it into the register form (`#register`, the same panel; closed registration says so), and **Play without an account** is a link that keeps the choice and opens the Play page (a line says when the choice was made already). Signed in: the account's name, role and use, **Sign out**, **Change the password** (the form opens below), for an admin **Users**; **Cloud saves** (download, load from a file, earlier copies to restore) with **Link a phone** (a code for the Android game); folded under **Linked devices and signed-in browsers**: the linked games and Play pages, the signed-in browsers and **Delete the cloud saves**; then **Delete this account**. |
| `admin.html` | Users (admins only): search, filter by role and state, sort; a row opens its details; Create (role defaults to External user); reset password (a one-time link shown once); disable or enable; change role; sign out everywhere; delete (type the exact name); the registration switch. |
| `set-password.html` | A one-time link from an admin, a reset or the bootstrap command: set the password, then signed in. |
| `connect.html` | The Play page's way to cloud saves (above): on the same host it says they are on once signed in; with a Play host it links the Play page. Signed out it offers **Sign in**, with Create an account and **Play without an account** (keeps the choice, then the Play page) as links. |

Their scripts are `js/api.js` (shared), `js/account-page.js`, `js/admin-page.js`,
`js/set-password.js` and `js/connect.js`.

The choice "Play without an account" is kept in this browser's own storage (`localStorage`
`k2c.accounts`, the value `local`), never in a cookie, and nothing is sent. The pages ask
`GET /api/v1/config` (no cookie, no identifier) to learn whether the server has accounts: the Play
page only on a visit before a choice was made, the account pages when they are opened. The home
page asks nothing. `python -m k2c web serve`, which keeps no accounts, answers it with
`{"accounts":false}`.

## The API

`/api/v1/` on the site's host (and the saves part on the Play host). JSON in and out; errors are
`{"error": "<code>", "message": "<words for a person>"}`. Every answer has `Cache-Control: no-store`.
No query string is read anywhere.

Requests a browser page sends with the session cookie must come from the site itself (above). Rules for
every request that changes something: the `Origin`, when sent, must be the host's own
(the site's on the site, the Play page's on the Play host), and a request with a cookie must send
it; `Sec-Fetch-Site`, when sent, must be `same-origin`; the body must be `application/json`
(`application/octet-stream` for an upload), even when empty, so a form or a "simple" cross-site
request cannot reach the API; the server answers no CORS preflight. A request whose `Host` is
neither the site's nor the Play host's is answered 421.

| Endpoint | Who | What |
| --- | --- | --- |
| `GET /config` | anyone | without accounts `{"accounts": false}` (every other `/api/` path is 404 `no_accounts`); with them `{accounts, registration: "open"/"closed", registration_pinned, password_min, password_max, name_rule, save_max_bytes, save_quota_bytes, keep_revisions, play, play_link}` (`play_link`: a Play host links a token) |
| `POST /register` | the site | `{name, password}` → `{account, role}`: an external user, signed in. 409 `signed_in` when this browser is signed in, 403 `registration_closed`, 409 `name_taken` (the same words for every taken name), 503 `server_full`, 429 |
| `POST /session` | the site | sign in `{name, password}` → `{account, role}`; 401 `sign_in_failed` for a wrong name or password alike, 429 |
| `DELETE /session` | session | sign out |
| `POST /links/check`, `/links/redeem` | the site | a one-time link: `{token}`, then `{token, password}` → `{account, role}` (signed in) |
| `GET /me` | session or token | `{account, role, capabilities, auth, ...}` |
| `PUT /password` | session | `{current, new}` → 204; every other session and device ends, this one gets a new cookie |
| `DELETE /account` | session | `{password, confirm: <the exact name>}`: the account and all its saves are deleted |
| `GET /sessions`, `DELETE /sessions/{id}` | session | the account's signed-in browsers |
| `GET /devices`, `DELETE /devices/{id}` | session | linked games and Play pages |
| `POST /link-codes`, `DELETE /link-codes` | session | a code for the game: `XXXX-XXXX`, 10 minutes, one use |
| `POST /play-link` | session | `{}` → `{url, expires}`: the Play host's address with a code in the fragment; 409 `same_host` without a Play host |
| `POST /devices/link` | anyone (the game, the Play page) | `{code, device_name}` → `{token, account, device}` |
| `DELETE /device` | token | the device unlinks itself |
| `GET /saves` | session or token | the current revision and the kept ones |
| `GET /saves/current`, `GET /saves/revisions/{n}` | session or token | the archive; `ETag: "<n>"` |
| `PUT /saves/current` | session or token | the archive; `If-Match: "<n>"` or `If-None-Match: *`; optional `K2C-Save-Summary` |
| `POST /saves/revisions/{n}/restore` | session or token | a kept revision becomes current (as a new one); `If-Match` |
| `DELETE /saves/current` | session | every revision; `If-Match` |
| `GET /admin/users` | admin | every account, the registration switch, the number of enabled admins |
| `POST /admin/users` | admin | `{name, role}` (role defaults to `external-user`) → the account and a one-time link, shown once |
| `GET /admin/users/{id}` | admin | details: sessions, devices, saves (sizes and dates, never contents) |
| `POST /admin/users/{id}/reset` | admin | the password stops working at once, sessions and devices end; a one-time link, shown once |
| `POST /admin/users/{id}/disable`, `/enable` | admin | a disabled account is signed out everywhere and cannot sign in |
| `PUT /admin/users/{id}/role` | admin | `{role}`; the account is signed out everywhere |
| `POST /admin/users/{id}/sign-out` | admin | ends every session and device link |
| `DELETE /admin/users/{id}` | admin | `{confirm: <the exact name>}`: the account and all its saves |
| `PUT /admin/registration` | admin | `{open}`; 409 `pinned` with `K2C_RELAY_REGISTRATION=closed` |

**Admin rules**: an admin cannot disable, demote, reset or delete their own account on
the Users page (409 `self`; their own password and deletion are on the Account page). The last
enabled admin cannot be disabled, demoted or deleted by anyone, also not from the command and not
by two admins disabling each other at the same moment (the check and the change are one
transaction; 409 `last_admin`). Accounts are addressed by number, so a name freed by a deletion and
taken again is a different account.

**One-time links** (`set-password.html#<token>`): 72 hours, one use, the token only in the fragment
(no server or proxy log sees it), replaced by a newer link. A password is set only by its owner:
an admin never sees or chooses one.

## Limits

| What | Limit |
| --- | --- |
| Passwords | 15 to 128 characters, no control characters, not the account's name; argon2id |
| Names | 1 to 32 letters, digits, `.`, `_`, `-`, starting with a letter or digit; compared without case |
| Failed sign-ins | 5 per 15 minutes per address and name; 20 per 15 minutes per address; 30 per hour per name, after which the name is **locked** for everyone until the bucket refills (one try every two minutes). A failure is charged before the password is checked, so a burst sent at once is checked no more often than this; a successful sign-in costs nothing |
| Registrations | 5 per 10 minutes per address, 60 per hour for the server; a taken name counts |
| Wrong link codes | 5 per 15 minutes per address, 30 per 15 minutes for the server |
| Unknown one-time links | 10 per 15 minutes per address |
| Wrong current password (change, delete) | counted with the failed sign-ins |
| Uploads | 120 per hour per account after a burst of 30; 8 being received at once (4 per account); 2 archive checks at once, 5 s each |
| Downloads | 4 at once (2 per account) |
| Sessions | 30 days after the last use, 180 days at most; device links 180 days after the last use |

Addresses count the way the relay counts them: from `X-Forwarded-For` only behind the trusted proxy,
IPv6 per /64. No captcha and no request to anyone else: the limits are the protection.

## Cloud saves

The whole save set travels as one `.k2csave` (D13): the game's global file and its island files
belong together. The server checks every upload as the PC tool and the Android app do
(`internal/savearchive`): sizes bounded from the archive's directory before anything is unpacked,
entries exactly the manifest's, every file matching its SHA-256 and holding one strict JSON object.

Revisions: an upload names the revision it started from (`If-Match: "<n>"`, or `If-None-Match: *`
when the cloud holds none). When the cloud has moved on, the answer is 412 with the current
revision, and nothing is overwritten; the player chooses ("Use the cloud copy" or "Keep this
device's copy"). Of two uploads from one revision exactly one succeeds. The server keeps the last 10
revisions within the account's quota; a restore makes a kept one current as a new revision. Revision
numbers never go back, also after "Delete the cloud saves".

The rule a client follows (the game, the Play page):

| Cloud's current | This device | Action |
| --- | --- | --- |
| none | none | nothing |
| none | a save | upload with `If-None-Match: *` |
| = the revision last in step | unchanged | nothing |
| = the revision last in step | changed | upload with `If-Match` |
| newer | unchanged (or none) | download and install, before the game starts |
| newer | changed | conflict: the player chooses |

Co-op: every device uploads only its own save set. The host's kingdom is saved by the host's game
alone; a guest's game keeps its own kingdoms and nothing of the host's
(`docs/port/coop-saves-and-players.md`, section 2), so a guest's cloud copy never holds the host's
kingdom. Cloud saves change nothing in a co-op session and are never sent to the other players.

## The game's side

Both games follow the rule above; how is in `docs/port/cloud-saves.md`.

- **Browser.** The Play page (`apps/site/play/k2c-play.js`, `k2c-play-cloud.js`) syncs the game's
  save folder, which it keeps for the sandboxed game frame, before the game starts, after every save
  and when the tab is hidden: on the site's host with the session cookie, on a Play host with its
  token as a `Bearer` header and no cookie. The sync rule is `port/web-shell/page/k2c-cloud.js`.
  A player who never chose accounts makes no account request; one who chose them asks `GET /me`.
- **Android.** The app's saves screen (the second launcher icon) has **Link to an account**: the
  server's address (the game's relay host is offered) and the code from **Link a phone** on the
  account page. The game never asks for a password. A device that was never linked makes no account
  request; a linked one checks the cloud when the game starts and uploads when it leaves the
  foreground.

## Commands

On the server (in Docker: `docker compose exec relay /relay account ...`). Links are printed and
nowhere else; they are not logged.

```
relay account bootstrap NAME   the first admin and its one-time link (refused once an admin exists)
relay account list             the accounts
relay account reset NAME       the way back in: the password stops working, a one-time link to set a new one
relay account disable NAME | enable NAME
relay backup FILE              a consistent copy of the database, while the server runs
```

There is no default password and no default account: an empty server has no admin until the
command makes one.

## Tests

- `go test ./...` in `services/relay` (the `backend` suite): `internal/accounts` (registration and its
  limits, closed and full registration, sign-in and lockout, a burst of wrong passwords, Origin and
  content-type checks, bodies, sessions and their lifetime, password change, link codes and devices,
  the cookie's attributes (`session_test.go`: persistent, scoped, no page key; requests like the game
  frame's, with `Origin: null` or `Sec-Fetch-Site: cross-site`, refused on every endpoint even with
  the cookie; a new tab stays signed in; only a Play host links a token; admins hand out links,
  visitors pick their password), the Play page on the site's host and the Play host's saves-only API, one-time links, deleting one's own account and its saves, isolation
  between accounts, every admin action, admins and themselves, the last enabled admin under a race,
  the registration switch, the bootstrap command, quotas and storage bound, upload throttling, and
  the earlier save tests: round trip, conflicts, races, checks, bounded downloads and uploads);
  `internal/store` (schema, no personal columns, secure delete, purge, backup); `cmd/relay` (the
  commands); `internal/config`; `internal/web` (`/api/` with and without accounts, the account pages' opener policy).
- `tests/integration/test_site_accounts.py` (headless Chrome against the relay built from the tree,
  `K2C_RUN_WEB=1`): the pages' flows (register, sign in, an admin creating, disabling and deleting a
  user, the account page's one signed-out panel switching between Sign in and Create an account,
  the home page making no account request, the Play page offering one Sign in link before the file,
  and no account request after "Play without an account" on the account or connect page, which
  then open the Play page);
  `PlayCloud`: signed in once, a new tab and a restarted browser stay signed in, the Play page finds
  a save in the old IndexedDB layout and uploads it, a save the game frame writes reaches the Play
  page's IndexedDB and the cloud, survives a reload of the frame and comes back in a second browser,
  sign-out turns the sync off, and a Play host's token reaches the saves only; `GameFrame`: the
  cookie as Chrome keeps it (persistent, `Path=/api/v1/`, `HttpOnly`, `Secure`, `SameSite=Strict`,
  not sent to `/play/`), the frame's origin `null`, its script failing to read cookies, storage, the
  Play page or the account endpoints, to navigate the tab or open a window, hostile messages to the
  Play page refused, nothing changed on the account, the relay's WebSocket, `release.json` and the
  keyboard working in the frame and its policy allowing gamepads and full screen; an account page
  opened from the Play page stays out of its reach.
- `tests/integration/test_cloud_java.py`: the Android app's cloud code on a desktop JVM against the
  real server.
