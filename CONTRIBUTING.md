# Contributing to K2C Port

The rules below hold for every change.

## Rules

Each rule says how to check it.

1. **No game files, no binaries, original code only.** Nothing from the game (code, data,
   decompiled source, extracted shaders or text), from Unity or from an SDK is committed, and no
   build output. The commit guard enforces it: enable it once per clone with
   `git config core.hooksPath .githooks`, run it by hand with `python -m k2c guard`. Never bypass
   it (`--no-verify`, a changed hook, a weakened `k2c/guard.py`). An entry in `.k2c-guard-allow`
   needs a comment saying why, and only for original work.
2. **DLC only as the player's own Steam account owns it.** A build enables exactly the DLC app ids
   the account's licences name (the phone patcher's Steam sign-in writes them to `owned.json`) or
   that the player's own Steam install lists; the "download it yourself" route builds the base
   game only. Nothing in this tree may enable more: no fixed DLC lists passed to a build, no
   unlock switch, no save edits that grant DLC or progress. Check: `K2C.OwnedDlc` in a build's
   report equals the sign-in's list; review every change to `SteamCopy.owned_dlc_app_ids`,
   `OwnedListDlcProvider`, `CampaignGuard` and the patchers' `dlc` value.
3. **Display-only features change nothing in the simulation.** HUD numbers, zoom, the network
   overlay and anything else that only shows must not change game state or the co-op state
   hashes. Check: the `extras` suite compares state hashes with the features on; add a hash
   comparison to the test of every new display feature.
4. **The debug console's cheat marking stays.** The first command that changes the game marks the
   campaign as cheated for good, also through save export (`docs/port/debug-console.md`). Do not
   remove or weaken it, and add no new cheat or progress commands. Check: the debug-console tests
   in `extras` and `web-extras`.
5. **Accounts only for optional cloud saves, no tracking.** Accounts are optional and exist only
   for cloud saves (D39, `docs/services/accounts.md`): a player who never registers or links a
   game makes no account request, and nothing needs an account (downloads, `release.json`, play,
   the relay). No analytics, no tracking, no identifiers beyond the account itself. The only
   requests are to the relay and STUN server the player chose, the release file (once a day,
   with a switch to turn it off), the cloud-save API of the server a player linked to (only
   after linking) and, in the phone patcher, Steam and Unity's servers for the player's own
   downloads and, for a browser build, Termux's package server for 16 MB of open-source tools.
   No game file is served to anyone, whatever the role. Purchases stay disabled. Check:
   `docs/port/patches.md` lists every network path; a new request needs a line there or in
   `docs/patchers/patcher-versions.md`; a new stored field needs a line in
   `docs/services/accounts.md` ("What is stored").
6. **Releases and the public server are the maintainer's.** Contributors do not push, release
   or deploy, and tests never sign in with a real Steam account. Release steps are in
   `docs/release-checklist.md`.
7. **Tests before a commit.** `python -m k2c guard` and `python -m k2c test unit` must pass;
   `python -m k2c test` runs every suite this machine can run (`README.md`, "Tests"). Report test
   totals only from a fresh run.
8. **Builds stay in ignored folders.** A build writes gigabytes: a game copy is 3 GB, a built APK
   3 GB, a build's work folder up to 10 GB, an emulator's data image 20 GB and more. Build under
   the ignored `work/` and delete finished work folders, test APKs and the data images of test
   emulators when they are done. An emulator image does not shrink: clear the device when a run
   is over.

## Where things are

The folders are listed in `README.md` ("Layout") and named for the code in `k2c/layout.py`.
Every document is listed in `docs/README.md`; why things are built the way they are is in
`docs/decisions.md`.

## The commit guard

Nothing of the game may enter the repository: no code, data, decompiled source, extracted shaders
or text, and no binaries or build output. Enable the guard once per clone:

```
git config core.hooksPath .githooks
```

It runs `python -m k2c guard --staged` before every commit and compares text with the game's own
text on your machine (`docs/decisions.md`, D6). Never bypass it. If it refuses something you wrote
yourself, say so in the change; an exception goes into `.k2c-guard-allow` with its hash and a
comment saying why.

## Tests

```
python -m k2c guard                 # what is tracked is original
python -m k2c test unit             # needs no game; must pass before every commit
python -m k2c test <suite> ...      # chosen suites
python -m k2c test                  # every suite this machine can run; --strict counts a skip as a failure
python -m k2c doctor                # which tools are present for the other suites
```

| Suite | What it covers | Needs |
|---|---|---|
| `guard` | only original code is tracked | |
| `unit` | file formats, zip writers, shader translator, saves, protocol, mod logic, patchers' rules, the site's pages | Python; Node, .NET and a JDK for some parts |
| `integration` | Android build tools, patch tool, data conversion, shader oracle | Android SDK, .NET, the game copy |
| `backend`, `backend-docker`, `backend-proxy` | the relay: Go tests, the image with its health check, behind an nginx stand-in for Nginx Proxy Manager | Go, Docker |
| `rig` | the patched game on Unity's desktop player, headless: boot, new game, nights, save | the game copy, Unity |
| `saves` | save archives through real game instances and through the app on a device | rig; optionally a device |
| `multiplayer`, `multiplayer-soak`, `multiplayer-soak3`, `multiplayer-soak-direct`, `multiplayer-soak3-direct`, `multiplayer-nat`, `nat` | co-op through a local relay: sessions, the panel, hostile peers, 15-minute soaks with state hashes compared, the direct path, the direct path behind emulated NATs (`k2c/natlab.py`) | rig, Go; for `nat` the direct-connection library and .NET |
| `rtc` | the direct-connection library against itself and Chrome | the library's toolchain, Chrome |
| `extras` | the Mod page, HUD numbers, zoom and the debug console, alone and in co-op with state hashes compared | rig, Go |
| `device`, `device-soak`, `device-extras`, `device-coop`, `device-rtc` | the port on a phone or emulator: touch-only start, five nights, save and continue, a 30-minute soak, extras by touch, co-op with a PC-hosted game, the direct path | a device with the port |
| `bench` | the port against the official game on the same device, in turns | a device with both |
| `web-tools`, `web`, `web-firefox`, `web-input`, `web-extras`, `web-saves`, `web-coop`, `web-textures`, `web-android` | the browser build in Chrome and Firefox: boot, a campaign, input, extras, saves, co-op with the rig, the ASTC pack, Chrome on Android | the browser build, Chrome |

A suite whose needs are missing is skipped and says why. Results are recorded in
`work/reports/test-run.json`; `--no-record` leaves it alone. Report test totals only from a fresh
run.

## How changes to the game are expressed

The game's own files are never edited by hand and never committed. A change to the game is:

1. **A hook in the mod** (`port/mod/K2C.Mod/`, C#), compiled against the player's own assemblies at
   build time.
2. **An entry in a patch plan** (`port/mod/plan.json` and `port/mod/plan.d/*.json`, JSON with
   comments) that names the game's assembly, type and method and the hook:
   `prefix` (the hook runs first and may skip the original), `replace` (the hook replaces the
   method) or `redirect_call` (calls to one method are sent to the hook).
3. **A line in `docs/port/patches.md`** saying what the patch does, why, and whether it was seen
   working (on the rig, the emulator, a phone).

`port/patch-tool/` applies the plans on a PC and `port/phone-patch/` does the same on a phone,
both to a copy of the player's files. Behaviour that only shows something (numbers, overlays,
zoom) must leave the simulation and the co-op state hashes unchanged; its test compares them.

## Wording

For everything a player reads (the apps, the game's panels, the site, the user guides):

- Say what happens and what to do. One or two sentences.
- Numbers with units: "2.9 GB", "about 50 MB", "12 minutes", not "a while".
- Errors say what failed and what to try: "Steam did not accept the password." "Not enough space:
  3.1 GB more needed."
- No exclamation marks, no apologies, no "simply", "seamless", "powerful", "Let's", no marketing
  adjectives.
- What is not tested is called "not tested yet", not implied to work. The README is the exception:
  its "State of things" says what works and carries no "not tested yet" notes; those belong in the
  developer documents.
- In the game's menu font: capitals, no apostrophes or quotes (`docs/port/multiplayer.md`, "Panel
  texts").

Developer documents are precise and complete, and just as plain: name the file, the command, the
number and where it was measured.

## Commits

One topic per commit, a message in plain sentences that says what changed and why. Stage paths by
name. Discuss larger changes first at https://github.com/911bob2/k2c-port/issues.

By contributing you agree that your work is licensed under the GNU Affero General Public License,
version 3 or later.
