<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Cloud saves in the games (optional)

How the Android app and the browser game keep a player's saves in step with a K2C Port server that has
accounts (`docs/services/accounts.md`; decision D39). Cloud saves are optional: a game or Play page
that was never linked to an account makes **no** account request, and everything works as before.
Neither game ever handles a password: the Android app and a Play page on a Play host hold a token
that reaches the account's saves and nothing else; the Play page on the site's host uses the
site's sign-in, and the game it runs never sees it.

## Android

### What the player sees

**Linking.** On the site's account page, **Link a phone** shows a code like `K7MP-3QXA` (8 letters
and digits, 10 minutes, used once). On the phone, the app's saves screen (the second launcher icon,
"… saves", `SavesActivity`) has **Link to an account**. It asks for:

- **Server**: the site's address. The game's relay host is filled in when the game knows one (the
  mod reports it, below), so with the default server there is nothing to type.
- **Link code**: the code from the account page (with or without the dash, spaces or lower case).

Then a first sync runs and the screen says "Linked to NAME." and what the sync did. The answers:

| Outcome | Message |
| --- | --- |
| not 8 letters and digits | That is not a link code: it has 8 letters and digits, like K7MP-3QXA. |
| wrong, used or expired code | That link code does not work: used already, older than 10 minutes, or mistyped. Get a new one on the site. |
| too many tries (429) | Too many wrong codes. Wait a few minutes, then try again. |
| server without accounts | HOST keeps no accounts. Check the server's address. |
| no network | Could not reach HOST. Check the connection and the address, then try again. |
| no address, a bad one, plain http to a host other than 127.0.0.1, 421, 503 | a line saying so |

The saves screen then shows "Linked to NAME on HOST" and the last sync ("Saved to the cloud Today
21:40", "Loaded from the cloud …", "In step with the cloud, checked …", "Waiting for a connection",
"The server is busy; trying again after HH:mm.", a waiting cloud copy or choice, or the server's
refusal), with **Sync now** and **Unlink this device** (asks first; the saves stay on the phone).

**At app start** (linked devices only) the launcher (`StartActivity`) shows "Checking the cloud
save…" and asks the server before the game reads its saves:

- cloud newer, nothing new on the device: the cloud copy is installed (the device's copy goes to
  `Release.backup`, as with an import); a toast says so;
- new saves on the device, cloud unchanged: they are uploaded;
- both changed: "Which copy of your kingdoms?" lists both sides, with **Use the cloud copy** and
  **Keep this device's copy**. The copy not chosen stays as a safety copy: the device's in
  `Release.backup`, the cloud's as an earlier revision (the account page can restore one);
- nothing to do, no network, or no answer within 5 seconds: the game starts at once. Nothing is
  replaced after the game has started.

A device that was never linked starts the game at once, without a request.

**After the game saves** (the mod's save when the app leaves the foreground) a linked device
uploads the saves if they changed, with `If-Match`. If another device synced first (412), nothing
is overwritten; the choice comes at the next start.

Server answers: 503 and 429 wait for `Retry-After` (1 s to 1 h, default 30 s); 413 ("The saves are
larger than this server takes (N KB). They stay on this device."), 422 (the server's message) and
507 ("The server has no room for more saves.") keep the saves and are not retried until the saves change; 401 means the
device was removed on the site or the account ended: the token is forgotten, the saves stay, and
the screen says "Not linked".

### Who does what

| Java (`port/android-shell/java/org/k2c/port/`) | The mod (`port/mod/K2C.Mod/Android/`) |
| --- | --- |
| HTTPS to the API (`CloudApi`), linking (`CloudLink`), the token (`TokenStore`, `KeystoreSealer`), reading, packing and installing saves (`CloudSync`, `SaveArchive`, `SaveSummary`), the start check (`StartActivity`), the saves screen (`SavesActivity`) | two calls through JNI (`CloudAccount.cs`): `CloudBridge.gameRelay(url)` once at start and `CloudBridge.gameSaved(url)` after the background save (`AppLifecycle.cs`), both with the relay address in effect |

The mod sees no token, link state or account, and adds nothing to the relay connection: online
play is the same with or without a link. Why Java does the rest:

- **The network.** Java uses the platform's HTTPS stack and trust store, which get security
  updates with the phone; cloud saves do not depend on the game's own TLS.
- **The token.** Only Java can use the Android Keystore.
- **The saves.** They may be replaced only while the game is not running; Unity starts the game in
  `UnityPlayerActivity.onCreate`, so the check runs in a launcher activity before it, and the saves
  screen runs in its own process and stops the game before it installs anything.
- **No password in the game.** The code is made on the signed-in site and typed on the phone, so
  nobody can talk a player into approving a stranger's device.

The API address comes from the server field: `HOST`, `https://HOST` or `wss://HOST/v1/ws` all
become `https://HOST/api/v1`. Plain `http://`/`ws://` is accepted only for `127.0.0.1` (tests
through `adb reverse`); the app's network security config allows clear text there only.

### The sync rule as implemented

`CloudSync` keeps beside the saves, in `no_backup/cloud/sync.json`: the account and server it
belongs to, `base` (the revision last in step), the checksum of the save set at that moment
(SHA-256 over the file names and their SHA-256) and the last result. `dirty` is "there are local
saves and their checksum is not the one at `base`" (or there is no `base`). A link to another
account or server starts afresh. All runs go through one lock, across the game's and the saves
screen's processes.

| Cloud `current` | Local | Action |
| --- | --- | --- |
| none | none | nothing |
| none | exists | `PUT` with `If-None-Match: *` |
| = `base` | not dirty | nothing |
| = `base` | dirty | `PUT` with `If-Match: "base"` |
| ≠ `base` | not dirty | at start: download, check the SHA-256, install; elsewhere: "a newer cloud copy is waiting" |
| ≠ `base` | dirty | conflict: the player chooses |

With no cloud copy there is nothing to choose between, so the device's copy is uploaded even when
`base` is set (the cloud has none only after the account deleted its saves).

Every upload carries `K2C-Save-Summary`, built only from what the save holds: per campaign the
slot, `day` (the day the game shows), `island` and `cheated` (the port's mark); per challenge the
slot and `day`. Slots never played are left out; at most 32 entries and 4096 bytes. The server
checks it against the archive's own files (`internal/savearchive/summary.go`, cross-tested with
the Java code).

### How the token is kept

- An AES-256-GCM key in the Android Keystore, made on the first link, never leaves the device's
  keystore.
- The token is stored only sealed with it (`no_backup/cloud/device-token.sealed`: version byte,
  12-byte nonce, ciphertext and tag, with a fixed associated text); the account name and server
  are in `link.json` beside it. Both are in app-private `no_backup` storage, so neither Android's
  backup nor a save export carries them.
- The token is never in the game's preferences, a save archive or a log line. A token that cannot
  be opened (key lost, data cleared) clears the link: the player links again.

## Browser

The Play page (`apps/site/play/`) is `/play/` on the site's host (or on a Play host of its own,
optionally; `docs/services/accounts.md`, "The Play page and cloud saves"). The game runs in a
sandboxed frame there (`docs/port/browser-bundle.md`, "The game frame") and the Play page keeps
the game's saves for it, in its own IndexedDB `/idbfs` (the engine's layout, so saves from before
are found), and does the cloud sync (`k2c-play-cloud.js`):

- **On the site's host** it uses the site's session. A player who chose "Play without an account"
  makes no account request at all. A player who chose accounts asks `GET /me` once: signed in, the
  Play page says **Cloud saves are on** for the account; signed out, it offers **Sign in**. The
  session is the site's persistent cookie, so the player stays signed in across tabs and restarts
  until **Sign out**, a password change or an admin ends it.
- **On a Play host** the cookie is out of reach. **Use cloud saves** opens the site's
  `connect.html`; there the player signs in (or registers) and presses **Allow**, and the site sends
  the Play page back with a one-time code in the address's fragment. The Play page removes the
  fragment at once, redeems the code and keeps the token in `localStorage` (`k2c.cloud.token`,
  with the account's name in `k2c.cloud.account`). **Stop using cloud saves** unlinks it
  (`DELETE /device`) and forgets the token.

The sync rule is the one the Android app follows, in `port/web-shell/page/k2c-cloud.js`, applied
to the save folder of the game page (`/idbfs/<md5 of the page's address>`):

- before the game starts (the frame waits for it) the Play page asks the server; a newer cloud
  copy is installed, a changed local copy uploaded, and when both changed the player chooses in a
  dialog of the Play page;
- after every save the game makes (the frame's write reaches the Play page) and when the tab is
  hidden it uploads the saves if they changed, paced;
- with the session every request goes with the cookie (`credentials: 'same-origin'`) and no
  `Authorization`; with a token, as `Authorization: Bearer …` and no cookie (`credentials: 'omit'`);
- a 401 ends the sync and says so (signed out, or the Play page was removed on the site); the
  kingdoms stay in the browser.

A browser file the player picked runs in the frame, without the Play page's rights: it cannot read
the cookie, the token or the Play page's storage. It does get the game's own saves and writes them,
and the Play page uploads what it wrote: the server keeps 10 revisions to restore from.

## Co-op

Every device uploads only its own save set. The host's kingdom is saved by the host's game; a
guest's game keeps its own kingdoms and nothing of the host's (`docs/port/coop-saves-and-players.md`,
section 2), so a guest's cloud copy never holds the host's kingdom. Cloud saves change nothing in a
co-op session and are never sent to the other players.

## What is tested

| Test | What it proves |
| --- | --- |
| `tests/integration/test_cloud_java.py` (desktop JVM, the relay built from this tree with accounts on) | the rule above; server address → API base; the server field's host from the game's relay; the summary from a save; linking with a code from the site and the token sealed on disk; the whole rule through several revisions including both choices, the 412 after saving and a deleted cloud copy; 401 forgets the link and keeps the saves; 413 against a small limit; 507 from a full server; 503 with `Retry-After`; a silent server; a relay without accounts; a closed port; plain `ws://` to another host; the token reaches nothing but the saves. The Keystore is replaced by a file-key stand-in there. |
| `tests/js/k2c_cloud.test.js` (`tests/unit/test_web_cloud_js.py`) | the sync rule, the Bearer header without cookies or the session without a token, the choice, 401, 412, 503, 422, the pace |
| `tests/integration/test_site_accounts.py` (headless Chrome, `K2C_RUN_WEB=1`) | signed in once, the Play page syncs in a new tab and after a browser restart; an old-layout save found and uploaded; a save the game frame writes stored by the Play page, kept across a reload of the frame, uploaded and read back on the account page and in a second browser; sign-out ends the sync; a Play host's token reaches the saves only; the frame reaches nothing of the account |
| `services/relay/internal/savearchive/summary_java_test.go` | the server's summary check against the Java code |

Not tested yet: the Android path on a device or emulator (the mod's JNI calls, `StartActivity`
and the saves screen's dialogs by touch; the Java logic runs on the desktop JVM above), the
Keystore on a phone, HTTPS with a real certificate, mobile networks and a phone going offline
mid-upload, the browser path in Firefox and Safari.
