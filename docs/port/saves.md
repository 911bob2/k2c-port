<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Saves: export, import, PC saves

## What the game stores

The game keeps all progress in one file, `Release/global-v35`, under Unity's persistent data
path (campaigns with their islands, challenges, unlocks and the in-game preferences). Older
game versions also wrote `island-v35-…` files, which the game folds into the global file at
boot. The files are gzip-compressed JSON with nothing device- or account-specific in them, and
the port is compiled from the PC build's own code, so **PC and Android saves are the same
format** as long as the save was written by game version 2.5.0 or older (save version ≤ 16).

| Where | Folder |
|---|---|
| The port on Android | `Android/data/<application id>/files/Release/` on the shared storage |
| PC game, Windows | `%USERPROFILE%\AppData\LocalLow\noio\KingdomTwoCrowns\Release\` |
| PC game, macOS | `~/Library/Application Support/noio/KingdomTwoCrowns/Release/` |
| PC game, Linux | `~/.config/unity3d/noio/KingdomTwoCrowns/Release/` |

The game writes the file at every daybreak and when the player leaves to the menu.

## The `.k2csave` archive

A zip archive with

* `k2c-save.json`: `{"format": 1, "origin": "android"|"pc", "game_version", "port_version",
  "created", "files": [{"name", "bytes", "sha256"}]}`
* `Release/<name>`: each save file, byte for byte.

Both readers (the PC tool `k2c/saves.py` and the app's `SaveArchive.java`) treat an archive as a
file from a stranger. They refuse it unless all of this holds, and they refuse it before touching
the saves that are installed:

* the file is at most 68 MiB, holds at most 64 save files of at most 16 MiB each and 64 MiB
  together (sizes are taken from the archive's directory before anything is unpacked, and then
  checked against what was actually read);
* the manifest is present, at most 256 KiB, strict JSON, and of format 1 (the integer);
* the archive holds exactly the files the manifest lists, nothing else; the names in the
  archive's directory and in front of each entry agree; nothing is listed twice;
* every name is one of the game's save file names (`global-v<n>`, `demo-global-v<n>`,
  `island-v<n>-c<n>-l<n>`, `island-v<n>-ch<n>-l<n>`), which rules out paths;
* `global-v35` is among them: it is the one file this game version loads;
* every file matches its SHA-256 and holds exactly one JSON object (gzip or plain, like the game
  accepts) in strict JSON: valid UTF-8, no `NaN` or `Infinity`, nested at most 256 deep, at most
  128 MiB unpacked; in `global-v35` the member `serializedSaveDataVersion` is a whole number, at
  most 16, and appears once.

The two readers are tested against each other on about a hundred crafted files and archives
(`tests/integration/test_saves_java.py`): each must get the same verdict from both.

Installing writes the new files completely to a staging folder first. Only then are the saves
that were there moved into a sibling `Release.backup` folder and the new ones moved in; if that
last step fails, the old saves are put back. The backup is replaced only by saves the game could
load, so importing twice cannot replace a good backup with nothing. Files in `Release` that are
not saves are left alone.

### A campaign marked as cheated

The port's debug console ([debug-console.md](debug-console.md)) marks a campaign it was used in with an entry
`k2c.cheated` in the campaign's own list `shownOracleHints` inside `global-v35`. The mark is
therefore part of the save file: the archive carries it byte for byte, both readers accept it
like any other save content (the format stays 1, nothing about reading or refusing archives
changed), and it reaches every platform the save goes to. `saves info` lists the marked campaign
slots and challenge ids (`cheated_campaigns`, `cheated_challenges` per file, `cheated` overall,
and a line on stderr). Installing an archive replaces the save file as a whole, so it can bring a
campaign back to a copy saved before the debug console was used in it (a copy that was never cheated in);
it cannot remove the mark from a campaign that carries it.

## On the phone

The APK has a second launcher entry, "<app name> saves" (`SavesActivity`). It offers

* **Save to a file**: the system file picker asks where to put `kingdom-saves-<date>.k2csave`
  (Downloads, a cloud drive, a USB stick);
* **Load from a file**: pick a `.k2csave` file; after a confirmation the game is closed, the
  current saves are kept as a backup and the file's saves are installed. Reading and installing
  run off the screen's own thread, so a large file does not freeze it.

It uses the system's document picker, so the app has no storage permission. The screen runs in
its own process and task; before installing it ends the game's task and process, because a
running game would write its in-memory progress back over the imported file.

The port's own screens (this one and its **Licences** screen) keep clear of the status bar, the navigation or gesture bar and a camera
cutout: from Android 15 an app that targets it is drawn edge to edge, so their root view takes
the bars' sizes as padding (`SystemBars.pad`, `setOnApplyWindowInsetsListener` with the system
bars and the display cutout). The status line under the buttons shows only once there is
something to say. The Licences screen joins the notices' wrapped lines back into paragraphs
(`NoticeText.reflow`: a break is joined only where the next word would not have fitted on the
line; blank lines, headings, list items and indented lines stay), so the phone wraps them to its
own width.

## On the PC

```
python -m k2c saves pack my-kingdoms.k2csave              # wrap this PC's saves
python -m k2c saves pack out.k2csave --from <Release folder>
python -m k2c saves info my-kingdoms.k2csave               # check an archive, list its contents
python -m k2c saves unpack phone.k2csave                   # install into this PC's save folder
python -m k2c saves unpack phone.k2csave --to <Release folder>
python -m k2c saves export from-phone.k2csave              # fetch from a connected device (adb)
python -m k2c saves import my-kingdoms.k2csave             # install on a connected device (adb)
```

`export` and `import` drive the same code as the buttons, without the picker: the app reads or
writes the archive in its own `files/transfer/` folder. These two actions are honoured only for
a caller that presents a token whose SHA-256 the system property `debug.k2c.automation` holds.
The tool makes a fresh token for each call, sets the property (which needs adb), and puts the
previous value back afterwards. Another app can read the property but cannot derive the token
from it, so it cannot trigger the actions.

## In a browser

The game's data folder is `Application.persistentDataPath`, `/idbfs/<hash of the page's folder
URL>`: an in-memory file system that reaches the browser's IndexedDB only through a sync. Moving
the page to another folder URL loses the saves. The saves are the files in `<data path>/Release/`.

* **The game's own saves** (daybreak, leaving to the menu) work as on desktop through the task
  redirects of `docs/port/patches.md`, "Browser": the save is serialised and written in the frame it
  starts. When the game's save has finished (its completion callback is wrapped, `docs/port/patches.md`)
  and when its `SavingEnabled` comes back, the mod asks for a sync; with the page's
  `autoSyncPersistentDataPath` Unity also syncs after each file closes. Two guards in the bridge
  (`port/web-shell/lib/k2c_bridge.jslib`): a file whose contents changed while its time did not move forward
  (the game's `File.Copy` keeps whole seconds, and IndexedDB's layer stores a file only when its
  time changed) gets the current time before a sync, and a sync asked for while the stored files
  are still being loaded at start waits until they are (run earlier, it deleted the files not yet
  loaded from IndexedDB).
* **Hiding or leaving the page** (`visibilitychange` to hidden, `pagehide`, `freeze`): the mod is
  called inside the event, finishes a game save still waiting for its next frame, then makes the
  Android background save (`BackgroundSave`, same refusal rules, see `docs/port/android-input.md`) and
  starts a sync at once (a timer may not run any more after `pagehide`). A sync is started again
  on a following `pagehide` or `freeze`. On a phone the pause menu opens, as on Android; a
  desktop tab comes back to the game as it was (the browser stops the frames of a hidden tab, so
  no game time passes). Whether IndexedDB finishes writing when the tab is being closed is up to
  the browser; a save made on hiding, before the close, is the safer one.
* **The page's commands** (`Module.k2cPost(text)`, answered through `Module.k2cOnMessage(text)`;
  the full list is in the header of `port/web-shell/lib/k2c_bridge.jslib`):
  * `save`: the background save now, then a sync; answer `saved {"result":..., "reason":...,
    "synced":..., "sync_error":...}` once the IndexedDB copy is written.
  * `freeze-saves`: for the rest of the page's life nothing reaches the data folder: the game's
    file agent writes to `/tmp/k2c-frozen-saves/Release` (outside `/idbfs`, never stored), the
    data path the game and the mod use becomes that folder, and the background save refuses.
    Nothing is deleted. Answer `frozen {...}`. The page sends it before it writes imported save
    files into `<data path>/Release/`, syncs and reloads, so the running game cannot write its
    in-memory state over them.
  * `state`: answer `state {"where":"menu"|"game","day":N,"save_exists":...,"data_path":...,
    "saves_frozen":...,"touch":...}`. The same message is sent once at start-up and whenever
    the player goes between the menus and a game.
* **Export and import** are the page's: export reads `<data path>/Release/*` from the file system
  after a sync and builds the `.k2csave` archive; import validates it with the archive rules
  above, sends `freeze-saves`, waits for `frozen`, writes the files, syncs and reloads.
* The menu's SAVE + QUIT saves, then hands "quit" to the page (`docs/port/patches.md`, "Browser").

## Limits

* A save written by a newer game version than the one the APK was built from is refused (the
  game itself would offer only to delete it).
* DLC availability comes from the build's owned list (the DLC the player's Steam account owns,
  `docs/port/patches.md`, "DLC"), not from the save, so the biome, monarch and shop checks and the
  loaded-save checks agree. The stock game does not look again when it loads a campaign already under way in a DLC biome, so
  `port/mod/K2C.Mod/Saves/CampaignGuard.cs` still consults the same ownership provider. A campaign for a DLC
  absent from another build's list is skipped without being deleted; a challenge is left for the
  campaigns. An unknown DLC mapping is treated as not included. Nothing edits saves or grants
  campaign progression, and a DLC save does not open in a build whose list lacks that DLC.
* The PC game's own account sync is not part of the port. Optional cloud saves on a K2C Port
  server that keeps accounts (D39) carry the same archive (`docs/port/cloud-saves.md`); without
  them the archive file is the transport. The app's launcher entry is the game itself
  (`PortActivity`); nothing runs before it that could replace saves.

## Tests

The cheat mark's round trips: `tests/unit/test_saves.py` (`CheatMark`), the Java reader both
ways (`test_saves_java.py`), and through game instances in `tests/integration/test_cheats.py`.

`python -m k2c test saves` runs the format tests (`tests/unit/test_saves.py`), the Java reader
and writer against the Python ones on a desktop JVM (`tests/integration/test_saves_java.py`),
the round trip through real game instances on the desktop rig and, when a device with the port
is connected, the round trip through the app.
