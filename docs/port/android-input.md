# Android input: touch, back key, app lifecycle

The port is built from the macOS desktop build. The mobile builds of the same game version
compiled extra code behind `#if` blocks for iOS and Android; in the desktop bytecode those
blocks are gone. What is left are switches that are constant false, event handlers that the
scenes still call but whose bodies are empty, fields that are set but never read, and run-time
checks for `RuntimePlatform.Android` / `IPhonePlayer`. This page lists every such place found
in the game code, what it means for an Android player, and what the mod does about it.

The touch paths run only when `K2C.Mod.Android.TouchInput.Active` is true (the save on leaving
the app and the phone menu entries run on every Android device, touch or not): the
game runs on Android, `Input.touchSupported`, and the setting `K2C_TOUCH` (environment) or
`debug.k2c.touch` (Android system property) is not `0`. On desktop every hook returns at its
first line and the original method runs (prefixes) or the hook body is skipped; the replaced
methods were empty in the desktop build, so the desktop behaviour is unchanged.

To try the keyboard and pad path on a touch device, turn touch off:
`adb shell setprop debug.k2c.touch 0` and restart the app.

A phone browser runs the same touch paths; see "In a browser" below.

## How touch works in this game (mobile design, as restored)

| Where | Gesture | Effect |
|---|---|---|
| Biome, difficulty, monarch select | swipe left/right anywhere on the carousel | turn to the next/previous item (one per half item width; a short flick turns one) |
| | tap the bottom strip (hand icon) | select / continue |
| | tap the top strip | back (difficulty and monarch screens) |
| Campaign slots (save slots) | swipe left/right | next/previous slot |
| Intro (the boat) | drag and hold | the monarch moves, which ends the intro (as the stick does) |
| | three quick taps | skip the intro when the tutorial was completed before (game code, not tested) |
| In game | drag left/right and hold | walk; further than the outer deadzone: gallop |
| | drag down | pay / drop coins (`Player` uses the touch pay threshold) |
| | short tap | drop a coin (`Game.ShortTap`) |
| | swipe up after releasing | ruler ability |
| | tap the top left square | pause menu |
| Menus and popups | tap the buttons | as with a mouse (Rewired's UI input module accepts touch) |
| Anywhere | Android back key | back / cancel / pause menu (see below) |

Pixel sizes on the test emulator (2400x1080 panel): the game renders at half resolution
(`ScreenManager` on mobile calls `Screen.SetResolution`), so Unity's touch positions and
`Screen.width` are in 1200x540 game pixels while `adb shell input` uses device pixels. Deadzone
inner/outer 32/96 game px (64/192 device px), pause corner 156 game px (312 device px), tap
at most 0.2 s. The mod's `touch target` trace lines are in device pixels.

## Survey of the stripped and dormant mobile paths

Status: **restored** (by which hook), **works as is**, **not needed**, **not restorable**.
File names refer to the game's own classes.

### Constant-false switches, empty handlers, unread fields

| Place | What the desktop build does | Status |
|---|---|---|
| `TouchControls.Init` | Touch controls are only created when the scene's `allowTouchControls` is set or a constant-false platform switch is true; in the main scene the flag is false. No touch handler, no touch Rewired controller, so nothing in game reacts to touch. | **Restored**: prefix `TouchControls.Init` (`port/mod/K2C.Mod/Hooks/PlatformHooks.cs`, `TouchControls_Init`) sets `allowTouchControls` on Android touch screens. Verified: `TouchControls.Init: scene allowTouchControls=False`, then `in-game touch enabled, Rewired touch controller 'Custom Controller for Touch' id 0, handler controller set`. |
| `BiomeSelect.SetUpInput` | Chooses between the touch layout (tap strips and swipe areas) and key prompts with a flag that is constant false: always key prompts. | **Restored**: prefix → `TouchHooks.BiomeSelect_SetUpInput` (`port/mod/K2C.Mod/Android/TouchHooks.cs`). |
| `BiomeSelect.SetControlScheme` | Re-applies the key-prompt layout whenever the control scheme changes. | **Restored**: prefix → `TouchHooks.BiomeSelect_SetControlScheme`: touch layout while the scheme is Touch, key prompts after a key or pad is used (the original then runs and sets the prompt glyphs). |
| `BiomeSelect.SetSelectBiomeButtonActive` | Toggles the key prompt only. | **Restored** for the touch layout: prefix → `TouchHooks.BiomeSelect_SetSelectBiomeButtonActive`. |
| `BiomeSelect.OnValueChanged(float)` / `OnEndDrag()` | Wired in the scene to the three swipe areas (`ScrollHandler` drag and end-drag events), bodies empty. | **Restored**: replaced by `TouchHooks.BiomeSelect_OnValueChanged` / `_OnEndDrag` (turn the carousel through the game's own `MoveScreenHorizontal`, so sounds, locked-biome handling and DLC checks are the game's). |
| `BiomeSelect._touchToContinue` / `_touchToGoBack` | The tap strips' buttons set these flags (`On_touchToContinue` / `On_touchToGoBack`); nothing reads them. | **Restored**: `TouchBridge.BiomeSelectTaps` (`port/mod/K2C.Mod/Android/TouchBridge.cs`) consumes them once the screen accepts input and calls the game's `MoveScreenVertical`, as the keys do. |
| `UI.ManualScrollRect.OnEndDrag` | The campaign-slot scroll view adds up the drag distance, then drops it on release. | **Restored**: replaced by `TouchHooks.ManualScrollRect_OnEndDrag` (one slot per swipe, then the same selection update the menu does after a key press). Unverified on device: a fresh install has no saved campaigns, so the slot list does not appear. |
| Back key on the difficulty and monarch screens | The mobile build went back a screen; in the desktop build only the back action (6) does, and the Android back key arrives as the pause action (5). | **Restored**: `TouchBridge.BackKey`. |
| `Language.CheckLastControllerInput` | Switches prompts to the last used controller. The Android back key arrives in Rewired as the keyboard's Escape, so every back press switched the whole UI to keyboard prompts (and the biome select to key prompts). | **Restored** (mobile behaviour: back keeps touch prompts): prefix → `TouchHooks.Language_CheckLastControllerInput` ignores the keyboard while the back key is down or was let go less than 0.5 s ago. Any other key or a pad still switches; the next touch switches back (`TouchBridge.UpdateControlScheme`). |
| Touch prompts from the first screen | The game calls `Language.SetTouch` only from code that the desktop build lacks; the first-run biome select would show keyboard glyphs. | **Restored**: `TouchBridge.UpdateControlScheme` selects the Touch scheme once `Language` is initialised, and again on the first touch after a key or pad was used. |
| `AndroidManager.OnApplicationPause` / `OnApplicationFocus` | Empty. | **Restored** (the part that matters): `AppLifecycle.OnApplicationPause` writes the save and asks for the pause menu when the app goes to the background during play (the menu: single player or host without a client; the same call the game makes when the Steam overlay opens). See "App lifecycle". |
| `Menu.ShortcutNavigations`, `Menu.OnMove` | Empty (console shoulder-button shortcuts and a navigation callback). | **Not needed**: menus are used by tapping their buttons; keyboard and pad navigation is unchanged. |
| `SplashScreenVideoPlayer._PlayVideo` | Empty (the iOS intro video with its tap-to-skip area). | **Not needed**: the Android build shows the same splash as desktop. |
| `Managers.TABLET_COOP_ENABLED` | Never set true (tablet split-screen co-op with two touch players, gyro-driven camera in `CameraMarshaller`). | **Not restorable** without the stripped tablet co-op UI and second touch handler; not needed for single-player touch. Online co-op is unaffected. |

### Run-time platform checks (`RuntimePlatform.Android` / `IPhonePlayer`)

| Place | Behaviour on Android | Status |
|---|---|---|
| `ScreenManager.IsMobile` | Renders at a reduced resolution (here half). | **Works as is.** The touch code accounts for it (`TouchDiagnostics.NativeScale`). |
| `Menu.SelectScale` | Skipped on mobile (no UI scale option). | **Works as is.** |
| `Menu._ShowMainPanel` | With touch on, does not pre-select a button (no highlight under the finger); the fast sign-in catch-up is a no-op because no platform profile is set. | **Works as is.** |
| `Menu.ShowUserPanel` | Would show the Google Play login and "restore purchases" buttons on Android. | **Never called** in the port: only `Engagement` calls it, once a platform profile has registered, and none registers in a player build (`AndroidManager` disables itself; the mock profile is editor-only); `Menu.Awake` hides the panel. Checked on the emulator: `offline_menu` reports the user panel, restore purchases and Google Play hidden. No hook needed (docs/port/patches.md). |
| `Menu.UpdateMenuStatus`, `Game.StartTime` | The cloud-save login (CLOUD SAVE LOGIN, the "Welcome to Kingdom" popup) and the DLC promotion that opens by itself. | **Switched off on every platform** by `port/mod/plan.d/offline-menu.json` (`OfflineMenuHooks`): cloud saves off through the game's own `CloudSavesEnabled`, the DLC prompt marked as seen. See "Menu entries on a phone" below. |
| `Menu.AdjustPlatformLogo`, `Filer`, `Stats`, `PlayfabManager` platform switches | Platform names and paths. | **Works as is** (unchanged from before this work). |
| `InAppPurchaseManager` | Google Play billing. | **Neutralised** by `port/mod/plan.json` (`OnEnable` / `Start` prefixes); unchanged. |
| `BiomeSelect` peaceful-mode check, `PromoPopup` text, `LoginScreens` single sign-on | Switch- and iPhone-only branches. | **Not needed** on Android. |
| `CameraMarshaller` gyro | Only with tablet co-op. | **Not needed** (see above). |

### Touch consumers that were intact

These read the Touch control scheme or the touch handler and needed nothing once the two
switches above were restored: `MapTimelineMenu` (uses the touch custom controller when touch is
on), `InfoText` (touch pay glyph), `Player` (touch pay threshold), `Game.TapStarted` /
`Game.ShortTap`, `TouchHints`, `PerPlatformDisabler` (hides desktop-only objects on mobile),
`ExtendedInputField` (soft keyboard; its Steam Deck checks are already redirected), and
Rewired's `RewiredStandaloneInputModule`, which takes touches for UI buttons.

## Android back key

Unity reports the back key as `KeyCode.Escape`. Rewired's keyboard map gives Escape the game's
pause action (5), which the game's menus and popups also accept as cancel, so the game's own code
handles it:

- menu: closes the current panel or popup (Options, then the menu itself = resume);
- in game: opens the pause menu;
- biome select popups (DLC promotion, peaceful-mode notice): closes them.

The biome select's difficulty and monarch screens go back only on the back action (6), which
desktop keyboards have on another key. There `TouchBridge.BackKey` goes back a screen itself
(`back key: biome select back from DifficultySelect`); on the first screen the back key does
nothing. Wherever Rewired did not report either action, `TouchBridge.BackKey` makes the same
choices itself; otherwise it only logs `back key: handled by the game's own input (Rewired)`.

## App lifecycle (home button, app switch)

`port/mod/K2C.Mod/Android/AppLifecycle.cs` (a mod MonoBehaviour, Android only) handles
`OnApplicationPause(true)`, which Unity calls on the main thread from the activity's `onPause`:
HOME, the recents screen, another app in front, the screen turning off. In that order it

1. writes the save (`BackgroundSave.TrySave`, below), and
2. asks for the pause menu (`Game.TryShowMenu`) during play (single player, or a host without a
   client). Unity stops the player loop while paused, so the request runs on the first frame
   after the return; the player comes back to the open pause menu with the clock stopped.

Trace lines: `app paused (left the foreground)`, `save on pause: <result> (<reason>)[, day D clock
C, monarch x=X, <path>]`, `pause menu requested (app went to the background)`, `app resumed`.

### Save on leaving the app

Android may freeze or kill a background app at any moment without another callback, and the
game's own save cannot finish there: `Game.TriggerSave` → `IslandSaveData.SerializeObjects`
(synchronous) → `GlobalSaveData.SaveAsync` (JSON and gzip on a worker task, then `Filer.SaveAsync`
writes a temporary file with delays between steps and copies it over); `GlobalSaveData.Save` is
the same as a multi-frame routine, so there is no synchronous path in the game. `BackgroundSave`
does the same steps synchronously inside `OnApplicationPause`, with the game's own pieces:

- `IslandSaveData.SerializeObjects()` (the world into `GlobalSaveData.loaded`) and
  `prefs.PrepareBeforeSave()`, which `SaveAsync` does first;
- `JsonUtility.ToJson` and `Util.CompressData`, as `SaveAsync`; an unchanged save (same hash as
  `_lastSaveHash`) is not written again;
- the file: written beside the real one (`<save>-k2c-pause`), flushed to the storage device
  (`FileStream.Flush(true)`), then moved over it with one `File.Replace`. A kill at any point
  leaves either the old file or the new one, whole. The game's `_lastSaveHash` is updated, so
  its next own save of the same world is skipped as usual.

It writes only where the game itself would, and logs `skipped (<reason>)` otherwise:

| Refusal | Why |
|---|---|
| `no game` / `no campaign loaded` | Nothing to save. |
| `game state X (menu opened from Y)` | Only `Playing`, or the pause menu opened from `Playing`; not the intro, biome select, loading, or the end screens. |
| `a network client: the host keeps the world` | `NetworkBigBoss.HasWorldAuth` false: a client's world is the host's. |
| `the game's own save is under way` | `Game.SavingEnabled` false: the game clears it until its own file is written; never write at the same time. Leaving the app then waits up to 1.5 s for that save (its last steps run on worker threads, which go on while the main thread waits), logs `save on pause: the game's own save finished after N ms of waiting` (or `was still under way`), and when it has finished saves once more, so the file holds the moment of leaving. Without the wait the cloud upload that follows would read the files from before the game's save: in two of three emulator runs of `device-cloud`, HOME pressed about a second after daybreak gave `upload up_to_date` and the day's progress stayed off the cloud until the next pause. Checked on the emulator with the arm64 build (ee3bd90): HOME pressed right after skipping to daybreak hit the game's save in 2 of 5 tries; each time the pause waited 133 and 136 ms, then wrote the day's save, and the restarted game continued on that day. |
| `the game does not allow saving here (Game.CanSave)` | The game's protected places: boat about to sail, cave, serpent level, Greed queen. |
| `the island is being saved or loaded` | `IslandSaveData.isSavingGame` / `poppingObjectsToScene`. |

Unlike the game's own autosave, which waits for daybreak or a safe kingdom, this saves at night
too: leaving the app is the last chance, and the save is the world as it is (the same data the
game writes). Loading a save made at night was not tested separately; the checks below saved
by day. It runs on the main thread; on the emulator it took 38-883 ms for 44-46 KB
(the slowest with the emulator under load), inside the pause callback.

Removal from the recents list is covered because the recents screen pauses the activity first
(checked below). A kill while the app is in front (a crash, `am force-stop` without leaving) is
not covered; the last save is then the game's own, as on desktop.

**Verified on the emulator** (`background_save_check` in `k2c/touch.py`, integration test
`K2C_BACKGROUND_SAVE=1`): a new campaign, a day skipped (the game's own save at daybreak), the
monarch rides with the `input` command from x=-44 to x=-29.68; HOME → `save on pause: written
(44074 bytes in 38 ms), day 2 clock 7.83, monarch x=-29.68, .../files/Release/global-v35`;
`am force-stop`; start, continue: day 2, x=-29.6792. Negative case (the game's own save under
way, held with the automation command `background_save {"hold_game_saves":1}`): the monarch
rides back to x=-44.0; HOME → `save on pause: skipped (the game's own save is under way)`;
force-stop; start, continue: day 2, x=-29.6792, the file of the previous save, whole.
Removal from recents (by hand, not in the test suite): continue, ride to x=-19.28,
`KEYCODE_APP_SWITCH` → `save on pause: written (45716 bytes in 116 ms), day 2 clock 8.67,
monarch x=-19.28`; `am stack remove <task>` → the process is gone; start, continue: day 2,
x=-19.28.

The automation command `background_save` (registered through `K2C.Mod.Automation.Extensions`)
takes `{"hold_game_saves": 1|0, "save_now": true}` and replies with the last result, reason,
path, size, time, day, clock, monarch x, `game_saves_enabled`, `would_save_now` and
`refusal_now`.

The game's own `Menu`, `BiomeSelect` and `PromoPopup` focus handlers (menu status refresh,
locked-biome refresh, popup focus) run unchanged.

## DLC selection and purchases

A build enables exactly the DLC the player's own Steam account owns (`docs/port/patches.md`, "DLC";
`CONTRIBUTING.md`, rule 2). The touch code leaves the DLC provider and normal campaign progression
unchanged, and purchases remain disabled.

Tapping select on a DLC biome the build does not include (Pharaoh in the test copy, which
owned no DLC) opened the game's DLC promotion popup. It closed by tapping its X (`ButtonCancel`) or
with the back key; both were verified. Its Buy button calls `DlcService.BuyDlc`, which goes to the
registered DLC provider: only the mod's owned-list provider may register, and it fails every purchase
at once (`DlcService.SetCurrentProvider` in `docs/port/patches.md`); Buy was not tapped during testing. The
menu's wishlist banner uses the same `OpenStorePage`. For a product the account owns, a promotion or
banner for it need not appear.

## Menu entries on a phone

The game still has the switches its mobile platform code used, but nothing in this build calls
them: `Menu.showFullScreenOption` and `Menu.showPrivacyPolicyButton` (property setters that show
or hide the option rows), and `PromoManager.AreNonDlcAllowed` (the promotion banner may show
store pages of other games). `PerPlatformDisabler` components check `Application.platform` at run
time and work as they are. `port/mod/K2C.Mod/Android/AndroidMenu.cs` (Android only, touch screen or
not) uses the game's own switches:

| Entry | On Android now | How |
|---|---|---|
| Options: FULL SCREEN | Hidden. An Android app is always full screen; the toggle would only take `ScreenManager` out of its mobile mode. | `menu.showFullScreenOption = false`, once per `Menu` instance (`AndroidMenu.Tick` from `AppLifecycle.Update`); trace `android menu: full screen toggle and privacy policy link hidden`. |
| Options: PRIVACY POLICY | Hidden. The publisher's policy for its online services, which the port does not use; it would open a browser. | `menu.showPrivacyPolicyButton = false`, same place. |
| Promotion banner (main panel, right) | Only the game's DLC pages; the "wishlist" pages of other games are gone. | Replacement of `PromoManager.get_AreNonDlcAllowed` (`port/mod/plan.d/android.json`): false on Android, true elsewhere. |

Checked on the emulator with the control reports (`touch target ui.<name> ...`) and screenshots:
the options panel lists Language, Tutorials, Zoom, Sound, Music, Controls, Set Blazon (with the
name field) and Credits, no full-screen row and no privacy link; over seven taps on the banner's
right arrow (it also turns by itself) it showed six different pages, all of them DLC (the
Call of Olympus, Norse Lands and Pharaoh Lands pages and three skin packs), no store page of
another game. Earlier builds without the change showed the wishlist page there.

Looked at and left as they are:

- **Resolution, quit to desktop, key rebinding**: none of them is in this menu. CONTROLS shows
  the game's touch control card (move, tap to drop, hold to pay, sprint / mount ability,
  monarch ability), the right one on a phone.
- **SAVE + QUIT**: saves and calls `Application.Quit`, which on Android ends the activity. Kept:
  a phone game may have a quit button, and it does what it says.
- **The banner's own tap** (`OnClick`): when a promotion is available, opens it with Buy neutralised
  ("DLC selection and purchases"). Only the promotion that opened by itself is independently
  suppressed (below); all-owned products need not leave a banner entry.

Taken away, on every platform (`port/mod/K2C.Mod/Hooks/OfflineMenuHooks.cs`, `port/mod/plan.d/offline-menu.json`,
a row each in docs/port/patches.md):

- **CLOUD SAVE LOGIN** (PlayFab account, main panel) and the "Welcome to Kingdom" login popup a
  new game used to show after the first move: dead ends, since the mod answers every PlayFab
  request itself. A prefix on `Menu.UpdateMenuStatus` (called by `_ShowMainPanel` before it
  looks at `cloudSavesEnabled`) sets the game's own `CloudSavesEnabled` to false, whose setter
  hides the panel with the button; the frame goes with it, so no empty frame is left. The game's
  method then runs as usual.
- **The DLC promotion that opened by itself** (once per player, `GlobalSaveData`'s
  `LastSeenDLCPromptVersion` below 2): prefixes on `Menu.UpdateMenuStatus` and `Game.StartTime`
  (the two places the game checks it) mark it as seen. This prompt marker is independent of the
  configured owned list; all-owned products need not leave a promotion or banner entry.
- `Menu.ShowUserPanel` (Google Play, restore purchases) needs nothing: it is never called in a
  player build (table at the top), and `offline_menu` reports the panel hidden on the emulator.

`touch_smoke` checks both: after the first move it watches the game for 60 s and fails on a
`touch: menu open`, a `touch: DLC promotion popup open` or a reported Skip or CLOUD SAVE LOGIN
(`first-minute-*.png`), and the pause menu it then opens must have neither
(`pause-menu.png`).
- Keyboard or gamepad navigation in the options panel after the rows were hidden was not
  checked (the game's own setters rebuild the panel; touch was checked).

The options panel also carries the mod's **MOD** button (left of CONTROLS, on every platform):
it opens the Mod page with the port's own options (coin and stamina numbers, zoom). See
docs/port/mod-settings.md; the page is built from copies of the panel's own rows, so it reacts to
taps like the options panel does (`ui.K2C_ModButton`, `ui.K2C_Mod_<key>` for a toggle row,
`ui.K2C_Mod_<key>_Left`/`_Right` for a choice's arrows, `ui.HideOne` for its BACK). With more
rows than the panel holds the page shows seven at a time; the rows scrolled out of sight take
no taps and are not in the report (below), so a driver taps the scroll marker
(`ui.K2C_Mod_MoreBelow`, `ui.K2C_Mod_MoreAbove`) until the row it wants is reported. On
2026-12-08 the report still listed them, with rectangles where they would be drawn.

## The network panel by touch

The panel (`port/mod/K2C.Mod/Net/Ui/NetPanel.cs`, MULTIPLAYER in the pause menu) is ordinary Unity UI,
so taps reach it through the game's input module like any other button; nothing in it needed
an Android change. Its controls in the `ui` reports: `ui.OnToggleNetworkingAllowed` (ALLOW ONLINE
JOINING), the code field (`ui.<field object>` with `field "<text>"`, `read-only` while hosting),
`ui.OnButtonDirectConnect` (CONNECT), and the message box's OK. `k2c/touch.py`'s `touch_coop`
drives it with a relay on the PC (`k2c.relaydev.LocalRelay`, reached by `adb reverse`, URL given
to the port with `debug.k2c.relay`) and a headless desktop-rig instance as the other player:

- **(a) the device hosts.** Corner tap → pause menu; tap MULTIPLAYER; tap ALLOW ONLINE JOINING.
  The code appears in the field (read-only; the line below says "GIVE THE OTHER PLAYER THE CODE ABOVE"); the
  driver reads it from the `ui` report, the screenshot shows it. The rig joins with that code;
  the game closes the device's menu itself when the client connects. Both sides `Connected`,
  4/4 hash pairs equal. Tap the toggle again (menu reopened by tap) → the device is `Idle`.
- **(b) a wrong code.** Tap the field (it takes the focus), `adb shell input text ZZZZZZ`, enter;
  the field shows ZZZZZZ; tap CONNECT → `net panel: joining ZZZ-ZZZ`, `room_not_found`, the
  message box "There is no game with that code. Check the code with the host."; tapping its
  button (`ui.OnGenericDialogButtonOk`, labelled CONTINUE) closes it.
- **(c) the device joins.** The rig hosts (after leaving as a client it is on its title screen
  and first continues its campaign); the device's field is tapped, the code typed without the
  dash (`G9252R`), CONNECT tapped → `net panel: joining G92-52R`; the game loads the host's world
  and shows the second player's appearance choice (the monarch screen, `SkinSelect`), passed by
  tapping select (`biome select: tap continue on SkinSelect`); `Joining -> Connected`, game state
  `NetworkClientPlaying`; both sides `Connected`, 4/4 hash pairs equal.

All nine steps of `touch_coop` passed in one run (the build before the text-field trace line
below was added; panel and touch code the same). On the final build: (a) with the stop in one
run, (b) in two (a third failed only on the driver's own too-short wait for the box to close,
since fixed), (c) not to the end: once the driver gave up while the device was busy loading the
host's world (since fixed: it now waits), twice it followed a failed (a) (below).

**The soft keyboard.** On the emulator it does not open, and does not need to: Unity UI's
`InputField` opens the soft keyboard on Android only when `TouchScreenKeyboard.isInPlaceEditingAllowed`
is false. On the emulator the mod's line for the tapped field reads `touch: text field Input
Field focused: soft keyboard not open (supported True, in-place editing True, keyboard type
URL)`: the field is edited in place and the key events of `adb shell input text` go straight
into it (the field shows the typed code; the IME is never asked to show, `dumpsys input_method`:
`mInputShown=false`). The likely reason is the keyboard this emulator image reports (`am
get-config`: `keysexposed-qwerty`), which stayed even with `hw.keyboard=no` in the AVD (tried,
then put back) and with `show_ime_with_hard_keyboard=1`. On a phone without a keyboard Unity
should report no in-place editing and the same code opens the soft keyboard (keyboard type
URL, as the panel sets it); **that path is unverified** here, it needs a phone or an emulator
image without a keyboard. The `InputField` code that decides is
runtime platform checks in `UnityEngine.UI.dll`, not compiled-out mobile code, so nothing in the
desktop build removed it.

**Joining a device that hosts fails on the emulator now and then, for a reason that is not
touch.** In five of eight attempts on 2026-12-05 (four by touch, and a control run where the
device hosted through the automation command, no touch and no menu; the other three, all by
touch, connected) the rig gave up with the game's own `Client timed out waiting for host's
catchup`. The client waits a fixed 60 s of real time for the host's catch-up
(`ProgramDirector`, joining step 05), and the host's catch-up routine (`UNetRouter.SendCatchup`)
waits at least one frame per object pool and per queued weather and music event. At the
emulator's ~5 fps in game that loop, counted in frames, is the likely reason the 60 s run out
(likely, not measured: the host logged the catch-up request and never `Catchup Complete!`
before the client gave up; the number of pools was not counted); a run that passed
took 40 s from the world sync to `Connected`. On a phone at 30-60 fps the same loop should take a
few seconds. What would have to change, if it is to work at this frame rate too (in
`port/mod/K2C.Mod/Net/`, not here): on the host, send the catch-up without one frame per pool (a
replacement of `SendCatchup` that sends all pool messages in one frame, keeping the order of
messages), or, on the client, a longer wait than the game's 60 s. Raising the frame rate (the
rendering work in progress) removes the problem without either.

Seen twice, both times after such a failed join (the two runs where (c) followed a failed
(a)): the device stopped hosting (toggle, `Idle`), got the wrong-code message, and then its own
join of the rig's game failed at once: `net: Joining ->
Failed (join_failed)` 40 ms after `the game's connect step uses the relay connection`, with
`UNetRouter:Disconnect` and later the game's "Connection Failed." curtain. In the runs where the
first join had worked, the same join succeeded. Whether a host whose client timed out in the
catch-up keeps state that breaks its next join is for the network layer (`port/mod/K2C.Mod/Net/`)
to check; it is not a touch problem (the taps, the typing and the CONNECT reached the panel:
`net panel: joining JRF-VKM`, then `9K7-ZQ5`).

## The debug console by touch

The debug console (docs/port/debug-console.md) needed no touch code of its own: its switch is a row
of the Mod page, its button a copy of RESUME GAME, its sheet ordinary Unity UI. In the `ui`
reports: `ui.K2C_Mod_debug.console` (the switch), `ui.K2C_Cheats_Button` (DEBUG CONSOLE),
`ui.K2C_Console_Field`, `ui.K2C_Console_Run`, `ui.K2C_Console_Close`. `k2c/touch.py`'s
`touch_debug_console` drives it on the emulator by taps (report and screenshots in
`work/reports/touch-console-<serial>/`); all twelve steps pass on 2026-12-05:

- OPTIONS, MOD: the row DEBUG CONSOLE is there and off; a tap turns the policy on; BACK, BACK.
  (The main page's buttons stay in the `ui` reports while the options panel covers them, so the
  driver follows the menu depth from `mod_ui dump`, not the reports, to know where it is.)
- The DEBUG CONSOLE button: last in the main page's column, inside the screen, over no other
  button, label 61 of 92 px wide in the same font as its neighbours (`cheat_console dump`).
  While it shows, the whole column stands one button slot higher: DEBUG CONSOLE takes SAVE +
  QUIT's place and the DIFFICULTY line stays free (`console-button.png`; without the button,
  `console-no-button.png`). The column is a centred vertical layout that grows half a step each
  way per button; the console lowers its pivot by one slot (a button's height plus the spacing,
  measured) so it grows upward only, and puts the game's pivot back when the button hides
  (`cheat_console dump`: `column ... shifted=yes|no`). `console_button_problems` checks, from
  the dump's screen rectangles, that no column button overlaps another, the DIFFICULTY line, the
  version line or any other control, that each game button moved exactly one slot up, that
  navigation links are unchanged, and, after the switch goes off, that every button is back.
  On the emulator: the column pivot 0.434 with the button, 0.5 after.
- A tap opens the sheet; a tap on the field focuses it; `coins 5` typed (`input text`), run once
  with the enter key (`keyevent 66`) and once with a tap on RUN: each time exactly +5 coins, one
  `> coins 5` line and its answer on the sheet, the campaign marked.
- CLOSE closes the sheet only. The back key with the sheet open closes the sheet only (fixed
  here: it used to close the pause menu as well, see below). The pause menu then shows CHEATED
  above its version line (`console-marked.png`). The switch off on the Mod page removes the
  button; the mark stays.

Fixed in `port/mod/K2C.Mod/Cheats/CheatConsole.cs` on the way (each in its own commit):

- **The back key closed the console and the pause menu.** The console holds the menu's own
  "back" while it is open and gives it back one frame after it closes, but the frame to give it
  back was counted from the last open frame, which is the frame of the closing key itself: the
  same key press then also reached the menu. Close now starts the one frame. Desktop tests had
  closed the console through the automation command only, never with a real key.
- **The copied buttons looked disabled.** DEBUG CONSOLE, RUN and CLOSE were drawn at half
  brightness (measured: face 67 against 133 for the game's buttons): the template's colour
  block, unused by the game (its buttons animate), tints the normal state to half. The copies
  now use full brightness and a warm tint when selected.
- **The CHEATED mark broke the version line.** The version line is a horizontal layout; the
  mark, copied into it, became one more child: the line read "KINGDOM TWO CROWNS (R25916
  CHEATE", all three texts clipped. The mark is now outside the layout and placed above the
  line each time it is shown.

**A joiner's notice.** In `touch_coop` (c) the rig host has the console on and its campaign
marked before the device joins. On the device the game's notification popup slides up from the
bottom a few seconds after `Connected` (`coop-notice*.png`, a burst while `cheats`
`notice_popup_visible`), and the network panel's status line reads "PLAYING WITH ...", the path,
then "MARKED AS CHEATED, DEBUG CONSOLE ON" (`coop-net-status.png`; until 2026-12 "PLAYING IN
...'S GAME" and "CAMPAIGN MARKED AS CHEATED - DEBUG CONSOLE ON"). Fixed in
`port/mod/K2C.Mod/Cheats/CheatNotices.cs`: the popup's first line is drawn large (about 34 px a letter
on a 2400x1080 screen) in a box about 720 px wide, so "THIS CAMPAIGN IS MARKED AS CHEATED" ran
out of the box on both sides; every first line is now at most 20 letters and every second line
at most 37 ("MARKED AS CHEATED" / "THE DEBUG CONSOLE WAS USED HERE."), and both fit. A joiner
now gets one notice for both: "MARKED AS CHEATED" / "THE DEBUG CONSOLE IS ON."
(`notice_why` `join_marked_on`). Notices during the session stay separate; two close together
do not swallow each other, because the game's popup queues them and shows one after the other
(about 5 s each). `touch_coop` checks it: the rig host switches the console off and, 1.5 s
later, on; the device shows the OFF notice, then the ON notice (`coop-notice-first.png`,
`coop-notice-second.png`).

**The soft keyboard is still unverified, and this emulator cannot show it.** On the emulator
the field is edited in place (`touch: text field K2C Console Field focused: soft keyboard not
open (supported True, in-place editing True ...)`, `dumpsys input_method`: `mInputShown=false`).
The reason is now clear: besides its built-in keyboard (`qwerty2`) the emulator passes the PC's
keyboard through as "AT Translated Set 2 keyboard", so Android reports `keysexposed-qwerty`
whatever `hw.keyboard` says, and closing the emulated keyboard lid (`emu event send
EV_SW:SW_LID:1`) changes nothing. On a phone Unity opens its own keyboard with the input box
above it (the field sets `shouldHideMobileInput = false`); the sheet's field and RUN sit in the
lower third of the screen, where a landscape keyboard is, so the player would type into Unity's
box and finish with the keyboard's done key, which runs the line (the same `onSubmit` the enter
key uses here). Whether the answer stays visible above the keyboard needs a phone.

## In a browser

In a browser (Unity's WebGL player) a phone gets what Android gets and a desktop browser what the
desktop game has. The decision is made once, at start-up, by `port/mod/K2C.Mod/Browser/WebDevice.cs`
(rule in `WebRules.DecideTouch`, unit tested): `K2C_TOUCH` in the page config (`Module.k2cConfig`)
"0" gives the desktop look, "1" the phone look; unset, a touch screen (`Input.touchSupported` or
`navigator.maxTouchPoints` above 0) whose primary pointer is coarse, or that the browser reports
as a mobile device, gets the phone look. A laptop with a touch screen and a touchpad keeps the
desktop look. The inputs are in the line `[k2c-web] device: ...`.

On a phone browser:

- `TouchInput.Active` is true, so every touch hook of this page and `TouchBridge` run as on
  Android (`touch: phone browser, touch paths on ...`).
- The game's mobile checks answer as on Android through `port/mod/plan.d/web.json`:
  `Util.IsRunningOnSmallScreenDevice` true, `Menu.SelectScale` skipped, `PerPlatformDisabler`
  lists read for `Android`. `ScreenManager.IsMobile` stays false: its only use is the
  half-resolution `Screen.SetResolution`, and in a page the canvas size and its drawing-buffer
  scale are the page's (the page caps the device pixel ratio). The touch layout is in game
  pixels relative to `Screen.width` and `Screen.height`, so it follows whatever size the page
  gives; the dead zones use `Screen.dpi`, which the mod answers with the density of the drawing
  buffer (`docs/port/patches.md`, "Browser").
- Hiding the page (another app, another tab, the screen off) saves like the Android app pause
  (`docs/port/saves.md`, "In a browser") and opens the pause menu during play.
- The menu has no privacy policy link and no promotions of other games, as on Android. The full
  screen toggle stays: in a page it asks the browser for full screen, which also hides the
  address bar. SAVE + QUIT saves and hands "quit" to the page instead of stopping the player.
- There is no Android back key: the browser's back gesture belongs to the page. The game's own
  touch control (top left corner) opens the pause menu.

On a desktop browser the keyboard goes through Rewired's Unity input as on desktop, and gamepads
through the mod's Rewired custom platform ("Gamepad in a browser" below); the touch hooks return at
their first line, and the game's menus scale as on desktop with the canvas density. Hiding the tab
saves, without the pause menu.

### Gamepad in a browser

Rewired's own browser support is a separate library the game does not ship, and its Unity-input
fallback knows no browser pad (for WebGL there is no fallback controller definition), so a pad
there would be an unknown controller without any of the game's maps. Rewired has a public API for
platforms it has no library for (`Rewired.Platforms.Custom`): a component on Rewired's input
manager object hands it an input source and a "platform map" provider at start-up. The mod uses it
(`port/mod/K2C.Mod/Browser/WebGamepad*.cs`):

- **Where.** `RewiredHooks.DetectPlatform` calls `WebGamepad.Install`, which in the WebGL player
  (unless the page config sets `K2C_PAD` to `0`) adds that component; Rewired then runs on the
  custom platform. Keyboard and mouse have no source of the mod's, so Rewired reads them from Unity,
  as before. Everywhere else (desktop, Android, the rig without the test setting) `Install` returns
  at once. Trace: `browser gamepad: Rewired custom platform installed`.
- **The pads.** `port/web-shell/lib/k2c_pad.jslib` copies `navigator.getGamepads()` once per Rewired update
  (the first four slots; four axes and seventeen button values of the W3C standard layout; a
  "generation" per slot that changes when another pad takes it). Each pad with the standard layout
  becomes a Rewired joystick with six axes (sticks, then the triggers as 0..1) and the seventeen
  buttons, added when it appears, removed when it goes (`browser gamepad: pad '<id>' plugged in
  (slot N, shown as Xbox)`, `... removed`). Pads without the standard layout are left out (their
  buttons are in no known order); Chrome and Firefox map the common pads to it. The browsers show a
  pad only after its first button press.
- **What Rewired makes of it.** For each controller definition in the game's own controller data
  Rewired asks the custom platform for a map; the mod answers for the game's "Xbox 360 Controller"
  and "Sony DualShock 4" definitions with a map from the standard layout to their elements (found
  by name; face buttons by position, so A / cross is the bottom one). A pad whose id carries Sony's
  vendor id (054c) or a Sony name is shown as the DualShock 4, every other pad as the Xbox 360
  controller, Nintendo pads included (the game shows Switch prompts only for a controller whose
  name says "nintendo", and its "Pro Controller" definitions are not named so). The joystick then has the name, template
  (`DualAnalogGamepad`) and maps the game gives that controller on desktop: Default, Menu and
  Menu.PS4-JP. So everything downstream is the game's own: left stick and d-pad ride, the triggers
  gallop, A, B and d-pad down pay, X, Y, the bumpers and d-pad up are the ruler ability, Start
  pauses; in menus the d-pad and the stick move the selection, A confirms, B goes back.
  `Language.CheckLastControllerInput` sees "Xbox 360 Controller" or "Sony DualShock 4" and switches
  the prompts to Xbox or PlayStation glyphs, as on desktop.
- **Dead zones.** A radial dead zone with the rest rescaled, from Microsoft's XInput recommendation:
  0.24 of the travel for the left stick, 0.27 for the right; a trigger counts from 0.12
  (`WebGamepadRules`, unit tested). The game rounds the horizontal axis, so the monarch walks once
  the stick is past about 0.62 of its travel.
- **Plugged in and out.** A pad that appears is a new joystick, which Rewired gives to player one
  when player one has none (as on desktop); one that goes is removed (`ReInput` disconnect events,
  the game's own handling). Another pad in the same slot is removed and added.

What differs from a real pad on desktop: no vibration (the Gamepad API's rumble is not wired up);
the Guide / PS button is mapped but the game does not use it; a Nintendo pad gets Xbox prompts;
a second pad is a second Rewired joystick, left to Rewired and the game's own co-op prompt as on
desktop, but split-screen co-op in a browser was not tested; rebinding does not come up (the game
has no rebinding screen, its options show a control card); pads the browser maps without the
standard layout are not used.

**Checked on the desktop rig** (`tests/integration/test_pad_rig.py`, `K2C_RUN_PAD=1`): with
`K2C_PAD_TEST=1` the mod installs the same custom platform on the Windows player and the pads are
stand-ins set by the automation command `pad` (`{"action": "connect"|"set"|"release"|"disconnect",
"slot": 0, "name": "<browser id>", "standard": true, "axes": [...], "pressed": [...], "values":
[...]}`); `pad_report` (also in a browser) says what Rewired sees: whether the custom platform runs,
the controller definitions used, the joysticks with name, browser id, template and owning players,
with `"maps": true` player one's maps, the game's actions (0 Horizontal, 1 Pay, 2 Gallop, 3
Vertical, 4 Submit, 5 Start, 6 Cancel, 19 ruler ability), the last active controller, the prompt
scheme, the pause menu (shown, depth, selected button); with `"definitions": "*"` or a name, the
game's controller definitions. The test checks both stick and d-pad directions, the dead zone, a
trigger gallop (8.6 against 5.1 world units walking in 2.5 s), A paying, Start, menu navigation by
d-pad and stick, A into OPTIONS, B back and B closing, the prompts switching to Xbox and then
PlayStation, unplugging and a PlayStation pad, a pad without the standard layout left out, and the
game's touch device (`input`) still riding; and, without the test setting, that nothing of it is
installed. The JavaScript side is tested under Node (`tests/unit/test_web_pad.py`), also against
the browser tests' gamepad stand-in. In Chrome: `tests/integration/test_web_input.py`
(`GamepadRides`), with a stubbed `navigator.getGamepads`, not real hardware.

Unverified until a browser build runs: what `Input.touchSupported` and `Application.isMobilePlatform`
report on a phone, the `PerPlatformDisabler` lists, and how the 160/96 dpi estimate feels for the
dead zones.

## Testing

- `tests/unit/test_touch.py`: the gesture helpers, log parsing, and the plan fragment (every
  hook exists with the right signature and checks `TouchInput.Active`), the offline-menu
  fragment (its hooks exist, let the game's method run and use the game's own switches, with
  no `SetActive`, `Destroy` or DLC service call), and `console_button_problems` on made-up dumps.
- `tests/integration/test_android_touch.py`: the touch-only smoke run on a device
  (`K2C_TOUCH_SMOKE=1 K2C_DEVICE=<serial>`; it clears the port's data), driven by
  `k2c/touch.py` (`python -m k2c.touch`). From a fresh install it goes through the biome,
  difficulty and monarch select by swipes, taps and the back key, walks, then watches for a
  minute that nothing opens by itself (no menu, cloud-save login or DLC promotion; it fails if
  one does), gallops, pays, opens the pause menu from the corner, checks it has no CLOUD SAVE
  LOGIN and no promotion, and resumes, then opens and closes the menu with the back key.
  Report and screenshots in `work/reports/touch-smoke-<serial>/`. Each step waits for the game's reaction in the `[K2C]`
  trace lines (`touch target`, `biome select: swipe ...`, `touch: handler ...`, `touch: menu
  open`), not only for adb to deliver the input.
- The same file, opt-in as well: `K2C_BACKGROUND_SAVE=1` runs `background_save_check` (the save
  on leaving the app, above) and `K2C_TOUCH_COOP=1` runs `touch_coop` (the network panel by
  touch; needs the desktop rig and Go for the relay; report and screenshots in
  `work/reports/touch-coop-<serial>/`). Both clear the port's data. `K2C_TOUCH_MOD=1` runs
  `touch_mod_settings`: options, MOD, each toggle on/off/on and the zoom arrow by tap, BACK,
  then the HUD numbers against the game and two zoom steps (docs/port/mod-settings.md; screenshots
  in `work/reports/touch-mod-<serial>/`). `K2C_TOUCH_CONSOLE=1` runs `touch_debug_console`
  (the debug console by touch, above; `work/reports/touch-console-<serial>/`).

The driver finds buttons through the mod's `touch target <name> <x> <y> <w> <h> (<object>)` lines
(device pixels, origin top left). The biome select reports `select`, `back` and `swipe` once a
screen has settled; everywhere else `TouchBridge` lists every interactable, on-screen UI control
(buttons, toggles, sliders, text fields; not scroll bars nor controls under a `CanvasGroup` that
takes no taps or is drawn transparent, `TouchBridge.Reachable`) as `ui.<method its click or change event
calls>`, or the object name when it calls none (for example `ui.OnButtonContinue` = Resume Game,
`ui.OnContinueClick` = Skip on the cloud-save login, `ui.ButtonCancel` = the DLC popup's X,
`ui.OnToggleNetworkingAllowed` = allow joining), with the object name and its state in
parentheses: the label in quotes, `on`/`off` for a toggle, `field "<text>"` (and `read-only`) for
a text field. A report is written once the list, states included, has stayed the same for half a
second, followed by `touch: N ui buttons reported`. A new
game used to show, after the first move, the menu with the cloud-save login popup and then a
DLC promotion; the port no longer opens either ("Menu entries on a phone"), and the smoke run
fails if one appears.
