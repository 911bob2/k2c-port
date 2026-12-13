<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Debug console

An optional extra (decision D18): a small console in the pause menu with a few debug commands,
like the debug console of other ports. It works only while the host of the game (or a player
alone) has switched it on, and the first command that changes the game marks the campaign as
cheated for good. The code, the frames and the automation commands still use the word "cheat"
(`port/mod/K2C.Mod/Cheats/`, CHEATS / CHEAT / CHEAT_RESULT, `cheats` / `cheat` / `cheat_console`, the
mark `k2c.cheated`); players and this document say "debug console".

Code: `port/mod/K2C.Mod/Cheats/` (`CheatPolicy.cs` the switch and the mark, `CheatCommand.cs` the
command language, `CheatRunner.cs` running commands, `CheatConsole.cs` the console,
`CheatAutomation.cs` the automation commands). Frames: `port/mod/K2C.Mod/Net/Framing.cs`,
`Session.cs` ("internals: cheats").

## The switch

`K2C.Mod.Cheats.CheatPolicy` (static, main thread, no user interface):

| Member | |
|---|---|
| `bool HostAllows` | the debug console may be used now: this side's switch, or (a playing client, a watcher) the host's |
| `void SetHostAllows(bool)` | turns the switch; only with world authority and while a campaign is played (`CanSet`), otherwise it does nothing and logs why |
| `bool CanSet` | this side may turn the switch (alone or hosting, in a campaign) |
| `event Action<bool> Changed` | `HostAllows` changed (on every side, also when the host's word arrives) |
| `event Action StateChanged` | anything below changed |
| `bool InfiniteMoney`, `bool Invulnerable` | the lasting commands that are on |
| `bool CampaignMarked` | the campaign being played carries the mark (online: the host's campaign) |
| `bool FollowsHost`, `bool HostKnowsCheats` | this side follows a host's policy; that host sent it |

The switch is off at start and belongs to the campaign being played, not to a reign or a land.
It stays on, with the lasting commands, through everything that keeps the campaign: the game's
own saves (the dawn autosave, `save`), a lost crown (a new reign), sailing to another land or back
to an earlier one, an island restarted, and the game's loss in a Greed Queen fight, which reloads
the campaign's last save. It goes off when another campaign is played (another
`CampaignSaveData` object, other than that reload), when this side joins someone else's game, and
when the program starts; it is not saved, so SAVE + QUIT (which ends the program) and a restart
bring the campaign back with the switch off. Turning it off also ends the lasting commands and
stops a running skip; the mark stays.

How the mod tells (`CheatPolicy.Tick`, the rule in `Cheats/CampaignContinuity.cs`): the game
loads every land, also after a lost crown, through its loading states (`ProgramDirector`:
`LoadingIslandSaveData`, `ShowingSplash`, ... `RunningGame`), with no campaign for a while and then
the same `CampaignSaveData` object again. While no campaign is there everything is held, the mark
too, so the host's CHEATS word does not change while a land loads. The same object keeps the
switch; another object turns it off. The one exception is the reload after a loss
(`Game.OnLossReload`, then `Game.Result.Reload`): the game reads its global save from disk again,
a new object of the same slot. The mod notes the slot (`currentCampaign`, `currentChallenge`)
when the game announces that reload, and the next campaign played in that slot, if it is not a new
one, keeps the switch and the lasting commands. Reloads for other reasons (the game's own cloud
sync, `Game.Reload`) are another copy of the save, like an installed archive, and turn it off.
Earlier builds turned the switch off on every land load: they took `ShowingSplash` for the title
screen, which this game passes whenever it loads a land. Reproduced on the rig with those builds:
the switch and the lasting commands were off after a lost crown and after each sail, the mark was
dropped for the moment of each load (and with it the host's word to the joiners), and a loss
reload lost a mark that no save had yet.

The Mod page shows the switch (`Cheats/CheatSetting.cs`; [mod-settings.md](mod-settings.md)): key
`debug.console`, label "Debug console", a live toggle that reads `CheatPolicy.HostAllows`, calls
`CheatPolicy.SetHostAllows` and is shown while `CheatPolicy.CanSet`, so only a player alone or
hosting, in a campaign, has the entry (not while a land loads). Nothing is stored for it; the page
follows the policy when the policy switches itself off, and shows it still on after a lost crown
and after sailing (`tests/integration/test_debug_console_setting.py`).

## The console

While the debug console is on the pause menu's main page has a **DEBUG CONSOLE** button (a copy of its
"resume game" button, last in the list); a watcher's menu never has it. When it goes off the
button goes, an open console closes, and a selection on the button moves to "resume game".
While the button shows, the page's column of buttons moves up by one slot: DEBUG CONSOLE sits
where the game's last button (SAVE + QUIT) is otherwise, so nothing covers the difficulty line
at the bottom left; when it goes the column is back where the game has it. (The column is a
layout group sized to its buttons and centred on its pivot; the pivot is lowered so the column
grows upwards. A gamepad or the arrow keys move through the page by the buttons' explicit links:
while the button shows it is linked in under the game's last shown button, whose "down" then
leads to it; its "up" leads back and its "down" goes where the game's button's went. The game's
own link is put back when the button hides; no other link changes.) It opens a dark sheet over the menu with the answers, a
text field (a copy of the network panel's address field, with the game's scripts removed) and
**RUN** and **CLOSE** buttons. A PC keyboard types into the field and Enter runs the line; on a
phone tapping the field opens the on-screen keyboard and its done key runs the line. Closing the
pause menu closes the console. When the campaign is marked, the sheet says so and the pause menu
shows **CHEATED** above its version line (on every side, watchers included); the mark's box is
widened to its text.

The sheet's texts keep the menu font's size: the answers never shrink to fit (no best fit); the
sheet shows the newest lines that fit its box, at most 14 (older ones go off the top; 40 are kept). The field's
text and its hint ("TYPE A COMMAND, OR HELP") are left-aligned and never leave the field; RUN and
CLOSE have their labels centred in the button. A gamepad or the arrow keys move field -> RUN ->
CLOSE and back by explicit links. While the host has it on for everyone the header reads "DEBUG
CONSOLE - ON (SET BY THE HOST)". `cheat_console dump` adds `want=(w,h) fits=...` (and the letters
a font lacks) and `label_offset_y` to each text it describes.

Keys while the console is open. The game reads the pause menu's keys through Rewired, not
through the text field: `Menu.Update` and `Menu.OnCancel` close the menu on the cancel action
(Escape on a keyboard) whenever the menu's private `_interactable` is set, focus or not. While the
console is open the mod clears that flag (not the `interactable` property, which also locks the
menu's canvas) and sets it back one frame after the console closes, if the menu had it before;
Escape then closes only the console. Gameplay keys do not reach the monarch while the menu is
shown (`Game.Update` forwards input only in the Playing states). Arrows, letters and Enter go to
the focused field: Unity's input module gives the selected field the key events first and sends
no navigation or submit while it uses them.

The game's check for a second player (`InactiveInputDetector`) is not stopped by the pause menu's
main page: any key of the second player's keyboard map (E, H, I, K, V among the letters) opened
the game's "ENTER SPLITSCREEN MODE?" prompt behind the console, which then took the next Space or
Enter. The game's own sub-panels (options, the network panel with its address field) suppress
that check while they show; the console does the same while it is open (`Suppress`, and
`EndSuppress` when it closes, only if it was the one that suppressed it). While the field has
the keys, the keyboard maps of both players are switched off too, so typed letters are not also
the monarchs' buttons; the maps it switched off are switched on again when the field loses the
keys or the console closes (the field reads Unity's key events, not the maps). This holds on
Android with a hardware keyboard as well. After a line runs, the field gets the keys back on the
next frame when the line came from a keyboard's Enter, or on a device without an on-screen
keyboard (a PC, a PC's browser); a phone's on-screen keyboard (done key, or RUN tapped) stays
closed until the field is tapped. `cheat_console dump` has an `input:` line (field focus, the
check held, maps held). The rig test checks the flag while the console is
open and after it closes, and the selection after the console goes off; real key presses cannot be
sent to a headless instance, so typing itself (letters and arrows in the field, Escape) is
verified by reading the game's code only.

Alone, the pause menu pauses the game: coins, gems and the switches take effect at once, a skip
runs once the game runs again. Online the game does not pause.

## Commands

| Command | Effect |
|---|---|
| `help` | the list (changes nothing, never marks) |
| `coins N`, `gems N` (1-999; `give coins N` also works) | adds to the purse of the player who typed it; the purse's capacity limits it ("the purse is full") |
| `invulnerable on/off` | the monarchs take no damage (the game's own damage flag, as its debug panel sets it; a new monarch gets it within half a second) |
| `infinite_money on/off` | paying does not empty the purse (the game's own `Wallet.InfiniteMoney`) |
| `skip dawn/dusk` | runs the clock, half an hour per frame, to the next dawn or dusk (at most 48 hours); it stops when the debug console is switched off, the game stops, or the client that asked leaves |

Aliases: `?` for `help`; `coin`, `gem`; `god` for `invulnerable`; `infinitemoney` and `money`
for `infinite_money`; `give` before any command; for the switches `on`/`1`/`true`/`yes` and
`off`/`0`/`false`/`no`; for skip `day`/`morning` (dawn) and `night`/`evening` (dusk). Case does
not matter, a leading `/` is ignored. A number after a switch (`money 500`) is answered with
the switch's usage and `coins 500`. Anything else is answered "Unknown command: x. Type help
for the list." The help and the usage lines write the choices with a slash (`on/off`): the
game's menu font draws `|` like an `I`, and has no quotes or apostrophes, so no answer uses them.

### Scope

The list is closed and no command reaches a general mechanism (no "set", "load", "exec"). Unknown
commands are still rejected. The console does not touch DLC: a build enables exactly the DLC the
player's own Steam account owns (`CONTRIBUTING.md`, rule 2), and nothing in the console changes that or
completes campaign progression; cheat marking and normal progression remain independent of DLC.

### Cheap to add

From the game's own debug facilities, each a few lines in `CheatRunner` plus a parser entry:
enemies retreat (`enemies.Retreat()`), advance the clock by one hour, no taxes
(`Wallet.DebugDisableTaxes`, carried like infinite money), auto-build and auto-chop
(`ConstructionBuildingComponent.AllAutoBuild`, `WorkableTree.AutoChopTrees`), no upgrade
cooldown (`PayableUpgrade.DebugDisableCooldown`), infinite stamina for the mount. The debug panel's
progression buttons (deities, items, lands, quests, rulers, steeds) and setting the tech age are outside
the console's current scope, and no progression command is to be added (`CONTRIBUTING.md`, rule 4).

## The mark

The game's save data has no flag for this (no cheat or debug-tools field in `CampaignSaveData`
or `GlobalSaveData`). The mark is an entry `k2c.cheated` in the campaign's own list
`shownOracleHints` (the oracle hints it has shown). The game only adds hint keys to that list
and asks it whether it holds one, so the entry changes nothing in play; it is saved and loaded
with the campaign, and so travels inside `global-v35` to every platform, in every `.k2csave`
archive, and through the PC game itself. This was chosen over a separate file of the mod beside
the saves because the save has no stable campaign identity to key such a file on (slots are
reused, fields like the start date or the coat of arms can repeat or change), and because a mark
inside the campaign cannot be separated from it by copying saves around; the archive format and
both readers stay as they were.

- Set by the first command that changed the game (status "done"), on the side that ran it: alone
  that side, online the host, in the same frame as the effect. A refused or unknown command, or
  `help`, does not mark. A skip marks as it starts. If a game call throws part way through a
  command, the command answers "failed" and the campaign is still marked when anything may have
  been applied (`CheatRunner.Execute`, `finally`): never an effect without the mark.
- Never removed by the mod. Switching the debug console off leaves it. In co-op it is the host's campaign's;
  the mod marks nothing on a client or watcher.
- Shown in the pause menu ("CHEATED"), in the console, and by `python -m k2c saves info`
  ([saves.md](saves.md)).
- Installing an archive replaces the save file as a whole: it can bring a campaign back to a copy
  saved before the debug console was used in it, which was never cheated in; it cannot strip the mark from
  a campaign that carries it. Like any save content, the mark can be edited out of the JSON by
  hand; it is a record, not a protection.
- It is written to disk with the campaign at the game's next save (daybreak, leaving to the
  menu). If the game is ended before that, the command's effects are lost with the mark. Coins and
  the mark are in the same file (`global-v35`) and the same save: the game's save routine
  (`Game.SaveGameWithFailurePromptRoutine`) first serialises the island's objects (the purses)
  in one frame, then writes the global save with the campaign (the mark). A command between the
  two lands as mark without coins, never the reverse, since the mark is set in the effect's frame.
- What the game does to the list: only `CampaignSaveData.AddShownOracleHint` (called by
  `Oracle`) adds to it and `Contains` reads it; nothing in the game removes from it or clears it,
  and an unknown key is never looked up. Losing the crown (a new reign, `Game._Run`: `reign++` on
  the same campaign, which the game then saves), restarting an island (`ProgramDirector`,
  `Game.Result.RestartIsland`: the island's data is deleted, the campaign kept) and sailing keep
  the campaign object and its mark (rig test). The game's loss in a Greed Queen fight
  (`Game.LossReload`) does not save: it reads the campaign's last save again, so a mark set since
  then would be lost with the command's effects; the mod puts it back on the copy that comes back
  (see "The switch"; rig test with a save made before the first command). Only a new campaign
  replaces it: `GlobalSaveData.CreateNewCampaign` (a new game in the
  slot, `Game.Result.RestartCampaign` handled in `ProgramDirector`, `IslandSaveData.Save` when the
  slot is empty, the global save's own wipe) and, for a challenge, `GlobalSaveData.DeleteChallenge`
  / `TryDeleteChallenge` (restarting the challenge). That new campaign starts from nothing, no
  cheated state carries into it, so it is deliberately not marked; carrying the mark over would be
  a few lines on `CheatPolicy.CampaignLoaded` keyed on the slot.
- A challenge run's campaign is its own `CampaignSaveData` (in `challenges`); a command during the
  run marks that one, and `saves info` lists it under `cheated_challenges` (rig test).

## Online

The host decides and runs everything; its game's own replication carries the results to the
others, as it carries every change the host makes, so the state hashes keep matching.

- `CHEATS` (0x16, `u8` flags): host to the player when it is handed to the game, to a watcher
  when it says hello, and to both on every change of the policy, the lasting commands or the mark.
  A playing client or watcher keeps the host's flags while in the session and forgets them when
  it ends. Every side sets `Wallet.InfiniteMoney` and the monarchs' damage flag from them (below).
- `CHEAT` (0x17, `u32` id, the line): the playing client's console line, normalised. Sent only
  after a CHEATS that said "allowed". The host takes it only from its player or a watcher (from
  anyone else it is not answered), counts it against the limit (five per two seconds per peer,
  before any answer; one "slow down" per window, then silence), refuses a watcher's, checks its
  own switch and authority, and runs it as the client: coins and gems go to the client's
  monarch (player two; the host sets the purse and sends the game's own purse message, which the
  client's game takes as its own count). An oversized or truncated CHEAT, and CHEATS or
  CHEAT_RESULT sent to the host, count as framing errors (three: the peer is refused). A command
  that throws is caught and answered "failed".
- `CHEAT_RESULT` (0x18, `u32` id, `u8` status, text): the host's answer. A joiner gives up on an
  answer after 300 s or when the session ends.

**Watchers (decision A).** Only the monarchs use the debug console. A watcher's pause menu has no DEBUG CONSOLE button,
its own runner refuses ("Only the monarchs can use the debug console"), and the host refuses a raw CHEAT from
it with the same answer; a watcher never runs or marks anything. It still receives CHEATS: its
pause menu and console show **CHEATED** for a marked host campaign, and it sets
`Wallet.InfiniteMoney` from the flags like the others (it pays nothing, so this only keeps every
side's view of the game alike).

**Invulnerability.** Damage is decided only where the world is: `Damageable.ReceiveDamage`
returns at once without world authority, so the host's flag is the one that protects. The game
sends the flag to a client when it changes (`SendInvulnerableState`, only while the client has
caught up), so a client that joins later would not have it; the mod sets it on every side from
the policy (on a client and a watcher from CHEATS), within half a second of a new monarch. The
rig test checks the client's view of both monarchs and a blow on the client's monarch on the
host: without `invulnerable on` it costs coins, with it nothing changes on either side, and the hashes
keep matching.

Saved invulnerability. The flag is written into the save with each monarch
(`Damageable`'s persistent data, `DamageableData.invulnerable`; the rig test reads `true` for
both monarchs in a save made with `invulnerable on`). On this build the monarchs nevertheless come
back vulnerable when the campaign is loaded again (after a kill and after the menu's save and
quit, both in the rig test; a likely reason, not checked further, is that `Damageable.OnDisable`
resets the flag to its prefab value while the loaded world is set up). As a guard for load paths
where the saved value would stick, the campaign carries a second entry, `k2c.invulnerable`, in
the same list while `invulnerable` is on; when a campaign loads with that entry and the console off, the mod
sets the monarchs' flag back once the game plays (it logs how many it found: so far 0) and removes
the entry. A campaign without the entry is left alone, so the game's own uses of the flag (a
monarch on the boat, a steed's jump attack) are untouched; switching `invulnerable` off while one of
those is in effect also clears it, which the game sets again when it next needs it.

Versions (decision B): the network tag stays `m1`. Every peer of a session runs 0.2.0 or later
(the tag carries the game version, and builds before 0.2.0 are for another game version), so every
host sends CHEATS and every joiner reads it. A joiner sends CHEAT only once the host's CHEATS
said "allowed".

**Notices for the people playing with the host.** The mark and the switch must be hard to miss
for whoever joins, not only readable in the pause menu (`CheatNotices.cs`):

| When | Who | Notice |
|---|---|---|
| joined (3 s after the session is connected), the host's campaign marked and the console on | client, watcher | MARKED AS CHEATED / THE DEBUG CONSOLE IS ON. (one notice for both) |
| joined, the host's campaign marked, the console off | client, watcher | MARKED AS CHEATED / THE DEBUG CONSOLE WAS USED HERE. |
| joined, the console on, the campaign not marked | client (watcher: THE HOST HAS IT ON.) | DEBUG CONSOLE ON / YOU CAN USE IT FROM THE PAUSE MENU. |
| the host switches it on | client (watcher: BY THE HOST.) | CONSOLE SWITCHED ON / YOU CAN USE IT FROM THE PAUSE MENU. |
| the host switches it off | client, watcher | CONSOLE SWITCHED OFF / BY THE HOST. |
| the campaign becomes marked | client, watcher | MARKED AS CHEATED / THE DEBUG CONSOLE WAS JUST USED. |
| switched on with a player connected, or a player joins while it is on | host | DEBUG CONSOLE ON / <PLAYER> CAN USE IT TOO. |

The first line is drawn large, the second small, in a box that on a phone holds about 20 large
or 37 small letters (measured on the emulator at 2400x1080); the earlier, longer first lines ran
out of the box on both sides (docs/port/android-input.md, "The debug console by touch"). At join
there is one notice, never two. Changes during the session give one notice each; two that come
within the popup's five seconds (the host switches off and on again) do not cover each other: the
game's popup keeps its own queue (`InterfaceOverlay.AddNotification` enqueues; its routine shows
one notice, waits for it to slide out, then a second later shows the next). Checked on the rig
(`notice_popup_text` shows the first while `notice_popup_queued` is 1, then the second) and on
the emulator (screenshots of both, `touch_coop`).

The host gets no notice about its own mark. Shown with the game's own notification popup
(`InterfaceOverlay.AddNotification`, the one its party invitations use; `allowInMenu` set so it
also shows over the pause menu): two lines for five seconds of real time, no pause, no input
taken, nothing in the game's state, so no effect on the hashes. Chosen over the message box
(modal: it waits for OK) and over the tutorial texts (`InfoText`, which belong to
the tutorial's state). Where the popup is missing the notice goes only to the log and the status
line. On a joiner the network panel's status line carries the facts for the whole session
("PLAYING WITH HOSTY" / "DIRECT CONNECTION" / "MARKED AS CHEATED, DEBUG CONSOLE ON"), and the pause
menu shows **CHEATED** on every side. The rig test checks the text, the reason and that the
popup was used (not how it looks: the rig is headless).

## Automation

Through `Automation.Extensions` (only while automation is on):

| Command | Fields | Reply |
|---|---|---|
| `cheats` | `value` 1/0 (optional): turn the switch first, as the Mod page does; fails without `CanSet` | the state below |
| `cheat` | `text`; `what` `console` (default: pause menu, DEBUG CONSOLE, field, RUN, as a player) or `direct` (the same entry point without the menu); `wait` s | the state plus `status` (`done`, `refused`, `failed`, `info`, or `pending` after `wait`) and `result` |
| `cheat_console` | `action` `open`, `menu` (only the pause menu), `close` (also the menu), `back` (only the console), `select` (the menu's selection on the DEBUG CONSOLE button), `save_quit` (the menu's own save and quit, to the title), `state`, `dump` (the console's objects with screen rectangles) | the state |
| `cheat_test_hit` | `value` 1 or 2: one blow on that monarch through the game's damage call, where the world is (test hook) | the state |
| `cheat_test_end` | `what`: `lose` (`Game.Lose`, the call the game makes when the last crown is taken), `loss_reload` (`Game.LossReload`, its loss in a Greed Queen fight), `sail` with `value` the land (`Game.SailAway` with no boat group and that land, as the game's own debug panel sails), `advance` (the signal the game's tap gives on its loss, loss-reload and sailing screens). Where the world is, while the game plays (`advance`: on those screens). Test hook, not a console command | the state |

State: `allowed`, `can_set`, `follows_host`, `host_knows_cheats`, `infinite_money`,
`invulnerable`, `marked`, `mark_drops` (how often the published mark went from set to unset in
this program; within one campaign it stays), `executed` (commands this side ran), `skipping`,
`wallet_infinite_money`, `p1_/p2_coins`, `p1_/p2_gems`, `p1_/p2_invulnerable`, `role`,
`dlc_owned`, `biome`, `is_watcher`, `can_use`, `console_ready`, `console_open`,
`console_button`, `mark_label`, `menu_shown`, `menu_interactable`, `holding_menu`, `selected`
(the menu's selected object), `program_state`, `game_state`, `land` and `reign` (of
`CampaignSaveData.current`, -1 while there is none), `invulnerable_note`,
`saved_invulnerability_cleared`, `notice_text`, `notice_why` (`join_marked_on`, `join_marked`,
`join_on`, `on`, `off`, `marked`, `host_on`, `host_player_joined`), `notice_age` (s), `notice_count`,
`notice_popup` (the last went to the game's popup), `notice_popup_visible`, `notice_popup_text`
(the two lines the popup shows now), `notice_popup_queued` (notices waiting behind it), `net_status` (the
network panel's status line now), `console_lines`, `console_results`. docs/port/automation.md lists
the same commands. Events: `cheat` (on the side that ran a command: `status`,
`text`, `who`, `command`, `marked`), `cheat_result` (on a joiner, the host's answer).

## Tests

- `tests/unit/net` (`python -m unittest tests.unit.test_net_framing`): the command language
  (accepted forms, aliases, written-back forms, refusals, `money 500`) and the three frames. Its `hostile` mode has two cheat scenarios run by the online rig test:
  `cheat-player` (a CHEAT before ROLE and while pending gets no answer; one while the host is off
  is refused; a flood of 12 gets 5 answers and one "slow down"; after the window it is answered
  again; an oversized, a truncated CHEAT and a CHEAT_RESULT cost the place) and `cheat-watcher`
  (refused "Only the monarchs"; three CHEATS frames send it home). Its unit mode also checks the
  switch's rule across a campaign (`Cheats/CampaignContinuity.cs`).
- `tests/unit/test_saves.py` (`CheatMark`), `tests/integration/test_saves_java.py`: the mark in
  `saves info` and through both archive readers.
- `tests/integration/test_cheats.py` on the desktop rig
  (`K2C_RUN_CHEATS=1 python -m unittest -v tests.integration.test_cheats`). Alone: refused while
  off, the console as a player, the menu's "back" held while it is open and given back, every
  command, the switch and lasting commands past the dawn save, switching off while a skip waits
  (the skip stops, the console closes, the selection moves), the mark after save, kill, restart,
  save and quit, and an archive both ways, saved invulnerability not coming back, a challenge run
  marked as a challenge, and with `cheat_test_end` a loss reload over a save made before the
  first command, a lost crown, sailing to the next land and back: the switch, a lasting command
  and the mark stay, the mark never drops on the way (`mark_drops`), and it is on disk after
  the next save. Online (host, client, watcher): the raw-frame scenarios, refused while
  off, the client's commands run by the host, invulnerability on the client's side and against a
  blow on the host, skips through dusk and midnight asked by the client, the host's own command,
  the watcher refused, matching hashes, and the host sailing to another land with the console on:
  its switch and mark stay, and the client follows and gets no notice for it (the watcher leaves
  first: a land change ends watching, [multiplayer.md](multiplayer.md)).
- `tests/integration/test_debug_console_setting.py`: the Mod page's entry still on after a lost
  crown and after sailing.
- `tests/integration/test_web_extras.py` runs the same rig classes with browser instances.

Not tested: a real Greed Queen fight (the loss reload is started through `cheat_test_end`, the
game's own call); a lost crown online (online only the host's sail is tested); the game's own cloud
sync reload (`Game.Reload`, code only: it turns the switch off); typing with real keys (see "The
console"); a running skip stopped because the asking client left (`CheatRunner.StepSkip`, code
only); an earlier-build peer against this build with the debug console on.
