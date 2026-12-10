# Player names in co-op

A player sets a name on the Mod page; the other players see it in their network panel, in the
join, leave and rename notices, in the network overlay (`docs/port/network-overlay.md`) and, while
the game shows it, in the game's own name box of the pause screen. The feature is display only.
Nothing in the simulation reads a name, and the state hashes do not change (`QolCoopHashes`
in `tests/integration/test_qol.py` plays with names set).

## The setting

- Key `player.name`, label "Name". It is a text row on the Mod page
  (`port/mod/K2C.Mod/Net/PlayerNameSetting.cs`), stored with the other mod settings on this device
  (the game's preferences, key `K2C.Mod.player.name`, `ModSettings.PreferencePrefix`).
- The row is a copy of the network panel's address field (`ModPage.CreateFieldRow`). So typing
  works as it does there on every platform:
  - on Android the system keyboard opens;
  - on desktop the keys type;
  - in the browser it takes typing as the address field there does.
- The field takes 32 characters while typing. What is stored is the cleaned name (below). An empty
  field, or the name "Player", stores nothing.
- Escape (a phone's back key) ends the typing and keeps what was typed, as the address field does.
- The row comes after "Connect directly" and "Network info", not first, so that opening the page
  does not put the keyboard focus in a text field.
- The test knob `K2C_PLAYER_NAME` (desktop and browser) or `debug.k2c.player_name` (Android) still
  comes first when it is set. The co-op tests rely on it; while it is set, the Mod page entry has
  no effect.

## Cleaning: one rule, on both ends

`port/mod/K2C.Mod/Net/PlayerNames.cs` `Clean` is applied in four places:

- when a name is stored;
- when this side's name is read;
- when a HELLO is read (`Framing.ReadHello`);
- again where the session records it (`Session.OnHello`).

A received name is untrusted. The sender's cleaning is never relied on. `Clean`:

- removes markup as whole tags (`<b>`, `<color=red>`, at most 64 characters each). It also removes
  any stray `<` and `>`, so a name can never become rich text. Every text that shows a name also
  has rich text switched off;
- removes control characters, including tab and line breaks. It also removes:
  - format characters (direction overrides, zero-width characters);
  - line and paragraph separators;
  - private-use characters;
  - unassigned characters, lone surrogates and U+FFFD;
- turns every run of blanks (any space separator) into one blank, and trims the ends;
- keeps at most 16 visible characters (text elements) and 64 UTF-8 bytes, cutting only between
  elements. It keeps at most 2 combining marks per letter;
- returns "Player" when nothing is left.

There is no profanity filter. Older peers that send no name show as "Player". In the panel's
sentences such a peer gets that sentence's own words, as before (`TextFit.PeerName`: "PLAYER 2",
"THE HOST").

## On the wire

Both frames go through the relay's opaque binary payload. The relay reads neither of them
(`docs/port/relay-client-needs.md`, section 8). `K2C_NET_VERSION` keeps its meaning: neither
frame needs a new protocol number, because older builds skip both safely.

- **HELLO** (0x10), unchanged in layout: `[0x10][u8 mod net version][UTF-8 name]`.
  - The name runs to the end of the frame and is read up to 64 bytes.
  - A changed name is sent again with a new HELLO. It is sent at most once a second, to every peer
    this side has already said hello to:
    - the host sends it to its player and to each watcher it has answered;
    - a joiner sends it only after its first HELLO went out at the connect step. A HELLO from a
      peer that has no place yet is an older joiner's request to play.
  - An older peer simply takes the new name.
- **INFO** (0x19, new): `[0x19][u8 version 1][u8 platform][ASCII patch version]`.
  - Platform: 1 Android, 2 browser, 3 desktop; any other value is read as unknown.
  - The patch version is accepted only in the shape `v?N(.N){0,2}(-suffix)?`, with numbers of up
    to 5 digits and a suffix of up to 16 letters, digits or dashes. Anything else, for example a
    four-part dotted number that could be an address, is dropped.
  - The host sends INFO right after each HELLO it sends to a peer. An older joiner ignores an
    unknown kind from the host.
  - A joiner answers with its own INFO once, and only after the host's INFO arrived. So an older
    host never receives INFO; its watcher feed would count an unknown frame from a watcher as a
    bad frame.
- On a new host, a second HELLO from a watcher is a rename. The host does not answer it again with
  HELLO, INFO and the cheat state; it answers only the first one.

## Where names show

| Place | Host | Player | Watcher |
|---|---|---|---|
| Network panel status | "BEN IS PLAYING", next line "WALT IS WATCHING" (or "WALT AND n MORE WATCHING"; "SOMEONE" before a watcher's hello), then the path | "PLAYING WITH ANNA, THE HOST" | "WATCHING ANNA, THE HOST" |
| Notices | "BEN JOINED" / "AS THE SECOND PLAYER."; "WALT JOINED" / "TO WATCH YOUR GAME."; "BEN LEFT" / "BEN LEFT YOUR GAME."; "WALT LEFT" / "STOPPED WATCHING YOUR GAME." | "ANNA" / "HOSTS THIS GAME. YOU PLAY TOO."; "ANNA LEFT" / "THE ONLINE GAME HAS ENDED." when the host ends it | as the player, with "YOU WATCH." |
| Rename notice (any side, at most one per peer in 5 s) | "BEA" / "IS THE NEW NAME OF BEN." | same | same |
| Network overlay, Detailed | every peer, with role and name | the host | the host |
| The game's pause-screen name box | see below | | |

A notice's first line keeps to 20 large letters: a long name is cut with "..." ("MALLORYXXXXX...
LEFT"). The second line keeps to 37 small letters.

## The game's pause-screen name box

The game has a box for both monarchs' names: `Menu.remoteUserPanel` with `localUserText` and
`remoteUserText`.

- The router switches it on when hosting starts and when a client connects, and fills it from the
  Steam names, which the port answers with `SteamHooks.LocalUsername` / `RemoteUsername`.
- It fills the box once, before the peers' HELLOs arrive. A Steam host never learns the player's
  name, so the box showed "--" for the other side.
- While a session runs, the mod now keeps both texts current twice a second
  (`Session.SyncUserBox`): this side's name and the other monarch's (the host's player, or a
  joiner's host), or "--" while there is none.
- **The pixel font.** The box's two texts are TextMeshPro texts in a smooth font, made for Steam
  names; the rest of the mod's interface uses the game's pixel menu font. While the box is shown
  the mod draws each name over its text in the menu font at the menu's size, in capitals as every
  name in the port's menus ("HOSTY", "--"), centred as the game's text, in its colour
  (`Net/Ui/UserBoxText.cs`, each frame after the game's update). The game's text keeps its value
  and its place in the layout and is drawn transparent (`alpha` 0), so the router and
  `SyncUserBox` work as before and `user_box` still reports `local` and `remote` as the game holds
  them.
- **Letters the pixel font lacks.** The same as in the network panel, the notices and the
  overlay: Unity draws such a letter from a system font, the rest of the name stays in the pixel
  font. Names are cleaned (`PlayerNames.Clean`) and put in capitals first, so small letters never
  need it; letters outside the font (for example the apostrophe and the other signs in
  `TextFit.MissingFromMenuFont`, and scripts and emoji a pixel font of Latin capitals does not
  cover; which accented capitals it has was not measured) are drawn smooth. If the system
  has no font for one either, Unity leaves a gap for it. `user_box.missing` names those letters.
- Automation `net_ui state` reports the box as `user_box`: whether it is active, whether it is in
  the hierarchy, its texts and its screen rectangle, and the pixel texts (`pixel`, `shown_local`,
  `shown_remote`, `font`, `font_size`, `missing`, `game_alpha`). The rig result is recorded in
  "State" below.

## Automation

- `net_ui state` gains these fields:
  - `notices`, the last 12 notices;
  - `local_name`;
  - `status_line`, the panel's status line even before the panel was set up;
  - `peers`: each connected peer with `peer`, `role`, `name`, `named`, `net`, `patch`, `platform`
    and `has_info`;
  - `user_box`.
- `mod_settings set` on a text entry stores the value as the page's field would (cleaned).
- `mod_ui type` with `key` and `value` types into a text row of the open page and ends the typing.

## Tests

- `tests/unit/net` (`NamesTests.cs`) covers:
  - trimming and an empty name;
  - 16 visible characters with accents, marks, emoji and the 64-byte bound;
  - control characters and markup;
  - the bound on receipt (HELLO);
  - INFO read and write;
  - the patch shape.
- `tests/integration/test_names_coop.py` (rig, local relay, two or three instances started without
  the test knob) covers:
  - a name typed into the Mod page's field;
  - each side naming the other in the panel and the notices;
  - a rename both ways;
  - a hostile over-long name cut down;
  - a watcher;
  - the pause-screen box;
  - the leave notices.
- `tests/integration/test_qol.py` (`QolCoopHashes.test_the_name_box_uses_the_pixel_font`, in the
  `extras` suite): on both sides the box's names drawn in the menu's font (the font the HUD
  numbers' Game font is), in capitals, no letter missing, the game's texts unchanged and
  transparent; the state hashes of that session match.
- `tests/integration/test_multiplayer_hostile.py` now expects a hostile HELLO name with markup to
  arrive as "BadName" and 9 "x" (tags removed whole, 16 characters).

## State

- 2026-12-08: built and tested on the desktop rig (`test_names_coop.py`, 9 tests with the watcher).
  With the menu open in an online game the game's name box is active and in the hierarchy on
  both sides (at 490, 215, 444 x 123 screen pixels on the rig's 1424 x 710 screen). It showed
  "Anna" and "Ben" on the host, and "Ben" and "Anna" on the client. Before this change the host's
  box showed "--". The rig runs headless, so no screenshot was taken. Android and the browser are
  untested: the
  keyboard on the Name row, the box on a phone screen, and typing into the copied field in a
  browser.
- 2026-12-08, later: the box's names in the pixel font, on the desktop rig (`QolCoopHashes`): on
  both sides `pixel` true, "HOSTY" and "CLEO" in KingdomMenu at 8, no letter missing, the game's
  texts "Hosty" and "Cleo" unchanged and transparent; 8 and 8 hash pairs equal. Headless, so not
  seen; the look on a phone screen is still to be checked on a device.
