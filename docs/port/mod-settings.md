# Mod settings: the Mod page, HUD numbers, zoom

The port's own player options live on a **Mod** page inside the game's options menu. Every
option that changes what the game shows is off by default, so the stock game looks and plays
stock until a player turns one on. The one exception is **Connect directly**, a network choice
that is on by default (see its entry below).

| Entry | Key | Kind | Default | What it does |
|---|---|---|---|---|
| Show coin count | `hud.coins` | toggle | off | The monarch's coins as a number next to the coin pouch while it shows; with gems `12 COINS  3 GEMS` when the monarch carries any. |
| Show stamina | `hud.stamina` | toggle | off | The steed's stamina in whole percent next to the coin pouch, with `FED` while it runs for free after eating and `TIRED` while it cannot run. |
| Number size | `hud.size` | choice | Small | Small / Medium / Large: the numbers drawn at 1, 2 or 3 times the game's pixel size, smaller where two lines would take more than a twelfth of the player's view; Medium then stays below Large where a whole size lies between Small and Large ("Size" below). Shown only while one of the two numbers is on. A Medium stored by an older build stays Medium. |
| Number font | `hud.font` | choice | Game | Game: the game's menu font, with a drawn `%`. Clear: a plain font drawn at the screen's full resolution. Shown only while one of the two numbers is on. |
| Zoom | `view.zoom` | choice | Game default | The game's pixel scale for the current screen, kept across restarts. |
| Connect directly | `net.direct` | toggle | on | Not in the browser build, which has no direct path (no entry, every game on the relay). Online co-op over a direct connection to the other player when the network allows it, the relay when it does not ([multiplayer.md](multiplayer.md), "Direct path"). The description says that the other player then sees the internet address and the local address of this device (nothing else: VPN, link-local and other unreachable addresses are never offered, multiplayer.md "Direct path"). Off: this side stays on the relay; a change takes effect at once, also in a running game. |
| Network info | `net.overlay` | choice | Off | Off / Compact / Detailed: while playing online, the path (direct or relay) and the ping in the top right corner; Detailed adds each peer, a one-minute graph and the traffic. Never an address ([network-overlay.md](network-overlay.md)). |
| Name | `player.name` | text | empty ("Player") | The name the other players see in their network panel, their notices, their network overlay and the game's pause-screen name box. Cleaned as a received name is, at most 16 letters; an empty field or "Player" stores nothing ([player-names.md](player-names.md)). |
| Debug console | `debug.console` | live toggle | off | The debug console's switch ([debug-console.md](debug-console.md)). Not stored: it belongs to the campaign being played. Shown only to a player alone or hosting, in a campaign. |

The first four are local display or local camera only: nothing is written to the game's state, the
save or the network (see "Co-op" below). **Connect directly** is registered by the network code
(`port/mod/K2C.Mod/Net/DirectSetting.cs`); its default is one constant there (`DefaultOn`), so it
can be flipped in one line. On is the useful choice (lower latency, less relay traffic); off
is the private one (the other player never learns this device's address). The game state is the
same on either path. The debug console's switch is the host's word in an
online game and is registered by the console's own code (`port/mod/K2C.Mod/Cheats/CheatSetting.cs`).
**Network info** (`port/mod/K2C.Mod/Hud/NetOverlay.cs`) and **Name**
(`port/mod/K2C.Mod/Net/PlayerNameSetting.cs`) are registered by their own code, right after
**Connect directly** (`Bootstrap.cs`); both are display only and change nothing in the game's state.

## The settings store (`port/mod/K2C.Mod/Settings/ModSettings.cs`)

One registry and store for every mod option. Values are ints (a toggle is 0/1, a choice is the
index of its option), kept with the player's preferences under `K2C.Mod.<key>`: through
`Isolation.Prefs_*`, the same path the relay choice uses (`Net/RelaySettings.cs`), so on a
device they are `PlayerPrefs` and on the desktop rig they land in the instance folder's
`prefs.json`. Setting a value saves the preferences at once.

```csharp
namespace K2C.Mod.Settings;
public static class ModSettings
{
    void RegisterToggle(string key, string label, string description, bool defaultValue,
                        Action<bool> onChanged = null, Func<bool> visible = null);
    void RegisterChoice(string key, string label, string description, string[] options, int defaultIndex,
                        Action<int> onChanged = null, Func<bool> visible = null);
    void RegisterLiveToggle(string key, string label, string description,
                            Func<bool> get, Action<bool> set, Func<bool> visible = null);
    void RegisterText(string key, string label, string description, int maxLength, string hint,
                      Func<string, string> clean = null, Action<string> onChanged = null, Func<bool> visible = null);
    bool GetBool(string key);  void SetBool(string key, bool value);
    int  GetInt(string key);   void SetInt(string key, int value);
    string GetText(string key); string SetText(string key, string value);
    void Refresh(string key = null);
}
```

- Register once, from the feature's install code. The page shows entries in registration order
  and rebuilds itself when an entry is registered or replaced (registering a key again replaces
  the entry in place, for example a choice whose options depend on the screen).
- `SetBool`/`SetInt` store the value and call `onChanged` (every time, from the page, an
  automation command or code). `onChanged` is not called at registration: read the stored value
  with `GetBool`/`GetInt` there.
- `visible` hides the entry while it returns false (asked whenever the page refreshes).
- A stored choice index outside the options reads as the default. Keys that were never
  registered read their stored value (or 0).
- A **text** entry stores a string under the same prefix: what its `clean` function makes of the
  typed text (`SetText` returns it); an empty value removes the key. `maxLength` is how many
  characters the field takes while typing, `hint` shows dimmed in the empty field. `GetInt` reads
  1 when a text is stored, 0 otherwise. The page shows it as a copy of the network panel's address
  field (`ModPage.CreateFieldRow`); the one text entry is **Name**.
- Main thread only. Also: `Find(key)`, `Entries`, `Reset(key)`, the `Changed` event.

### Live toggles

A **live toggle** is an on/off entry whose value lives with its owner rather than in the
preferences: a switch that belongs to the running campaign, say, and that the owner may refuse
to change.

- Nothing is stored (no `K2C.Mod.<key>` preference is ever written). The page shows `get()`.
- A tap calls `set(!get())` and then shows `get()` again, so a refused change shows the old
  value at once.
- `GetBool`/`GetInt` return `get()`; `SetBool(key, v)`/`SetInt` call `set(v)`; `Reset(key)` calls
  `set(false)`. Exceptions from `get`/`set` are caught and logged once per key (`get` failing
  reads as off).
- When the value or the visibility changes by itself (the owner's own event, the host's
  decision), the owner calls `ModSettings.Refresh(key)`: an open page re-reads every value and
  every entry's visibility in the same frame. An open page also re-reads both four times a
  second, so an owner that forgets still shows the truth within a quarter second.

The debug console's switch is such an entry; it needs one call and nothing on the page
(`port/mod/K2C.Mod/Cheats/CheatSetting.cs`):

```csharp
ModSettings.RegisterLiveToggle("debug.console", "Debug console", "A console in the pause menu ...",
                               () => CheatPolicy.HostAllows,
                               value => CheatPolicy.SetHostAllows(value),   // refuses without world authority
                               () => CheatPolicy.CanSet);
CheatPolicy.Changed += _ => ModSettings.Refresh("debug.console");
```

## The Mod page (`port/mod/K2C.Mod/Settings/ModPage.cs`)

- **MOD button**: a copy of the options panel's CONTROLS button, placed in the empty left slot
  of the CONTROLS row (the row's spacer is hidden). The options panel keeps its height, so the
  phone layout does not change. Explicit navigation: MOD is left of CONTROLS.
- **The page**: a copy of the whole options overlay (backdrop, panel, BACK). Its rows are
  replaced by one row per entry: toggles are copies of the TUTORIALS row (the whole row is the
  toggle, as there), choices are copies of the ZOOM row (`<` and `>` arrows; on a pad,
  left/right on the row press them, through the game's own `HorizontalArrowKey`). Under the
  rows a text line shows the description of the selected (or last tapped) entry; the selected
  row's label is tinted orange (240, 160, 90), as the game marks a chosen line. Labels and
  values are drawn in capitals, as the game's menu font is.
- **Labels select.** A click or tap on a row's label selects that row and shows its
  description (`ModPage.LabelTap`). On a toggle row a mouse click on the label also flips it at
  once, as before; a tap (touch) on the label of a row whose description is not the one
  showing only selects it, so a phone can read a description without changing the value, and a
  second tap flips it. The box
  and the rest of a toggle row flip it at once, the arrows step a choice, as before.
- **The page's row.** The page always knows which row is lit and described (`ModPage._row`,
  `mod_ui` `selected`), whatever the game's event system has selected (`focus`): the first touch
  after the menu opened leaves nothing selected there (the menu clears the selection the first
  time the pointer moves, `Menu.Update`), and so does a tap on a toggle row, its label included
  (the row's `MenuButtonEventHandler` clears it as the finger lifts, `Menu.OnPointerExit`); a
  tap on a choice's label selects its arrow, and a marker clears nothing (a selected row scrolled
  away hands the selection to the nearest shown row). So the
  page follows the event system while it selects a row of the page and keeps its own row
  otherwise. Opening the page lights the first row; a tap on a row, a pad step onto a row and a
  marker tap that scrolls the lit row away set it; BACK selected leaves no row lit and no
  description. Before 2026-12-08 the row was remembered only from taps and presses, so a marker
  tap on a freshly opened page lost it, and the picture (row lit) and `mod_ui` (nothing
  selected) disagreed after a tap.
- **Touch, then a pad.** The game's menus answer the first stick or d-pad input after a touch
  (nothing selected) by selecting the open panel's own button (`Menu.Update`,
  `canvasGroupsButtons`), which for this page is BACK: the first d-pad step selects BACK and
  lights no row, the next one walks on from BACK to the first row, as from BACK anywhere. A
  selection that lands on the options panel underneath (it stays open, not interactable) is given
  to BACK on the page's next frame (`ModPage.KeepSelectionOnPage`, logged). Without it, on the
  rig, the stand-in pad's first d-pad step after a toggle tap selected the LANGUAGE row's left
  arrow of the panel underneath (`Options/Language/LanguageControls/Button Left`) and the next
  one FULL SCREEN, while the page kept a row lit; what picks that arrow was not traced (the
  page's BACK heads `Menu.canvasGroups`). `mod_ui move` after a touch does the same as the pad.
- **Selection kept.** The rows are built again when an entry is registered again (the zoom's
  choices follow the screen's size, so a window resize, full screen or a turned phone does
  that); the selected row is found again by its key and stays selected (left arrow, right
  arrow or toggle as before), so the description and the arrow keys keep working.
- **Values fit.** A choice's value that is wider than the box between its arrows, measured as
  the text measures itself at the screen's canvas scale, is shown shorter (`TextFit.FitValue`):
  without its first words ("GAME DEFAULT" becomes "DEFAULT" where it needs 61 units of 60),
  else cut with three dots. The stored option and `setting_text` stay the full name.
- **Descriptions fit.** The description line is as tall as the longest description needs at the
  page's width (`ModPage.FitDescription`, measured with the line's own font and size, at the 216
  units the column gives the line; until 2026-12-08 it was measured at the 100 units a new line has
  before its first layout, which made it 70 units tall instead of 30), so no description runs out
  of its box at any screen shape. Descriptions are kept short (at most 125
  letters, `tests/unit/test_ui_rules.py`) and use only letters the menu font has: no
  apostrophes, quotes, `%`, `$`, `&`, `{`, `}`, `~` (`TextFit.MissingFromMenuFont`); Unity would
  draw those from a system font. `mod_ui fit` reports each description's height against the
  line's.
- The copies keep their looks, animations and the game's selection and sound handlers; their
  click handlers and `LocalizedText` are removed (the mod's labels are English). BACK keeps its
  call to `Menu.HideOne`.
- The page works like the game's CONTROLS sub-panel: opening it takes one level of the menu's
  depth (`Menu.targetDepth`), so BACK, the cancel input (Escape, B, the Android back key) and
  closing the menu close it. While it is open the options panel underneath is not interactable,
  and the page's BACK heads the menu's "select something when nothing is" list
  (`Menu.canvasGroups`), and a selection that lands behind the page goes to BACK ("Touch, then a
  pad", above).
- It is set up per `Menu` instance, as the network panel is; if the options panel ever does not
  look as expected (no CONTROLS button, no TUTORIALS or ZOOM row) the page is not built and the
  menu is left as it is (logged once).
- **Room: a list that scrolls with the selection** (`Ui/PageLayout.cs`, the arithmetic;
  `ModPage.UpdateCapacity`, `Follow`, `ApplyWindow`). The panel is 300 x 220 units at every screen
  shape (the canvas grows around it: 578 x 260 at 20:9, 462 x 260 at 16:9, 460 x 345 at 4:3), so
  the room does not depend on the shape. From the first row's top (6 units under the panel's top)
  it holds 7 rows of the game's height (the TUTORIALS row: 22 units, 21.5 apart, in the Android
  data; 21.56 in the desktop data of the rig and the browser; labels at the menu's size 8, as the
  interface review left them), the description line (30), a gap of 6 units and the build's line
  (11.2), inside the panel's 4-unit frame; an eighth row would not fit. The description's text
  sits on its line's bottom (`TextAnchor.LowerCenter`) and an empty row of
  `PageLayout.GapRowHeight` (6 units less twice the column's spacing, which applies on both of its
  sides) keeps the build's line 6 units under it, so one, two and three lines of description keep
  the same gap at both row sizes; before 2026-12-08 a three-line description touched the build's
  line. With more
  visible entries than that (ten for a player with both numbers on, eleven with the automation's
  test row) the page shows 7 at a time:
  - The rows outside the window stay in the page and in the pad's path, drawn transparent and
    taking no taps (a `CanvasGroup` each; they take no room in the column). The phone's touch
    report leaves them out (`TouchBridge.Reachable`, docs/port/android-input.md).
  - **Pad and keys:** up and down move through every visible row and BACK, as before. When the
    selection lands on a row out of sight the window moves to it, with one more row beyond it in
    sight where the list goes on. The selected row is always shown.
  - **Touch and mouse:** a tap on a shown row never moves the list (so a tap is not lost under
    the finger). An arrow beside the first shown row says that more is above, one beside the last
    shown row that more is below: copies of the ZOOM row's arrow button turned up and down, in the
    panel's right margin, with the hit area grown towards 48 dp (`TouchTargets.Enlarge`, at most
    6 units each side). A tap scrolls a page (the window's rows less one, so one row of the old
    page stays in sight); the mouse wheel over the panel scrolls a row a notch. If the selected
    row scrolls out, the shown row nearest to it is selected, so the description and the
    highlight stay with what is shown. The markers are not in the pad's path.
  - Rows that hide themselves (number size and font while both numbers are off) take no room and
    leave no gap. Pages of rows or smaller rows were the alternatives: pages need a page control
    and a page count that the game's menus do not have, and the selection would jump between
    pages; smaller rows would undo the review's sizes. A list that moves with the selection keeps
    the game's rows and its up/down navigation as they are.
- **The fit check** (`mod_ui fit`, `PageLayout.Problems`) measures the page as it is laid out (the
  rows' and lines' rectangles, in the panel's units) and reports each problem: a shown row, the
  description or the build's line outside the panel's frame, the panel off the screen, shown
  rows that overlap or leave a gap, the description over the rows or shorter than a description
  needs, the build's line less than 6 units under the description or the description's text not
  on its line's bottom, a visible row the pad's up and down do not reach, and a hidden row with no marker to tap
  towards it. `clean` is true when there is none. Before this, `mod_ui` compared each text only
  with its own box, so a row on the panel's border and a description under the panel passed.
- **The build's name.** The page's last line, under the description, says which build this is:
  `K2C Port` and `GAME-PATCH` (`K2C Port 2.5.0-0.1.0`: the game version the build was made from, a dash,
  the patch version; `ModEnv.GamePatch`). It is what a player quotes when asked which version
  they have, and what the patchers compare. `mod_ui state` reports it as `version`, `ModPage.Dump`
  as `version line=`.
- **Check for patches** (`net.update_check`, a toggle, on by default; registered by
  `Net/UpdateCheck.cs`): the patch notice, docs/port/patch-notice.md. Off: no request is made.

## HUD numbers (`port/mod/K2C.Mod/Hud/HudNumbers.cs`)

- Read each frame (LateUpdate) from each **local** monarch (`Player.hasLocalAuthority`, active):
  `Player.coins`/`gems` (the wallet), `Steed.Stamina` (0..1), `Steed.IsTired`,
  `Steed.WellFedTimer > 0`. Nothing is written.
- Stamina, as the game runs it (decompiled `Player` and `Steed`): galloping uses stamina only
  while the steed is not well fed; walking and standing restore it, standing faster; at 0 the
  steed gets its reserve and is tired for `tiredDuration` (no galloping). Eating fills stamina
  and starts the well-fed time. The percent is rounded down, so 100 means full.
- Drawn on a screen overlay canvas (sorting order -100) in the game's light grey (233, 233, 233,
  measured on its menu texts) with one shadow exactly one game pixel down and right, black,
  opaque, in whole screen pixels: the way the game's own pixel texts are shaded (an outline on
  all sides made the 2-pixel strokes of the font run together).
- **Font.** *Game* (default): the menu's font (`KingdomMenu` at the menu's size). It has no
  `%`, `$`, `&`, `{`, `}`, `~`, apostrophe, quotes or ellipsis; the `%` is drawn from a 5 x 5
  pixel pattern (`PercentGlyph` in `Hud/HudLayout.cs`: two 2 x 2 dots and a one-pixel slash,
  one blank column after it), as a point-filtered image beside the digits, the same height as
  they are and with the same shadow. *Clear*: Unity's built-in `LegacyRuntime.ttf`
  (`Resources.GetBuiltinResource`), or, if a build lacks it, a dynamic font from the system
  (Roboto, Noto Sans, Arial, DejaVu Sans, Liberation Sans, `Font.CreateDynamicFontFromOSFont`);
  `mod_hud` names the source (`clear_source`). A dynamic font is rasterised at font size x canvas
  scale, so it is sharp at the screen's resolution. No font file is part of the port.
- **Size.** The game's pixel size is screen height / interface render target height (rounded);
  the canvas scale is that times the **Number size** (Small 1, Medium 2, Large 3), each lowered
  to the cap where it would not fit: the largest whole number at which two lines take at most a
  twelfth of the player's view height (half the screen in top/bottom split screen). Always whole
  numbers, so the pixel font stays crisp. Large is the cap where three game pixels do not fit;
  Small stays one game pixel (or the cap). Medium moves below Large when a whole number lies
  strictly between Small and Large, so the three stay apart: 1920x1080 at the game pixel 2 gives
  2, 3, 4 (Medium was 4 like Large), 1440 pixels 3, 5, 6. Where no whole number lies between
  them, Medium is two game pixels or the cap as before and equals a neighbour: 720 pixels 2, 3, 3;
  800x600 or zoom 4x at 1080 all the cap; the Android emulator's 1200x540 render 1, 2, 2.
  `HudLayout.Scale`, unit tests in `tests/unit/ui`.
- **Place.** Next to the monarch's coin pouch (`CurrencyBag`'s sprites, projected through the
  interface camera to a screen rectangle), inside the player's own view: the whole screen, or in
  split screen the half that holds that pouch (`CameraMarshaller.camerasCurrentlySplit`, top and
  bottom halves when the split is horizontal), so a number never crosses the dividing line.
  Centred under the pouch when the pouch is in the upper half of the view, above it otherwise,
  one game pixel away; when centred does not fit in the view, the other side; when neither fits,
  level beside the pouch on the side with more room. The rule is `HudLayout.Place` (unit tests in
  `tests/unit/ui`); `HudNumbers.Layout(pouch, size, screen, gap, view)` and `mod_hud layout` call it.
- **Follows the pouch.** The game shows the pouch only when coins change hands and fades it in
  and out (`CurrencyBag`'s closed, front and back sprites); the numbers take the pouch's
  opacity (the most opaque of the three sprites) each frame and are hidden while it is gone.
- Hidden while a menu is on screen and outside play. The game's `Menu.IsMenuShown` stays true
  after PLAY LOCAL COOP (its co-op prompt raises the menu depth and never lowers it, a bug of the
  game's that the port leaves alone), so the numbers ask whether the menu is really drawn
  (`HudNumbers.MenuOnScreen`: the menu object active, or the map open). With both toggles off the
  canvas does not exist.
- In online co-op each side shows only its own monarch (the other monarch is not local there).

## Zoom (`port/mod/K2C.Mod/Hud/ZoomSetting.cs`)

The game draws every game pixel as `ScreenManager.Zoom` screen pixels. Valid values for a
screen are `MinZoom..MaxZoom`: `MinZoom = ceil(max(h / 7.5, w / 16) / 32)`,
`MaxZoom = floor(min(h / 6, w / 12) / 32)` (w, h: `Screen.width/height`, which on a phone is
the reduced render resolution). The game sets `Zoom = MinZoom` at start and at every screen size
change; its own options row (ZOOM `<` `>`) changes it only until then.

- **Game default** (option 0) leaves all of that alone.
- **n x** picks that scale; the options are the current screen's valid steps. It is applied on
  start, when chosen, and again whenever the game resets the scale (screen change, campaign
  switch). The monarch screen's temporary zoom-out is left alone (the game puts the scale back
  afterwards). A change made with the game's own ZOOM row while the Mod zoom is set is taken
  over into the setting.
- When the screen allows only one scale the entry hides itself. When a screen allows fewer
  steps than the stored index, the entry reads as Game default.
- Setting `Zoom` goes through the game's own setter: `RecomputeScreen` (camera orthographic
  size `h / 32 / 2 / zoom`, units shown, render textures) and `CameraMarshaller.OnZoomChanged`
  (shader zoom, camera height). The game itself also stores the value as `PreferredZoom` in its
  preferences, as it does for its own ZOOM row.

### Touch and phones

- Zoom does not change the render resolution: `RecomputeScreen` calls `Screen.SetResolution`
  on mobile only when the scaled width exceeds the display, which a zoom of 1 or more never
  does. So `TouchDiagnostics.NativeScale` (display pixels per game screen pixel) and every
  screen-space touch region (the menu corner, the move dead zones, UI buttons) stay as they
  are; only the world under them is drawn larger. The touch routine checks it on the emulator:
  same render size at both zoom steps and the corner tap still opens the menu.
- The half-resolution rendering on phones (`mobileRenderPercent`) is unchanged; the steps are
  computed from that reduced resolution.
- In-game taps that address the world use the zoom only under `TABLET_COOP_ENABLED`
  (`Game.TapStarted`), which this build does not set.

## Co-op

The game compares state hashes between host and client (docs/port/multiplayer.md). The options
touch only the overlay canvas and the local camera, so the hashes must match with an option on
at one side and off at the other. `tests/integration/test_qol.py` (`QolCoopHashes`) checks it on
two rig instances through a local relay: host with both numbers on and the top zoom, client
with everything off, the host's monarch galloping; then the other way round, the client's
monarch galloping. Every paired hash sample must match.

## Automation commands

Registered through `K2C.Mod.Automation.Extensions` (`port/mod/K2C.Mod/Settings/SettingsCommands.cs`).

| Command | Parameters | Reply |
|---|---|---|
| `mod_settings` | `action`: `list` (default), `get`, `set`, `reset`, `test_live`; `key`; `value` (string: `on`/`off`/`true`/`false`, a number, or an option's text) | `list`: `entries` [{`key`, `kind` (`toggle`, `live_toggle`, `choice`, `text`), `label`, `description`, `value`, `bool`, `stored`, `default`, `visible`, `value_text`, `options`; a text entry also `text`, `max_length`, `hint`}], `prefix`; otherwise one entry's fields. `value` is the live value for a live toggle; `set` answers with the value after the attempt (the old one when the owner refused); `set` on a text entry stores the value as text, cleaned as the page's field does |
| `mod_hud` | `action`: `state` (default), `show_pouch` (the local monarchs' pouches fade in as when paying, and out again 6 s later; answered a second later), or `layout` (`pouch` `"x,y,w,h"`, `text` `"w,h"`, `gap`, optional `view` `"x,y,w,h"`, screen pixels) | `state`: `coins_on`, `stamina_on`, `scale` (0: no canvas), `size`, `size_text`, `multiplier`, `pixel` (screen pixels per game pixel), `text_scale` (screen pixels per text pixel, after the cap), `font`, `font_text`, `font_name`, `clear_source`, `font_size`, `screen` [w, h], `menu_shown`, `menu_on_screen`, `split`, `menu_depth`, `players` [{`slot`, `shown` (the HUD text), `drawn`, `text_rect` and `pouch_rect` ([x, y, w, h], screen pixels, origin bottom left), `text_units` (the text's size in text pixels), `view_rect` (the player's view), `side` (`below`, `above`, `left`, `right`), `alpha`, `pieces` (each text and `%` image with its rectangle), `local`, `active`, `coins`, `gems`, `stamina`, `stamina_percent`, `tired`, `well_fed`, `bag_active`, `bag_state`}]. `layout`: `rect`, where the placement rule puts that text, and `screen` |
| `mod_zoom` | `action`: `get` (default) or `set`; `value` (`"3x"`, `"Game default"`, or an option index) | `setting`, `setting_text`, `target`, `steps`, `zoom`, `min`, `max`, `orthographic_size`, `units_wide`, `units_high`, `scaled_width`/`scaled_height`, `screen_width`/`screen_height`, `native_width`/`native_height`, `preferred_zoom`, `cameras` [{`name`, `orthographic_size`, `enabled`}]; `set` answers a few frames later, after the scale was applied |
| `mod_ui` | `action`: `state` (default), `open`, `press` (`key`, `value` `-1` for a choice's left arrow), `type` (`key`, `value`: the text typed into a text row's field, then the typing ended), `move` (`value` `up`, `down`, `left`, `right`: a pad's or the arrow keys' step from the selected control), `scroll` (`value` `up` or `down`: a tap on that scroll marker; fails while it is not shown), `tap` (`key`, `value` `control` (default), `left`, `label`, or `above`/`below` with no key: a finger's tap there, sent through the pointer events the game's buttons answer; fails for a row out of sight or a control that takes no taps), `back`, `close`, `dump`, `dump_options`, `fit`; `wait` (s) | `ready`, `open`, `opens`, `menu_shown`, `selected` (the page's row: the key of the row lit and described, `BACK` while BACK is selected, or empty), `focus` (what the game's event system has selected: a row's key, `BACK`, another object's name, or empty, as after a touch), `first` (the first shown row among the visible ones), `capacity` (rows shown at once), `more_above`, `more_below` (a marker is shown), `description`, `version` (the last line, `K2C Port GAME-PATCH`), `rows` [{`key`, `kind`, `label`, `value`, `visible`, `shown` (in the window), `toggle_on`}]. `fit`: `clean`, `problems` (the fit check's findings, words), `capacity`, `first`, `more_above`, `more_below`, `marker_above`, `marker_below`, `inside` (the panel inside its frame), `screen`, `description_rect`, `version_rect` (rectangles [x, y, w, h] in the panel's units, origin at its centre; null when absent), `description_gap` (units between the description's line and the build's line), `description_bottom_aligned`, `rows` [{`key`, `visible`, `shown`, `wired` (in the pad's path), `tappable` (in the phone's touch report), `rect`, `height`, `label_size`}], `game_row_height`, `game_label_size` (the game's TUTORIALS row the rows copy), `row_height`, `width` (the description line, canvas units) and `entries` [{`key`, `length`, `height` (what the description needs at that width), `unsafe` (letters the menu font lacks)}]. In `dump` every text line ends with `want=(w,h) fits=yes|no|clipped` and `missing="..."` when its font lacks letters of it, and a line `window first=... capacity=...` follows the version line |

`mod_netinfo` (the network overlay's state) is registered by `Hud/NetOverlay.cs`; its fields are in
[network-overlay.md](network-overlay.md), "Automation".

`mod_ui open` presses what a player presses (menu, OPTIONS, MOD); `press` goes through the row's
own control (the toggle, or the arrow's click), as a tap or a pad submit does; it selects the row
first, so a row out of sight is scrolled in as a pad reaches it (to test what a finger reaches,
`scroll` until the row is `shown`). `move` sends the move event to the selected control as the
input module does, so the game's `NavigationOverflow` and Unity's navigation pick the next one;
with nothing selected (after a touch) it selects BACK, as the game's menu does for the first
stick or d-pad input. `tap` sends what a finger sends (the pointer moving first, which clears
the selection once after the menu opened; enter, down, up, click, exit), so after it `focus` is
empty and `selected` the row the page lights, as on a phone.

`mod_settings test_live` is a test hook for live toggles. The first call registers `test.live`, a
live toggle backed by a static bool; the fields `refuse` (`"1"`: its `set` refuses every
change), `visible` (`"1"`/`"0"`), `outside` (`"1"`/`"0"`: the value changes as its owner would,
without `set`) and `refresh` (`"1"`: `ModSettings.Refresh`) are applied, and two frames later the
reply carries the entry's fields, `refuse`, `backing` and `ui` (the `mod_ui` state). It exists
only behind the automation channel: nothing registers `test.live` unless an automation client
asks, and the automation server runs only when its gate is set (`ModEnv`: the automation
environment variable on the rig, the system property on a device).

## Tests

- `tests/integration/test_qol.py`, `K2C_RUN_QOL=1 python -m unittest tests.integration.test_qol -v`:
  defaults off (Small, Game font); the page opened and used through its controls, the size entry
  hiding and showing as the numbers go off and on; every description no taller than its line
  (`mod_ui fit`); the fullest page (both numbers on, the test row: more rows than the panel
  holds) with a clean fit check, every row of the game's height and label size, in the pad's path;
  the pad walking down and up through every row with the selected row shown and the fit clean at
  each step; taps on the markers bringing every row into sight, and each row changed through its
  own control and put back; a marker tap on a freshly opened page keeping a row lit and
  described; a finger's tap on a label, then two d-pad steps of the stand-in pad (`K2C_PAD_TEST`):
  BACK with no row lit, then the first row, the state the page reports matching what it lights,
  `mod_ui move` doing the same and no setting changed; the rows out of sight left out of the
  touch report (`tappable` equal to `shown`); the description 6 units over the build's line and
  on its line's bottom; HUD text against the `player` command and the steed's stamina (standing and
  after galloping), drawn with the pouch shown; each number size: text height = text units x
  text scale, the scale the size's or capped to a twelfth of the view and no lower than needed,
  centred under or above the pouch or level beside it, never over it, inside the view; the Clear
  font found and drawing the same text; the placement rule for a pouch at the edges
  (`mod_hud layout`: level beside it when centred does not fit); the live
  toggle through `test_live` (a tap turns it on, a refused change leaves it off, an outside
  change shows at once with `Refresh` and within half a second without, visibility flips on the
  open page, `set` and `reset` go through `set()`, nothing in `prefs.json`); each zoom step
  against the cameras' orthographic size; numbers off again leaves no canvas; values and the
  zoom after a restart of the same data folder; the co-op hash check above (with the pause
  screen's name box drawn in the pixel font on both sides before the hashes are taken).
- `tests/unit/ui` (`Program.cs`, run by `tests/unit/test_ui_rules.py`): the page's arithmetic
  (`PageLayout`): the room at the page's measures (7 rows), every count of entries up to 24 inside
  the panel at eight screen shapes, the old unscrolled layout failing the fit check with ten, the
  window always showing the selection and never moving for a tap on a shown row, a pad walk and a
  marker walk reaching every row, the description of one, two and three lines keeping the same
  6-unit gap to the build's line inside the frame at both row sizes, and each kind of fault
  reported (a build's line on the description, a description hung from its line's top among
  them).
- `k2c/touch.py` `touch_mod_settings` (`K2C_TOUCH_MOD=1 K2C_DEVICE=emulator-5554 python -m
  unittest tests.integration.test_android_touch -v`, or call it): the page by taps on a device,
  each toggle on/off/on by tap with the size entry's visibility, the zoom arrow, the size
  arrows, BACK, then the numbers against the game, the three sizes at the smallest zoom step
  (rectangles checked, one screenshot each), two zoom steps with camera size, render size and a
  corner tap; screenshots in `work/reports/touch-mod-<serial>/`.

## Community mods (for ideas only)

Two PC mods for Kingdom Two Crowns cover the same ground; nothing was taken from either:

- **BagText** by DewMods (Nexus Mods, Kingdom Two Crowns mod 13, BepInEx): coin and gem totals
  next to the coin pouch. No source repository or licence found; not read.
- **StaminaBar** in abevol/KingdomMod (GitHub, BepInEx): a bar for the steed's stamina with
  the well-fed and tired times in colour. The repository has no licence file (all rights
  reserved by default), so its code was not opened; only its readme's description of the
  game's stamina states was read, and it agrees with the decompiled code. The `FED`/`TIRED`
  marks here follow the same states.
