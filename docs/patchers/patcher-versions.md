# Versions and updates

The patcher knows the game version and the patch version, notices a new patch and offers to
re-patch.

## What has a version

| Thing | Example | Changes when | Who sets it |
|---|---|---|---|
| Game version | `2.5.3`, Steam manifest `8192917642263231940` of depot 701162 | the publisher updates the game | Steam |
| Patch version | `0.2.1` | we fix a bug or add a feature in the mod, the patch plans, the Java shell or the build scripts | us, semantic versioning |
| Patcher version | `0.2.1` | the app or its bundled compilers change | us |
| Protocol version | an integer | co-op peers would no longer understand each other | us, inside the patch |

The game version is the one the game shows in its menu: the constant `BuildInfo.version` in the
game's assembly, read by `k2c/gameversion.py`. The Mac app's `Info.plist` holds an older number
(2.4.7 for the copy that shows 2.5.0) and is used only when the assembly cannot be read
(`docs/decisions.md`, D38).

A patch is made for exact game versions: it lists the manifests it supports. A built game carries
both: its version name is `GAME-PATCH` (`2.5.3-0.2.0`, as the PC build already names its APK) and its
Android version code rises with every patch, so Android installs the new build over the old one and
keeps the saves (same signing key).

The game shows `GAME-PATCH` in its Mod page, and a co-op room refuses a peer whose protocol version
differs, with a line that says which side has to update.

## How a new patch reaches the player

Recommended: **one patcher, patches as small signed bundles.**

- The compilers and runtimes (about 100 MB) stay in the patcher and change rarely.
- A patch bundle is a few megabytes: the prebuilt mod, the patch plans, our prebuilt dex and shell
  resources, the build scripts, the expected-hash lists for the game versions it supports, and a
  manifest (`patch version`, supported game manifests, minimum patcher version, protocol version,
  notes for the player).
- The bundle is signed with the project's release key; the patcher holds the public key and refuses
  a bundle that does not verify. This matters more than for a download of data: the bundle's scripts
  run in the patcher and its code is built into the game.
- Where the patcher learns of a new patch is the version check below. A self-hoster serves their
  own release file and bundles; the public key can be replaced only by building the patcher.
- The patcher ships with the bundle that was current when it was built, so it works offline.

## The version check (patchers and game, from the first release)

The patchers and the game each have a version check: compare version numbers, ask at most once a day and send the last ETag, so an unchanged answer costs nothing. The
same here, with one file instead of GitHub's `releases/latest` API, because there are two versions
to report (patcher and patch):

- **The file.** `release.json`, asked at these addresses in order: a configured release address
  when one is set (the phone patcher's Advanced page, `k2c-patcher updates url`, the game's
  `--release-url`; none is built into the project's own builds), then `https://SERVER/release.json`
  on the host of the server the build is for (the server of step 4; the game: the relay address it
  plays on). There is no GitHub or other fixed address. This way a self-hoster's players are told about the
  self-hoster's versions: a self-hoster who runs an old patch with an old relay does not get "new
  version" alerts. The second address
  is tried when the first is empty, does not answer, or answers with an error or with something
  that is not a release file. Its form is in "The release file" below.
- **How often.** At start, at most once in 24 hours, with the stored ETag. Within the day the kept
  answer is used. Offline or an unreadable answer is silent: nothing is shown and the next start
  tries again.
- **What is sent.** An ordinary HTTPS GET of that file. No identifier, no version, no device data.
  The README and the patchers' own pages (the phone patcher's Advanced page, the PC patcher's
  `updates` command and user guide) say that the check exists and which address it asks.
- **Turning it off.** A switch on the phone patcher's Advanced page, `k2c-patcher updates off` (or
  `--no-update-check` for one run) for the PC patcher, and one on the game's Mod page. Off means no
  request is made.
- **What the check may do.** Only tell. The game never downloads or installs anything. The phone
  patcher downloads a patch bundle only when the player taps Update, the PC patcher only when the
  player presses Update, answers yes in the wizard or runs `updates patch` ("Patch bundles in the PC
  patcher" below); both only use one whose signature verifies with the key built into them. A wrong
  or forged `release.json` can therefore show a false notice and nothing worse.

**In the patcher:** the home card's state line and a badge ("Patch 0.2.1 available", "Patcher 0.2.1
available" with a link to the release page).

**In the PC patcher** (`k2c/pcupdates.py`, from 2026-12-09): the same check in the console program.
It asks the configured address (`updates url`, kept in `settings.json` in the patcher's folder,
`%LOCALAPPDATA%\k2c-patcher`; none by default), then `https://<host>/release.json` of the server
the last build was made for (the wizard's or the window's step 4, `build --server`; before the
first build the default `k2c.911bob.dev`; a build with `--server none` leaves only the configured
address). A build for another server makes the next start ask that server at once, and an answer
kept from the old one is not shown. The request is a plain GET with `Accept`, `If-None-Match` (the
stored ETag) and the `User-Agent` `K2C-Patcher` (the same for every copy, no version); at most
256 KiB is read, 10 s per address. The last good answer, its address, its ETag and when it came
are kept in `updates.json` beside `settings.json`. It tells a newer PC patcher
(`patcher.pc.version`, else `patcher.version`; nothing when the release has no `patcher.pc`, which
means no PC download) with its link (`patcher.page`, else `patcher.pc.url`, https only), and a
newer `games.2.5.3.patch` (its own game version's) than the patch it builds now (its own, or a downloaded bundle's):
- a patch it can apply, with a key built in to check the bundle: "Patch 0.2.1 is available. You
  have 0.2.0." (with " Patcher 0.2.1 is available too." when there is one), and **Update** beside the
  line on the window's start screen; the console's line ends "To download it: K2C_Patcher_cli updates
  patch", and the wizard asks "Download patch 0.2.1 (4.1 MB) now and build with it? [Y/n]" before
  its first step ("Patch bundles in the PC patcher" below);
- a patch that needs a newer patcher (`games.V.min_patcher`): "Patch 0.3.0 needs patcher 0.3.0 or
  newer. You have 0.2.0." with the release page, and no download;
- without a key built in (a build from source), or with no bundle it can take: "Patcher 0.3.0 is
  available, with patch 0.3.0. You have patcher 0.2.0 (patch 0.2.0).", or when no newer PC patcher
  is listed "Patch 0.2.1 is available for game 2.5.3. This PC patcher builds patch 0.2.0; no newer
  PC patcher is out yet.";
- "Patcher 0.2.1 is available. You have 0.2.0." when only the patcher is newer.

The window shows that line at the foot of its start screen with "Open the release page", which
opens the link only when clicked; the wizard and `build` print it once before they start (waiting
at most 8 s for the answer). The check itself downloads nothing; the one thing it refuses is a new
build by a patcher that is too old (see "Which patch works with which patcher" below).
`k2c-patcher updates` shows whether it is on, the addresses, which patch builds use, whether patch
downloads are possible and what the last answer says; `updates on`, `updates off`, `updates check`
(ask now), `updates patch` (download and install the patch on offer). Unit tests:
`tests/unit/test_pcupdates.py`, `tests/unit/test_pcpatches.py`.

**In the game:** the bubble shown at the title screen, once per new version and not during play:
"Patch 0.2.1 is available. Update with the K2C Port patcher." In the browser build: "Patch 0.2.1 is
available. Make a new browser file with the patcher." It is dismissed with a tap and does not come
back for that version. Comparison is by numeric parts (`v` optional, a missing
part is 0, a build with a suffix such as `0.2.1-dev` counts as older than `0.2.1`).

Co-op is covered separately by the protocol version: joining a room with a different protocol
version is refused with a line that says which side has to update, whether or not the check is on.

A new patcher release is needed only when the bundle's `minimum patcher version` says so (a new
compiler, a new stage, and for the PC patcher a change to what stays the patcher's: see "Patch
bundles in the PC patcher"). The patcher then says "Patch X needs patcher Y or newer." with a link
(see "Which patch works with which patcher" below).

The alternative, a new patcher for every patch, costs the player a 100 to 190 MB download and an
app reinstall for every bug fix, and us a full app release each time. It needs no signature
checking of bundles and no index, which is its one advantage.

## Patch bundles in the PC patcher

Decided 2026-12-10: the PC patcher does what the phone patcher does, apart from its screens. Code: `k2c/pcpatches.py` (download, checks, install,
the patch a build uses), `k2c/pcupdates.py` (the offer, `updates patch`, the wizard's question),
`k2c/pcpatcher.py` (`patch_for_build`, `run_with_patch_code`), the window's Update (`k2c/pcgui.py`,
the console program's `patch` job in `k2c/pcengine.py`).

**One bundle per game version, for both patchers; `release.json` unchanged.** The bundle
(`python -m k2c.patchbundle make`) already holds everything the PC build takes from a patch:

| In the bundle | The phone patcher | The PC patcher |
|---|---|---|
| `parts/` (the prebuilt mod and its plans, `web/` with the browser mod, our JavaScript and the game page, `java/own.dex`, `shell.apk` and `shell.json`, the notices under `apk/`, `lib/<abi>/libk2c_rtc.so`) | the stages' parts (`PatchOverlay`) | the stages' parts: the same layout as the PC patcher's own `parts/` folder, made from the same sources (`patcherbundle.make_parts` and `pcpatcher.make_parts` build the same mod, classes, shell and notices) |
| `k2c/` (the build's Python, all of it, with `k2c/data`) | first on `PYTHONPATH` | runs every stage: the stage's process drops this program's own `k2c` modules, puts the bundle's folder first on the import path and hands the stage to the bundle's `k2c.pcpatcher` (`--patch-code`, `run_with_patch_code`; no bytecode is written into the bundle's folder) |
| `patch.json` (version, game versions, `min_patcher`, protocol, notes, every file's SHA-256) | checked | checked |

What stays the PC patcher's own, from its package, whatever the bundle: the patch tool
(`parts/phonepatch`, a .NET program for the host, as on the phone where it is in the tool archive),
the key maker (`parts/java/keygen.jar`), the lists of Unity's files and of the game's files
(`unity-manifest*.json`, `game-<version>.json`: the downloads and the file check), the stage list
and the build's orchestration, the version check, the Steam sign-in and the window. A patch that
changes one of these needs a new PC patcher and says so with `min_patcher`. So no extra part and no
per-platform entry is needed: one `make` run writes the bundle both patchers take, and `make`
refuses parts the PC patcher could not build from (`patchbundle.patch_files`, `pcpatches.NEEDED`);
`patchbundle verify` says whether the PC patcher's build files are there. `games.V.min_patcher` is one
value for both patchers, which are released together with the same version (a unit test holds
`pcpatcher.PATCHER_VERSION` equal to the app's `VERSION_NAME`).

Why not a PC bundle of its own: it would hold the same files twice, need a second signature and a
second `games` entry that the phone patcher would have to ignore, and let the two patchers build
different patches of one version. Why not leave the PC patcher without bundles: a 67 MB download
and a new unpacked folder for every patch fix, which is what the bundles exist to avoid.

**The key.** `python -m k2c release --patch-key <public.pem>` builds the same public key into the
APK (`BuildConfig.PATCH_KEY`) and the PC package (`_internal/k2c/patch-key.pem`, written by
`pcpatcher package --patch-key`); `release-files.json` records `"patch_key": true` for both. A PC
patcher without a key (a build from source; there `K2C_PATCH_KEY=<public.pem>` names one for tests)
never offers a download, and neither does one whose `cryptography` package is missing. An offer
whose `bundle.key_id` names another key is not made.

**The offer** (`pcupdates.notice`, pure): the patch for this patcher's game version is newer than
the patch it builds now, this patcher is not too old (`patcher.pc.min_version`), the patch does not
need a newer patcher (`games.V.min_patcher`), and the bundle entry is usable (an `https://`
address, a size up to 64 MiB, a SHA-256, a base64 signature or none, `key_id` this patcher's or
none).

**The download** (on the player's request only): one GET of `games.V.bundle.url`, read up to its
listed size (one byte more is refused), and of `<url>.sig` when the release file carries no
signature; the `User-Agent` is the version check's `K2C-Patcher` and nothing about the player or
the computer is sent. Then, in this order, each refusing with the player's line and keeping the
patch in use: the size and SHA-256 against the release file ("The downloaded patch is not the file
the release file names."), the signature over the whole file with the built-in key ("The patch's
signature does not verify."), the manifest against the files ("The patch's files are not the ones
its manifest lists.", "A file of the patch is not what its manifest says."), `min_patcher` ("This
patch needs patcher 0.3.0 or newer."), the game version ("This patch is not for game 2.5.3."), the
patch version against the release file's, and the files a PC build needs ("The patch lacks files a
build needs: …"). The console and the window add "The patcher keeps building patch 0.2.0.".

**The install** (`pcpatches.install`): the files are unpacked into `patch/new/` in the patcher's
folder (`%LOCALAPPDATA%\k2c-patcher\patch\`), with the bundle and its signature and the manifest
last; only then the patch in use moves to `patch/old/` and the new one to `patch/current/`. If the
second move fails, the old one goes back; a run that ended between the two moves is mended at the
next start. **Every build checks the installed bundle again** (the signature with this patcher's
key, every file against the manifest) and uses it only when it is newer than the patch the patcher
carries; otherwise the carried one, with a note. So a newer PC patcher that carries a newer patch
wins over an older download, and a changed or broken download is never built. The built game is
named `GAME-PATCH` with the bundle's patch version: the version name and code come from the
bundle's `shell.json` and code, as on the phone.

**Requests** (rule 5 of `CONTRIBUTING.md`): the PC patcher's requests are the version check's GET of
`release.json` (above), the bundle's GET and, without a signature in the release file, the GET of
`<bundle url>.sig`, both at the addresses the release file names and only after the player asked;
the tool downloads of its first build (docs/patchers/pc-patcher.md) and the Steam sign-in's
(docs/patchers/pc-patcher.md, "Steam sign-in") are the player's own downloads. With the check off
(`updates off`, `--no-update-check`) nothing is offered and nothing is downloaded.

**Tested** (`tests/unit/test_pcpatches.py`, no request leaves this computer): the offer in every
case above, the refusals in their words (stub signatures in the tools venv, real ECDSA P-256 keys
made under `work/` with the system Python's `cryptography`), the download against a local HTTP
stand-in (headers, the `.sig` beside the bundle, a wrong file, a larger one, 404), the install and
its rollback when the second move fails, a halfway install mended, a changed or older or foreign-key
download not used, `updates patch` and the wizard's question, a build that takes the bundle's parts
and code and keeps the patcher's patch tool and lists, a stage process running the bundle's
`k2c.pcpatcher`, and the window's Update in a hidden window with the stand-in engine in the console
program. The code swap was also tried in a program packaged by PyInstaller 6.22.3 with
`--debug noarchive` like the patcher.
Not tried: a real release's bundle in the packaged patcher, end to end.

## Which patch works with which patcher, and the forced update

Three versions meet here (table "What has a version" above): the **game** version the publisher
sets, the **patch** version (the mod and its build scripts, delivered as a bundle to both
patchers, and inside each new patcher) and the **patcher** version (the app or the PC program, with its
compilers). The release file states two rules between them, and every patcher follows them only on
an answer its version check received (fresh, or the one kept from the daily check, from an address
it asks now). Offline, no answer, an unreadable answer or the check switched off: nothing is refused,
and the player builds as before. No new request is made for this: it is the same `release.json`.

1. **A patch needs a patcher** (`games.V.min_patcher`, written by `make --min-patcher`, the same
   value as the bundle manifest's `min_patcher`). The phone patcher compares it with its own
   version before any download: when this patcher is older, the patch is not offered for download;
   the home card's state says "Patch 0.2.0 needs a newer patcher" and both the home screen and step 5
   show "Patch 0.2.0 needs patcher 0.3.0 or newer. You have 0.2.0." with "Open the release page".
   The patcher goes on building the patch it has. The manifest's `min_patcher` is checked again
   after a download ("This patch needs patcher 0.3.0 or newer."), a second guard. The PC patcher
   does the same with the same words: a patch it can apply is offered with Update (the window),
   `updates patch` (the console) and the wizard's question; one that needs a newer patcher shows
   "Patch 0.2.0 needs patcher 0.3.0 or newer. You have 0.2.0." with the release page and is not
   downloaded; the manifest is checked again after the download.
2. **A patcher may be too old to build** (`patcher.min_version`, or for one platform
   `patcher.android.min_version` / `patcher.pc.min_version`, which take its place; written by
   `make --min-version`, `--min-version-android`, `--min-version-pc`; none by default). A patcher
   older than it starts no new build and says "This patcher is too old. Get patcher 0.3.0 to build;
   you have 0.2.0." (the platform's newest patcher in the release when it is at least the least
   one, else "Get patcher 0.3.0 or newer"), with the link to the release page:
   - the phone patcher: on the home screen (state "Patcher too old", the line in red) and in step 5;
     Start, Build again, Update, Start building and Try again of a failed build are off. Settings,
     the Advanced page, the update check's switch, Storage, the log, a download under way,
     installing or saving what was built and the built game itself keep working (turning the check
     off on the Advanced page drops the answer at once);
   - the PC patcher's window: the start screen's line in the error colour and its Start off;
     "Start the build" and Retry are off as well, and the build job refuses on the kept answer;
   - the PC patcher's console: `wizard` and `build` print `error: This patcher is too old. …
     Download: <page>` and end with exit code 1 before the first question or stage; `updates`
     shows the same line. `--no-update-check` (no check for that run) and `updates off` refuse
     nothing, as rule 5 of `CONTRIBUTING.md` wants the check to be optional.
   A build that is running is never stopped by an answer that comes during it.

`python -m k2c.patchbundle check` refuses a release whose least patcher no release reaches: a
`min_version` that is not a plain version or is newer than `patcher.version` (or than the
platform's own download, for `patcher.<platform>.min_version`, and for the general one when that
platform names none of its own), and a `games.V.min_patcher` newer than `patcher.version`.

## What the player sees

On the start screen, when the installed game is older than the newest patch for its game version:

"Patch 0.2.1 is available. You have 0.2.0." with the notes for the player and **Update**.

Update runs the build again with the new bundle. Inputs that did not change are kept: the game
copy and Unity's parts are not downloaded again, and only the stages whose inputs changed run (the
changed code is converted and compiled again, then link, pack, sign). The estimate comes from which
stages will run.

When the publisher has updated the game and no patch supports the new version yet, the patcher
keeps building the supported version: Steam serves older manifests, and both routes ask for the
manifest by number. The start screen says "The game was updated to 2.5.4. Patches support 2.5.3; you
can keep playing that." When a patch for the new version exists, Update also fetches the new game
files (only the chunks that changed).

## What is recorded where

- In the patcher's state: game manifest, patch version, patcher version, the options of the last
  build (target, server, generics mode), and whether the file check was bypassed.
- In the built game: `GAME-PATCH`, protocol version, the server address.
- In the bundle manifest: everything in the list above, plus a hash of each file in the bundle.

## The release file

`release.json` is one JSON object in UTF-8. This is its only form; every program in the tree
writes or reads this one. `python -m k2c.patchbundle make` writes it, `python -m k2c.patchbundle
check FILE` checks it (`check_release` in `k2c/patchbundle.py`), and the sample
`apps/site/release.json` is a file of this form with placeholder values.

```json
{
 "about": "optional text for people; ignored by every reader",
 "sample": true,
 "patcher": {
  "version": "0.2.0",
  "page": "https://…/releases/v0.2.0",
  "min_version": "0.2.0",
  "android": {"version": "0.2.0", "file": "k2c-patcher-0.2.0.apk", "url": "https://…/k2c-patcher-0.2.0.apk",
              "bytes": 104857600, "sha256": "<64 hex>"},
  "pc": {"version": "0.2.0", "file": "k2c-patcher-0.2.0-windows-x64.zip", "url": "https://…", "bytes": 60817408,
         "sha256": "<64 hex>"}
 },
 "games": {
  "2.5.3": {
   "patch": "0.2.0", "protocol": 1, "min_patcher": "0.2.0", "note": "For game 2.5.3.",
   "bundle": {"url": "https://…/k2c-patch-2.5.3-0.2.0.zip", "bytes": 4194304, "sha256": "<64 hex>",
              "signature": "<base64>", "key_id": "<64 hex>"}
  }
 }
}
```

| Member | What it is | Rule (`check_release`) |
|---|---|---|
| `about` | a note for people who open the file | optional, any value |
| `sample` | `true` only in the sample; the site then shows the figures but no download buttons | optional |
| `prerelease` | `true` for test builds offered before the first release; the site shows the downloads with a pre-release notice | optional |
| `patcher.version` | the newest patcher release | required, a version |
| `patcher.page` | its release page | optional, `https://` |
| `patcher.min_version` | the oldest patcher still allowed to build; an older one refuses to start a build | optional, a version without a suffix, not newer than `patcher.version` nor than a download's `version` that has no `min_version` of its own |
| `patcher.android`, `patcher.pc` | the patcher APK and the PC patcher's zip | each optional; when present all five members below |
| `….version` | the version of that download (may differ between the two) | a version |
| `….file` | its file name | letters, digits, `._+-` |
| `….url` | where it is downloaded | `https://` |
| `….bytes` | its size | a whole number above 0 |
| `….sha256` | its SHA-256 | 64 lower-case hex digits |
| `….min_version` | in place of `patcher.min_version` for that platform's patcher | optional, a version without a suffix, not newer than that download's `version` |
| `games` | one entry per supported game version, keyed by the game's version (`2.5.3`); a patcher or game reads only the entry of the game version it was built for | required (may be empty) |
| `games.V.patch` | the newest patch for game version V | a version without a suffix |
| `games.V.protocol` | the co-op protocol that patch speaks | a whole number from 0 |
| `games.V.min_patcher` | the oldest patcher that can apply it; the bundle's manifest holds the same value | a version, not newer than `patcher.version` |
| `games.V.note` | one or two sentences for the player | optional text |
| `games.V.bundle.url` | where the signed patch bundle is | `https://` |
| `games.V.bundle.bytes`, `.sha256` | its size and SHA-256 | as above |
| `games.V.bundle.signature` | the bundle's detached signature: ECDSA P-256 over the whole file, SHA-256, DER, base64 | written every time; a reader that finds none fetches `<url>.sig`, which `make` writes beside the bundle |
| `games.V.bundle.key_id` | which key signed it: the SHA-256 of the public key (DER, SubjectPublicKeyInfo), hex | written every time; optional for readers |

Versions are numeric parts with dots (`1.0.0`); compared as described under "In the game" above.
Every reader ignores members it does not know, so members can be added without breaking a
released patcher or game; renaming or removing one needs all readers changed first.

**Who reads what.**

| Program | Reads |
|---|---|
| The game (`port/mod/K2C.Mod/Net/VersionRules.cs`, `ReleaseEntry`) | `games.<its own game version>.patch` and `.protocol`; nothing else |
| The phone patcher (`apps/android-patcher/.../Updates.kt`, `ReleaseInfo`, `Compat`) | `patcher.android.version` (else `patcher.version`), `patcher.page` (else `patcher.android.url`), `patcher.android.min_version` (else `patcher.min_version`); for each game version `patch`, `protocol`, `min_patcher`, `note` and `bundle.url`, `bytes`, `sha256`, `signature` (else `<url>.sig`). It verifies the signature with the one public key built into it (`BuildConfig.PATCH_KEY`) |
| The site's download page (`apps/site/js/get.js`) | `sample`, `patcher.version`, `patcher.android` and `patcher.pc` (all five members each), `games.<V>.patch` |
| The PC patcher (`k2c/pcupdates.py`, `notice`, `too_old`, `bundle_offer`; `k2c/pcpatches.py`) | `patcher.pc.version` (else `patcher.version`; none without `patcher.pc`), `patcher.page` (else `patcher.pc.url`), `patcher.pc.min_version` (else `patcher.min_version`); for its game version `patch`, `min_patcher`, `note` and `bundle.url`, `bytes`, `sha256`, `signature` (else `<url>.sig`), `key_id`. It verifies the signature with the one public key built into it (`_internal/k2c/patch-key.pem`). It also passes a release address to the game it builds (`build --release-url`) |
| `python -m k2c relaycheck` | only that `/release.json` is a JSON object, with its headers |

A unit test (`tests/unit/test_patchbundle.py`, `ReleaseFile`) checks the sample with
`check_release`, compares the members `make` writes with the sample's, and checks that the game's
reader and `get.js` name the members listed here. The two rules of "Which patch works with which
patcher" are tested in `tests/unit/test_pcupdates.py` (`TooOldTests`, `TooOldCheckTests`,
`WindowTooOldTests`), `tests/unit/test_patchbundle.py` (the `make` options and `check`) and the
app's JVM test `CompatTest.kt` (the fields as read and the decisions as pure functions).
