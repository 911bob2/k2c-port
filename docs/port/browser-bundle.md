# The browser file (`.k2cweb`) and the play page

The public site must let a player play the browser
build without the server ever holding game files. The patcher writes **one file**, the player
opens the site's Play page on any computer, picks that file with an ordinary file chooser, and the
game runs from it. Nothing is uploaded.

| Part | File |
|---|---|
| Writer and checker | `k2c/webbundle.py` (`python -m k2c.webbundle make / verify / info`) |
| Play page | `apps/site/play/index.html`, `k2c-play.js`, `k2c-play.css` |
| Reader (page and worker share it) | `apps/site/play/k2c-bundle.js` |
| The game frame's host | `apps/site/play/k2c-stage.js`, `k2c-saves-db.js`, `k2c-play-cloud.js`; in the frame `port/web-shell/page/k2c-host.js` |
| Keep and check worker | `apps/site/play/k2c-import.js` |
| Game page | `port/web-shell/page/`, served by the site at `play/game/`, in a sandboxed frame |
| Tests | `tests/unit/test_webbundle.py`, `tests/integration/test_web_bundle.py` |

The game page runs in a sandboxed frame at `play/game/`, the Play page is its host, and the reader
is in `apps/site/play/`.

## The file

- **A zip, every entry stored** (method 0), no data descriptors, no encryption, no comments, fixed
  time stamps (1980-01-01), names in UTF-8 (flag bit 11). Any entry is a byte range of the file:
  the page reads it with `File.slice(start, end)` without unpacking or copying anything. Any zip
  tool opens the file, which helps when something goes wrong.
- **The first entry, at offset 0, is the manifest `k2c-bundle.json`.** The page reads the first
  4 KiB, finds the manifest, and can say what the file is before it looks at the end of the file.
  That is how it tells a copy that was cut short (manifest present, size wrong) from a file that
  is not a bundle at all.
- **Then the build's files with their paths in the build folder**: `k2c-build.json`, `code/…`,
  `data/…`, `StreamingAssets/…`, `audio/…` (in that order). The page files (`index.html`,
  `k2c-loader.js`, …) are not in it: the page is the site's.
- **Zip64** records are written where an offset, a size or the entry count needs them (an entry
  field holds `0xFFFFFFFF` and the value is in the Zip64 extra field; the end of the file then has
  the Zip64 end record and locator). Readers accept Zip64 at any size; the tests force it on small
  files (`zip64_limit=0`), and Python's `zipfile` reads those too. A file over 4 GiB is written with
  a warning, not refused: it does not fit on a FAT32 USB stick. Today's build is 1.66 GB.
- **Extension `.k2cweb`.** Not `.zip`: Windows' reflex for a zip is "Extract all", which would turn
  one file into 3,671 and make the page useless; a distinct name also lets the file chooser filter
  (`accept=".k2cweb"`) and matches the game's own `.k2csave`. It is still a zip inside, on purpose.
- The writer writes `<out>.part` and renames it when complete, so a half-written file never
  carries the final name. The same build gives the same bytes.

### The manifest

```json
{"format": "k2c-browser-bundle", "bundle": 1, "build_format": 1,
 "game_version": "2.5.0", "patch_version": "0.1.0", "protocol": 1,
 "server": "wss://relay.example.org/v1/ws", "unity": "6000.3.8f1",
 "textures": ["plain", "astc"], "compressed": "gzip", "file_bytes": 1658345078,
 "entries": [{"path": "code/k2c.f919….wasm.gz", "bytes": 22956206, "sha256": "…", "decoded": 94906507}, …]}
```

- `format` is the magic word; `bundle` is the page contract (this page reads 1); `build_format` is
  `k2c-build.json`'s `format`, which the game page's loader checks (1).
- `patch_version` is `patch_version` or `port_version` of `k2c-build.json`; `protocol` is
  `k2c-build.json`'s `protocol` when the build records it, else `k2c.version.PROTOCOL_VERSION` of
  the tool that packs it (the patcher packs right after building); `server` is the build's
  `config.K2C_RELAY_DEFAULT`.
- `file_bytes` is the size of the whole file. The manifest's own length changes the layout, so the
  writer lays out, writes the size in, and repeats until it stays (two rounds).
- Each entry: its size and SHA-256 as stored, and `decoded` (the size after decompression) for a
  stored `.gz`. The manifest itself is covered by the CRC-32 in its local header. For today's build
  the manifest is 482 KB (3,670 rows).

### Pre-compressed files: stored as `.gz`, decompressed in the game frame

The build has the wasm and the framework as plain, `.gz` and `.br`, and the data pack parts only
as `.bin.gz`. The browser cannot be made to apply `Content-Encoding` to a response a script
makes up, so a `.gz` entry is either stored decompressed or decompressed in the page. Rule
(`k2c/webbundle.py`, `collect`): `.br` is never taken; a `.gz` is taken instead of its plain file
when the plain file is at least 1 MiB or does not exist; else the plain file. With `--plain` every
file is stored decompressed. The game frame answers a request for `N` from entry `N`, or from
`N.gz` piped through `DecompressionStream('gzip')`, which also checks the gzip CRC-32 and length,
so the code and the data pack are verified on every load for free.

Measured with a full browser build of game 2.5.0 (headless Chrome with the GPU on this PC, warm disk cache, median of
three runs):

| | file | loader done downloading (ms after the game page starts) | pick to running | peak private memory (all / tab) |
|---|---|---|---|---|
| `.gz` entries (default) | 1.66 GB | 713-813 | 2.9 s | 3,082 / 2,952 MiB |
| `--plain` | 1.78 GB | 264-309 | 2.5 s | 3,184 / 3,054 MiB |

Decompressing about 180 MB costs about 0.45 s here. Chosen: **`.gz`**. The file is 120 MB smaller,
and at start the page reads 108 MB of it instead of 210 MB: on a USB 2 stick (20 to 30 MB/s, the
school case) that is 3 to 5 s saved, far more than the decompression costs; the free integrity
check is the other gain. `--plain` stays as an option.

## Making and checking

```
python -m k2c.webbundle make dist/web kingdom.k2cweb      # [--plain]
python -m k2c.webbundle verify kingdom.k2cweb             # structure, CRC-32 and SHA-256 of every entry
python -m k2c.webbundle info kingdom.k2cweb               # the version line, from the manifest only
```

Standard library only (the phone patcher runs it under CPython 3.14). Two passes: the first reads
every file once (size, CRC-32, SHA-256; a `.gz` is also decompressed once, which checks it and
gives `decoded`), the second writes. Memory stays at a few MiB (1 MiB pieces). Progress on
standard output as `@progress <done> <total> <text>` (texts "Reading the build", "Writing the
browser file", "Checking the browser file", "Done"), at most two lines a second. The build folder
is checked first: `k2c-build.json` of format 1, and every file it and the pack indexes name. For
a full build of game 2.5.0: make 13 s, verify 2 s (warm cache).

## The play page

`/play/` (`apps/site/play/index.html`) is a site page with the menu. The player:

1. **Picks the file**: "Pick the file" (Chromium: `showOpenFilePicker`, so the browser can
   remember the file; elsewhere the `<input type="file" accept=".k2cweb">`), or drops it anywhere
   on the page. Picking each visit is the first-class path and works everywhere.
2. The page reads the manifest and the central directory (two small reads, 0.2 s for the real
   file), with a progress bar, and shows File, Game ("Kingdom Two Crowns 2.5.0, patch 0.1.0,
   protocol 1, server relay.example.org") and Size, or one line for each problem:

   | Case | Line |
   |---|---|
   | not a zip, or a zip without the manifest first | This is not a K2C Port browser file. Pick the file that ends in .k2cweb. |
   | cut short | The file is incomplete: it has 995.0 MB of 1.66 GB. Copy it again. |
   | larger than written | The file is larger than the patcher wrote it. Copy it again. |
   | central directory or manifest damaged, entries missing | The file is damaged. Copy it again from where the patcher saved it, or make it again. |
   | `bundle` or `build_format` newer than the page | This browser file was made by a newer patcher than this page knows. Reload the page; if this stays, the site has not been updated yet. |
   | older | This browser file is older than this page reads. Make a new one with the patcher. |
   | the file moved or changed after picking | The browser file can no longer be read. Pick it again. |
   | "Check the file" finds a part that differs | The file is damaged: 1 part differs from what the patcher wrote. Copy it again, or make it again. |

   Under the lines, a quiet line with what the file says it is (when it has a manifest) and the
   technical detail. The quick reading checks the structure only; **Check the file** reads every
   entry and compares its SHA-256 (in a worker; 1.66 GB in 7.4 s here).
3. **Play** shows the game page in a sandboxed frame that fills the window; the rest of the page
   steps aside.

**Keep on this computer** (offered when `navigator.storage.estimate()` leaves the file's size plus
256 MB free, and the origin private file system exists): a worker copies the file into
`bundles/<name>.k2cweb` of the origin private file system with `createSyncAccessHandle`, 8 MiB at a
time, then checks the **copy** entry by entry (SHA-256), then writes `bundles/kept.json`, which
marks the copy as complete; only then are older kept copies removed (one kept copy at a time). On
a full disk (`QuotaExceededError`) the partial copy is deleted and the page says "There is not
enough room to keep the file on this computer." After keeping, the page asks
`navigator.storage.persist()`. Next visits show "Kept on this computer" with the version line,
**Play** and **Remove** (a dialog: "Keep it" / "Remove"; the kingdoms stay). Measured: copy and
check 20 to 28 s for 1.66 GB (two runs); from the kept copy to the running game 2.5 to 2.8 s.

**Remembering the file** (Chromium's File System Access): the handle from `showOpenFilePicker` (or
from a drop, `getAsFileSystemHandle`) is stored in IndexedDB `k2c-play`; the next visit shows "Last
file" with **Open again**, which asks for read permission once (one click) and reads it. A file that
moved: "The file is no longer where it was. Pick it again."

### The game frame: the game page sandboxed, the Play page its host

The game page (`port/web-shell/page/index.html` and its scripts) is served by the site at
`/play/game/`. The Play page puts it in a frame
`<iframe sandbox="allow-scripts allow-pointer-lock allow-orientation-lock" allow="fullscreen *; autoplay *; gamepad *">`,
without `allow-same-origin`. The allow lists say `*` because the frame's origin is opaque: it is
not the `src` origin a plain `allow="fullscreen"` grants, and Firefox then refuses full screen and
gamepads. The server sends `/play/game/` with the same sandbox in its policy (below), so the page
is sandboxed also when opened on its own. The browser gives the frame
an **opaque origin** (`self.origin` is `"null"`; `location` is still `/play/game/`): it cannot reach
the Play page, the site's storage, cookies or account pages (`docs/services/accounts.md`, "The Play
page on the same host"). The Play page (`apps/site/play/k2c-stage.js`) is the frame's host; the
frame's first script, `k2c-host.js`, is the other end. They talk by `postMessage` only, in
messages `{k2c: 1, type, id, ...}`:

| From the frame | The Play page answers |
|---|---|
| `hello` | `welcome {saves}`, once the cloud saves had their say (`docs/port/cloud-saves.md`): the game's save database as it keeps it (below), or nothing |
| `file {path}` (`k2c-build.json`, `code/`, `data/`, `audio/`, `StreamingAssets/` only) | `{found, blob, gzip, mime}`: a `Blob` slice of the picked file, nothing copied |
| `store {db: '/idbfs', ops}` | `{}` once the operations are written to its own IndexedDB, or a refusal (the game then sees its transaction fail) |
| `download {name, bytes}` (a `.k2csave` name, up to 64 MiB, after the player used the page, at most one every 5 s) | `{}` after a download link was clicked in the Play page |
| `state {data_path}` | nothing: the game's save folder, for the cloud saves |

The Play page reads a message only from its own frame's window (`event.source`) and checks every
field; anything else is refused. The frame takes answers only from its parent.

- **The game's files.** `k2c-host.js` wraps `fetch` for those paths: it asks the Play page, then
  answers like a server: `200` with `Content-Type` by extension (`application/wasm`, so streaming
  compilation works; `text/javascript`, `application/json`, `audio/ogg`, ...), `Content-Length`;
  a `.gz` entry piped through `DecompressionStream('gzip')`, which also checks the gzip CRC-32 and
  length, so the code and the data pack are verified on every load for free; a single `Range`
  `206` with `Content-Range`, an unsatisfiable one `416`; `HEAD`; `404` for anything the file does
  not hold. The query string is ignored (the loader adds `?<time>` to `k2c-build.json`). The loader
  takes the framework and its other scripts as `blob:` URLs of those answers
  (`k2cHost.scriptUrl`); the engine, the audio library's short clips and `StreamingAssets` use
  `fetch`. The long clips are streamed by media elements (`element.src = 'audio/…'`): a media
  element given one of the game's files gets a `blob:` URL of its entry instead, made in the frame
  (a slice of the picked file, nothing copied), and its `play()` and `load()` wait for it. Without
  that the element would ask the server, which has no game files, and a clip from another origin
  plays silent through the audio graph.
- Before answering, the Play page reads one byte of the slice, so a file that was moved or changed
  gives a refusal now rather than a broken stream later, and the Play page closes the game and
  says "The browser file can no longer be read. Pick it again."
- **Saves.** An opaque origin has no IndexedDB of its own (opening one throws `SecurityError`), so
  `k2c-host.js` gives the engine one in memory, filled from the `welcome` message: every
  transaction runs in the frame as IndexedDB's do, and one that writes sends its operations to the
  Play page and completes only when the Play page has stored them (`k2c-saves-db.js`: the
  database `/idbfs`, version 21, store `FILE_DATA`, the engine's own layout). Saves from before
  the frame was sandboxed are in that same database, so they are found as they were. The engine's
  save folder is named from the game page's address, which stays `/play/game/`, so saves survive
  new bundles. The game's "Load from a file" reloads only the frame; the picked file is kept.
- **Save to a file.** The frame cannot download by itself (no `allow-downloads`); it hands the
  archive to the Play page, which makes the download.
- **The game page on its own** (top-level `/play/game/`) has no file and no host: it goes back to
  `/play/`.
- **What still works in the frame:** the keyboard once the frame has the focus (the Play page
  focuses it), gamepads (`gamepad *`), audio (`autoplay *`), WebAssembly, `blob:` workers, WebRTC,
  the relay's WebSocket (it sends `Origin: null`; the relay accepts that when it serves the Play
  page, `docs/services/relay.md`, "Browser clients") and the update check (`release.json` is
  readable from any origin), checked in headless Chrome 158 and headless Firefox 162, with the
  real game running in the frame in both (Firefox: 3.6 s from Play). Full screen (`fullscreen *`) and pointer lock (`allow-pointer-lock`)
  are allowed by the frame's policy (`document.fullscreenEnabled` is true in both browsers); the
  frame, not the Play page, goes full screen, so the Play page's own notices are hidden meanwhile.
  The switch itself was not seen: headless Chrome refuses every full-screen request from a frame
  ("not granted", the same in a plain same-origin frame) and headless Firefox refuses it even at
  the top level.

**Why a sandboxed frame and not a service worker.** Until this change a service worker answered
the game page's requests and the game ran with the site's origin: a picked file could reach the
account session in the same origin, which needed a page key kept per tab and made players sign in
again in every tab. A sandboxed frame takes the file's code out of the origin altogether, so the
session can be an ordinary persistent cookie. It cost a host script in the frame instead of an
unchanged loader: the framework comes from `blob:` URLs, and the engine's IndexedDB is the Play
page's copy. A second host name would also separate the origins, but asks every server to run one.

## Content-Security-Policy

The relay's web root sends these headers (`services/relay/internal/web/web.go`; the table of every
header by path is in `docs/services/relay.md`, "Headers by path"). For `/play/` and everything
under it except `/play/game/` (the Play page and its keep-and-check worker):

```
default-src 'none'; script-src 'self'; worker-src 'self'; frame-src 'self';
connect-src 'self'; img-src 'self' data:; style-src 'self'; font-src 'self';
base-uri 'none'; form-action 'none'; frame-ancestors 'none'
```

with `X-Frame-Options: DENY`; and for `/play/game/` and below (the game page), a sandbox first and
the game's needs after it, framed by its own origin only:

```
sandbox allow-scripts allow-pointer-lock allow-orientation-lock;
default-src 'none'; script-src 'self' blob: 'wasm-unsafe-eval'; worker-src blob:;
connect-src 'self' blob: wss: https:; img-src 'self' data: blob:; media-src 'self' blob:; style-src 'self';
font-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self'
```

with `X-Frame-Options: SAMEORIGIN` and `Cross-Origin-Resource-Policy: cross-origin` (the frame's
opaque origin loads the page's own files). The rest of the site keeps `frame-ancestors 'none'`.

- The Play page runs no game code: `script-src 'self'` without `blob:` or WebAssembly,
  `connect-src 'self'` (its own files, the API, nothing else), `worker-src 'self'` for the
  keep-and-check worker, `frame-src 'self'` for the game frame.
- `sandbox ...` on the game page: an opaque origin wherever the page is opened, with the same
  rights as the frame's `sandbox` attribute (scripts, pointer lock, screen orientation; no
  `allow-same-origin`, popups, top navigation, forms, modals or downloads).
- `script-src 'self' blob: 'wasm-unsafe-eval'`: the game page's own scripts, the framework from a
  `blob:` URL of the Play page's answer, WebAssembly. No `'unsafe-eval'`. `worker-src blob:` for
  the engine's workers.
- `connect-src 'self' blob: wss: https:`: the game's own requests (`blob:` for its scripts' data);
  the relay, which the player may choose (any `wss:` host); and the release file
  (`/release.json`, readable from any origin). `wss:` already reaches any host, so `https:` gives a
  bundle no new way out.
- `frame-ancestors` by path: the Play page frames the game page; nobody frames the Play page.
- Measured with the test server of `tests/integration/test_web_bundle.py` (the same headers): no
  policy violation and no console error while picking, playing, keeping and removing. Measured with
  the relay itself serving the folder of `python -m k2c sitebuild`
  (`tests/integration/test_site_relay.py`): the site's pages and the Play page load with no console
  error and no violation, the game frame gets its files from a picked file, and with
  `K2C_RELAY_PLAY_HOST` the Play page moves to its own host and loads clean there.

The Play page's own meta element repeats its policy without `frame-ancestors` (a meta element
cannot carry it).

## Security: a bundle is code, kept out of the site's origin

`framework.js` is JavaScript and the wasm is code. Anyone can make a bundle (it is the patcher's
output), and a checksum or a signature in it would prove nothing: each player builds their own. So
a bundle's code runs only in the sandboxed game frame, with an opaque origin.

What a hostile bundle **could** do there: read, change or delete the game's saves the Play page
keeps for it (and so, with cloud saves on, upload over the account's saves; the server keeps 10
revisions to restore from); show anything in the frame, which fills the Play page under the
site's address (phishing); open WebSockets and `https:` requests to any host and send the saves
there; ask for one save download every 5 seconds once the player used the page. What it **could
not** do: read or change the Play page, the site's pages, `localStorage`, `sessionStorage`,
IndexedDB, the kept copy, the remembered file handle or cookies (all another origin's); open a
window, navigate the tab, submit a form; use the account session (its requests are cross-site:
no cookie, and the API refuses them); register a service worker; read other sites' data or any file
on the computer other than the picked one. The measures and what remains are in
`docs/services/accounts.md`, "The Play page on the same host".

What the page does besides: the policy keeps code and requests on this origin (relay WebSockets
and `release.json` aside); the page says once "Only open browser files you made with the K2C Port
patcher."; saves can be exported to a file from the game's menu.

**A separate Play host** (for example `play.<host>`, one more proxy host to the same container) is
optional: the relay serves `/play/` there with `K2C_RELAY_PLAY_HOST` (`docs/services/relay.md`, "A
separate Play host"), the address bar then tells the Play page from the site, and the Play page's
own storage (the kept copy, saves, the remembered file) is that host's. Saves live per origin:
moving the Play page to or from a Play host later leaves the browser's saves behind on the old
one (export them first). On a separate origin the Play page's menu links (relative) are redirected
by the relay to the site's host (`K2C_RELAY_SITE_HOST`).

## Where the pieces live

- The web root: `python -m k2c sitebuild <folder>` (`k2c/sitebuild.py`) copies `apps/site/` and
  `port/web-shell/page/*` (the files `k2c/webgame.py` lists as `PAGE_FILES`) to `play/game/`; no
  game files, no build output. The server image is made with the same command.
- The web root's headers: `services/relay/internal/web` (the policies above by path); `.k2cweb`
  files are never served (the site has none, and `sitebuild` leaves them out).
- Both patchers (`k2c/phonebuild.py`, `k2c/pcpatcher.py`, `k2c/patcherbundle.py`): after a browser
  build, `webbundle.make(<dist/web>, <out>.k2cweb)`, passing the `@progress` lines through (the PC
  patcher has no browser build yet).

## Proof and tests

- `python -m unittest tests.unit.test_webbundle`: the writer and checker on a made-up build (no
  game files): plain zip readable by `zipfile`, manifest first, `.gz` choice, `--plain`, same bytes
  twice, Zip64 forced, progress lines, refusals, a cut-short file, a changed byte, a foreign zip, a
  newer format, the command line.
- `K2C_RUN_WEB=1 python -m unittest tests.integration.test_web_bundle.PageLogic`: the page and the
  game frame in headless Chrome against bundles from the made-up build: the reader's pure
  functions, a good file and its Zip64 twin, the refusal lines, the check finding a changed byte,
  the frame's answers from the picked file (gzip entries decompressed, ranges, `416`, `HEAD`,
  `404`, types, the manifest not served), the frame's origin `null` without the Play page's
  storage, cookie or document, the game page alone going back to `/play/`, and these policies in
  this document.
- `K2C_RUN_WEB=1 python -m unittest tests.integration.test_site_relay`: the relay built from
  `services/relay/` serving the folder of `python -m k2c sitebuild`, in headless Chrome: the
  site's pages and the play page with no console error and no policy violation, the game frame
  getting its files from a made-up file, the headers by path; with
  `K2C_RELAY_PLAY_HOST=play.localhost:<port>`, the redirect to the Play host, the play page clean
  there, and the site's pages 404 on it. With `K2C_BUNDLE_BUILD` (or `K2C_WEB_BUILD`) also the real
  game from a picked file on the relay's play page (`RealGame`).
- `python -m unittest tests.unit.test_sitebuild`: what the web root holds and leaves out, and that
  the relay's policies, this document, `docs/services/relay.md` and the site's meta policy agree.
- `K2C_BUNDLE_BUILD=<dist/web> [K2C_BUNDLE_FILE=<a .k2cweb of it>] [K2C_BUNDLE_RUNS=3] python -m
  unittest tests.integration.test_web_bundle.RealBuild`: the plain-files baseline, playing from the
  picked file in the game frame with the game's sound clips fetched through the Play page, keeping
  and removing, a foreign, a cut-short and a
  damaged file, and screenshots of the first screen with software GL (headless Chrome with the GPU
  captures a black canvas). Numbers and screenshots go to `work/public/play/proof/`.

Measured on this PC (a full build of game 2.5.0, 3,671 entries; headless Chrome, GPU; warm disk cache;
medians of three runs; peak memory sampled about once a second, so short peaks may be missed):

| | Plain files (`k2c.webserve`, gzip encoding) | From the picked file |
|---|---|---|
| To the running state | 2.7 s from navigation | 2.9 s from the pick (0.2 s of it reading the file) |
| Loader done downloading | 917-1,100 ms | 713-813 ms |
| Peak private memory, all processes / tab | 2,935 / 2,815 MiB | 3,082 / 2,952 MiB (+147 / +137) |

Again with the game in the sandboxed frame (2026-12-09): plain files 2.3 s to running, loader done
at 916 ms, 3,015 / 2,893 MiB (one run); from the picked file 2.4 to 2.6 s from Play, loader done at
580-592 ms, 3,030-3,118 / 2,902-2,986 MiB (four runs; in one of them the all-process peak read
6,700 MiB with the tab at 2,951 MiB, not explained, and the range is of the other three). 13 long clips streamed from `blob:` URLs and 40 more
fetched through the Play page, none failed. The frame costs no measurable time.

## Not verified

- Safari and Edge, and Firefox beyond one headless start of the game in the frame (by a script
  over WebDriver BiDi, not a test of this tree); phones and tablets (Android's file chooser and
  `accept=".k2cweb"`; 1.7 GB files on phones); Safari's strictness about `206` answers.
- Managed school machines: policies that block site data, quotas, cold disks and USB sticks (all
  numbers above are with the file in the disk cache).
- The remembered-file path (`showOpenFilePicker`, "Open again", permission prompts) and real drag
  and drop: they need a person's click; the tests hand the file over through the file input.
- Two tabs playing at once: each Play page keeps the same save database, and the last write wins.
- A person's click on "Save to a file" in the game's menu with the real game (the Chrome test hands
  an archive over through the frame's `k2cHost.download`, as that button does, and finds the file).
- Full screen and pointer lock in a browser with a window (headless browsers refuse the request).
