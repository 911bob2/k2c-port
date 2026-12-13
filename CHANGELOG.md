<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Changelog

K2C Port tracks three versions (`docs/patchers/patcher-versions.md`): the **game** version it is
made for (Kingdom Two Crowns on Steam), the **patcher** version (the phone and PC patchers, always
released together with the same number) and the **patch** version (the mod, the patch plans, the
Java shell and the build scripts). A built game is named `GAME-PATCH`, for example `2.5.3-0.2.0`.

K2C Port is experimental: early and still changing.

## 0.2.2 (2026-12-13)

Patcher 0.2.2, patch 0.2.1, game 2.5.3.

- **A correct game copy passes the check again:** patcher 0.2.1's list of the 2.5.3 files had the
  wrong size and SHA-256 for two files (`resources.assets.resS` and `sharedassets0.assets.resS`).
  A Steam download in the phone patcher then failed with "2 files differ", deleted them, and
  failed the same way after every Retry; the PC patcher said the files differ. The list was made
  from a copy that Steam's console had updated in place from 2.5.0, which leaves old bytes at the
  end of a file that got smaller. Both patchers now carry a list checked against Steam's own
  manifest, and the tools that make the lists refuse a copy that does not match it.
- **Downloading the game yourself:** if you downloaded an earlier version with `download_depot`
  before, delete the folder `app_701160` first (the user guides say where it is).
- Patchers before 0.2.2 no longer build.

## 0.2.1 (2026-12-13)

Patcher 0.2.1, patch 0.2.1, game 2.5.3.

- **The phone patcher checks the game copy:** a phone patcher updated from 0.1.x kept the 2.5.0
  copy it had and would build from it, with the name 2.5.3-0.2.0; co-op then refused the game.
  Now every file of the copy is checked against the sizes and SHA-256 sums of version 2.5.3 the
  patcher carries before a build uses it. The full check runs once; after that a record of it is
  enough until a file changes. Signed in to Steam, a copy of another version is updated in place:
  only what differs is downloaded, and files that 2.5.3 does not have are deleted. A copy you
  brought yourself that does not match stops the build, says which version it is and offers to
  delete it (with its size) or to build with it anyway after a warning; that choice holds for that
  copy only, and the result screen says the game was built from a copy that did not pass.
- **Downloaded patches on the phone:** a patch downloaded by an older patcher (such as 0.1.2 for
  game 2.5.0) is removed when the app starts, and the app builds with its own patch again. A
  downloaded patch is used only when it is for game 2.5.3, newer than the patch inside the app, and
  its signature and every file still check. A download must have the size and SHA-256 the release
  file names before it is unpacked; without them in the release file, nothing is downloaded.
- **The build checks the version too:** the phone's and the PC patcher's game and browser builds
  stop before their first step when the copy's game version is not the one the patch was made for,
  unless you chose to build with that copy anyway; the build's report then says so.
- **PC patcher:** a copy of another game version is named as such ("This is Kingdom Two Crowns
  2.5.0; this patcher builds version 2.5.3.") with how to get 2.5.3, and builds only with
  `--use-anyway` (the window asks). An old copy in the patcher's own folder can be deleted:
  `--delete-old-copy`, or the button in the window. A Steam download also deletes the files of an
  earlier version.
- **No folder names in built games:** the IL2CPP part of a built game no longer names the folders
  it was compiled in, such as your home folder on a PC.

## 0.2.0 (2026-12-13)

Patcher 0.2.0, patch 0.2.0, game 2.5.3.

- **Game 2.5.3:** both patchers build Kingdom Two Crowns 2.5.3 (Steam's update of 2026-12-11)
  instead of 2.5.0. The Steam sign-in downloads 2.5.3, and the line to download it yourself is now
  `download_depot 701160 701162 8192917642263231940`. A 2.5.0 copy no longer passes the file check:
  download the game again with that line or sign in with Steam.
- **Versions before 0.2.0 are no longer supported:** they get no patches or fixes, and the release
  file names 0.2.0 as the oldest patcher allowed to build, so a 0.1.x patcher says it is too old.
  Install patcher 0.2.0 over it: it is signed with the same key as 0.1.1 to 0.1.3, so the key your
  games are signed with stays, and the game it builds installs over your old one with its saves.
- **Co-op:** every player needs a 0.2.0 build for game 2.5.3; a room refuses a player whose game
  version differs. A server that speaks another version of the online protocol now says so and
  names who has to update, instead of a bare error code.
- **Debug console:** the switch, the lasting cheats (such as infinite money) and the campaign's
  cheated mark stay with the campaign when the crown is lost, when the court sails to another
  island and when the game reloads after a loss. Before, the switch turned itself off and the
  lasting cheats ended.
- **Play page:** a player who has not chosen accounts makes no account request when a game starts.

## 0.1.0 to 0.1.3, game 2.5.0 (no longer supported)

- **0.1.3** (patch 0.1.2): the phone patcher downloads only in step 3 and always opens on the home
  screen, with Resume and Start over for a build that stopped.
- **0.1.2:** the phone patcher carries the browser build's libraries itself; one sign-in panel on
  the account page.
- **0.1.1:** first release with published source code: the name K2C Port, signed patch updates
  without a new patcher, the oldest patcher a release allows, the PC patcher's version check,
  optional accounts with cloud saves, short sound effects in the browser game, the project's
  release key for the phone patcher.
- **0.1.0:** pre-release for testers, without published source code.
