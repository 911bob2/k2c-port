# K2C Port: Kingdom Two Crowns on Android and in the browser, with online co-op

K2C Port turns your own copy of Kingdom Two Crowns from Steam into an Android game or a browser game,
with online co-op by join code. You make it yourself with the K2C Port patcher, on your phone or on a
PC. The game's code is compiled for your device during the build; nothing of the game comes from
us.

- **A fan project.** It is not made or endorsed by Raw Fury, Fury Studios or anyone else behind
  Kingdom Two Crowns, and not by Valve or Unity.
- **It ships no game files.** The game's code, pictures and sounds come from your copy and stay on
  your phone or computer. Without the game on Steam there is nothing to build.
- **DLC only as your Steam account owns it.** When you sign in to Steam in the phone patcher, the
  build enables the DLC that account owns. Built from files you download yourself, you get the
  base game.
- **No tracking; an account only if you want cloud saves.** The patchers and the game send
  nothing about you. Online play goes through a relay server (`k2c.911bob.dev` by default, or
  your own), and once a day the game and the patchers ask that server's small release file whether
  a newer patch exists; the checks can be switched off. A server may offer optional accounts that
  keep your kingdoms as cloud saves (`docs/services/accounts.md`); without one everything stays on
  your device and the game asks the server nothing about saves.

Source: https://github.com/911bob2/k2c-port. K2C Port is experimental: early and still changing.

## What you need

<!-- Sources: docs/patchers/phone-patcher-app.md (14 GB, minSdk 28), docs/patchers/pc-patcher.md
     (12 GB: 8.2 GB build peak, 2.9 GB copy, 0.57 GB of tools, 0.12 GB patcher; 229 MB fetched),
     apps/site/index.html. -->

| To | You need |
|---|---|
| build on a phone | Kingdom Two Crowns on your Steam account; an Android phone with a 64-bit (arm64) processor, Android 9 or newer, about 14 GB of free storage |
| build on a PC | the game on Steam; Windows, 64-bit, about 12 GB of free disk space (21 GB for both outputs); then an arm64 Android phone or a desktop browser to play on |
| play in a browser | a browser file made from your copy (see below) and a current desktop browser (only Chrome is tested) |

A build on a phone with 4 GB of memory can take several hours. The phone patcher downloads the
game from Steam (2.9 GB) and about 50 MB of engine parts from Unity; the PC patcher downloads
229 MB of build tools on its first run.

## Get the game on Android

**On the phone** ([guide](docs/user-guide-android.md)): install the K2C Port patcher app, then follow
its five steps: what to build, sign in to Steam (or download the game yourself), downloads,
server, build. At the end, tap Install. Export the signing key and keep it: updates need it.

**With a PC** ([guide](docs/user-guide-pc.md)): unzip the PC patcher, double-click
`K2C_Patcher_gui.exe`, go through the same five steps in its window, then copy the APK to the phone and
install it there.

The patchers are downloaded from the release page (https://github.com/911bob2/k2c-port/releases), which
`https://k2c.911bob.dev/get` links to with each file's SHA-256.

## Play in a browser

([guide](docs/user-guide-browser.md)) The patcher makes one file, about 1.7 GB, ending in
`.k2cweb`. Open `https://k2c.911bob.dev/play/`, pick the file, press Play. Nothing is uploaded;
your kingdoms are saved in that browser. The phone patcher makes the file ("Browser build" or
"Both"), the PC patcher too (`--target web`), or it is made from source (below).

## Play together

Both players open the pause menu and its multiplayer button. The host switches on **Allow online
joining** and reads out the code (6 letters and digits, like `K7M-P3Q`); the other player types
it into the field and presses **Connect**. A third player who joins a full game can watch.
Android and browser players can play together when both have the same game version and patch.

## State of things

<!-- Sources: docs/patchers/*.md, docs/port/web-port.md,
     docs/port/browser-bundle.md. "Emulator" is an x86_64 Android 16 emulator on a desktop PC. -->

| Piece | State |
|---|---|
| Android game built by the phone patcher | works on the emulator (three memory profiles; installed from the app and played: five nights, save, restart) |
| The same on a real phone, arm64 | not tested yet |
| Steam sign-in in the phone patcher | built; tested against a stand-in for Steam; a real Steam account not tested yet |
| "Download it yourself" route | the file check works on a zipped copy; the Choose zip and Choose folder pickers not tested yet |
| Engine parts from Unity, fetched on the device | works: 50 MB, every file identical to an install |
| PC patcher, Windows | builds the APK; that APK passed the play check on the emulator; one build in one go by the packaged program not done yet. Builds the browser file too (`--target web`, 31 min, 232 MB of downloads): it passed the bundle and Play-page tests and the web play check (start, ride, a night, save, reload) in Chrome; the packaged program made it in one go too |
| PC patcher, Linux and macOS | not built |
| Browser file from the patchers | PC patcher: built and proven (row above). Phone patcher: built inside the app on the emulator's 4 GB profile (13 min; "Both" 24 min, the APK installed and started); the file passed the bundle and Play-page tests and the web play check in Chrome; not run on a phone yet |
| Play page (browser file picked from disk) | works in Chrome on Windows (in automated tests); Firefox, Safari, Edge and phones not tested yet |
| Online co-op | works between test instances on one PC, Android emulator included (state hashes compared, 0 differences); a real network between two homes and mobile data not tested yet |
| Direct connection between players | works on one PC; across real routers not tested yet |
| Public relay with open mode | passes its tests; the new version is not deployed yet |
| Patch updates (signed bundles, version check) | built and unit-tested; no release key and no release yet |
| Save export and import | works: the Android app, the browser page and the PC tool read and write the same `.k2csave` files |

What the phone patcher does is described step by step in
[docs/patchers/phone-patcher-flow.md](docs/patchers/phone-patcher-flow.md).

## About Steam sign-in

<!-- Source: docs/patchers/phone-patcher-steam.md, "What users should be told". -->

The phone patcher is not made or approved by Valve. It signs in as a Steam client would, with the
open-source JavaSteam library, and downloads only what the account owns. Steam lists use of an
"unauthorized" client among reasons for account restrictions; using it is your decision. Your
password goes to Steam only and is not saved. Steam treats the patcher as a new device ("K2C Port
patcher (Android)"): you may get an e-mail about it, and you can remove it in Steam's settings.
If you would rather not sign in, use "I want to download it myself" (base game only).

## Self-hosting

Run your own relay for your friends or for anyone: Docker Compose in `services/relay/` behind a
TLS proxy, optionally closed with a key that players type as `KEY@your.host`. Steps:
[docs/services/self-hosting.md](docs/services/self-hosting.md).

## Building from source

For developers. Needs the game's Mac depot (`download_depot 701160 701162` in the Steam console),
Unity 6000.3.8f1 with Android Build Support (only its build tools are used; no project, no
licence activation), Android SDK build-tools 36 and NDK 27.2.12479018, Python 3.11+, .NET SDK 8+,
JDK 17 and Git; Go and Docker for the relay; Unity's WebGL Build Support and ffmpeg for the
browser build.

```
git config core.hooksPath .githooks        # the commit guard: no game files in commits
python -m k2c doctor                       # what is present and what is missing
python -m k2c build                        # signed APK in dist/ (--abi x86_64 for an emulator)
python -m k2c build --target web           # browser build in dist/web
python -m k2c.webbundle make dist/web kingdom.k2cweb    # the browser file
python -m k2c web serve                    # the browser build at http://127.0.0.1:8000
```

`--relay wss://your.host` sets the server built into the game. The developer build signs with a
key in your per-user data folder, which is not the patchers' key: one does not install over the
other. The browser build is for you; do not put it on a server others can reach. How the pieces
work: [docs/README.md](docs/README.md).

**Building a release.** `build_release.bat --test-signing` (on Windows; `python -m k2c release` with
the same arguments elsewhere) makes the phone patcher APK for arm64 and the PC patcher zip in one
run into `dist/release/`, each with a `.sha256` and a `.json` side file and a `release-files.json`
listing them. `--test-signing` signs the APK with a throwaway key for a trial; a release takes
`--keystore`, `--key-alias`, `--patch-key` and `--release-url`. It needs a committed tree whose unit
suite passed (`python -m k2c test unit`), skips the steps whose inputs did not change, and checks
what it made. The steps around it are in [docs/release-checklist.md](docs/release-checklist.md), F.

## Tests

```
python -m k2c guard                 # only original code is tracked
python -m k2c test unit             # the unit suite, no game needed
python -m k2c test                  # every suite this machine can run
python -m k2c test --failed         # the suites that did not pass in the recorded run
```

Most suites need the game copy, Unity, an emulator or Chrome; a suite whose needs are missing is
skipped and says why. The suites (`guard`, `unit`, `integration`, `backend*`, `rig`, `saves`,
`multiplayer*`, `extras`, `nat`, `rtc`, `device*`, `bench`, `web*`) are described in
[CONTRIBUTING.md](CONTRIBUTING.md). Reports land in `work/reports/`.

## Layout

```
apps/android-patcher/  the phone patcher app (Kotlin, Compose; Java engine)
apps/pc-patcher/       what only the PC patcher ships (its Steam sign-in tool)
apps/site/             the public website, the Play page and release.json
port/mod/              the mod compiled into the game (C#) and its patch plans
port/patch-tool/       the bytecode patch tool (C#, Mono.Cecil)
port/phone-patch/      the patch tool's on-device twin and the key tool
port/android-shell/    the APK's manifest, resources and Java sources
port/web-shell/        the browser build's page and JavaScript libraries
port/native/           the library for direct connections (C)
services/relay/        the relay (Go, Docker)
services/stun/         the STUN server (Go, Docker)
k2c/                   the build pipeline, the PC patcher and the test tooling (Python)
design/                icon work
docs/                  documentation, indexed in docs/README.md
tests/                 unit and integration tests
```

`k2c/layout.py` names these folders for the code. `game/`, `analysis/`, `tools/`, `work/` and
`dist/` are local only and ignored by Git.

## Licence, notices, credits

K2C Port, its patchers, its server and its website are free software under the GNU Affero General
Public License, version 3 or later (AGPL-3.0-or-later, `LICENSE`). Kingdom Two Crowns is not
covered by it: it belongs to its owners. Unity's engine parts come from Unity under Unity's terms
(see [docs/patchers/phone-patcher-unity.md](docs/patchers/phone-patcher-unity.md)).

Third-party software in what players receive is listed once, in
`apps/site/design/licences.json`, with version and licence; `tests/unit/test_notices.py` fails
when something is missing from it. The APK carries `assets/licenses/NOTICES.txt`, its saves screen
shows them under "Licences"; the phone patcher shows its own (`NOTICES-patcher.txt`, written from
the same list, with the libraries' licence texts and copyright lines from
`apps/site/design/patcher-licences.json`) under About; the PC patcher's zip carries `NOTICES.txt`;
the server image carries `/licences/`, and the site's licences page shows the list. The source
address in that list (`project.source`) is https://github.com/911bob2/k2c-port.

Credits: the phone patcher's look and behaviour were inspired by the manager app of the Morphe
project; none of its code is included. The Steam client library is JavaSteam (MIT). The site's
fonts are Jacquard 24, EB Garamond and Silkscreen (SIL Open Font License 1.1).
