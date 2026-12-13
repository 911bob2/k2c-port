<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Automation channel, protocol v1

The mod (`port/mod/K2C.Mod`) can expose a small control channel so tests can drive the game: the
desktop test rig (`k2c/rig.py`) and, later, the Android build through `adb forward`. The Python
client is `k2c/automation.py`.

## Gate: off unless asked for

The channel exists only when its gate is set. Without the gate the mod opens no socket and
starts no thread.

| Platform | Gate | Who can set it |
|---|---|---|
| Desktop | environment variable `K2C_AUTOMATION=<port>:<token>` (or the hashed form below) | whoever starts the process (the rig does) |
| Android | system property `debug.k2c.automation` = `<port>:sha256=<SHA-256 of the token, hex>` | only `adb shell setprop` (or root); read with bionic's `__system_property_get` |
| Browser | page config `K2C_AUTOMATION` = `<port>:sha256=<hex>`; the port is the runner's, which the game dials (see "In a browser") | whoever serves the page (a hosted page ignores query parameters, W6) |

On Android, forward the port with `adb forward tcp:<port> tcp:<port>` and connect to
`127.0.0.1:<port>` on the PC. `k2c.automation.gate_value(port, token)` gives the property value.

**Why a hash on Android.** Setting a `debug.*` property needs adb, but *reading* one does not:
every app on the device can read it, and every app can connect to a loopback port. So the
property never holds the token. It holds the token's SHA-256; the client sends the token and
the game compares hashes (`port/mod/K2C.Mod/Automation/Gate.cs`). An app that reads the property
learns nothing it can present. The plain `<port>:<token>` form is refused on Android. On the
desktop the value is an environment variable of the game process, so either form is taken.
Port 0 means "no listener"; the tools use it when they want only the saves screen's test
actions (`docs/port/saves.md`), which check the same property the same way.

**What a client gets before it has shown the token** (`Server.cs`): one line of at most 1 KiB
(nothing more is read from it until the game has accepted that line), 10 seconds to send it,
and a place among at most 4 clients waiting (a fifth pushes out the one waiting longest). At
most 16 clients are connected at once. A wrong token closes the connection, and whatever else
that client had sent is never run.

## Transport

- TCP, listening on `127.0.0.1:<port>` only (loopback).
- Newline-delimited JSON, UTF-8, one message per line (a line may be at most 64 KiB).
- The first line from the client must be `{"token":"<token>"}`. A wrong token gets
  `{"id":0,"ok":false,"error":"bad token"}` and the connection is closed. A correct token gets
  the `boot` event as the first line back.
- Requests: `{"id":N,"cmd":"name", ...parameters}`.
- Replies: `{"id":N,"ok":true, ...}` or `{"id":N,"ok":false,"error":"..."}`. Replies to slow
  commands (`new_game`, `skip_time`, `save`) arrive when the work is done, so replies may come
  out of request order; match them by `id`.
- Events: unsolicited lines with an `event` key, sent to every authenticated client.
- Several clients may be connected at once.

Socket I/O runs on background threads; every request is executed on Unity's main thread from the
bootstrap object's `Update`, one frame after it arrives at the latest.

### In a browser

A page cannot listen on a socket and runs one thread, so the browser build turns the channel
around (decision W5 in `docs/port/web-port.md`): the game dials the runner.

- Gate: the page's config value `K2C_AUTOMATION` (read through `ModEnv.Get`, as on the other
  platforms), hashed form only, `<port>:sha256=<hex>`, as on Android: every script on the page can
  read the config. The plain form is refused.
- The game opens a WebSocket to `ws://127.0.0.1:<port>/k2c-automation`. The host is always the
  loopback address; nothing in the config can point it elsewhere. A phone reaches the runner with
  `adb reverse tcp:<port> tcp:<port>`.
- One WebSocket text message is one protocol line without the newline, both ways. Everything
  above the transport is unchanged: the runner sends `{"token": ...}` first, then requests.
- The limits for a party without the token are the TCP server's: a first message of at most
  1 KiB, sent within 10 seconds of the connection opening, nothing after it taken until the game
  has accepted the token; later lines at most 64 KiB. A message waiting in the page while the game
  was busy (loading) still counts as sent in time.
- Dialling: at once, then about once a second while nobody answers (an attempt still connecting
  after 5 s counts as failed), for up to 30 seconds; then the game gives up and logs it. Each time
  an established connection ends, a new 30-second round starts, for as long as the page lives.
  One connection at a time.
- `quit` cannot end a page. The game replies, saves PlayerPrefs, asks the page to write the save
  folder to IndexedDB (waits up to 10 s for it), then closes the connection with code 1000 and
  stops dialling. The runner closes the browser when the connection has closed.
- `net_test_fps` sets `Application.targetFrameRate` instead of sleeping (a sleep would stop the
  page's only thread), and restores the previous value when set to 0.
- Code: `Automation/DialTransport.cs` (unit tested with a fake socket in `tests/unit/automation`),
  the page's WebSocket in `port/web-shell/lib/k2c_ws.jslib`, chosen in `Controller.TryCreate`. Runner side:
  `Client.accept(server, token)` on a `k2c.websocket.Server` listening on the port (no `path`, or
  `path="/k2c-automation"`).

### JSON on the game side

Messages are `[Serializable]` classes read and written with `UnityEngine.JsonUtility`
(`port/mod/K2C.Mod/Automation/Messages.cs`). It is the engine's native serializer: no reflection emit,
no dynamic code, the same behaviour under Mono and IL2CPP. Consequences for clients: every reply
carries all fields of its type (unused ones hold their defaults, e.g. `-1`), and unknown request
keys are ignored.

## Commands

| cmd | parameters | reply fields | notes |
|---|---|---|---|
| `ping` | | `protocol`, `frame` | |
| `state` | | `program_state`, `game_state`, `game_running`, `day`, `night`, `clock`, `land`, `biome`, `coins`, `time_scale`, `frame`, `realtime`, `platform`, `game_version`, `unity_version`, `mod_version`, `data_dir`, `errors_logged`, `exceptions_logged` | `day`/`land`/`biome`/`coins`/`clock` are `-1` when not applicable. `game_running` is true in the game's Intro and Playing states. |
| `new_game` | `tutorial` (bool, default false) | `biome`, `day`, `program_state`, `game_state` | Starts a campaign on a **fresh save** (empty data folder): picks the default biome (0) the way the game's own `Loader.singleBiome` switch does, closes the biome select if it is already showing, switches tutorials off (the intro otherwise waits for the monarch to ride off) unless `tutorial` is true, and marks the first-play DLC promotion menu as seen. Replies once the game is in `RunningGame`/`Playing`. If the game has already gone on into the campaign of an empty save (the save was new when the main scene began to load, and it is still day 1), that campaign is the one asked for and the command waits for it. Fails if a campaign already exists in the save or another game is loading/running. |
| `timescale` | `value` (0..100) | `time_scale` | Through `World.SetTimeScale` when a level is loaded, else `Time.timeScale`. The game itself resets the time scale when it loads levels. |
| `skip_time` | `hours` (0..720) | `hours`, `day`, `night`, `clock` | Requires the Playing state. Advances the director's clock by at most 0.5 in-game hours per frame, so dusk, night and day flips happen through the game's own per-frame logic. |
| `save` | | `path`, `written`, `size` | Requires the Playing state. Waits for a save the game already has under way (the game drops a request made meanwhile), calls `Game.TriggerSave`, and replies when that save has finished and the global save file has changed: its time, length or bytes (the time alone has whole seconds on some platforms, a browser among them). After 30 s without a change it replies with `written:false`; the game skips writing an unchanged save. |
| `quit` | | | Replies, then calls `Application.Quit` on the next frame. In a browser: replies, writes the saves to the page's storage, closes the connection (see "In a browser"). |

## Events

| event | fields | when |
|---|---|---|
| `boot` | `protocol`, `mod_version`, `game_version`, `unity_version`, `platform`, `data_dir`, `access`, `frame` | right after a correct token (the bootstrap ran long before; this tells the client what it is talking to). `game_version` is the version the game shows in its menu, as the build read it from the game copy (`K2C.GameVersion`), not Unity's `Application.version` |
| `state` | `program_state`, `game_state`, `frame` | whenever the ProgramDirector state or the Game state changes |
| `day` | `day`, `frame` | when the day number increases |
| `log_error` | `type` (`Error`, `Exception`, `Assert`), `message`, `stack` (≤ 2000 chars), `frame` | for the first 100 errors/exceptions the game logs (`Application.logMessageReceivedThreaded`); later ones are only counted in `state` |

## Example (desktop rig, trimmed)

```
> {"token":"…"}
< {"event":"boot","protocol":1,"mod_version":"0.1.0","game_version":"2.5.0","platform":"WindowsPlayer",…}
> {"id":2,"cmd":"new_game"}
< {"event":"state","program_state":"ShowingSplash","game_state":"None",…}
< {"event":"state","program_state":"RunningGame","game_state":"Playing",…}
< {"id":2,"ok":true,"biome":0,"day":1,"program_state":"RunningGame","game_state":"Playing"}
> {"id":4,"cmd":"skip_time","hours":30}
< {"event":"day","day":2,…}
< {"id":4,"ok":true,"hours":30.0,"day":2,"night":false,"clock":10.75}
> {"id":5,"cmd":"save"}
< {"id":5,"ok":true,"path":"…\\instances\\drive\\data\\Release\\global-v35","written":true,"size":44627}
> {"id":6,"cmd":"quit"}
< {"id":6,"ok":true}
```

## Multiplayer commands

The online co-op layer (`port/mod/K2C.Mod/Net`, docs/port/multiplayer.md) adds these commands
(`port/mod/K2C.Mod/Automation/NetCommands.cs`). Errors are the short identifiers of
docs/port/multiplayer.md ("Errors"), e.g. `room_not_found`, `room_full`, `net_mismatch`, `rate_limited`,
`unreachable`, `game_not_ready`, `join_failed`.

| cmd | parameters | reply fields | notes |
|---|---|---|---|
| `host` | `relay` (URL; default: the relay in effect, docs/port/multiplayer.md "Setup"), `wait` (s, default 60) | `code`, `display_code`, `relay`, `net`, `state` | Needs a running game; waits up to `wait` seconds for one. Replies once the room exists **and** the game hosts it. |
| `join` | `relay`, `code`, `wait` (s, default 120), `what` (`watch` to join as a watcher) | `code`, `relay`, `net`, `state`, `remote_name`, `program_state`, `game_state`, `role` (`Client` or `Watcher`) | Waits up to `wait` seconds until the game can start a join (playing, or the title screen), then joins and runs the game's own join flow. Replies once the game plays in the host's world (`state: Connected`), or with the error. If the game shows the joining player's appearance choice, automation confirms the preselected one after 1.5 s (as a button press would). A room whose player is there already gives `room_full` (the offer to watch is declined). With `what: watch` (docs/port/multiplayer.md, "Watching"): replies when the watcher watches (`Connected`), or at once with `state: Waiting` when the room has no player yet; poll `net_state` for `Connected`. |
| `leave` | | `state`, `last_error` | Ends the session through the game's own disconnect. |
| `net_state` | | `role`, `state`, `code`, `last_error`, `relay`, `net`, `peers`, `remote_name`, `online`, `is_host`, `is_client`, `caught_up`, `relay_rtt_ms`, `bytes_sent`/`_received`, `frames_sent`/`_received` (relay level), `messages_sent`/`_received`/`_dropped`, `packets_sent`/`_received` (game level), `heartbeat_age` (s since the router's last heartbeat answer, -1 if none), `heartbeat_rtt_ms`, `allows_android`, `allows_web` and `allowed_platforms` (the patched platform check: Android, the browser build, and every platform of the port it accepts, comma-separated), `hash_streaming`, `hash_interval`; watching: `watchers`, `watcher_phase` (`Waiting`, `Starting`, `Handshaken`, `Syncing`, `CatchingUp`, `Live`), `watcher_name`, `watcher_bytes_sent`, `watcher_messages_copied`, `watcher_max_queue` (bytes), `watcher_upstream_dropped` (host side), `messages_withheld`, `despawns_left_to_stream` (local despawns of synchronised objects left to the stream since watching began), `watch_offer` (watcher side); the monarchs as this game sees them: `p1_x`, `p2_x`, `p2_active`, `p2_local_authority`, `p2_sends_sync`, `camera_target`, `input_target` (object names) | Counters keep the values of the last session after it ended. `role` is `Host`, `Client` or `Watcher`; `peers` counts the playing client only. |
| `hash` | | `role`, `hash`, `day`, `night`, `clock`, `components`, `diagnostics` | This side's state hash now (unpaired). |
| `hash_stream` | `interval` (s; 0 stops) | `interval` | Host in a session with a caught-up client: every `interval` s sends a sample marker through the game stream and emits its own `hash` event; the client and a watcher emit their `hash` event when the marker arrives (they need no command). Outside a session: unpaired `local` samples. |
| `perturb` | `what`: `days` (default) or `archers` | `detail` | **Test hook.** Changes this side's game state so it no longer matches the other side (see docs/port/multiplayer.md). |
| `rulers_invulnerable` | `value` (1 on, default; 0 off) | `detail` | **Test hook.** Sets the monarchs' damage flag (as the game's debug panel does) so unattended long runs keep their crowns. Call it on the host; the game replicates it. |
| `net_test_fps` | `value`: frames per second, 0 = off | `detail` | **Test hook.** Holds this game to a low frame rate, to test joining a slow host (docs/port/multiplayer.md, "Slow games"). |
| `net_path` | `what`: `status` (default), `close`, `blackhole`, `restore`, `retry`, `close_on_burst`; `peer` (the host's peer number, 0 on a joiner; -1, the default, every peer); `dir` (`in`, `out`, `both`; for `blackhole`/`restore`); `value` (bytes, for `close_on_burst`) | `status`: `active`, `setting` (Connect directly), `shows_direct` (the panel's label), `links` {`host`, `announce`, `allow_direct`, `library`, `local_direct`, `stun`, `bind`, `offer_host` (false with `K2C_DIRECT_SRFLX_ONLY`), `peers` [{`peer`, `caps_sent`/`_received`, `peer_flags`, `numbering`, `peer_numbering`, `ended`, `end_reason`, `send_path` (`relay`/`direct`), `peer_on_direct`, `direct_state`, `direct_end_reason`, `phase`, `attempt`, `attempts_started`, `offers_taken`, `selected_pair`, `open_ms`, what this side's last description (offer or answer, of the latest attempt) offered: `candidates_offered`, `candidates_withheld`, `candidates_rewritten` (lines changed: `raddr`/`rport`, `c=`, `m=`, `o=`), `withheld_why` (`reason:count,...`, e.g. `shared:1,unique_local:1`; reasons in docs/port/multiplayer.md, "What a side offers"), `offered_candidates` (`address type,...`, for assertions; holds this machine's addresses, so a test should not log it), and over the session `descriptions_sent`, `candidates_offered_total`, `candidates_withheld_total`; `next_attempt_in_ms`, `blackhole_in`/`_out`, frame and byte counters per path (`relay_wire_bytes`, `direct_wire_bytes`, `direct_data_bytes`, `direct_data_received`, `relay_data_received`, `retransmitted_frames`, ...), `switches_to_direct`/`_relay`, `direct_deaths`, the largest buffers (`max_retained_bytes`, `max_reorder_bytes`, `max_output_bytes`, `max_relay_inflight_bytes`, `max_direct_inflight_bytes`), `rtt_ms`, `swallowed_in`/`_out`, `burst_closed_at_unacked`}]}; otherwise `done` | **Test hook** (`port/mod/K2C.Mod/Net/NetPathCommands.cs`), registered only with automation on (docs/port/multiplayer.md, "Direct path"). `close` closes the current direct path; `blackhole` makes it drop what arrives (`in`) or what is sent (`out`) silently, so the link has to find out by itself; `restore` stops that (a path the link gave up on stays dead); `retry` on the host starts an attempt now and resets its attempt count, on a joiner asks the host for one (RTC_END "retry please", heeded once per 30 s); `close_on_burst` closes the path once `value` bytes wait unacknowledged on it, once; with `peer` -1 also for peers that join later. |
| `net_ui` | `action`, `text`, `value`, `wait` (s, default 20) | see below | The in-game network panel (docs/port/multiplayer.md, "Playing"), driven through its own controls: the same handlers a player's clicks reach. Registered as an extension command (`port/mod/K2C.Mod/Net/Ui/NetUiCommand.cs`). |

`net_ui` actions:

| `action` | What it does |
|---|---|
| `state` (default) | Reports the panel. |
| `dump` | `state` plus `dump`: the menu's state, where the panel's routine waits, and the panel's objects with their components, texts, toggles and button listeners. |
| `open` | Opens the pause menu (the game's own request), closes the cloud-save login screen if it shows, presses the menu's multiplayer button; replies once the panel has faded in and its routine waits for input. |
| `close` | The menu's own hide; replies once the menu is closed. |
| `toggle_host` | Sets "allow joining" to `value` (1/0; default: flip) through the toggle, which fires its own listeners. Fails while the panel does not take input. Replies at once; poll `state` for the outcome. |
| `connect` | Puts `text` into the address field (unless it is read-only) and clicks the connect button. Replies at once. Refused while the button is greyed out (hosting, joining, in an online game), as a tap would be. |
| `dismiss` | Presses OK on the message box once it takes input; replies when it has closed. On the offer to watch, OK means "watch". |
| `cancel` | The same with the box's cancel button (the offer to watch: "do not watch"). |
| `confirm_skin` | During a join started from the panel: presses "select" on the preselected appearance when the game shows the choice (as `join` does), and replies once the session is `Connected` (or with the error). |

Reply fields: `ready` (panel set up), `menu_shown`, `panel_open`, `online_section`,
`join_allowed_visible`, `direct_visible`, `disconnect_visible`, `toggle_on`,
`toggle_interactable`, `field_text`, `field_read_only`, `field_hint`, `field_interactable`,
`connect_interactable`, `status` (the status line, whole), `status_shown` (as drawn: wrapped,
at most three lines), `message` (last message shown), `message_count`, `dialog_open`,
`dialog_text` and `dialog_wrap_width` (the open box's text as wrapped, and the width it was
wrapped to), `notice` and `notice_count` (the panel's last game notification, such as "PLAYER
LEFT"), `hit_areas` (each control's size and touch area in pixels, and the screen's dpi), `watch_offer` (the open box is the
offer to watch), `session_state`, `session_role`, `code`, `relay`
(in effect), `relay_source` (`environment`, `player`, `build`, `none`), `net` (compatibility tag),
`game_version`, `game_version_baked` (true when the version came from the build's
`K2C.GameVersion`), and `dump` (for `dump`). For player names ([player-names.md](player-names.md)):
`notices` (the last 12 notices), `local_name`, `status_line` (the status line as it would be now,
also before the panel was set up), `peers` (each connected peer: `peer`, `role`, `name`, `named`,
`net`, `patch`, `platform`, `has_info`; the last three from its INFO frame) and `user_box` (the
game's pause-screen name box: `exists`, `active`, `in_hierarchy`, `alpha`, `local`, `remote`
(the game's own texts), `screen_rect`, and for the pixel-font texts drawn over them `pixel` (both
exist), `shown_local`, `shown_remote`, `font`, `font_size`, `missing` (letters of the names that
font lacks) and `game_alpha` (the game's texts' alpha, 0 while the pixel texts stand in)).

| event | fields | when |
|---|---|---|
| `net_session` | `previous`, `state`, `role`, `code`, `error`, `frame` | every session state change (`Idle`, `Connecting`, `Hosting`, `Joining`, `Waiting` (a watcher waiting for the host's player), `Connected`, `Failed`) |
| `net_peer` | `peer`, `joined`, `name`, `frame` | the remote player was handed to the game / left |
| `hash` | `role` (`host`, `client`, `watcher`, `local`), `seq`, `day`, `night`, `host_time`, `hash`, `components`, `diagnostics`, `frame`, `realtime` | a sample (pair host and client or watcher samples by `seq`) |

## Mod page and overlay commands

The Mod page's commands (`mod_settings`, `mod_hud`, `mod_zoom`, `mod_ui`, among them `mod_ui type`
for a text row such as **Name**, `mod_ui move` for a pad's or the arrow keys' step, `mod_ui scroll`
for a tap on a scroll marker, `mod_ui tap` for a finger's tap on a row's control or label or a
marker, and `mod_ui fit` with the page's fit check; `selected` is the page's lit row, `focus`
what the game's event system has selected) are listed in
[mod-settings.md](mod-settings.md), "Automation commands". `mod_netinfo` (no parameters; registered by `port/mod/K2C.Mod/Hud/NetOverlay.cs`) reports
the network overlay: what it shows, where, and what it would show now; its fields are in
[network-overlay.md](network-overlay.md), "Automation". Reads only.

## Test commands

Registered through the extension registry by `port/mod/K2C.Mod/Testing/GameCommands.cs` when the channel is on.
The save and device tests use them.

| Command | Parameters | Reply fields | Notes |
|---|---|---|---|
| `continue_game` | | `program_state`, `game_state`, `day`, `night`, `clock`, `land`, `biome`, `coins` | Replies once the campaign in the save is being played. A campaign whose monarch was never picked (one started with `new_game`) stops at the monarch screen on the next start; the command confirms that screen with the monarch it proposes, the way the screen's own "select" input does. Fails when the save holds no campaign (the biome select shows) or after 240 s. |
| `input` | `move` (-1..1), `gallop`, `pay` (bools), `seconds` (0..600, default 1) | the values held, plus the `player` fields | Holds movement, gallop and pay for player one for `seconds`, through the game's own on-screen-controls input device (the Rewired custom controller its touch handlers write), so everything downstream is the game's normal input path. A new `input` replaces the previous one. |
| `player` | | `player` (bool), `x`, `coins`, `has_crown` | Player one's position and purse; `player:false` outside a game. |
| `challenges` | | `challenges` (list of `id`, `type`), `current` | The challenges this game version knows (the ids live in the game's data) and the one the save says is being played (0: none). |
| `audio_pools` | | `listener_paused`, `pools` (one per sound emitter prefab that has played: `name`, `max` simultaneous, `size`, `playing`, `held`, `played`, `retrigger`), `emitters`, `playing`, `held` | Reads only (`port/mod/K2C.Mod/Testing/AudioReport.cs`): the game's pools of sound emitters (`AudioPool`). A pool plays nothing more while all of its `max` emitters say they are playing; `held` counts one-shots still "playing" more than a second past the end of their clip. The browser sound test (`web`, `WebEffectSounds`) reads it beside the page's own count of effect plays. |
| `memory` | | `engine` (bytes: `allocated`, `reserved`, `unused_reserved`, `managed_heap`, `managed_used`, `graphics_driver`, `temp_allocator`; `system_memory_mb`, `graphics_memory_mb`), `textures` (`count`, `bytes`: what the engine's profiler counts, `pixel_bytes`: what the graphics driver holds, worked out from size, format and mip levels, `readable_count`, `readable_bytes`, `render_count`, `render_bytes`, `by_format`: `pixel_bytes` per graphics format, `largest`: the twelve largest by `pixel_bytes` with `name`, `bytes`, `pixel_bytes`, `width`, `height`, `mips`, `format`, `kind`, `readable`), and `audio_clips`, `meshes`, `sprites`, `animation_clips`, `materials`, `game_objects` (each `count`, `bytes`) | Reads only: the engine's own memory figures and the loaded objects by size, as the engine's profiler functions report them. Answered at any time. |
| `texts` | | `language` (`hintInsist0`, `hintInsist1`: the game's `Language.Get` for two of the ghost's hint ids), `meshes`: up to 80 active world-space texts (`TextMesh`: the ghost's hints, banners), each with `name` (its path in the scene), `text` (≤ 80 chars), `text_id` (its `LocalizedText` id), `alpha`, `font`, `font_size`, `character_size`, `renderer` (`enabled`/`disabled`/null), `visible` (the renderer is in a camera's view), `material`, `shader`, `shader_supported`, `main_texture`, `layer`, `sorting`, `position`, `bounds` | Reads only (`port/mod/K2C.Mod/Automation/TextReport.cs`). Tells a text that is empty or transparent from one that is there but not drawn: in the browser the ghost's hints were the latter (docs/port/shaders.md, "Fragment outputs in a browser"). Answered at any time. |

## Patch notice command

Registered by `port/mod/K2C.Mod/Net/UpdateCheck.cs` (docs/port/patch-notice.md).

| Command | Parameters | Reply fields | Notes |
|---|---|---|---|
| `update_check` | `action`: `state` (default) | `enabled` (the Mod page switch), `phase` (`Waiting`, `Asking`, `Done`), `result` (in words), `asked` (the addresses asked this run, in order), `answers`, `pending` (the notice waiting for the menu), `shown_patch`, `shown_text`, `told` (the version last told, kept), `answered_at` (Unix seconds of the last good answer, kept), `etag`, `at_menu`, `game_patch`, `protocol` (the `m` number this build says), `release_url`, `message_shown` (the panel's last message), `dialog_open` | Reads only. A test instance asks the release file only when `K2C_RELEASE_URL` is set; that variable also replaces the build's release address there (`ModEnv.ReleaseUrl`). `K2C_NET_VERSION` (1-9999) makes a test instance say another co-op protocol number (docs/port/multiplayer.md, "Versions"). |

## Direct-path library commands

Registered through the extension registry by `port/mod/K2C.Mod/Rtc/RtcCommands.cs` when the channel is on
(a player's build never has them). They drive one WebRTC data channel of the direct path's native
library (`port/native/rtc/`, `libk2c_rtc.so` / `k2c_rtc.dll`) without the game's networking, so a test on
the PC can prove that the library loads and works inside the game's own process
(`k2c/rtc.py`, `echo_with_game`; `tests/integration/test_rig_rtc.py`, the `device-rtc` suite). The
library is loaded by the first `rtc_open`; the connection is polled once per frame on the main thread.
Every reply carries the status fields listed under `rtc_status`; `sdp` is empty except where noted.

| Command | Parameters | Reply fields | Notes |
|---|---|---|---|
| `rtc_open` | `role`: `offer` or `answer`; `sdp` (the peer's offer, for `answer`); `bind` (local address, the only host candidate; empty: every interface); `stun` (`stun:host[:port]`, several separated by commas or newlines; empty: none); `port_min`, `port_max` (local UDP range; 0: any); `wait` (s, default 20, 1 to 120) | the status, with `sdp`: this side's complete description (no trickle) | Replaces a connection made earlier. `answer` takes the offer in `sdp` and replies with the answer; `offer` replies with an offer, to be completed with `rtc_answer`. Fails with `library not loaded: ...` when the library or one of its symbols is missing, with the ABI numbers when the library is not the one the mod expects, and with `no local description in time` after `wait`. |
| `rtc_answer` | `sdp`: the peer's answer | the status | Only after `rtc_open` with `role: offer`. |
| `rtc_echo` | `value` (1 on, default; 0 off) | the status | While on, every message that arrives is sent back in the same frame; messages that find the send buffer full wait in a backlog (`echo_backlog`) and go first on the next frame. |
| `rtc_status` | | `loaded`, `load_error`, `abi`, `handle`, `role`, `description`, `open`, `closed`, `closed_code`, `state` and `states` (the connection states seen, in order: 0 new, 1 connecting, 2 connected, 3 disconnected, 4 failed, 5 closed), `echo`, `bytes_in`/`_out`, `messages_in`/`_out`, `echo_backlog`, `events`, `low_events`, `buffered`, `errors` (at most 16), `selected_pair`, `create_ms`, `open_ms` (from the remote description to the channel open), `threads_before`, `threads`, `new_threads` (Linux: thread names that came with the library, `name xN`), `rss_kb`, `cpu_ms`, `frame`, `platform` | Only this command reads the process's threads, memory and CPU time (what the library costs); -1 where the platform does not tell (Unity's Mono player). |
| `rtc_close` | | the final status | Closes the channel, takes the events up to the close, and destroys the connection. A reply `rtc_open` still owed ends with `connection replaced or closed`. |

## Debug console commands

Registered by `port/mod/K2C.Mod/Cheats/CheatAutomation.cs` (docs/port/debug-console.md); the rig test
`tests/integration/test_cheats.py` uses them. Every reply carries the debug console's state listed in
docs/port/debug-console.md, "Automation".

| Command | Parameters | Reply fields | Notes |
|---|---|---|---|
| `cheats` | `value` (1/0, optional) | the state | With `value`, first turns the debug console's switch as the Mod page would; fails without world authority and a campaign (`can_set`). |
| `cheat` | `text`; `what`: `console` (default) or `direct`; `wait` (s, default 60) | the state plus `status` (`done`, `refused`, `failed`, `info`, or `pending` after `wait`) and `result` | `console`: opens the pause menu (the game's own request), presses DEBUG CONSOLE, types `text` into the field and presses RUN, as a player does. `direct`: the console's entry point without the menu. |
| `cheat_console` | `action`: `state` (default), `dump`, `open`, `menu`, `close`, `back`, `select`, `save_quit`; `wait` (s, default 30) | the state (`dump`: plus the console's objects with screen rectangles, the main page's column, the difficulty and version lines and the page's other controls, each control's gamepad links) | `open`: pause menu, then CHEATS. `menu`: only the pause menu, on its main page; replies a second after it shows. `close`: the console and the menu. `back`: only the console, as Escape or its CLOSE button; replies two frames later. `select`: puts the menu's selection on the DEBUG CONSOLE button. `save_quit`: the menu's own "save and quit"; replies at the title screen (the desktop build ends the program instead, so the connection closes). |
| `cheat_test_hit` | `value`: 1 or 2 (the monarch) | the state | **Test hook.** One blow through the game's damage call (`Damageable.ReceiveDamage`, source troll) on the side with world authority; fails elsewhere. |
| `cheat_test_end` | `what`: `lose`, `loss_reload`, `sail` (with `value`: the land, 0 to the campaign's last), `advance` | the state | **Test hook**, not a debug-console command. The game's own end of a reign or a land, to check what the debug console keeps across it: `lose` is `Game.Lose` (what the game calls when the last crown is taken), `loss_reload` is `Game.LossReload` (its loss in a Greed Queen fight, which reloads the last save), `sail` is `Game.SailAway` with no boat group and the land (as the game's debug panel sails: no boat, no map). `advance` gives the signal the game's tap gives on its loss, loss-reload and sailing screens. Only on the side with world authority; the first three while the game plays, `advance` on those screens. The game then loads the land as it always does; `continue_game` confirms the monarch screen a lost crown brings. |

Events: `cheat` (`status`, `text`, `who`, `command`, `marked`) on the side that ran a command,
`cheat_result` on a joiner when the host's answer arrives.

## Extending

Other parts of the mod can add commands without touching the controller
(`port/mod/K2C.Mod/Automation/Extensions.cs`):

```csharp
Extensions.Register("my_cmd", (line, reply) =>
{
    // line: the raw request, e.g. {"id":7,"cmd":"my_cmd","x":1}; parse what you need.
    reply("{\"answer\":42}", null);   // or reply(null, "error text"); may be called on a later frame
    return true;                      // false: decline, the client gets "unknown cmd"
});
Extensions.Emit("my_event", "{\"n\":1}");   // {"event":"my_event","n":1} to every client
```

Handlers run on the main thread from the controller's per-frame tick, only when automation is on.
Built-in commands take precedence. Only the first `reply` call counts; the reply's `fields` must be
a JSON object (its members are added after `id` and `ok`). `ext_ping` is a built-in example
(replies one frame later with `line_length` and `frame`, and emits an `ext_ping` event); the
multiplayer suite tests it.

## Python client

```python
from k2c import rig
instance = rig.launch(rig.existing_rig(), "demo", automation=True)
with instance.client() as game:      # connects, sends the token, waits for "boot"
    game.new_game()
    game.timescale(20)
    game.skip_time(30)
    game.save()
    game.quit()
```

`Client.connect(host, port, token, timeout=, alive=)` retries until the game listens;
`request(cmd, **params)` raises `AutomationError` on `ok:false`; `wait_event(name, predicate)`
waits for an event; `events` lists everything received.
