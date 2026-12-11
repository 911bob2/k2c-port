<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Changelog

K2C Port tracks three versions (`docs/patchers/patcher-versions.md`): the **game** version it is
made for (Kingdom Two Crowns on Steam), the **patcher** version (the phone and PC patchers, always
released together with the same number) and the **patch** version (the mod, the patch plans, the
Java shell and the build scripts). A built game is named `GAME-PATCH`, for example `2.5.0-0.1.1`.

K2C Port is experimental: early and still changing.

## Patcher 0.1.3, patch 0.1.2, game 2.5.0

The patch is unchanged. Both fixes are in the phone patcher itself, so they need the 0.1.3 phone
patcher; the PC patcher changes only its version number.

- **Phone patcher, downloads only in step 3:** step 3 says Done only when every download of the
  chosen build is on the phone (a download for Android no longer counts for a browser build), Update
  on the home screen opens step 3 when something is missing, and step 5 sends you there instead of
  downloading during the build.
- **Phone patcher, always opens on the home screen:** a build or download that stopped, or that the
  app was closed in, waits there with **Resume** and **Start over** (which asks first). The app no
  longer jumps into it or takes it up by itself.

## Patcher 0.1.2, patch 0.1.2, game 2.5.0

- **Browser build on the phone:** the step "Get the browser tools" no longer stops when Termux
  has replaced a library with a newer build ("Termux's newer libsqlite 3.55.0 lacks a library").
  The phone patcher now carries the browser build's libraries itself, so a browser build downloads
  nothing from Termux. A 0.1.1 phone patcher gets the fix with the patch update.
- **Site:** one sign-in panel on the account page, with **Create an account** and **Play without an
  account** under it; the home page asks nothing of an account, and the Play page says in one line
  whether cloud saves are on.

## Patcher 0.1.1, patch 0.1.1, game 2.5.0

First release with published source code.

- **Name:** the project is now called K2C Port, and its patchers K2C Port Patcher.
- **Patch updates without a new patcher:** both patchers can download a new patch as a small signed
  file instead of a new patcher (about 100 MB). They offer it when the daily version check finds
  one, download it only when you choose Update, check its signature and contents, and keep the old
  patch if anything is wrong. The 0.1.0 patchers cannot take patch updates: get 0.1.1 once.
- **Which patch works with which patcher:** a patch that needs a newer patcher says so before any
  download, and a release can name the oldest patcher still allowed to build ("This patcher is too
  old"). Offline, or with the version check off, nothing is ever blocked.
- **PC patcher:** a version check, the same as the phone patcher's, once a day against the
  server you build for, with a switch to turn it off. A console program (`K2C_Patcher_cli.exe`)
  and its window (`K2C_Patcher_gui.exe`) in one small package.
- **Phone patcher:** a cleaner build screen.
- **Optional accounts and cloud saves:** a server may offer accounts that keep your kingdoms as
  cloud saves. Accounts are optional; without one everything stays on your devices. On the Play
  page the game runs in a sandboxed frame, so a browser file cannot reach your account.
- **Browser game:** short sound effects (coins, buying) no longer drop out while their sound is
  still being prepared.
- **Signing:** the phone patcher is signed with the project's release key from now on. Android
  installs an update only over an app signed with the same key, so the test-signed 0.1.0 patcher
  has to be uninstalled once. **Uninstalling it also deletes the key your games are signed with**,
  so do it in this order: in the 0.1.0 patcher, tap **Export key** on the result screen and keep
  the file and its password off the phone; uninstall the patcher; install 0.1.1; tap **Import
  key** before you build. Without the old key, the next game build cannot be installed over your
  game without losing its saves (`docs/user-guide-android.md`, section 4). The game itself and its
  saves are not touched by uninstalling the patcher.
- **Downloads:** the patchers are now downloaded from the GitHub release page.

## Patcher 0.1.0, patch 0.1.0, game 2.5.0

Pre-release for testers, without published source code.
