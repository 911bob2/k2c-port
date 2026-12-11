<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Boot patches

The plan is `port/mod/plan.json`; the hooks are in `port/mod/K2C.Mod/`. `k2c/mod.py` builds the patcher,
writes publicized reference copies of the game assemblies, compiles the mod against them and
applies the plan to a copy of the game's `Managed` folder. The user's files are only read.

"Verified" below means seen on the desktop rig (`k2c/rig.py`: the patched macOS Mono assemblies
on Unity's Windows Mono player, headless): the hook's first call writes a `[K2C] …` line to the
player log, or the failure without the patch was observed. "Android" items are written per
`Application.platform` and have not been run on a device.

## Bootstrap

| Patch | What and why | Status |
|---|---|---|
| prefix `Managers.DisableAnalytics` → `PlatformHooks.Managers_DisableAnalytics` | The game's earliest method the player calls by itself (a `RuntimeInitializeOnLoadMethod` at BeforeSceneLoad, listed in the build's `RuntimeInitializeOnLoads.json`). The hook creates the mod's single persistent `GameObject` ("K2C", `Bootstrap`) and then lets the original run. No Unity JSON file is edited; the mod assembly is loaded by Mono on first reference. | Verified (`[K2C] bootstrap: …`, frame 1) |

The bootstrap also: switches off Unity Cloud Diagnostics exception upload
(`CrashReportHandler.enableCaptureExceptions = false`), sets `SeasonalEventManager.FakeNoConnection`,
registers the owned-list DLC provider, mutes audio in test instances, and starts the automation
channel when its gate is set (docs/port/automation.md).

## Steam

| Patch | What and why | Status |
|---|---|---|
| prefix `SteamManager.Awake` (skip) | The original initialises Steamworks and calls `Application.Quit` when the native library is missing. | Necessary by code reading; never run unpatched (the rig must not touch the Steam API). |
| replace `SteamManager.get_Initialized` → false | The original getter creates a `SteamManager` on first use; `SteamPlatformManager` polls it every frame. With the replacement nothing ever creates one, and no private field has to be set. | Applied; polled every frame without effect. |
| replace `SteamPlatformManager.GetSteamAuthTicket` → null | Called by `PlayfabManager.Init` during boot (state PlayfabLogin); the original calls `SteamUser` and would throw inside the boot routine. | Verified hit at PlayfabLogin. |
| replace `LocalUsername` / `RemoteUsername` | Names come from `K2C_PLAYER_NAME` (Android: `debug.k2c.player_name`), default "Player"; the remote name from the multiplayer layer later ("--" for now). | Not reached in single player. |
| prefix `CreateLobby`, `JoinLobbyFromBoot`, `OpenStorePage`, `HandleBuyFullGameRequest`, `ResetAllStats` (skip); `HandleBuyDlcRequest` (fails with "no store") | Unguarded Steamworks calls behind UI and network entry points. | Not reached in these runs. |
| redirect `SteamUtils.IsSteamRunningOnSteamDeck` / `IsSteamInBigPictureMode` → false (all assemblies, 2 sites each) | Text-input fields ask Steam about Steam Deck / Big Picture. | Not reached. |

Defence in depth (rig only): the rig's Mono config maps `steam_api`, `steam_api64`, `Galaxy64` and
`GalaxyCSharpGlue` to non-existent files, so even a missed call cannot load a Steam library.

## Online services

| Patch | What and why | Status |
|---|---|---|
| replace `PlayfabManager.SendPlayfabRequest` | The game's wrapper around most PlayFab calls. The request never runs; the failure callback gets a `ConnectionError` on the next frame. | Applied (nothing reached it after the analytics patches). |
| replace `PlayFab.PluginManager.CreatePlayFabTransportPlugin` → `OfflineTransport` | The only factory of PlayFab's HTTP transports; 39 direct API calls bypass the wrapper. The offline transport fails every call locally (error callback on the next frame). | Backstop; not reached in these runs. |
| prefix `PlayfabAnalytics.Setup`, `SendEvent`, `SetPlayerStatistic` (skip) | Anonymous login at boot, event and statistic uploads. | Verified: `Setup skipped`; events dropped: `IslandStarted`, `CampaignStarted`, `SessionEnded`. |
| prefix `SeasonalEventManager.OnEnable` (skip) + `FakeNoConnection = true` | The original polls PlayFab every 5 s; the boot-time check of a seasonal save then reports "no connection" (which the game treats as valid). | Verified `seasonal-event polling not started`. |
| prefix `InAppPurchaseManager.OnEnable` (disable component), `Start` (skip) | Unity IAP on Android/iOS. On desktop the original already disables itself, so this matters on Android only. | Hit on desktop; Android unverified. |
| bootstrap: `CrashReportHandler.enableCaptureExceptions = false`, `logBufferSize = 0` | **Found on the rig.** Unity Cloud Diagnostics uploads every logged exception. Seen on the first rig run: `Uploading Crash Report` followed by `Curl error 7: Failed to connect to 127.0.0.1 port 9` (caught only by the rig's dead proxy). After the change: no curl attempts, no connections. | Verified. Needed on Android too (no proxy there). |
| `port/mod/plan.d/offline-menu.json`: prefix `Menu.UpdateMenuStatus` (the original runs) | The CLOUD SAVE LOGIN button (a framed panel in the pause menu's centre) and the cloud-save login popup the menu opens by itself while the player has never logged in lead to a PlayFab account the port cannot reach, and the popup asks for an e-mail and a password that would go nowhere. The menu calls `UpdateMenuStatus` each time its main panel opens, before it checks whether to offer the login; the hook sets the game's own switch `Menu.CloudSavesEnabled = false` (its setter also hides the panel, frame and button together), so the menu offers no login and its navigation code takes the game's own "no cloud saves" path. Every platform. Nothing is destroyed. | Verified on the desktop rig (`offline_menu`: `cloud_saves_enabled` false, panel and login hidden in the open menu) and on the emulator (`offline menu: cloud-save login not offered`; no `ui.OnButtonManagePlayfabAccount`, no `ui.OnContinueClick` in the pause menu, `pause-menu.png`). |
| `port/mod/plan.d/offline-menu.json`: prefix `Game.StartTime` (the original runs); the same mark in the prefix above | After a new campaign's first move the game checks whether the player's global save has seen its latest DLC prompt (`GlobalSaveData.LastSeenDLCPromptVersion < 2`); if not, it opens the pause menu, which opens the DLC promotion (BUY NOW cannot work here; DLC comes from the player's Steam copy at build time). The game records the prompt as seen once it has shown it; the hook records it just before the check (`StartTime` runs right before it), so neither the menu nor the promotion opens by itself. The menu's own check gets the same mark (a menu opened before the first `StartTime`). The automation's `new_game` already did this for test runs (`Controller.cs`). Prompt suppression does not depend on the owned list; any BUY still fails ("DLC" below). | Verified on the emulator: `offline menu: DLC prompt marked as seen (0 -> 2, game)` on a fresh install, then nothing opens by itself in the first minute after the first move (`touch_smoke`, `first-minute-*.png`). |

`Menu.ShowUserPanel` (the user panel with the Google Play, restore-purchases, switch-player,
achievements and leaderboards buttons) is called only by `Engagement` when a user profile platform
has registered; in this build none does (`AndroidManager` disables itself, `MockUserProfile` only
registers in the editor), so the panel stays hidden as `Menu.Awake` leaves it: `offline_menu`
reports `user_panel_shown` false and every one of its buttons hidden, on the rig and on the
emulator. No hook.

Unity Analytics/PerformanceReporting are already switched off by the game (`Managers.DisableAnalytics`).
The engine still writes its own analytics session ids to the player-settings registry key and a
`Unity/…/Analytics` folder; see isolation below.

### What the port itself sends

With the game's own services closed, these are the only requests a port build makes (rule 5 of
`CONTRIBUTING.md`):

| Request | When | Where described |
|---|---|---|
| The relay (WebSocket) and its STUN servers | Online play, to the server the player chose | `docs/services/relay.md` |
| The release file | Once a day; a switch turns it off | `docs/port/patch-notice.md` |
| The cloud-save API of a K2C Port server | Only on a device or browser **linked to an account** by the player: the Android app's Java side (`CloudBridge`, `CloudSync`) when the game starts, when it leaves the foreground and from the saves screen; in the browser the Play page (not the game, which runs in a sandboxed frame), with the sync rule of `k2c-cloud.js`, before the game starts, after a save and when the tab is hidden, and one `GET /me` when the player chose accounts on the site. Nothing else is sent: no account request at all on a device that was never linked or a browser where the player chose to play without an account, and the game never sees a password. | `docs/port/cloud-saves.md`, `docs/services/accounts.md` |

These cloud saves are K2C Port's own and optional (D39); the game's PlayFab cloud-save login above stays
closed.

## DLC

A build enables exactly the DLC app ids the player's own Steam account owns: the phone patcher's
Steam sign-in writes them to `owned.json`, a copy found through Steam's own manifest lists them
(`SteamCopy.owned_dlc_app_ids`), and the "download it yourself" route builds the base game
(`CONTRIBUTING.md`, rule 2). The build records the list in `K2C.Mod.dll` as `K2C.OwnedDlc` metadata.
This decides which DLC content the game offers, not campaign progression.

| Patch | What and why | Status |
|---|---|---|
| prefix `DlcService.SetCurrentProvider` | Only the mod's `OwnedListDlcProvider` may register; Steam's (`SteamPlatformManager.OnEnable`) and the IAP manager's attempts are ignored. The provider answers from the owned list baked into `K2C.Mod.dll` at build time (`AssemblyMetadata("K2C.OwnedDlc")`, from `SteamCopy.owned_dlc_app_ids`), mapping each `DlcType` to its Steam app id through the game's `DlcData` assets. `CampaignGuard` uses the same ownership answer for loaded saves. Purchases fail immediately. | Verified with an empty list (the base game): `DLC provider SteamPlatformManager not registered`, `owned list []`. |

## Platform behaviour hard-coded for macOS

| Patch | What and why | Status |
|---|---|---|
| prefix `Rewired.InputManager.DetectPlatform` | The generated method claims macOS/Mono on every platform. The hook reports the real platform (Windows/Linux/Android; Mono or IL2CPP detected at run time) and leaves macOS alone. | **Necessary on desktop**: without it the first run logged `Rewired: An exception occurred during initialization` / `DllNotFoundException: /System/Library/Frameworks/CoreFoundation.framework/CoreFoundation`, then NullReferenceExceptions in `Menu.Awake`, `Loader.Awake`, `CursorSystem.Start`, and the boot routine died at ShowingSplash. Verified fixed (`Rewired platform set to Windows (Mono)`). Android unverified. |
| prefix `Rewired.Utils.ExternalTools.GetPlatformInitializer` → null except on macOS | The only platform initializer in this build is the macOS one (native CoreFoundation). Without one Rewired falls back to Unity input. | Verified on desktop. |
| replace `AndroidAabUtils.get_AssetPacksPresent` → true | The boot loop on Android waits for Play asset packs a sideloaded APK does not have. Only consulted on Android. | Android unverified. |
| replace `AndroidManager.GetAndroidAPILevel` | Returns the real API level parsed from `SystemInfo.operatingSystem` ("API-NN") on Android, -1 elsewhere (original: always -1, which turns emissive rendering off). | Android unverified. |
| prefix `TouchControls.Init` | On Android with a touch screen, sets the public `allowTouchControls` before the original runs. | **Necessary on Android**: the main scene has the flag off (`TouchControls.Init: scene allowTouchControls=False`); with the hook the in-game touch handler and Rewired's touch controller exist. Verified on the emulator. |
| `port/mod/plan.d/android.json`: prefixes `BiomeSelect.SetUpInput`, `SetControlScheme`, `SetSelectBiomeButtonActive`, `Language.CheckLastControllerInput`; replacements of the empty `BiomeSelect.OnValueChanged`, `BiomeSelect.OnEndDrag`, `UI.ManualScrollRect.OnEndDrag` | The biome/difficulty/monarch select's touch layout and swipes, the campaign slots' swipe, and touch prompts that survive the Android back key. Each hook returns at once unless on an Android touch screen. Survey and details: `docs/port/android-input.md`. | Verified on the emulator (campaign-slot swipe unverified). |
| `port/mod/plan.d/android.json`: replace `PromoManager.get_AreNonDlcAllowed` → false on Android | The menu's promotion banner otherwise also cycles through store promotions of other games (the Steam "wishlist" pages); on Android only the game's DLC promotions remain. True elsewhere, as the original. Not a hook but at run time (`AndroidMenu.Tick`): the game's own `Menu.showFullScreenOption` / `showPrivacyPolicyButton` setters turned off. | Verified on the emulator: the options panel has no full-screen row or privacy link; the banner cycles through six DLC pages only. |
| not a patch: `AppLifecycle.OnApplicationPause` (a mod MonoBehaviour) | Writes the save synchronously when the app leaves the foreground, under the game's own conditions (`Game.CanSave`, no save under way, world authority), and opens the pause menu. Details: `docs/port/android-input.md`, "App lifecycle". | Verified on the emulator: HOME then `am force-stop`, and removal from recents, continue at the day and monarch position of the moment of leaving; with the game's own save held as under way the pause skips the save and the previous file loads. |

## Isolation (test rig)

Real game: saves in `%USERPROFILE%\AppData\LocalLow\noio\KingdomTwoCrowns\Release\`, settings in
`HKCU\Software\noio\KingdomTwoCrowns` (names from the game's player settings).

| Patch / measure | What and why | Status |
|---|---|---|
| redirect `UnityEngine.Application.get_persistentDataPath` → `Isolation.PersistentDataPath` (all game assemblies, 12 sites) | With `K2C_DATA_DIR` set the game's data path is that folder; otherwise (normal runs, Android) it passes through. | Verified: saves land in `work/rig/instances/<name>/data/Release/global-v35`. |
| redirect `UnityEngine.PlayerPrefs.*` (all overloads; ~55 sites incl. Unity Services Core's installation id) → `Isolation.Prefs_*` | With `K2C_DATA_DIR` the preferences live in `<data>/prefs.json` (JsonUtility) instead of the registry (parallel arrays `keys`/`kinds`/`ints`/`floats`/`strings`: JsonUtility writes a list of the mod's own classes as `{}`); otherwise pass-through. | Verified: no game preference reached the registry; `prefs.json` holds the game's keys (`…:PlayfabPersistentLogin1`, `…:SaveTimeStamp`, …). |
| rig: company/product renamed in the rig's copy of `globalgamemanagers` (`noio`→`k2cr`, `KingdomTwoCrowns`→`K2CRig-TwoCrowns`, same lengths, patched in place) and `app.info` | **Necessary**: the engine itself writes PlayerPrefs (`unity.cloud_userid`, `unity.player_sessionid`, `unity_connect.*`) and creates `LocalLow\<company>\<product>\Unity\…\Analytics` natively, outside any managed call. On the first run these went to `HKCU\Software\k2cr\K2CRig-TwoCrowns` and `LocalLow\k2cr\…`, proving the rename is what keeps them off the real key. These engine values are shared by all rig instances (harmless). | Verified. |

## Browser

`port/mod/plan.d/web.json`, hooks in `port/mod/K2C.Mod/Browser/`. The plan is applied on every target; each
hook does what the original did unless `Application.platform` is `WebGLPlayer` (read once at boot,
`Browser.WebPage.IsWeb`). The browser has one thread, no thread pool and no timers: work given to
`Task.Run`, a `ContinueWith` on the default scheduler and `Task.Delay` never complete there, while
`await` continuations posted to Unity's main-thread context do run.

| Patch | What and why | Status |
|---|---|---|
| redirect `Task.Delay(int)` within `Filer/DotNetAgent` (the save writer `SaveFileToDiskAsync`, 2 sites) → `TaskHooks.SaveWriterDelay` | The writer pauses 20 ms, then 5 ms after each 8 KiB chunk. In the browser the delay is already complete, so the whole file is written at once. Listed before the next entry, which would otherwise take these sites. | Off the browser: unchanged (calls `Task.Delay`). Browser unverified. |
| redirect `Task.Delay(int)` (all game assemblies: `Oracle.ResetPay`, `UNetRouter.PollMessages`, the console save managers), and the optional overloads `(int, CancellationToken)`, `(TimeSpan)`, `(TimeSpan, CancellationToken)` → `TaskHooks.Delay*` | In the browser a task that `Browser.FrameTasks.Pump` (run by `WebRuntime` in `Update` and `LateUpdate`) completes once the time has passed; an `await` on it continues on the main thread. The router's 25 ms network poll therefore runs every frame or two. | as above |
| redirect `Task.Run(Action, CancellationToken)` (`GlobalSaveData.SaveAsync`) and optional `Task.Run(Action)` → `TaskHooks.RunWithToken` / `Run` | In the browser the action (JSON and gzip of the save) runs at once on the calling thread; the task is completed, cancelled or faulted as the real one would be. | as above |
| redirect `Task.ContinueWith(Action<Task>, CancellationToken)` (`GlobalSaveData.SaveAsync`) and optional `ContinueWith(Action<Task>)` → `TaskHooks.ContinueWithToken` / `ContinueWith` | In the browser the continuation (the file write) runs on the main thread at the next pump after its antecedent finished, never inside the call; a cancelled token cancels it (the game cancels when the save did not change). A daybreak save thus completes in the frame it starts: `Game.SavingEnabled` comes back and the data folder is synced. | as above |
| prefix `Filer/DotNetAgent.GetOnCompatiblePlatform` | For WebGL the game tests a write in `persistentDataPath` and falls back to a dummy agent that saves nothing. In the browser the hook creates the folder first, makes the same test and logs the outcome (`[k2c-web] save agent: ...`). | as above |
| redirect of `GlobalSaveData.SaveAsync(Action<SaveLoadResult>)` (every call site in the game) | The game's own save. In the browser its completion callback is wrapped: after the game's callback has run, the save is stored in IndexedDB (`[k2c-web] the game's save ended ...`). Off the browser the call is passed through unchanged. Watching `Game.SavingEnabled` alone missed saves that start and end inside one pump of the mod's task runner; subscribing to `Filer.OnFileSaved` was tried and dropped, because with a subscriber the game clears `GlobalSaveData.SaveData` after each save. | as above |
| prefix `ScreenManager.SetFullScreen(bool, bool)` | The original resizes to the window-mode size or the last of `Screen.resolutions`, and `ScreenManager.Update` calls it every time `Screen.fullScreen` changes. In the browser only `Screen.fullScreen` is set (Unity requests full screen at the next user input); the canvas size stays the page's, and the manager records the current state and recomputes its zoom. | as above |
| redirect `Screen.SetResolution(int, int, bool)` in `Assembly-CSharp` → `WebHooks.Screen_SetResolution` | In the browser the call is dropped and logged once: the page sizes the canvas and its drawing buffer. (`ScreenManager.IsMobile` stays false there, so its half-resolution path does not run.) | as above |
| redirect `Screen.dpi` in `Assembly-CSharp` → `WebHooks.Screen_Dpi` | Touch dead zones, menu scale, device size. In the browser: 160 dpi (phone) or 96 dpi (desktop) per CSS pixel times the canvas's drawing-buffer pixels per CSS pixel, since the game's pixel sizes are drawing-buffer pixels. An estimate. | as above |
| prefix `Menu.SelectScale` | Skipped on a phone browser, as the mobile builds skip it; a desktop browser runs it. | as above |
| prefix `Util.get_IsRunningOnSmallScreenDevice` | True on a phone browser (larger hint text), as on Android. | as above |
| prefix `PerPlatformDisabler.Awake` | The component keeps its object only if its serialized list holds the running platform; no list holds `WebGLPlayer`. In the browser the list is read for `Android` on a phone and `OSXPlayer` (the build the data comes from) elsewhere. Each decision is logged once with the list. | The lists in the scenes were not inspected. |
| redirect `Application.Quit()` (all game assemblies: SAVE + QUIT, the invalid-save prompt's quit, unreached service paths) → `WebHooks.Application_Quit` | Unity's quit in a page stops the player and leaves a dead canvas. In the browser the page gets the message `quit` and decides; a page without a message handler is reloaded after a sync (back to the title screen). | as above |
| `port/mod/plan.d/android.json`: `PromoManager.get_AreNonDlcAllowed` | False in the browser too: only the game's own DLC promotions. | as above |

Not patches, in the browser only (`Browser.WebRuntime`, created by `PlatformHooks.Managers_DisableAnalytics`):
`Application.targetFrameRate` is set to -1 (the browser's animation frame drives the loop) unless
the page config has `K2C_FPS`; the privacy policy link is hidden (`AndroidMenu.TickWeb`; the full
screen toggle stays); the touch paths of `docs/port/android-input.md` run on a phone; the page's
commands and the save on hiding the page (`docs/port/saves.md`, "In a browser"). `ModEnv.Get` reads the
page's `Module.k2cConfig` (same names as the rig's environment variables). At start-up one line
`[k2c-web] boot: ...` records platform, touch decision and its inputs, screen and densities, data
path, whether a 1 ms redirected delay completed, a gzip round trip, a file round trip in the data
folder, the sync, graphics device, audio and page state.

Gamepads in the browser need no patch of their own: the existing prefix on
`Rewired.InputManager.DetectPlatform` (`RewiredHooks`, "Platform behaviour hard-coded for macOS")
also calls `Browser.WebGamepad.Install`, which in the browser (and only there, or in the rig's
`K2C_PAD_TEST=1` mode) puts a component on Rewired's input manager object that Rewired asks for a
custom platform right after `DetectPlatform`; the pads then come from `port/web-shell/lib/k2c_pad.jslib`
(`docs/port/android-input.md`, "Gamepad in a browser"). Everywhere else `Install` returns at its first
line and Rewired starts as before.

The JavaScript side is `port/web-shell/lib/k2c_bridge.jslib` (its header lists every function and the page
hooks). Its `[DllImport("__Internal")]` declarations are in `port/mod/K2C.Mod/Web/`, which only the web
build of the mod compiles (`python -m k2c.mod build --target web`, MSBuild property
`K2CTarget=web`, symbol `K2C_WEB`): an unresolved `__Internal` import stops the IL2CPP link on
Android and the desktop player. The rest of the mod reaches it through `Browser.WebPage`, whose
members are stubs in the other builds. `tests/unit/test_mod_build.py` checks both rules.

## Patcher change

`redirect_call` now honours `params`: it restricts the rewrite to call sites of that one overload of
the target (needed for `PlayerPrefs.GetInt(string)` vs `GetInt(string,int)` etc.). Test:
`tests/integration/test_patcher.py::test_call_sites_of_one_overload_are_redirected`.

`redirect_call` also takes `within`: a type's full name (nested types with `/`); only call sites in
that type and the types nested in it are rewritten, which includes the state machines of its async
methods. Used for the save writer's delays. Tests:
`test_call_sites_within_one_type_and_its_nested_types_are_redirected`,
`test_within_a_type_that_has_no_call_site_fails`.

## Access to private members

The mod compiles against publicized reference copies; the shipped assemblies keep their
visibility. Measured on Unity 6000.3.8f1's Mono (rig, `AccessProbe`, swapping mod variants):

| Mod assembly carries | private static field | protected static field |
|---|---|---|
| `IgnoresAccessChecksTo` + `SecurityPermission(SkipVerification)` | ok | ok |
| only `SecurityPermission(SkipVerification)` | ok | ok |
| only `IgnoresAccessChecksTo` | FieldAccessException | FieldAccessException |
| neither | FieldAccessException | FieldAccessException |

So **Unity's Mono does not honour `IgnoresAccessChecksTo`**; it skips access checks for assemblies
marked `[assembly: SecurityPermission(SecurityAction.RequestMinimum, SkipVerification = true)]`,
which the C# compiler emits for this project (`AllowUnsafeBlocks` is set to make that explicit; the
build emitted it even with it off). That is what the mod relies on; `IgnoresAccessChecksTo` is kept
for CoreCLR tools. No field is made public in shipped assemblies. A call to a private *method*
did not fail in any variant (the probe method was compiled but the call never executed, so this
says nothing either way). IL2CPP performs no run-time access checks; whether il2cpp.exe accepts the
mod is for the Android pipeline to confirm. Hooks are written to avoid private access where a public
route exists; today only the Rewired hook and the probe use it.
