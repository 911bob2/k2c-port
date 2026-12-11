<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Co-op saves and players: who owns what

Research note, December 2026. Sources: the game's code (2.5.0, macOS depot, cited as `File.cs:line`), the project's own code as of
December 2026 (mod code cited as `port/mod/K2C.Mod/...:line`, docs as `docs/...`; line numbers may
have moved since), and host save
files left by the desktop test rig (read only).
Every claim says whether it is the **original game** (ORIGINAL) or the **port's mod** (MOD).
Where the code does not settle a point, the text says so and names the test that would.

## Summary (for players)

- **A kingdom has two monarch seats, not more.** Player 1 and Player 2. The game cannot have a
  third monarch; the port's third person can only *watch*: no pouch, no horse, nothing saved.
- **A seat is a number, not a person.** Player 1 is whoever has the save on their device and
  hosts it. Player 2 is whoever joins (or the second controller in split-screen on the host's
  device). The save stores no name, account or device for either seat.
- **What a seat keeps:** the coins and gems in the pouch, the crown, the mount being ridden, the
  look (monarch, colours, hat, crown style, ruler item), a hermit riding along, carried cargo,
  and a position on the current island. **What the kingdom keeps:** the gems in the gem chest,
  the banker's coins, the unlocked mounts, hermits and monarchs, buildings, people, the boat and
  the islands.
- **Only the host's device saves the kingdom.** A friend who joins keeps their own kingdoms as
  they were and gets nothing of the host's kingdom on their device.
- **When the friend leaves,** Player 2 disappears from the world (it cannot be attacked and does
  not count for losing the crown), a hermit they carried is set down, and everything else stays
  in the Player 2 seat: coins, gems, mount, look. The seat is saved and goes along when the
  host sails to another island.
- **Whoever joins next sits in that seat and gets all of it.** If friend B joins after friend A,
  B gets A's coins, gems, mount and A's chosen look. The order of joining makes no difference.
- **If the kingdom falls** (no monarch with a crown), both pouches are emptied, as always.
- **Names:** the port does send a name to the other side, but there is no place to type one, so
  every copy calls itself "Player". The multiplayer screen says "PLAYER IS PLAYING"; the game's
  own name box shows "--" for the other side. This is a known bug.
- **Tutorial:** the game refuses newcomers while the opening scene of a fresh kingdom is running
  (until the first monarch rides off); the port makes the friend wait, and the friend gives up
  after 4 minutes. Nothing else in the network code looks at the tutorial.
- **What players can do today:** before a friend stops for good, they pay their gems into the gem
  chest and drop or spend their coins. A host who plays with different friends can keep one
  kingdom per friend: the game has 10 kingdom slots.
- **Recommended changes, smallest first:** (1) a name setting and names shown on both sides;
  (2) remember who last sat in Player 2 and warn the host when someone else takes the seat;
  (3) a host-only "return Player 2's things to the kingdom" (gems to the chest, coins on the
  ground at the camp, mount to a stable), done with the game's own actions while nobody is
  connected. Per-person seats with a hidden stash, and a save editor in the saves app, are
  larger and riskier and are not recommended first.

---

## 1. What a save contains about players

### Where the save keeps things (ORIGINAL)

One file, `global-v35` (gzip JSON, `docs/port/saves.md` "What the game stores"), holds up to 10
campaigns (`GlobalSaveData.MAX_CAMPAIGNS = 10`, `GlobalSaveData.cs:14`). Each campaign
(`CampaignSaveData`) holds its islands (`_islands`, one `IslandSaveData` per land), and each
island holds a list of saved objects (`IslandSaveData.Save`, `IslandSaveData.cs:740`: the list is
cleared and rebuilt from the live objects at every save). The two monarchs are two of those
objects, named "Player 1" and "Player 2" (`Player.SetupAsPlayer` sets the name,
`Player.cs:559-605`; network ids 900/901, `Kingdom.SetupPlayerIDs`, `Kingdom.cs:1277-1310`).

### Per seat

| What | Stored in | Scope | Code (ORIGINAL) |
|---|---|---|---|
| Coins, gems, crown, and the other carried currencies (skulls, shades, merchandise, candle, egg) | The seat's `Wallet` component in the island's object list (`WalletData.currency`, a map per `CurrencyType`) | per seat, per island copy; the current island's copy is the live one | `Wallet.RetrieveData`/`ApplyData`, `Wallet.cs:727-760`; `WalletData.cs`; `CurrencyType.cs`. The crown is the `Crown` currency: `ApplyData` calls `ForceCrownState` |
| Seat number, crown style, hermit passenger, formation, carried cargo | `PlayerIslandData` on the same object (`playerId` 0 or 1, `crownPair`, `passenger`, `isFormationActive`, `carryingCargoDataID/Variant`) | per seat, per island | `Player` as `Persistent.IBehaviour`, `Player.cs:2232-2282`; `PlayerIslandData.cs` |
| Position | the object's `localPosition` | per seat, per island | overwritten when a guest joins (section 3) |
| Mount | **not** on the player object: the campaign's `steedStatuses[46]`, one entry per steed *type* with `position = Ridden` and `player = 0/1` | per campaign | `SteedStatus.cs`; `CampaignSaveData.GetPlayerSteedType`, `CampaignSaveData.cs:1831-1841`; at every island load `ApplyAppearance` creates each seat's steed from it (`CampaignSaveData.cs:1110-1120`), and `CheckForSteedlessRuler` gives a seat without one its default steed (`:2154-2165`) |
| Look | `player1Appearance` / `player2Appearance` (model, hat, crown pair, ruler item, skin and colours) and `player1SelectedAppearance` / `player2SelectedAppearance` | per campaign | `CampaignSaveData.cs:11-31, 348-354`; applied in `ApplyAppearance` |
| Hermit being carried | `hermitStatuses[type]` with `position = Passenger`, `player = 0/1` | per campaign | `Hermit.cs:22-40`; `ApplyAppearance` `CampaignSaveData.cs:1137-1180` |
| Pouch while sailing | `carryForward.currencyP1` / `currencyP2` (older saves: `coins1/2`, `gems1/2`, `crownedP1/P2`) | per campaign, between islands | `PopulateCarryForward`, `CampaignSaveData.cs:1730-1752`; `ApplyCarryForwardCurrency`, `:1687-1719` |
| Statistics and challenge rank | `P1_...`/`P2_...` stats inside `persistentStats`; `challengeRank` / `challengeRankP2` | per campaign | `Stat.cs:113-147`; `CampaignSaveData.cs:267-269` |
| Which island | the campaign's `currentLand`; both seats are always on the same island | per campaign | there is only one live island |

Consequences of the layout (ORIGINAL):

- A steed type can be ridden by one seat at a time (`steedStatuses` is indexed by type). A mount
  held by Player 2 is not lying around for Player 1.
- On a new reign after the crown is lost, both pouches are emptied (`ApplyInventory`,
  `CampaignSaveData.cs:1378-1383`: `p1.wallet.Reset(); p2.wallet.Reset()`), and the look is
  chosen again (`Game.cs:1229-1232`).
- When the campaign sails on, both seats' pouches travel, present or not
  (`PopulateCarryForward` reads `kingdom.playerTwo.wallet` unconditionally), and both crowns are
  restored on arrival (`ApplyInventory`, `:1369-1377`).

### Per kingdom (campaign or island), not per seat

| What | Stored in | Code (ORIGINAL) |
|---|---|---|
| Gems in the gem chest (the "bank" for gems) | campaign field `storedGems`, one number for the whole campaign; every island's chest shows it | `PayableGemChest.cs:46-50` (write), `:63-68` (read on enable) |
| Coins with the banker | the island's `Banker` object, `BankerData.stashedCoins` | `Banker.cs:493-506`, `BankerData.cs` |
| Gem chests found on islands | island `Chest` objects; summarised per land as `LandMapData.gems` for the map | `CampaignSaveData.cs:112-116, 180-203` |
| Unlocked mounts, hermits, monarchs, items of power, gods | `steedStatuses`, `hermitStatuses`, `rulerStatuses`, `itemOfPowerStatuses`, `deityStatuses` | `CampaignSaveData.cs:282-297` |
| Boat, dock, buildings, people, dropped crowns, stolen gems | island objects; `KingdomData` (`droppedCrown`, `droppedSecondCrown`, `numStolenGems`); reign info `boatConstructed` | `Kingdom.cs:3221-3267`, `KingdomData.cs`, `CampaignSaveData.cs:33-70` |
| Coat of arms, reign number, previous reigns | campaign | `CampaignSaveData.cs:277, 358` and `ReignInfo` |
| "Tutorial completed", options, play time | the whole file (`GlobalSaveData._hasCompletedTutorial`, `prefs`) | `GlobalSaveData.cs:44, 145-155` |

### How many seats, and how a seat is identified (ORIGINAL)

Exactly two. A seat is identified **only by its index**: `playerId` 0 or 1 in the saved object,
the object names "Player 1"/"Player 2", the `player` field in steed and hermit statuses, the
`P1`/`P2` names of the appearance and carry-forward fields. `SetupAsPlayer` rejects any id other
than 0 and 1 (`Player.cs:561-565`). There is no name, platform account or device id anywhere in
the save, and nothing in it is bound to a Steam id.

The port's decision D7 (`docs/decisions.md:99-117`) records the same from the
other side: every layer assumes exactly one remote peer and "the save format all have exactly two
slots"; a third monarch would be a rewrite of the game's co-op.

Observed in the rig's host saves (read only): every save holds both objects. In `saves-pc` and
`qol-rig`, single-player rig runs, Player 1 had moved (x = -32.8 and -26.4) while Player 2 was
still at the spawn point (x = -44.0) and was written all the same, with its wallet and
`PlayerIslandData`; `steedStatuses[8]` is `Ridden` by player 0 and `[9]` by player 1 in every
file. So the absent seat **is** written while it is inactive. (Whether that comes from the
player prefab's `persistInactive` flag is set in the asset, not in code; the behaviour is what
matters and the files show it. What has not been observed is a non-empty wallet on an absent
seat: all examined seats held 0 coins except `cheats-a`'s Player 1. Test in "Could not
determine".)

## 2. Who holds the save in online co-op

- **Only the host writes it** (ORIGINAL). The host's run loop saves at daybreak (`kingdom.IsSafe`)
  and on request (`Game.cs:715-833`, `IslandSaveData.SerializeObjects`), and the island save
  writes both player objects, so **the joiner's pouch, gems, crown, look, carried hermit and mount
  are in the host's save**, as the host's game sees them. The mount is in the host campaign's
  `steedStatuses`.
- **The joiner keeps nothing of the host's kingdom** (ORIGINAL). On connecting, the client's
  game swaps in throw-away stubs: `NetworkBigBoss.Client_OnConnected` creates
  `_clientCampaignStub` and `_clientGlobalStub` (`NetworkBigBoss.cs:635-636`) and
  `CampaignSaveData.current` / `GlobalSaveData.loaded` return them while they exist
  (`CampaignSaveData.cs:393-395`, `GlobalSaveData.cs:94-96`); they are dropped on disconnect
  (`:676-677`). The host's world reaches the client only as a stream (world sync).
- **The joiner's own kingdoms** stay as they were. MOD measurement: a joining game writes its own
  save once when it leaves its campaign to join, and not again; on the way home it reloads its
  own save (`docs/port/multiplayer.md:229-235, 875-878`, test `WatchSessions`). The
  joiner's own campaign has its own two seats; nothing that happens in the host's kingdom changes
  them.
- The MOD does not change any of this. A watcher's game is a client world as well and is never
  saved (`docs/port/multiplayer.md:829-831, 875-878`).

## 3. Joining: which seat, and is there an identity

- **The joiner always gets seat 2** (ORIGINAL). The router has one connection and rejects a second
  client (`UNetRouter.Server_HandleOnConnect`, `UNetRouter.cs:219-248`, `RejectClient(1)`); when
  the client has caught up, the host activates Player 2 next to Player 1
  (`UNetRouter.CatchupPlayers`, `UNetRouter.cs:992-1010`) and the client takes control of
  Player 2 (`Kingdom.RecvSpawnP2`, `Kingdom.cs:3287-3308`). Nothing resets Player 2's wallet,
  mount or look on the way in.
- **Not tied to who they are, and order does not matter**: there is only one guest seat, so
  friend A and friend B take the *same* seat whenever each joins, and each gets what the seat
  holds at that moment (the last guest's coins, gems and mount).
- **The look**: only the first guest of a campaign chooses one. The host lets a joiner choose only
  while `player2SelectedAppearance` is false (`NetworkBigBoss.cs:562`,
  `ProgramDirector.cs:869-876`); the choice is stored for seat 2 (`UNetRouter.RecvP2SelectSkin`,
  `UNetRouter.cs:1208-1215`). A later guest inherits it until a new reign resets the flag.
- **Identity in the ORIGINAL**: on Steam, the menu shows the other side's Steam persona name
  (`SteamPlatformManager.RemoteUsername`, `SteamPlatformManager.cs:89-96`) in the menu's
  "remote user" box (section 6). It is display only: never saved, never used to pick a seat.
- **Identity in the MOD**:
  - The relay gives each connection a peer id: host 0, clients 1, 2, 3 in join order, never
    reused within a room (`services/relay/PROTOCOL.md:17-20`). It changes on every join.
  - The HELLO frame carries a name (`Framing.Hello`, `port/mod/K2C.Mod/Net/Framing.cs:111-120`; at most
    64 bytes, cleaned, `:122-150`). The local name is `SteamHooks.LocalUsername`
    (`port/mod/K2C.Mod/Hooks/SteamHooks.cs:41-45`): the environment variable `K2C_PLAYER_NAME`
    (`ModEnv.cs:26`) or, on Android, the system property `debug.k2c.player_name`, else
    **"Player"**. Players cannot set it (test knobs only; the rig tests set it,
    `tests/integration/mp_support.py:51`). The host keeps it as `Session.RemoteName`
    (`port/mod/K2C.Mod/Net/Session.cs:147, 727-756`) for the panel; it is not stored and not used to
    choose a seat.
  - There is no install id, account id or device id in the session protocol. (The optional cloud-save
    account (D39) never travels in a game session.)

## 4. The scenarios, traced

### (a) Two play; the friend disconnects; the host sails on; the friend joins again

1. Friend leaves. ORIGINAL `NetworkBigBoss.Server_OnClientDisconnected`
   (`NetworkBigBoss.cs:582-619`): Player 2's running payment is cancelled
   (`CancelTransaction`); `DropFloatingCurrency` runs but does nothing on the host, because it
   only acts with local authority, which the host does not have over Player 2
   (`Player.cs:1855-1866`); the carried hermit is set down (`DumpPassenger`, hermit status back to
   `Roaming`, `Player.cs:2153-2163`); Player 2 is switched off (`SetActive(false)`); crowns are
   checked (`CheckCrownsAfterCoop`, below). MOD: the host's session goes back to `Hosting` and the
   room stays open (`docs/port/multiplayer.md:36, 229-231`); the panel says
   "PLAYER LEFT / PLAYER LEFT YOUR GAME." (`port/mod/K2C.Mod/Net/Ui/NetPanel.cs:687-692`).
2. Host sails. ORIGINAL: `PopulateCarryForward` copies **both** pouches, Player 2's included
   (`CampaignSaveData.cs:1734-1739`). On the new island `ApplyStartPosition` puts Player 2 at the
   boat only if it is active (`:1320-1323`), `ApplyInventory` gives both seats their crown back
   (`:1369-1372`), `ApplyAppearance` recreates Player 2's steed from `steedStatuses`
   (`:1110-1120`) and `ApplyCarryForwardCurrency` restores Player 2's pouch (`:1695-1698`).
   Player 2 stays switched off.
3. Friend joins again (same room if it is still open, else a new code). ORIGINAL: Player 2 is
   placed next to Player 1, on the side towards the camp (`CatchupPlayers`), with **the same mount
   and the same pouch** as when they left, crown restored by the voyage, same look. A hermit they
   carried before was left on the old island.

Open: the project never tested land travel in a session, with or without the guest
(`docs/port/multiplayer.md:729-732`). Whether the room survives the host's land change while no guest
is connected is not settled by the code (the mod ends the session only when the router stops
hosting, `Session.cs:582-587`). Test below.

### (b) "Three play, each carries 3 gems, one never returns"

Three monarchs cannot play: the third participant is a watcher with no seat, pouch or mount
(D7; `docs/port/multiplayer.md:758-878`). The question therefore applies to Player 2. If Player 2 holds
3 gems and their player never returns (ORIGINAL throughout):

- **Gems, coins, mount: kept in the idle seat.** Not lost, not dropped, not returned to the
  kingdom. They are saved with the seat at every save, carried to every new island, and handed to
  whoever next takes seat 2 (a later online guest, or the host's own split-screen second
  player). Player 2's mount stays reserved: that steed type is `Ridden` by player 1 and Player 1
  cannot ride it.
- **They are lost only when the reign ends**: `wallet.Reset()` on both seats
  (`CampaignSaveData.cs:1378-1383`).
- **The body**: an absent Player 2 is not in the world (`SetActive(false)` on disconnect, and at
  every load on a host without a guest, `Player.SetupAsPlayer`, `Player.cs:579-590`). It cannot be
  attacked and cannot lose its crown.
- **Does the absent seat's crown keep the reign alive?** No. `Kingdom.GetCrownsLeft` counts only
  active monarchs (`Kingdom.cs:824-836`); greed ends the reign when no active crown is left, or
  when Player 2 is not active and Player 1 has no crown (`Enemy.cs:277`).
- **Crown hand-over**: when Player 2 leaves (and at launch), `CheckCrownsAfterCoop`
  (`Kingdom.cs:3168-3194`) gives a crownless Player 1 Player 2's crown (Player 2 loses it), or
  hands Player 2's dropped crown to Player 1, or removes a leftover loose crown.
- **Hermit**: set down at disconnect; at load, a hermit saved as Player 2's passenger while
  Player 2 is absent is turned loose ("Couldn't find hermit's owner P2, so they're roaming now",
  `CampaignSaveData.cs:1143-1147`). This is the only "absent player" handling the game has.
- **Carried cargo**: stays in the seat's `PlayerIslandData`; at load, a Player 2 cargo is
  created as a free object at Player 2's position (`Player.cs:2268-2280`).

### (c) Rotation: host with F1, later host with F2

The belongings do **not** stay separate. F2 takes the same seat 2 and gets F1's coins, gems,
mount and look (F2 is not offered a look of their own, section 3). When F1 comes back, F1 gets
whatever F2 left. ORIGINAL; the MOD adds nothing. Workaround without code: one campaign slot per
friend (10 slots), each slot's seat 2 then belongs to one friend in practice.

### (d) The host's kingdom played alone after co-op, then in co-op again

- Alone (ORIGINAL): Player 2 is switched off at load (`SetupAsPlayer`), its pouch and mount stay
  in the seat and are written at every save (observed, section 1), `CheckCrownsAtLaunch` runs the
  crown hand-over (`Kingdom.cs:3152-3166`), a carried hermit is turned loose. The host's own seat
  1 is unaffected.
- If the host turns on **split-screen** on that device, the local second player takes seat 2 with
  everything in it (`Menu` toggle, `Menu.cs:1850-1870`, `HandleCoopToggle` `:3240-3270`). Same
  seat as the online guest.
- In co-op again: whoever joins gets seat 2 as it was saved (section 3).

### (e) A save moved to another device or exported and imported

Nothing player-related changes. The `.k2csave` archive carries the game's files byte for byte
(MOD, `docs/port/saves.md:22-55`), and the files hold nothing device- or account-bound (ORIGINAL). Seat
2 travels unchanged, the cheat mark too (`docs/port/saves.md:57-67`). One effect follows from "seat 1
is the device holding the save": if the save is installed on F1's phone and F1 hosts, F1 plays
seat 1 with the old host's pouch and mount, and the old host, joining, gets seat 2.

## 5. The tutorial

What the code shows (no claim beyond it):

- ORIGINAL: **joins are refused while the opening intro runs.** Every run starts unjoinable
  (`Game._Run`, `EnterUnjoinableSegment`, `Game.cs:481`) and becomes joinable only on reaching
  `State.Playing` (`Game.cs:683-687`). In a fresh campaign with tutorials on, the intro waits
  until the monarch rides off or the player holds the skip button (`Game.cs:602-682`, skip offered
  only if the tutorial was completed before, `:614-619`). With tutorials off it is skipped at once
  (`:609-612`). While unjoinable the router rejects a connecting client (`RejectClient(4)`,
  `UNetRouter.cs:233-240`). The same block applies during loss, sailing away, greed defeat and a
  few cut scenes (`Game.cs:746-756, 1080, 1238, 2060`, `CliffPortalState.cs:266`,
  `TimeStatue.cs:160`).
- MOD: the host does not hand a joiner to the game until `joinAvailable` is true
  (`Session.TryAttach`, `port/mod/K2C.Mod/Net/Session.cs:869-884`, check at `:873`). The joiner waits;
  its join gives up after 240 s (`join_timeout`, `docs/port/multiplayer.md:142`). So a host idling in
  the intro for 4 minutes makes the friend's join fail.
- ORIGINAL: `Game.InSaveSkipJoinState` (`Game.cs:453-460`) is true while the starting tutorial is
  incomplete; its only caller is the Steam invite path, which then skips saving the joiner's own
  campaign before leaving it (`SteamPlatformManager.cs:492-495`). The port does not use that path
  (it joins through `Game.JoinRemoteGame`), so this check is never reached.
- ORIGINAL: the starting tutorial counts as complete once the campaign reaches day 2, or when
  completed or skipped (`TutorialManager.IsStartingTutorialComplete`, `TutorialManager.cs:19-33`);
  a run that starts with split-screen co-op active completes it at once (`Game.cs:552-555`).
  Until then the **host's** world holds back beggar camps (`IsBeggarSpawnAllowed`), the merchant
  (`MerchantSpawner.cs:49`) and some archer and javelin behaviour (`Archer.cs:945, 1352, 1376`,
  `JavelinThrower.cs:995, 1043`). These are host-side world rules and are replicated like the rest.
  One local rule (`Player.cs:1284`, the mount's tiring while running) reads the local game's
  tutorial state; on a joiner it comes from the joiner's own stats. Whether that makes the guest's
  mount behave differently on day 1 is not settled.
- ORIGINAL: tutorial hint texts are shown on Player 1's camera (`InfoText.ShowPos.P1MainCamera`,
  `Game.cs:607-620`); nothing places them for the guest.
- No check in the MOD's network code (`port/mod/K2C.Mod/Net/`) looks at the tutorial, and the
  project's docs contain no advice about it. All co-op tests start campaigns with tutorials
  switched off (`docs/port/automation.md:67`; `port/mod/K2C.Mod/Automation/Controller.cs:467-477, 539-541`),
  so hosting or joining a campaign still in its tutorial has **never been run** by the project.

Plain reading: the advice "finish the tutorial before inviting friends" matches the one hard
block found (no joins during the intro), plus the untested ground after it. Nothing found breaks
a save.

## 6. Player names

- ORIGINAL: the menu has a "user" box and a "remote user" box (`Menu.userPanel`,
  `remoteUserPanel`, texts `localUserText` / `remoteUserText`, `Menu.cs:298-301, 504-507`; set by
  `Menu.SetRemoteUserPanel(local, remote = "--")`, `Menu.cs:1177-1186`). On Steam it is filled
  with persona names: the host's at hosting start, with "--" for the other side
  (`UNetRouter._StartHosting`, `UNetRouter.cs:650-656`), updated by Steam lobby/P2P callbacks when
  someone connects (`SteamPlatformManager.cs:409-431`); the client's at connect
  (`UNetRouter.Client_HandleOnConnect`, `UNetRouter.cs:166-178`); hidden at disconnect
  (`UNetRouter.cs:905`). No nameplate or HUD label for co-op monarchs was found; where on screen
  the remote-user box sits (pause page or multiplayer page) is laid out in the menu asset, not in
  code.
- MOD protocol: HELLO carries a name (section 3). The relay itself carries no names.
- MOD, what is shown today (public build, no name set anywhere, so every copy is "Player"):
  - multiplayer panel status line (`NetPanel.StatusLine`, `port/mod/K2C.Mod/Net/Ui/NetPanel.cs:477-508`):
    host "PLAYER IS PLAYING / DIRECT CONNECTION", guest "PLAYING WITH PLAYER / ...";
    on the guest's departure "PLAYER LEFT YOUR GAME." (`:692`); the debug-console notice
    "PLAYER CAN USE IT TOO." (`Cheats/CheatNotices.cs:83`);
  - the game's remote-user box: on the host, "--" for the guest for the whole session, because
    the only code that would update it is the Steam callbacks above, which never fire in the port
    (the mod's `CreateLobby` hook, `Hooks/SteamHooks.cs:49-55`, replaces the lobby). On the guest
    it is filled at connect with `SteamHooks.RemoteName`, which the host's HELLO sets
    (`Session.cs:748-749`); the host sends that HELLO only after receiving the guest's
    (`Session.cs:878`), while the guest's connect event fires on its next poll (`Session.cs:1301`),
    so it most likely also reads "--" (inference from ordering, not observed);
  - the pause menu's own page gets only the mod's "CHEATED" label from the port
    (`docs/port/debug-console.md:61-62`); no names.
- Confirmed: other players' names are not shown in a useful way. Causes: (1) there is no player
  name setting (only `K2C_PLAYER_NAME` / `debug.k2c.player_name`, `docs/port/patches.md:31`); (2) the
  game's remote-user box is never refreshed by the port. Where a name could come from without
  accounts: typed by the player in the port's settings, stored with the preferences, sent in
  HELLO (already wired), shown in the panel and pushed into `Menu.SetRemoteUserPanel` when HELLO
  arrives.

## 7. Options

Two cross-cutting facts decide most risks:

- **State hashes** (`port/mod/K2C.Mod/Net/StateHash.cs:106-155`) compare days, land, biome, kingdom
  counters, bookkeeping set sizes and the active count of every synchronised pool
  (`pool.Coin` included). Wallets, steed statuses, the gem chest and appearances are **not**
  hashed (`diag.coins` is diagnostics only, `:153`). A change the host makes while **no guest is
  connected** happens before the next guest's world sync, so host, guest and watcher start equal.
  A change made while a guest plays must go through the game's replicated paths (pool spawns,
  RPCs) or it will split the two worlds, even where the hash would not notice.
- **Loadable by the unmodified game**: changes made through the game's own objects are saved by
  the game's own routine in its own fields. Extra mod data can ride in the campaign's
  `shownOracleHints` list, as the cheat mark does: the game only adds to it and looks keys up
  (`docs/port/debug-console.md:125-136`, `docs/decisions.md:285-289`).

The project's rules: the debug console marks a campaign for good at its first state-changing
command (`docs/port/debug-console.md:5-9, 138-144`); `CONTRIBUTING.md` (rules 2 and 4) rules out save
edits that grant DLC or progress, and new cheat or progress commands. None of the options below is a console
command. The ones that move belongings are judged by **conservation**: they may move a seat's own
coins, gems and mount into the kingdom's own stores, never create any.

### A. Do nothing, explain

- Player sees: a short text (in the multiplayer docs and, optionally, the panel's "player left"
  message: "THEIR COINS, GEMS AND MOUNT STAY WITH PLAYER 2: WHOEVER JOINS NEXT GETS THEM.").
  Advice: a friend stopping for good pays gems into the gem chest and drops coins (the game's
  own drop: pressing pay away from anything payable, `Player.cs:1640-1660, 1908-1913`); one
  campaign slot per group of friends.
- Mod change: text only (`NetPanel.cs:692`, `docs/port/multiplayer.md`).
- Risks: none. Not cheating. **Small** (hours).

### B. Player name setting, names shown

- Player sees: a NAME entry on the Mod page; the panel says "CARLA IS PLAYING"; the game's
  remote-user box shows the other name on both sides.
- Mod change: a string preference (as `Net/RelaySettings.cs` stores the relay, through
  `Isolation.Prefs_*`), read by `SteamHooks.LocalUsername` (`Hooks/SteamHooks.cs:41-45`) after the
  test knobs; a text row on the Mod page, which today has only toggles and choices
  (`Settings/ModSettings.cs` stores ints, `docs/port/mod-settings.md`), so the row is new UI (a copy of
  the network panel's `InputField`, soft keyboard on Android, the browser build too); in
  `Session.OnHello` (`Net/Session.cs:727-756`) call `Menu.SetRemoteUserPanel(local, RemoteName)`
  on both sides. Names are already cleaned on receipt (`Framing.CleanName`) and fitted for the
  menu font (`TextFit.Name`).
- Risks: none to game state or hashes; wire format unchanged (`m1`). Not cheating.
- **Small to medium (1-2 days)**: the text-entry row and its touch/keyboard check are the work.

### C. Remember the seat's owner and warn (the "lock" with a bypass)

- Player sees: when someone other than the last Player 2 joins, the host gets the game's message
  box: "THIS KINGDOM'S PLAYER 2 THINGS (12 COINS, 3 GEMS, THE UNICORN) WERE CARLAS. BOB WILL TAKE
  THEM." OK lets Bob in (the bypass), Cancel refuses him with a clear message on his side. An
  optional "keep Player 2 for Carla" switch refuses others until switched off. A "fixed player
  count" lock adds nothing: the game has exactly one guest seat; "allow online joining" already
  is the on/off.
- Mod change: an install id (random, made once, stored with the preferences) sent in a **new
  frame kind** before HELLO (HELLO's name runs to the frame's end, so it cannot be extended; older
  builds skip unknown kinds, `docs/port/multiplayer.md:244-251`, network tag stays `m1`); the owner
  record as one `shownOracleHints` entry (for example `k2c.seat2=<id>`), written by the host at
  attach; the prompt between HELLO and `TryAttach` (`Net/Session.cs:869-884`), reusing the
  message box with OK/Cancel that the watch offer uses; a refusal through the existing ROLE_REPLY
  "full" and relay kick path (`docs/port/multiplayer.md:585-592`) with a new reason text. Depends on B
  for readable names (the id alone works without it).
- Risks: no game-state change, so no hash or loadability risk; the unmodified game keeps the
  extra hint string, as with the cheat mark. The prompt must be answered before the guest's
  240 s join deadline. The id is not authentication (a friend could copy another's id); fine
  among friends, say so. Not cheating.
- **Medium (2-3 days)** with B, mostly the prompt flow and a rig test with three instances
  (host, F1, F2) joining in turns.

### D. "Return Player 2's things to the kingdom" (absent-player handling)

- Player sees: when hosting with no guest connected (and offered inside C's warning), "RETURN
  PLAYER 2'S THINGS": Player 2's gems go into the gem chest, the coins are dropped at the camp
  (or handed to the banker if the island has one), the mount goes to a stable and Player 2 gets
  the default steed. Player 1 can then use all of it through the game's normal actions.
- When to run it: **on demand**, not automatically. At disconnect would empty the pouch of a
  friend whose connection merely dropped; at load the host cannot know who will come back. The
  game's own precedent (hermits turned loose at disconnect and at load) is the same idea for a
  smaller thing.
- Mod change: a new host-only routine (e.g. `port/mod/K2C.Mod/Saves/SeatRelease.cs`) that refuses
  while a guest or watcher is attached, then uses the game's code: gems into `storedGems` through
  the chest (`PayableGemChest.Pay`, one gem per call, when the island has the chest object; else
  the campaign field, which the next chest shows) and out of Player 2's wallet; coins dropped as
  real coins near the camp (`Wallet.DropCurrency` with Player 2 placed there first) or put in the
  banker's stash; the mount through `Player.Ride` with a default steed, which sends the old one
  to a stable or loose and records it as roaming (`Player.cs:714-761`); a carried cargo dropped.
  UI in `Net/Ui/NetPanel.cs`. Patch-plan entries only if a game method must be hooked.
- Risks: the mount step is the delicate part (Player 2 is inactive; `Ride` expects a live rider;
  unique steed types; island without a stable). Coins on the ground can be taken by greed or
  beggars, which is the game's normal risk for dropped coins; the banker avoids that where it
  exists. Hashes: safe if it only runs with nobody attached (the next world sync carries the
  result; `pool.Coin` then agrees on both sides). Loadability: only game fields change, written
  by the game's own save. Cheating: conserving and through the game's own sinks, so not a cheat
  in the sense of the console rule; recommend no mark, a log line, and a decision
  recorded in `docs/decisions.md`.
- **Medium (3-5 days)**: three separate transfers, the mount handled through the game's own
  routine, and rig tests (seat with coins, gems and a special mount; release; save; reload; then a
  guest joins and hashes match).

### E. Per-person seats: the same person always gets their own belongings

- Player sees: F1 and F2 each find their own coins, gems, mount and look when they come back,
  whatever happened in between.
- Mod change: everything in C, plus a per-identity stash in the save (a `shownOracleHints` entry
  per person with their pouch, mount type and look), and a swap at attach **before** the world
  sync: park the leaving owner's seat contents in their stash, load the newcomer's stash or a fresh
  seat (empty pouch, default steed, `player2SelectedAppearance = false` so they choose a look).
  Stashes must be discarded on a new reign (else they would survive a lost crown, which the game
  never allows) and on a new campaign.
- Risks: largest of all. The swap runs inside the join, between `TryAttach` and the guest's world
  sync request; anything done after the snapshot splits the worlds. Steeds are unique per type:
  a parked special mount has to go somewhere (back to a stable, i.e. it stops being personal).
  Stashed gems are invisible to the unmodified game (the save still loads, but they are simply
  not there), and while parked they are safe from greed and from loss of the crown, which is an
  advantage the game does not give: careful rules needed for this not to count as cheating.
- **Large (1-2 weeks)**: protocol, stash format, swap timing, steed handling, reign rules, tests
  with rotating guests.

### F. A players view (and recovery) in the saves app

- Player sees: in "K2C Port saves", per kingdom slot: island, day, Player 1 and Player 2 with
  coins, gems, crown, mount, plus the gems in the chest and the cheated mark. A recovery button
  would offer D's transfer.
- Mod change (read only): parse each campaign's current island object list (the wallet and
  player data are JSON strings inside the JSON, `componentData2[].data`), `steedStatuses`,
  `storedGems`; in `port/android-shell/java/org/k2c/port/SavesActivity.java` and the PC tool
  (`k2c/saves.py`, a `saves info` extension), with the cross-reader tests
  (`tests/integration/test_saves_java.py`). The Java parsing would be built on
  `JsonScan`/`SaveArchive`.
- Recovery offline is where it gets risky: the app has no game logic (stables, steed objects,
  coin objects), so editing the island object list by hand can produce saves the game handles
  badly. Safer: the app only writes a request (`k2c.release-seat2` in `shownOracleHints`) that
  D's routine carries out at the next host load, with the game's own code.
- Risks: read-only listing none. Edits: loadability risk if done by hand; cheating unless strictly
  conserving; `CONTRIBUTING.md` rules out edits that grant progress, so no free-form editor.
- **Medium (2-3 days) read-only**; recovery by request **small on top of D**; a real offline
  editor **large (a week or more)** and not recommended.

### G. Simpler things not on the list

- One campaign slot per group of friends (10 slots): separates belongings today, no code.
- Show the absent seat's contents in the host's panel while hosting alone ("PLAYER 2 HOLDS 12
  COINS, 3 GEMS, THE UNICORN"): **small**, read-only, makes the problem visible.
- Finish the intro before switching "allow online joining" on, or have the panel say "THE GAME
  ACCEPTS PLAYERS ONCE THE MONARCH RIDES OFF" while `joinAvailable` is false: **small**.

### Recommendation

The smallest set that makes the common cases sensible:

1. **B** (names), because the warning in step 2 needs them and it fixes the reported bug.
2. **C** (seat owner record and warning with OK as bypass), so nobody takes a friend's pouch
   without the host knowing.
3. **D** on demand, offered inside C's warning and in the panel, for the friend who stopped
   playing: their gems go to the chest, coins to the camp or banker, mount to a stable.
4. **A** text and the panel line from **G**, so players understand the one-seat model.

Together about 1-1.5 weeks, none of it touching the wire format's compatibility (`m1`), the
state-hash design, or the save format. Rotating friends then either keep separate campaign slots
(no code) or get a warning and a clean seat; a friend who stops has their belongings returned to
the kingdom. Skip E and an offline editor unless rotation with personal belongings turns out to
matter a lot in practice.

## Could not determine, and the test that would

| Question | Test |
|---|---|
| A non-empty wallet on an absent seat survives a host-alone save and reload | Rig: host + guest, guest picks up coins and gems, leaves; host plays to a daybreak save, quits; read Player 2's `WalletData` in `global-v35`; reload and join again, check the guest's purse |
| The room survives a land change while no guest is connected | Rig/device: host with "allow joining" on, guest leaves, host sails; check `net_state` (`Hosting`) and join with the same code |
| The full trace of scenario (a) (position, mount, pouch after rejoin on a new island) | Same session as above, `net_state` plus a save inspection on both islands |
| Where the game's remote-user box appears and what it reads in the port | Rig session with `K2C_PLAYER_NAME` set on both sides; UI dump of `remoteUserText`/`localUserText` and a screenshot of the pause and multiplayer pages on host and guest |
| A guest's mount tiring on the host's day 1 (`Player.cs:1284`) | Join a fresh campaign with tutorials on; compare the guest's stamina behaviour with the host's |
| Anything else that breaks when hosting a campaign still in its tutorial | `new_game` with `tutorial: true`, host, let a guest join after the monarch rides off, run `MultiplayerSoak` style hashing for a day |
| Coins mid-payment when a guest disconnects (host-side `DropFloatingCurrency` is a no-op) | Guest disconnects while holding pay over a payable; count `pool.Coin` and the guest seat's wallet before and after |
| Which islands show the gem chest (`PayableGemChest`) | Level data, not code; check each island's object list in a late-campaign save |
