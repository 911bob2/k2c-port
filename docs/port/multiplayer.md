<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# Online co-op through the relay

The port plays the game's own two-player online co-op over the K2C Port relay (`services/relay/`, protocol in
`services/relay/PROTOCOL.md`) instead of Steam lobbies. The mod adds a network connection of its own that
the game's networking layer uses like any other transport; game logic, world sync, snapshots and
RPCs are entirely the game's. Code: `port/mod/K2C.Mod/Net/`.

## Setup

The relay address is looked up in this order (`Net/RelaySettings.cs`); the first one set wins:

| Order | Source | How |
|---|---|---|
| 1 | environment | desktop: variable `K2C_RELAY=ws://host:port/v1/ws`; Android: system property `debug.k2c.relay` (`adb shell setprop`). For testing; it also wins over the player's choice. |
| 2 | the player | typed into the network panel (below), stored with the game's preferences (key `K2C.RelayUrl`; PlayerPrefs on Android, the instance's `prefs.json` on the rig) |
| 3 | the build | `python -m k2c build --relay wss://…` (or `--target web`; the patchers bake in the address of their server step themselves) → `mod.build_patched(relay_url=…)` → MSBuild property `K2CRelayUrl` → assembly metadata `K2C.RelayUrl`; recorded as `relay_url` in the build report JSON. Without `--relay` nothing is baked in. |

A local relay for tests: `python -m k2c.relaydev` (builds `services/relay/cmd/relay` with Go into
`work/relay/`, runs it on a free port). A URL without a path gets `/v1/ws`; `http(s)://` becomes
`ws(s)://`. The relay address is the only thing the mod sends anywhere; nothing else (no
telemetry) is added.

## Playing

Both players start or load a game, open the pause menu and its multiplayer button (the network
panel). In a session in a DLC land both peers need a build that includes that DLC, made from the
same game and patch version: a matching network tag alone does not say which DLC a build has.

The mod switches the panel's online part on with the menu's own `SetupMultiplayerUI`
(direct-connect mode; local co-op stays as before) and uses its existing controls:

| Control | What it does |
|---|---|
| **Allow online joining** (toggle) | On: opens a room on the relay through the game's own hosting routine. The code (e.g. `K7M-P3Q`) appears in the address field (read-only while hosting), once; the status line under it points at it ("GIVE THE OTHER PLAYER THE CODE ABOVE / WAITING FOR THEM TO JOIN", then "CARLA IS PLAYING"); it stays there while the room is open. Off: closes the room (the game's own disconnect; with a client present the game asks first). When the other player leaves, the host gets the game's notification "PLAYER LEFT / CARLA LEFT YOUR GAME." and the room stays open. |
| **Address field + connect** | A join code: joins that room (case does not matter, the dash and surrounding spaces are optional; a code never has two characters that look alike, and `B`, `S`, `Z`, `G` typed for `8`, `5`, `2`, `6` are read as the digit). When that game has its second player already, the message box offers to watch instead (OK / cancel; see "Watching"). A server address (`ws://` or `wss://`, or a bare host name such as `relay.example.org`, which means `wss://`; a closed server's key goes in front of it: `KEY@relay.example.org`): stores it as the player's server and confirms with a message. Hint text: "ENTER CODE". While hosting, joining or in an online game CONNECT is greyed out (the game's own disabled look), and the field too except while it shows the host's code. |
| Status line (added by the mod under the field) | The server in use (its host name; never a key), "THIS SERVER NEEDS A KEY: TYPE KEY@HOST" after a closed server refused, the hint while hosting, the join in progress, who is playing or watched and how the game is connected, or the last message; at most three lines (see "Panel texts"). |

The field, CONNECT and the toggle take touches in a larger invisible area around
them (`Ui/TouchTargets.cs`, a transparent child image): at least 48 dp tall and wide where the
layout leaves room, without changing how they look.

How a typed code travels: the connect button's handler (`Menu.OnButtonDirectConnect`) is
prefixed (`NetHooks.DirectConnect`, `port/mod/plan.d/net.json`) and the game's own direct connect
(which would leave the world and try a UDP address) does not run. The mod first asks the relay
for the room (`Session.Join`); only when the relay accepted the join does it start the game's
own join flow (`Game.JoinRemoteGame`, the path the "join friend" invitation takes), which then
connects to the relay through the marker address as described below. So a wrong code, a full
room, a version mismatch or an unreachable relay are found out while the player is still in
their own game; each gives a message and nothing else changes.

Messages use the game's own message box (`Menu.ShowGenericDialog`, OK button) and stay as the
status line for 30 s:

| Situation | Message |
|---|---|
| no server known (hosting or joining) | No server is set. Type its address into the field, then press CONNECT. |
| server stored | Server saved: relay.example.org. (plus "This device uses … for now." when the environment forces another one) |
| wrong code / full room | There is no game with that code. Check the code with the host. / That game already has two players. (when it has a watcher as well, or the offer to watch could not be shown) |
| game with two players | That game has two players already. Watch it instead? You see the kingdom of the host but cannot play. (OK watches, cancel stays in the own game) |
| watcher sent home | The other player left, so there is nothing to watch any more. / The host sailed to another land. Join with the code again to keep watching. |
| version mismatch, the host is behind | The host has an older version of the port (patch 0.1.0). The host has to update with the K2C Port patcher. |
| version mismatch, the joiner is behind | Your version of the port is older than the one of the host (patch 0.2.0). Update with the K2C Port patcher. |
| version mismatch, other game version | The host plays game version 2.5.1, you play 2.5.0. Both need the same game version. |
| version mismatch, nothing told (an old relay or an old host) | That game runs another version of the port (yours: 2.5.0/p9/m1). |
| closed server, no key or a wrong one | This server needs a key. Type it in front of the address: KEY@relay.example.org. |
| the server refused the upgrade (HTTP 401/403) | The server relay.example.org refused the connection. |
| too many attempts | Too many attempts. Wait a minute, then try again. |
| server unreachable / busy | Could not reach the server relay.example.org. Check the connection and the server address. |
| not a code | XYZ is not a join code. A join code has 6 letters and digits, like K7M-P3Q. |
| connect while hosting | You are hosting: give the other player your code K7M-P3Q. To stop, switch ALLOW ONLINE JOINING off. (CONNECT is greyed out then; this answers automation and a pad that reaches it anyway) |
| host left / connection lost | The host left the game. / The connection was lost. (host: The connection to the server was lost. Hosting has stopped.) |
| anything else | Could not host the game (id). / Could not join the game (id). |

### Panel texts

Everything the panel writes is drawn in the game's menu font (`KingdomMenu`), in capitals in the
status line and the message box. The rules (`port/mod/K2C.Mod/Ui/TextFit.cs`, unit tests in
`tests/unit/ui`):

- **Words.** The toggle's words: "server" (never "relay", "relay server", `ws://`), "join
  code", "key", "patch", ALLOW ONLINE JOINING. No possessives:
  "PLAYING WITH CARLA", not "CARLA'S GAME".
- **Letters.** Only letters the menu font has: no apostrophe, quotes, `%`, `$`, `&`, `{`, `}`,
  `~` or the ellipsis character (`TextFit.MissingFromMenuFont`; Unity would draw them from a
  system font, in another size and style). Three dots are three full stops.
- **Names** (player names) are cleaned of line breaks and control letters
  and cut to 16 letters plus "..." (`TextFit.Name`), everywhere: status line, messages, the
  debug console's notices. A player who set no name (the Mod page's **Name**,
  [player-names.md](player-names.md); the test knob `K2C_PLAYER_NAME`, on Android
  `debug.k2c.player_name`, comes first) goes by the stand-in "Player" (`TextFit.DefaultPlayerName`, what the
  game's own user panel shows and the HELLO carries); the other side's panel and notices read
  that as no name and use their own words: "PLAYER 2 IS PLAYING", "PLAYING WITH THE HOST", "THE
  OTHER PLAYER LEFT YOUR GAME" (`TextFit.PeerName`), never "PLAYING WITH PLAYER".
- **The field.** Its text keeps 4 units from the frame on both sides, the caret too
  (`Fields.InsetText`). What is typed is shown in capitals, in the panel and in a phone's input
  bar alike, unless it is or starts to be a server address (`ws://`, `wss://`, `http://`,
  `https://`), which keeps its case (`TextFit.FieldCase`). Enter, or a phone keyboard's OK, does
  what CONNECT does when CONNECT can be pressed and something is typed. Escape (a phone's back
  or cancel key, a pad's cancel) leaves the field and keeps what was typed; the next one closes
  the panel. While a client plays or watches, the field shows that game's code as the host's
  does ("K7M-P3Q", greyed), and is emptied when the game ends.
- **No empty row.** The game's disclaimer row ("play over WiFi") keeps its height when the game
  hides its text (everywhere but phones): the row is hidden with its text, so the field is not
  pushed down by a gap.
- **Addresses** are shown as their host name only (no scheme, port, path or credentials), long
  ones cut to 30 letters keeping the end: "...games.example.org" (`TextFit.ShortAddress`).
- **Message box.** The game's box does not wrap; the mod wraps each message itself at word
  breaks to 60 % of the screen's canvas width, measured with the box's own font and size
  (`NetPanel.DialogText`), so it fits at 4:3, 16:9 and the phone's 20:9.
- **Status line.** Three lines at most: each line is wrapped to the line's width with the
  line's font (`NetPanel.FitLines`), and what does not fit is cut with "...". Hosting: "GIVE
  THE OTHER PLAYER THE CODE ABOVE / WAITING FOR THEM TO JOIN"; host with a player: "CARLA IS
  PLAYING[, 1 WATCHING] / DIRECT CONNECTION" (or "CONNECTED THROUGH THE SERVER"); client:
  "PLAYING WITH HOSTY / DIRECT CONNECTION[ / DEBUG CONSOLE ON]"; idle: "SERVER: RELAY.EXAMPLE.ORG
  / LINKED TO DORA / <last sync>" or "THIS DEVICE IS NOT LINKED"; no server: "NO SERVER SET:
  TYPE ITS ADDRESS, THEN PRESS CONNECT".
- `net_ui state` reports `status` (the full text), `status_shown` (as drawn), `dialog_text`
  (as drawn, wrapped), `dialog_wrap_width`, `connect_interactable`, `field_interactable`,
  `notice` and `notice_count` (the last notification), and `hit_areas` (each control's size and
  its touch area in pixels). In the UI dump every text line carries `want=(w,h) fits=...`.

Sessions can also be started from code (`K2C.Mod.Net.Session`, below) or by automation (`host`,
`join`, `leave`, and `net_ui`, which drives the panel's own controls; docs/port/automation.md).

Observation (not changed here): on the desktop rig, where cloud saves are enabled, the first
pause-menu opening of a session shows the cloud-save login screen on top of the menu
(`LoginScreens`); it has to be closed with "continue" before the multiplayer button can be used.

## C# API (`K2C.Mod.Net.Session`, main thread)

| Member | Meaning |
|---|---|
| `Host(relayUrl = null)` | Opens a room (`max_peers: 3`: host, player, watcher) and makes the running game host it. False with `LastError` if it cannot start. |
| `Join(relayUrl, code, intent = Play)` / `Join(code)` | Joins a room and runs the game's own join flow. The code is normalised (case, `-`, spaces, `0/O`, `1/I/L`). `JoinIntent.Play`: a room with its player gives `room_full`; `Watch`: join as a watcher; `PlayOrAsk` (the panel): raise `WatchOffered` and wait for `AcceptWatch()` or `Leave()`. |
| `AcceptWatch()`, `WatchOffered`, `WatchOfferPending` | The offer to watch (above). |
| `Leave()` | Ends the session through the game's own disconnect. Safe in any state. |
| `CanHost(out why)` / `CanJoin(out why)` | Whether a session could start now. |
| `State` | `Idle`, `Connecting` (socket/handshake), `Hosting` (room open, game hosts, no client yet), `Joining` (game join flow running), `Waiting` (a watcher in the room before its player), `Connected` (both sides play; a watcher watches), `Failed` (see `LastError`) |
| `Role`, `Code`, `DisplayCode`, `RemoteName`, `PeerCount`, `WatcherCount`, `WatcherPhase`, `IsWatching`, `RelayUrl`, `NetTag`, `Stats` | Session facts; `Role` is `Host`, `Client` (the player) or `Watcher`; `PeerCount` counts the player only; `Stats` has relay RTT, byte/frame/message/packet counters (and the messages a watcher withheld) and the game's heartbeat age/RTT. |
| `StateChanged(previous, current)`, `PeerChanged(peer, joined)` | Events (main thread). |
| `RequestSample()`, `SamplePoint` | State-hash sampling (below). |

### Errors

`LastError` (and automation errors) are short identifiers:

| Identifier | Cause |
|---|---|
| `room_not_found` | No room with that code (also for a malformed code, checked locally) |
| `room_full` | The room already has its two players (or its player and a watcher, or is locked) |
| `player_left`, `land_changed`, `watch_failed` | A watcher was sent home: the player left, the host changed land, or its join could not be served |
| `net_mismatch` | The other side runs a different game/protocol/mod network version (compatibility tag) |
| `app_mismatch`, `unsupported_proto`, `bad_request`, `protocol_error` | Relay protocol problems (wrong client) |
| `rate_limited` | Too many failed joins / connection attempts from this address (relay refusal or HTTP 429) |
| `server_full`, `server_busy` | The relay is at its room or connection limit (HTTP 503) |
| `unreachable`, `timeout`, `bad_url`, `forbidden` | The relay cannot be reached / did not answer / URL invalid / HTTP 403 |
| `host_left`, `idle_timeout`, `shutdown` | The room was closed (host gone, idle, relay shutting down) |
| `connection_lost`, `disconnected` | The socket dropped, or the game ended the session |
| `payload_too_large` | A frame above the relay limit (cannot happen with the splitter) |
| `game_not_ready`, `busy`, `already_online`, `networking_disabled` | Local: no running game / a session is active / the game is already online / no router |
| `host_failed`, `join_failed`, `join_timeout` | The game's host start or join flow did not complete (join gives up after 240 s) |

## Transport

### Relay link (`RelayClient`)

`System.Net.WebSockets.ClientWebSocket`, one socket per session, protocol v1 of
`services/relay/PROTOCOL.md`: the first text frame is `host` or `join` (app `k2c`, `net` tag below,
`max_peers: 3`), then control frames are text JSON and game data are binary frames
`[peer id][payload]`. A receive thread and a send thread do all socket I/O; they only fill and
drain queues, and the game is touched solely on the main thread (`Bootstrap.Update` →
`Session.Tick`, and the game's own poll). An application `ping` every 2 s measures relay RTT.
`Leave` sends a normal close; a stuck close is aborted after 5 s. Control JSON is written by hand
and parsed by a small parser (`RelayProtocol.ParseObject`, at most 4096 bytes and 16 levels of
nesting), no reflection.

IL2CPP: the code uses no `Reflection.Emit`, no expression compilation and no LINQ; the WebSocket
class is plain managed code in Unity's class libraries. See "Android readiness" below.

The socket is behind `IRelayTransport`: `ThreadedRelayTransport` (the two threads above, desktop
and Android) or `PolledRelayTransport` (the browser, next section). Parsing, the item queue, the
counters and the limits are `RelayClient`'s and the same for both.

### In a browser

A page has one thread and no `ClientWebSocket`. The browser build uses the page's own WebSocket
through `port/web-shell/lib/k2c_ws.jslib`, which queues every event (open, message, error, close) per socket;
nothing calls into C#. `Session.Tick` calls `RelayClient.PumpAll()` once per frame, which for each
client not yet finished (closing ones included, after the session has let go of them) takes the
queued events into the same item queue, sends what is queued, sends the application `ping` every
2 s of running frames (one ping after a stall, not a burst), and applies the deadlines with the
game's real time: 15 s to open, 5 s for the relay to answer a close. The page holds at most 32 MiB
of messages the game has not taken, the same bound as the item queue; past either the connection
ends with `protocol_error`. Code: `Net/PolledRelayTransport.cs` (unit tested with a fake socket in
`tests/unit/net`), `Web/Net/BrowserSocket.cs`, chosen in `Session.NewClient`.

Differences a player can see: a browser does not report why a connection failed, so a refused
`Origin` (403), a rate limit (429), a full relay (503), a wrong address, a TLS problem and a `ws://`
address from an `https://` page all end as `unreachable` (the game log names what to check). The
host accepts browser players (`WebGLPlayer` in `NetHooks.IsPortPlatform`), and a browser hosts
desktop and Android players; the compatibility tag is unchanged.

**Hosting the page and the relay.**

- The relay accepts a browser only when the page's origin is the relay's own host (host and port
  equal to the request's `Host`) or matches a pattern in `K2C_RELAY_ALLOWED_ORIGINS`
  (`services/relay/README.md`; the default is empty and stays so). A pattern is matched against the
  origin's host including a port that is not the scheme's default, or against `scheme://host[:port]`
  when it contains `://`; `*` matches within a name. Page at `https://play.example.org`, relay at
  `wss://relay.example.org/v1/ws`: set `K2C_RELAY_ALLOWED_ORIGINS=play.example.org`. A page served
  by a test at `http://127.0.0.1:8000` with a local relay on another port: `127.0.0.1:8000`, for
  example `relaydev.LocalRelay.start(env={"K2C_RELAY_ALLOWED_ORIGINS": "127.0.0.1:8000"})`.
  The game on the site's Play page runs in a sandboxed frame and sends `Origin: null`; a relay that
  serves the Play page accepts it (`docs/services/relay.md`, "Browser clients").
- A page served over `https://` can only open `wss://`; the browser refuses `ws://` from it.
  `ws://` works from an `http://` page (local tests).
- The relay address comes, in this order, from the page setting `K2C_RELAY` (as `debug.k2c.relay`
  on Android; taken from the address only on loopback, for tests), the address the player typed, or
  the build's default (`RelaySettings`). In the browser build the default is not compiled in:
  `python -m k2c build --target web --relay wss://…` (or a patcher) writes it into `k2c-build.json`
  as `K2C_RELAY_DEFAULT`, the page passes it on, and the compiled game is the same for every relay.

**A hidden tab.** Chrome runs no animation frames in a hidden tab, so the game runs no frames:
nothing is pumped, no game message is handled or sent, no heartbeat is answered. The WebSocket
stays open and the browser answers the relay's WebSocket pings (every 20 s, 15 s to answer) by
itself, so the relay keeps the room; messages that arrive wait in the page (up to 32 MiB). What
the other player sees, from the game's code (`UNetRouter`): from 3 s without a heartbeat answer
the router reports a round trip of 1000 ms; at 60 s without one its router disconnects ("Disconnecting,
heartbeat timeout") and the session ends with `disconnected`. During a join the catch-up wait
gives up after 60 s in which nothing but heartbeats came (`join_failed`). If the tab is shown
again sooner, the queued messages are handled and play continues. A tab hidden for longer loses
its partner either way: the hidden game's own router makes the same 60 s check on its first frame
back. The same holds with the roles swapped (a hidden browser client is dropped by its host after
60 s). Not verified: what Chrome on Android does to a page in the background (it may freeze or
discard it).

### Game connection (`RelayConnection : INetworkConnection`)

The game talks to a transport through its `INetworkConnection` interface (`Send(code, message)`,
`RegisterHandler(code, handler)`, `PollMessages()`, static connect/disconnect events). The mod
implements it with the same packet layout as the game's Steam transport, which is the tested
reference: a packet is a 16-bit message count followed by `[message code][message body]` per
message, written with the game's own `NetworkWriter`, read with its `NetworkReader`, and handlers
are looked up by code and invoked in order. Messages are serialised immediately at `Send` and
batched; the batch is flushed after each poll (and before a control marker), or earlier when it
reaches ~63 KiB.

Each relay payload starts with a kind byte:

| Kind | Payload | Use |
|---|---|---|
| `0x01` DATA | a whole game packet | packets up to 65535 bytes |
| `0x02` FRAG_FIRST | `u32` total length, first bytes | larger packets (world sync chunks are 512000 bytes) |
| `0x03` FRAG_MORE | next bytes | |
| `0x10` HELLO | `u8` version, player name (at most 64 bytes) | sent once per side when the game connection starts; sent again, at most once a second, when the player changes the name ([player-names.md](player-names.md)) |
| `0x11` SAMPLE | `u32` seq, `i32` day, `u8` night, `f32` host time, then (hosts of this version) `u32` pool ops of the playing client handled so far | state-hash sample marker (below); readers take the first 14 bytes and the count only when present |
| `0x12` ROLE | `u8` 1 play, 2 watch | joining side, right after the relay's `joined` |
| `0x13` ROLE_REPLY | `u8` 1 player, 2 watcher, 3 offer to watch, 4 full | host's answer ("Watching") |
| `0x14` WATCH | `u8` 1 start, 2 end; `u8` reason (1 player left, 2 land changed, 3 host stopped, 4 failed) | host to a watcher |
| `0x15` WATCHING | `u8` 1 playing | a watcher whose game reached play |
| `0x16` CHEATS | `u8` flags: 1 allowed, 2 infinite money, 4 invulnerable, 8 campaign marked | host to the player and each watcher: the debug console's policy, on attach and on every change ([debug-console.md](debug-console.md)) |
| `0x17` CHEAT | `u32` id, UTF-8 console line (at most 200 bytes) | player or watcher to the host, only after a CHEATS with "allowed" |
| `0x18` CHEAT_RESULT | `u32` id, `u8` status (0 refused, 1 done, 2 failed, 3 info), UTF-8 text (at most 1024 bytes) | host's answer to one CHEAT |
| `0x19` INFO | `u8` version 1, `u8` platform (1 Android, 2 browser, 3 desktop), ASCII patch version | host to a peer right after its HELLO; the joiner answers once with its own, only after the host's arrived. Shown by the network overlay ([network-overlay.md](network-overlay.md)) and in `net_ui` |

Fragments are reassembled in order (the relay keeps per-sender order). A single packet may be
up to 1 MiB (the game's largest is a 512000-byte world-sync chunk plus a batch of at most
~64 KiB). Framing errors and the other limits on what a peer may send are in "Hardening".

### Wiring into the game

- **Hosting.** `Session.Host` opens the room; when the relay answers `hosted`, the mod starts the
  game's own host routine (`UNetRouter.StartHosting`), the same one the Steam menu uses. That
  routine asks Steam for a lobby (`SteamPlatformManager.CreateLobby`); the existing Steam hook
  (`Hooks/SteamHooks.cs`) now hands that call to `NetHooks.CreateLobby`, which, during a relay
  session, completes hosting with the router's own `CommonCoreHost` (host flag, server start,
  routine trigger) instead of a lobby. The relay connection becomes the router's `connection`
  when the client has said HELLO and the game accepts joins (`NetworkBigBoss.joinAvailable`), and
  the game's `Server_OnConnect` event fires then. Before that, the connection is pumped without
  dispatch (messages are held).
- **Joining.** `Session.Join` registers a pending connection to the marker address `k2c-relay`
  with the game (`NetworkBigBoss.RegisterPendingConnection`) and starts the game's own join path:
  from a running game the same call the "join friend" invitation uses (`Game.JoinRemoteGame`),
  from the title screen the `JoiningGame` program state. When the game's join flow connects to
  the pending address, the prefix `NetHooks.ConnectToIP` (patch in `port/mod/plan.d/net.json`)
  recognises the marker and attaches the relay connection through the router's custom-transport
  entry point (`UNetRouter.ConnectToIPCustom`); `Client_OnConnect` is raised on the next poll, as
  the game's other transports do. Everything after that (handshake, biome, world sync, catch-up,
  appearance choice, ready) is the game's flow.
- **Network panel** (`Net/Ui/NetPanel.cs`). Set up once per menu from `Session.Tick`:
  `Menu.SetupMultiplayerUI(true, DirectConnect, …)` with the menu's own co-op flags (its hidden
  local co-op toggle is restored afterwards), the field's content type and hint, and the status
  line (a copy of the panel's disclaimer row with its scripts removed). Three prefixes in
  `port/mod/plan.d/net.json`: `Menu.OnButtonDirectConnect` (the connect button, handled by the mod),
  `Menu.OnToggleNetworkingAllowed` and `Menu.OnButtonDisconnect` (both noted, the original runs).
  Switching "allow joining" on runs the menu's networking routine, which calls
  `UNetRouter.StartHosting`; its `CreateLobby` call reaches `Session.CompleteGameHosting`, which
  opens a room for the game (`HostForGame`) and finishes the routine with `CommonCoreHost` once
  the relay answers, or fails it with the routine's own `SteamCreateLobbyFailed` (on the next
  frame: the routine sets up its failure wait after `CreateLobby` returns), after which the menu
  shows the toggle off. Switching it off runs the game's `CallDisconnect`; the session then ends
  without an error.
- **Platform allow-list.** The host checks the joining player's platform against a list
  (`NetworkBigBoss.AllowedMultiplayerPlatform`). The second patch in `port/mod/plan.d/net.json`
  allows Windows, macOS, Linux and Android players, so PC and phone can play together.
- **Ending.** `Leave` on the host calls the game's `NetworkBigBoss.Disconnect`; on a client the
  router's `Disconnect`. A remote client leaving raises the game's `Server_OnDisconnect` (the
  host keeps hosting and can take a new client, `Hosting` again); the room closing or the socket
  dropping on a client ends the router connection, which the game treats as a lost host: it
  reloads the player's own save and goes back to its title screen, from where the player
  continues their campaign or joins again. If the game ends the connection itself (join refused,
  heartbeat lost) or leaves its join flow, the session ends with `join_failed`/`disconnected`.
  After any end, `Host` and `Join` work again (joining from the title screen uses the game's
  `JoiningGame` program state directly).

### Compatibility tag

`net` = `<game version>/p<game network protocol version>/m<mod net version>`, e.g. `2.5.0/p9/m1`
(`RelayProtocol.NetTag`): the version of the game copy the build was made from, the game's
`NetworkBigBoss.NetworkProtocolVersion` (9) and `Session.ModNetVersion` (1, bump on any change
to the framing above that an older build cannot ignore). The watcher's additions keep `m1`: an
older build skips frame kinds it does not know (`0x12`-`0x18`) and reads only the first 14
bytes of SAMPLE; a host of this version treats a HELLO without ROLE as a request to play, and a
joining build of this version that gets no ROLE_REPLY within 10 s joins as the player (or fails
with `watch_failed` if it asked to watch). The cheat frames keep `m1` as well: an older
joiner ignores CHEATS and never sees the debug console on; a joiner of this version sends CHEAT only to
a host that sent CHEATS, so an older host (which would count an unknown frame from a watcher as a
framing error) never gets one. INFO keeps `m1` the same way: an older joiner ignores it, and a
joiner of this version answers only a host that sent one. A HELLO with a new name is read by an
older peer as the new name. The relay only pairs equal tags (`net_mismatch` otherwise). Platform is
deliberately not part of it: the game's own protocol is the same on all platforms, and PC and
Android builds of the same version must meet. DLC ownership is not part of the tag either, so a
session in a DLC land needs that DLC in the builds at both endpoints.

The game version is baked in at build time, not read from the running player: `k2c/rig.py` and
`k2c/build.py` pass `copy.macos_version()` as `build_patched(game_version=…)` → MSBuild property
`K2CGameVersion` → assembly metadata `K2C.GameVersion`, read by `ModEnv.GameVersion`.
`Application.version` is only the fallback for a mod built without it (on Android it is the
port's own version, so it would not match a PC). Accepted characters: `[0-9A-Za-z._+-]`, at most
32 (`k2c/mod.py` `net_properties`). Pinned by `tests/unit/test_mp_build.py` (properties, csproj
wiring, `--relay`), `tests/unit/net` ("compatibility tag": format, truncation) and the rig test
`test_multiplayer_ui.py::test_tag_comes_from_the_build` (`game_version_baked`, tag equals
`<game copy version>/p9/m1`).


### Versions: who has to update

The `m` number of the tag is the patch's co-op protocol: `Session.ModNetVersion` in the mod,
`PROTOCOL_VERSION` in `k2c/version.py` (`tests/unit/test_versions.py` keeps the two equal; the
build also records it as assembly metadata `K2C.ProtocolVersion`). The patch version itself
(`PATCH_VERSION`, `K2C.ModVersion`, e.g. `0.1.0`) is not part of the tag: two patches with the
same protocol play together.

Both first frames carry the patch version as the optional member `patch`
(`RelayProtocol.HostFrame`/`JoinFrame`, `Session.PatchTag`: printable ASCII without blanks,
quotes or backslashes, at most 32 characters, `unknown` when nothing is left). A relay of the
public release (`docs/services/relay-protocol-changes.md` 4) then says more when it refuses a
join for `net_mismatch`:

* the joiner's error carries `host_net` and `host_patch`; `RelayProtocol.WhoUpdates` compares
  the game version and game protocol first, then the `m` numbers, and `VersionTexts.Joiner`
  writes the line (table above). Values that are not clean tags count as absent (`GetTag`);
* the host gets `{"op":"join_refused","code":"net_mismatch","net":…,"patch":…}` and shows the
  game's notification popup: "JOIN REFUSED" / "THEIR PATCH IS OLDER THAN YOURS", "YOUR PATCH IS
  OLDER THAN THEIRS" or "THEY HAVE ANOTHER GAME VERSION" (`VersionTexts.Host`), at most once in
  ten seconds (the relay also sends at most one per 10 s per room). Display only: the room, the
  session and the game are untouched.

A peer without the new fields gets the old behaviour: a joiner through an older relay, or
refused by an older host's room, reads "That game runs another version of the port (yours: …)";
an older host never receives `join_refused` (the relay sends it only to hosts that sent `patch`)
and an older game ignores unknown ops anyway. The check does not depend on the patch notice's
switch.

A closed server's key travels the same way: the player writes `KEY@host`; `RelayClient`
connects to the address without its user part and sends the key as the handshake's `key`
member (`RelayProtocol.KeyOf`). No `Authorization` header is sent. Details:
`docs/port/relay-client-needs.md`.

Test override: in a test instance (automation on, not in a browser) `K2C_NET_VERSION` (1-9999)
replaces the `m` number the build says about itself (`ModEnv.NetVersionOverride`,
`Session.NetVersion`), in the tag and in HELLO; nothing else changes. Tests:
`tests/unit/net` ("versions, keys and the release file", and live against a local relay "a join
refused for its version tells both sides"), `tests/integration/test_multiplayer_versions.py`
(two rig instances saying 2 and 1, then 2 and 3, through the panel).

## Direct path

Two builds of this version that both have the native WebRTC library (`port/native/rtc`, built with
`python -m k2c rtc build`) move their game traffic onto a direct data channel when the network
allows it, and back onto the relay whenever that channel stalls or closes, at any moment, without
the game noticing. The design and its reasons are in `docs/research/direct-path.md` and
`docs/research/direct-path-links.md`; this section is what the code does. The browser build has
no direct path (no native library): there `DirectSetting.Available` is false, the Mod page has no
**Connect directly** entry, and every session plays over the relay without trying to load it.

### Links under the game's connection

Every frame between two peers goes through that peer's **link** (`Net/Links/PeerLink.cs`), kept
by `Net/Direct/NetLinks.cs` (`RelayConnection.Transport`): `RelayConnection` routes each binary
relay item to the sender's link and takes the frames the link delivers, in the peer's order,
whichever path they came on; `Session`, `RelayConnection` and `WatchFeed` send every per-peer
frame through `RelayConnection.SendTo`. A link is **plain** until both sides have announced the
link layer: frames go on the relay exactly as before, nothing is added. After the exchange each
side numbers its frames (`LDATA`), keeps them until acknowledged, and sends them on the relay or
the direct path; a frame lost with a dying path is sent again on the relay; duplicates are
dropped. `PacketBatch` cuts game packets into pieces of at most `LinkWire.MaxFrame` (65531)
bytes so a numbered piece still fits one relay payload; the reassembler takes pieces of any
size, so older peers read them as before.

- A control item from the relay (`peer_joined`, `peer_left`, ...) is handled after the links
  have handed over everything delivered before it; `peer_left` reads what the leaving peer's link
  still holds first. The host makes a link per `peer_joined`, the joiner one for peer 0 on
  `joined`.
- A link that ends by itself (its peer stopped acknowledging, its backlog overflowed, the peer
  broke the link rules, `LEND` from the peer) ends that peer's session as a protocol fault does:
  the host lets the peer go (`link:<reason>` in the log), a joiner ends with `connection_lost`
  (or `protocol_error` for a rule broken). A link closed by the session itself, or by the relay
  going away, needs nothing.
- `WatchFeed` sends a watcher's queued live traffic only while that watcher's link holds at most
  1 MiB unacknowledged.

### Signalling

Through the relay, as opaque binary frames, never held for the game:

| Kind | Payload | Use |
|---|---|---|
| `0x20` LINK_CAPS | `u8` version 1, `u8` flags (1 direct, 2 browser), `u16` largest message (0: 65536) | host to a peer it gave a place (player or watcher), right after ROLE_REPLY; the joiner answers with its own and both start numbering; sent again when a side's flags change |
| `0x28` RTC_OFFER | `u16` attempt, SDP (ASCII, at most 16 KiB) | host, one per attempt, all candidates gathered (no trickle) |
| `0x29` RTC_ANSWER | `u16` attempt, SDP | joiner |
| `0x2B` RTC_END | `u16` attempt, `u8` reason (1 failed, 2 not now, 3 limit, 4 retry please, 5 closed) | either side ends an attempt; "retry please" asks the host for a new one |
| `0x21`-`0x27` | link frames (`LDATA`, `ACK`, `PROBE`, `PROBE_REPLY`, `PATH`, `LEND`) | `docs/research/direct-path-links.md` |

`0x2A` and `0x2C`-`0x2F` are reserved and ignored. A side announces "direct" only when its
**Connect directly** switch is on ([mod-settings.md](mod-settings.md)) and the library loaded;
with either side not announcing it, the link is numbered but stays on the relay. A peer that
never sends LINK_CAPS (an older build, the browser build today) gets plain frames only: an older
build ignores the one LINK_CAPS it receives (unknown kinds are skipped), and the joiner sends its
own only in answer to the host's, so an older host never sees one.

What the receiving mod enforces (`Net/Direct/DirectWire.cs`, `SdpRules.cs`, `DirectPeer.cs`):
descriptions are ASCII, at most 16 KiB, with exactly one `m=application` section and a
`sha-256` fingerprint; at most 16 candidates, UDP only, port 1024 or above, no loopback (unless
the test knob below), multicast, broadcast or unspecified address, host names only `*.local`;
anything else in a candidate line drops that candidate. A joiner takes at most 10 offers per
session and none closer than 10 s to the previous one (else RTC_END "limit"); "retry please" is
sent at most once per 30 s. A malformed signalling frame counts as a framing error of that peer.

### What a side offers

The library lists the address of every network interface (loopback and link-local aside), a
VPN's too. Before a side sends its own offer or answer, `OwnCandidates.Filter`
(`Net/Direct/OwnCandidates.cs`) keeps only what the other player could use to reach it:

| Offered | Withheld (`withheld_why` in `net_path`) |
|---|---|
| server-reflexive candidates: the public address the STUN server saw | `shared`: 100.64.0.0/10 (carrier NAT and VPN overlays: nobody outside can reach it) |
| public IPv4 host candidates | `unique_local`: fc00::/7 (VPN overlays' IPv6, home-router ULAs) |
| private IPv4 host candidates (10/8, 172.16/12, 192.168/16), at most 4: two devices behind one router that does not hairpin need them | `link_local`: 169.254/16, fe80::/10, fec0::/10 |
| global IPv6 host candidates (2000::/3), at most 2 | `loopback`: 127/8, ::1, unless `K2C_DIRECT_LOOPBACK` |
| a browser's `*.local` mDNS names | `tunnel`: Teredo 2001::/32, 6to4 2002::/16 |
| | `special`: unspecified, multicast, reserved, broadcast, 192.0.0/24 (Android's 464XLAT interface), 198.18/15, IPv6 outside 2000::/3 |
| | `name` (a host name not `*.local`), `tcp`, `type_relay`, `type_prflx`, `malformed`; `host_off` (every host candidate with `K2C_DIRECT_SRFLX_ONLY`); `cap_private`, `cap_ipv6`, `cap_total` (past the caps, or past 16 in all, in the library's order of priority) |

Rewritten: a server-reflexive candidate's related address always reads `raddr 0.0.0.0 rport 0`
(libjuice already writes it so; Firefox wants the pair present, browsers blank it the same way);
the `c=` address and the `m=` port name the default candidate as libdatachannel picks it (the
highest-priority host candidate, IPv4 first) among the offered ones, else `IP4 0.0.0.0` and port
9; an `o=` address other than 127.0.0.1 or 0.0.0.0 becomes 127.0.0.1. No other line of the
library's descriptions carries an address. The receiving side's rules above still apply.

So the other player sees this device's public address (its STUN mapping, and a global IPv6
address when it has one) and its address in the home network, nothing else. Global IPv6 host
addresses: a system usually has a stable and one or more temporary (privacy) addresses per
prefix; libjuice lists them as the system does, and says in its source that it cannot tell them
apart, and neither can a description. The cap of 2 bounds how many go out, but a stable address
may be among them (open, docs/research/direct-path.md 9.1; this PC has no global IPv6, so no
real description with one has been seen).

### Attempts

The host starts an attempt when both sides announced "direct": at once for the first, then
after 30, 60, 120, 240 s and every 300 s after an attempt ended; after two attempts in a row that
never opened it waits 600 s; at most 10 attempts per peer and session. Gathering is cut at 5 s.
The link gives the opened channel 15 s to answer its probes before the attempt is dead. Each
attempt is its own `DirectPath` (`Net/Direct/DirectPath.cs`) over the native binding
(`RtcConnection`): it is never resumed, only replaced. The joiner answers offers; it starts none.

STUN: the relay announces its deployment's servers in `hosted`/`joined` (`ice.stun`,
`services/relay/PROTOCOL.md` 3.1, `K2C_RELAY_STUN`); with none, only host candidates are offered (two
devices on one network). No TURN: what cannot go direct stays on the relay.

Without the native library (`NativeRtcFactory.TryLoad` fails: not built, not shipped) the side
announces no "direct" and plays on the relay; the log says so once (`direct.nolib`).

The Android build takes the library when it is there and never fetches or builds it during packaging:
a build (`python -m k2c build`, or a patcher's parts) adds `libk2c_rtc.so` with its
licence notices. When the library has not been built
for the ABI yet, the build does that first (what `python -m k2c rtc build --target android-<abi>`
does: the pinned sources are fetched and verified, about a minute of compiling) and says what it
fetches, so one command gives the whole product on a fresh checkout. Where that is not possible
(no network, no CMake or Ninja) or the library fails its checks, the APK is built without it;
the build's report (`dist/<apk>.json`) has `rtc` (true/false) and `rtc_note` (why), and the build
prints the same line. `--with-rtc` makes a missing library an error, `--no-rtc` leaves it out
and fetches nothing.
The Android build maps the PC's folders to neutral names (`-ffile-prefix-map`, `K2C_PATH_MAPS` in
`port/native/rtc/CMakeLists.txt`, `k2c/buildpaths.py`): the library's log and assert strings say
`rtc-src/...`, not the builder's home folder.
The desktop rig (`python -m k2c rig build`) copies `k2c_rtc.dll` into the player's plug-in folder
when it is built and says which in its "rig ready" line.

### The switch, the panel, the log

- **Connect directly** (`net.direct`, on by default, `DirectSetting.DefaultOn`): off makes this
  side announce no "direct" at once, which ends any direct path; on announces it again and the
  host starts an attempt 2 s later at the earliest.
- The network panel's status line has a line "DIRECT CONNECTION" or "CONNECTED THROUGH THE
  SERVER" (until 2026-12 a `(DIRECT)` or `(RELAY)` tag): the path to the game's peer
  (a joiner's host, the host's player), held steady by `PathLabel` (a new path shows after it
  lasted 3 s, the label changes at most once per 10 s), so a flapping path reads as the relay.
- `Trace` lines start with `link:` or `direct:`.
- **Network info** (`net.overlay`, off by default) shows the path and the ping while playing, and
  in its Detailed form every peer, a one-minute graph and the traffic, never an address
  ([network-overlay.md](network-overlay.md)).

### Test knobs and automation

Read when a session starts; desktop environment variable / Android system property:

| Knob | Effect |
|---|---|
| `K2C_NET_LINKS=0` / `debug.k2c.net_links` | this side never announces the link layer: plain frames only, as a build without links |
| `K2C_STUN` / `debug.k2c.stun` | STUN list to use instead of the relay's; `none` for none |
| `K2C_DIRECT_LOOPBACK=1` / `debug.k2c.direct_loopback` | bind 127.0.0.1 and accept and offer loopback candidates (two instances on one machine, no network) |
| `K2C_DIRECT_SRFLX_ONLY=1` / `debug.k2c.direct_srflx_only` | offer no host candidate at all, only server-reflexive ones (`withheld_why` `host_off`); `c=`/`m=` then read `0.0.0.0`/9. For the NAT emulator: with `K2C_DIRECT_LOOPBACK=1` and `K2C_STUN=stun:127.0.0.1:<port>` the emulator, as STUN server, is the only address in the description |
| `K2C_DIRECT_BIND=<address>` / `debug.k2c.direct_bind` | bind this address instead (after `K2C_DIRECT_LOOPBACK`, whose acceptance of loopback candidates stays); for the NAT emulator, where each instance has its own private address (`127.10.<block>.<n>`, `python -m k2c natlab serve` prints it); not an address: ignored, logged once |

`net_path` ([automation.md](automation.md)) reads every link and path counter and closes,
swallows, restores or retries a direct path; it exists only with automation on.

### Tests

- `tests/unit/direct` (`tests/unit/test_direct.py`): signalling frames, SDP rules, what a side
  offers (a table of candidate lines kept, withheld and rewritten; a description shaped like the
  library's; the caps; the `net_path` counters), the path label, a host and a joiner over an
  in-memory relay (compatibility both ways, negotiation, forced switches with every frame
  delivered once and in order, the schedule, hostile frames, the switch), and, when the library
  is built, the same over it on loopback, a pair offering server-reflexive candidates only
  (against a small STUN responder on 127.0.0.1), and this machine's own description from every
  interface, filtered (it prints counts, never addresses).
- `tests/integration/test_multiplayer_direct.py` (suite `multiplayer`): `DirectSwitching` (host +
  client, a seeded schedule of closes, one-way and two-way swallows on either side and returns,
  state hashes compared; then a watcher joins while every direct path is closed under its
  world-sync burst, and the relay's fullest send queue is read from its metrics) and
  `DirectCompat` (one side with `K2C_NET_LINKS=0`, each side hosting once) and `DirectAddresses`
  (two instances on every interface, no loopback knob, no STUN, go direct and offer no withheld
  address, checked against this machine's own VPN addresses when it has any; two with
  `K2C_DIRECT_SRFLX_ONLY=1` go direct on server-reflexive candidates alone). First run (a PC
  with a VPN overlay): each side offered 4 and withheld 2 (`shared:1,unique_local:1`), open in 140 ms;
  server-reflexive only: 1 offered, 1 withheld (`host_off:1`), open in 108 ms.
- Suites `multiplayer-soak-direct` (host + client) and `multiplayer-soak3-direct` (+ watcher):
  the same schedule for `K2C_MP_MINUTES` minutes (15) at normal game speed; reports in
  `work/multiplayer/direct-*.json`.
- Suite `multiplayer-nat` (`tests/integration/test_multiplayer_nat.py`): host, client and watcher
  each behind its own NAT of the user-space emulator (`k2c/natlab.py`): symmetric pairs stay on the
  relay, port-restricted ones go direct, silent blackholes, loss and delay, a watcher joining under
  them; results in docs/research/direct-path-experiments.md 6.

First runs (December 2026, this PC, loopback): host + client 935 s, 29 fault cycles (every kind
at least 3 times), 467 hash pairs, 0 mismatches, 30 switches to direct and 29 back on each side,
1.32 MB of game data sent directly and 0.87 MB on the relay by the host, 112 KB resent after
deaths, no message dropped, no link ended, no exception; the relay came back within 4.3 s of a
fault and the direct path within 0.5 s of a retry. Host + client + watcher 905 s, 29 cycles over
both peers, 452 pairs with each of client and watcher, 0 mismatches, 3.66 MB direct. Largest
buffers: 75 KB retained (one world-sync piece), 0 in reordering, 12 KB in flight on the relay. In
`DirectSwitching` the watcher's world sync was cut off the direct path with 75 KB unacknowledged
and the relay's fullest send queue was one 64 KiB frame (limit 1 MiB).

`device-coop` (k2c/suites/devicecoop.py) also reports the direct path, and requires it when both
sides carry the library. First run: the x86_64 APK built by default (library included) on the
emulator joined a rig host through the local relay: 5.1 min, 60 hash pairs, 0 mismatches, the
device received 11478 frames directly and 4 on the relay. The selected pair was the PC's own
host candidate and a peer-reflexive one (the emulator's user-mode network rewrites its source),
so it proves loading and switching under IL2CPP, not NAT traversal. The pair was an IPv6 address
of a VPN interface of this PC: host candidates then included every interface's address, VPN ones
too. Since then a side withholds those ("What a side offers" above); the run has not been
repeated with it.

## State hash

`StateHash.Compute` builds a list of named integer components and an FNV-1a 64-bit digest over
`name=value` lines. Host and client must sample at the same point of the game stream, so the host
sends a SAMPLE marker after everything it has sent so far and samples itself; the client samples
when it processes the marker, i.e. after all messages before it were handled. Samples pair by
`seq` (automation event `hash`, docs/port/automation.md). A watcher gets the same markers at the same
points of its stream and samples like the client (role `watcher`).

**The playing client's own pool operations.** Some pool spawns and despawns start on the client
(a coin it pays or picks up, objects it owns): it applies them at once and sends them (game
messages 111/112), the host applies them when they arrive. A marker the host sends while such a
message is on its way therefore finds the client one coin ahead or behind. The host counts the
client's 111/112 its game has handled and puts the count into SAMPLE; the client keeps the pool of
each 111/112 it sent (`Net/PoolOpLedger.cs`, the pool is resolved when the message is sent) and,
at the marker, takes the ones the host had not handled out of its `pool.<prefab>#<id>` counts
(reported as `diag.inflight.<prefab>` when non-zero). Both sides then count the same cut of the
stream. Evidence: with the client moving and paying every 10 s (three-instance soak), runs
without this had 2 of 90 and 1 of 45 client pairs differing, each in `pool.Coin` by one (host
8/client 7, host 0/client 1); with it, 0 of 90, 0 of 45, and 0 of 450 in the 15-minute run, where
the adjustment applied at one marker (`diag.inflight.Coin`). A host of an older build sends no
count and the client does not adjust. In the two-player soak the client does not act, so
nothing is ever in flight there.

Hashed components:

| Component | Source |
|---|---|
| `days` | the director's day count; on the client plus one while a received midnight time update has not been applied yet (the client's clock is smoothed and flips a moment later than the stream says) |
| `land`, `biome` | campaign land index and biome |
| `archers`, `knights`, `javelins`, `fleet`, `castle` | the kingdom's counters |
| `set.workers`, `set.farmers`, `set.pikemen`, `set.walls`, `set.towers`, `set.knights`, `set.archers` | sizes of the kingdom's bookkeeping sets |
| `pool.<prefab>#<sync id>` | active objects of every pool the game synchronises (coins, villagers, greed, animals, tools, …) |

Excluded (still reported as diagnostics):

| Component | Why |
|---|---|
| `pool.Beggar#…`, `set.beggars` | The host's starting beggars are scene objects counted in the set and not in the pool; the client creates the same beggars from the pool and does not put them in the set (host 8/0, client 0/8 at every sample). |
| `pool.Ghost#…`, `pool.Grass#…` | Cosmetic objects each side spawns locally (previous-monarch ghost: host 1, client 2; grass tufts ~131 vs ~152). |
| `night` | Derived from the clock, which the host sends twice a second and the client smooths, so around dusk and dawn the sides can disagree briefly. (`days` covers the progress of time; the sample key carries the host's night flag.) |
| `diag.coins` | The local player's purse; each player has their own. |
| `diag.clock_minutes` | Time of day moves continuously; the client lags by its latency. |

How the split was found (desktop rig, host and client headless, local relay, every component
reported for every pair):

- 30 pairs at normal speed on day 1: all components agreed except the beggar, ghost and grass
  entries above, which differed at **every** sample with constant values (a structural
  difference, not timing).
- 120 pairs over 8 in-game days at time scale 8 (nights with greed waves): the same constant
  differences, plus `days` at 5 samples, each the first sample after midnight (host one day
  ahead). The client flips its day on its smoothed clock; the correction described for `days`
  removed it: the next run had 0 of 120 pairs differing, 37 distinct hashes.
- The 15-minute soak (450 pairs, 14 in-game days, up to 17 greed on the island at once):
  0 hashed components differed; the excluded ones differed at all 450 samples as before.
  Components that changed during the run and agreed throughout: `days`, `pool.Coin` (0–12),
  `pool.Troll` (greed, 0–16), `pool.TrollMask`, animals (`pool.Deer`, `pool.Critter`,
  `pool.Fish`). Nobody played, so villagers, soldiers and buildings stayed at their start
  values; those components are hashed but were not exercised by a change.
- `night` never differed in ~600 pairs; it is excluded on design grounds (above), not because a
  difference was seen.

The divergence hook (automation `perturb`, only with the automation gate) moves one side's day
counter (`days`) or received-archer count (`archers`); the following pairs differ in that
component.

## Limits

- Two players and one watcher (the room is created with `max_peers: 3`; a second player is
  offered to watch, a fourth peer gets `room_full` from the relay). Watching has its own limits
  ("Watching").
- The relay has no flow control: a receiver whose queue exceeds 1 MiB / 1024 frames is dropped.
  The game paces its big transfer (world sync, 512000-byte chunks with acknowledgements), so a
  chunk is ~8 relay frames, well inside the queue. Continuous play sends a few KiB per second.
- The network panel offers hosting and joining by code (see "Playing"); the title screen has no
  entry of its own (a player joins from a running game).
- The game resets its time scale when a client finishes catching up; automation's `timescale`
  must be applied after that.

## Observations about the game's netcode

- The Steam transport serialises a whole packet into a fixed 512000-byte buffer, and the world
  sync sends chunks of up to 512000 bytes plus headers, so a full-size chunk (an island whose
  compressed state exceeds ~512 KB) could not be written by that transport. The relay
  connection grows its buffer and splits packets, so it is not affected.
- The game's writer for byte arrays uses the requested length instead of the actual one when
  called with "whole array" (-1) on arrays of 65535 bytes or more; the game's own callers pass
  explicit lengths, so nothing hits it today.
- When the client finishes catching up, the host sets `Time.timeScale = 1` directly (not through
  the world's time-scale call), so a raised speed is silently reset on the host; after that the
  world's time scale is replicated to the client normally.
- In an early trial where host and client ran at different time scales the client logged
  "CRPC update for Dynamic obj … no object with that ID was registered" a few times (the call is
  dropped, harmless). It did not occur in the final runs.

## Hardening

What a relay or another peer can make a game do is bounded. The limits, all in
`port/mod/K2C.Mod/Net/`:

| What | Limit | Beyond it |
|---|---|---|
| Relay address without a scheme | taken as `wss://` (a typed `ws://` still works) | |
| Relay address in logs, messages, `net_ui` | user info (`user:pass@`) removed (`RelayClient.SafeUrl`) | |
| Text frame from the relay | 4096 bytes, JSON nested at most 16 deep | the link ends with `protocol_error` |
| Data received but not yet taken by the game (`RelayClient`) | 32 MiB | the link ends with `protocol_error` |
| One packet (`Framing.MaxPacket`) | 1 MiB; the reassembly buffer starts at 64 KiB and grows as pieces arrive, never to the announced size up front | framing error |
| Framing errors from one peer (`RelayConnection`) | 3 (each a warning) | the peer is ignored: a host refuses it (ROLE_REPLY full, or a watcher is sent home with "failed"); a client ends with `protocol_error` |
| Data held from a peer that has not said HELLO | 1 MiB | the peer is ignored and refused as above |
| A peer given the player's place but silent | `K2C_NET_PENDING_TIMEOUT` seconds (default 120, 5-600; a test knob) without HELLO | refused (ROLE_REPLY full); the place is free again |
| A watcher's ROLE asking to play | not answered; the watcher keeps its place and the player's place stays free | |
| A watcher's requests for static data (game messages 1028, 1056) | answered once per join; repeats counted and ignored | |
| A watcher's heartbeat requests (70) | one answer per packet | |
| Data queued for a watcher (`WatchFeed`) | 16 MiB | the watcher is sent home with "failed" |
| Player names in HELLO | 64 UTF-8 bytes; markup removed as whole tags, control characters, `<`, `>`, U+FFFD and Unicode format characters (direction overrides, zero-width) removed, then trimmed and cut to 16 visible letters (`PlayerNames.Clean`, [player-names.md](player-names.md)) | |
| The patch version in INFO | one to three numbers of at most 5 digits, an optional leading `v`, an optional suffix of up to 16 letters, digits or dashes (`Framing.PatchShape`) | anything else: the version is dropped, the frame is still read |
| CHEAT from a peer without a place (before ROLE, or between ROLE and HELLO) | not answered, not counted | |
| CHEAT longer than 200 bytes of text, shorter than its header, or CHEATS / CHEAT_RESULT sent to the host | each counts as a framing error of that peer (above) | refused or sent home after three |
| CHEAT commands taken from one peer (`CheatRunner.Admit`) | 5 per 2 s, counted before any answer (refusals and `help` included); one "slow down" answer per window | further ones dropped unanswered |
| CHEAT from a watcher | answered "Only the monarchs can use the debug console"; never run | |
| A CHEAT that throws on the host | caught; the peer gets "failed"; the campaign is marked if anything was applied | |
| CHEAT_RESULT text | 1024 UTF-8 bytes, cleaned like names (line breaks kept) | |

An ignored peer's data is dropped as it arrives. Whenever the host refuses a peer (broken
framing, too much held, silent past the timeout, a ROLE answered "full", a watcher sent home for
broken framing or an overfull queue) it also has the relay remove it from the room
(`{"op":"kick"}`, `services/relay/PROTOCOL.md` section 6.4), so the peer's place is free for the next
joiner at once and nothing more of it is forwarded. A relay from before the kick op ignores it;
then a refused peer that stays connected keeps its relay place until it leaves (with two held
that way the real player gets `room_full`). A build from before the kick that is removed sees
the relay's error `kicked` as a protocol error and goes home; an old host never sends it.

None of this changes the wire format: the network version stays `m1`. An older build never sends
a packet over 1 MiB (its batches flush before 64 KiB), never sends HELLO late, and ignores a
ROLE_REPLY "full" it does not expect, so old and new builds still play together.

The relay's own limits (rooms per address, IPv6 counted per /64, failed-join budgets, metrics off
by default, which proxy headers it trusts) are in `services/relay/README.md` and `services/relay/PROTOCOL.md`
section 8.

## Slow games

The game's join flow asks the host for the world (message 84) and then waits a fixed 60 real
seconds for the whole catch-up (`ProgramDirector`'s join flow, "Client timed out waiting for host's
catchup"). The host spreads that catch-up over frames: its world-sync chunks wait for
acknowledgements frame by frame, and `UNetRouter.SendCatchup` waits at least one frame after
each synchronised pool, each queued weather and music state. On a host drawing a few frames per
second (a phone, about 5 fps in game, in device tests) that runs past 60 s, and the client gave up
while data was still arriving.

In relay sessions that one wait is replaced (`CatchupWait`, through a `redirect_call` of the
game's `Wait.For.RealSeconds` in `port/mod/plan.d/net.json`; every other real-time wait passes through
unchanged): it ends only after 60 s in which nothing but heartbeats came from the host, or after
15 minutes in all, or at once when the session is gone. Time this game itself spends stalled
(more than 5 s between two checks, e.g. loading the received world) does not count. The
session's own join deadline (240 s) is likewise extended while the catch-up keeps coming. The
host's side is unchanged, so an older client joining a slow host of this version still gives up
at 60 s.

A second, unrelated fault showed up after such a session: the game's router checks every 0.1 s
that its last heartbeat answer is under 60 s old once it has a ready connection, and stopping a
hosted session does not clear that clock (only the client paths do). A game that had hosted a
player and joined another game more than a minute later was dropped by its own heartbeat check
in the frame it connected ("Disconnecting, heartbeat timeout", `join_failed` 40-100 ms after
"the game's connect step uses the relay connection"). `Session.ConnectForGame` now clears the
clock (to the router's own "no heartbeat yet") before handing the connection over.

Test aid: the automation command `net_test_fps` (`value`: frames per second, 0 = off) holds a game
to that frame rate by sleeping on the main thread (`FrameThrottle`).

## Verified, and how

All on the desktop test rig (Windows Mono player built from the macOS depot, `-batchmode
-nographics`, muted, isolated data folders) with a local relay built from `services/relay/`
(`k2c/relaydev.py`). `python -m k2c test multiplayer` runs:

- `tests/integration/test_multiplayer.py::MultiplayerSessions`: one host and two clients.
  Hosting gives a code and the game hosts (`is_host`, Android allowed by the patched list);
  an unused code gives `room_not_found` and the client keeps playing; joining reaches
  `NetworkClientPlaying` with names exchanged; a second client gets `room_full`; paired hashes
  match; after `perturb days` on the client the next pairs differ in `days`; the client leaves,
  the host goes back to `Hosting` and takes the other client; the host leaves, the client sees
  `host_left`, returns to its title screen and joins the host's new room from there; no
  exceptions anywhere.
- `MultiplayerSoak`: host and client play `K2C_MP_MINUTES` (default 15) wall-clock minutes at
  time scale 8 (`K2C_MP_TIMESCALE`), hashes every 2 s; asserts every pair matches, ≥ half the
  expected number of pairs, the hash and the day changed (equal at the end on both sides),
  nights were sampled and greed was present, no exceptions, heartbeat answered (< 10 s), no
  dropped messages. Report: `work/multiplayer/soak-*.json`. Last full run: 450 pairs,
  0 mismatches, 54 distinct hashes, days 1→15 on both, 15 nights, ≤ 17 greed at once,
  host sent 4.15 MB / 423 299 game messages, relay RTT mean 1.5 ms (max 26 ms), game heartbeat
  age ≤ 1.1 s. The heartbeat check is sensitive to the machine: one 3-minute run on a loaded
  machine (two Android emulators and builds running) saw both games stall together for
  7–24 s (the test's own 10 s polls arrived late as well) and failed it; the rerun had ≤ 1.1 s.
- `tests/integration/test_multiplayer_ui.py::MultiplayerPanel`: the network panel, host and
  client, every step through `net_ui` (the panel's own controls). The online part shows with the
  field hint; with no relay known, "allow joining" gives the no-relay message and the toggle
  goes back off; a relay address typed with surrounding spaces is stored (`relay_source:
  player`) and confirmed in the game's message box, which closes with OK and leaves the panel
  open; "allow joining" hosts, the code is in the (read-only) field and the status line and
  equals `net_state`'s code, the relay has one room; switching it off ends the session without
  a message and the relay has no room; the closed room's code typed on the client gives "There
  is no game with that code", and after closing the menu the client plays its own game; the
  new code typed in lower case with a dash joins (appearance confirmed), both sides connected,
  hash pairs match; after a restart of the client with its data folder kept, the relay address
  is still the player's; the tag is `2.5.0/p9/m1` from `K2C.GameVersion`
  (`game_version_baked`); no exceptions.
- `tests/integration/test_multiplayer_watch.py::WatchSessions` (host, player, watcher): the
  watcher joins first and waits (`Waiting`, host `watchers: 1`, phase `Waiting`); the player
  joins; the watcher reaches `NetworkClientPlaying` with player two shown but not its own (no
  local authority, no position sync), camera on `Player 1`, input to nobody; the host's game
  still has exactly one client (the player); ≥ 6 hash pairs of the player and of the watcher
  match the host; the player moves (automation `input`) and player two on the watcher is
  within 1 unit of the player's; the watcher's own `input` (move, gallop, pay) moves nothing on
  either side and the hashes still match; the watcher leaves, host and player stay connected,
  the watcher is back in its own game; it rejoins through the panel (relay typed, code typed,
  offer "WATCH" confirmed with OK, status "WATCHING HOSTY") with matching hashes; the
  player leaves and the watcher gets `player_left` and goes home, the host is `Hosting` alone;
  player then watcher join again and the host leaves: both go home; the watcher's save keeps its
  one campaign and seed, and is not written while watching or on the way home; no exceptions.
- `WatchSoak`: host, player and watcher for `K2C_MP_MINUTES` (default 15) at time scale 8, hashes
  every 2 s, the player moving and paying through `input` every 10 s. Report
  `work/multiplayer/soak3-*.json` (`clients: 2`, roles, `pairs_compared`/`mismatches` summed and
  per peer). Last full run: client 450 pairs / 0 mismatches, watcher 450 pairs / 0 mismatches,
  177 distinct hashes, days 1→31 on all three, 31 nights, ≤ 35 greed at once, ≤ 11 coins, 90
  player inputs, host sent 10.5 MB (5.47 MB of it to the watcher, largest watcher queue 4 KiB),
  heartbeat age ≤ 1.0 s, no dropped or upstream messages, 145 game messages withheld on the
  watcher, 32 despawns left to the stream, no exceptions, no double despawn in any log. The
  unchanged two-player `SOAK` in the same run: 450 pairs, 0 mismatches, days 1→15.
- `tests/integration/test_multiplayer_hostile.py::HostilePeers`: a host (pending timeout 10 s),
  a normal client, and a misbehaving peer (the network test program, `tests/unit/net`, mode
  `hostile`) speaking the relay protocol and the mod's frames directly: a watcher asking to
  play gets no answer and the player's place stays free; a watcher sending broken framing is
  sent home after three errors; a player-to-be flooding 1 MiB before its HELLO is refused; a
  name with tags, a line break, a direction override and 3000 more bytes arrives cut to
  64 bytes and cleaned; a player-to-be that never says HELLO holds the place (the real client
  gets `room_full`) until the timeout, after which it is refused; a refused player-to-be and a
  watcher sent home for broken framing that both stay connected are removed by the relay
  (`kicked`), so the real client then joins (without the kick the room would be full) and plays;
  no exceptions.
- `tests/integration/test_multiplayer_slowhost.py::SlowHost`: a host held to 1 frame per second
  (`net_test_fps`; a fresh rig campaign's catch-up is short, so lower than the phone's ~5 fps to
  outlast 60 s) and a client: the client's join takes over 60 s and succeeds (before the change:
  `join_failed` after 62.5 s, "Client timed out waiting for host's catchup"); a second join is
  left during the catch-up and the host keeps hosting; the host then stops and, over a minute
  after its client went, joins a game the client hosts (before the change: dropped at once by
  the heartbeat check); no exceptions.
- `tests/integration/test_multiplayer_relay.py`: the relay client alone against the local relay
  (packets 0 B–1 MiB both ways through the splitter, each large pair awaited before the next
  as the relay has no flow control, order, RTT, `room_full`, `room_not_found`,
  `net_mismatch`, `peer_left`, rejoin, `host_left`, `unreachable`, the host removing a member
  with `kick` and the next joiner taking the place).

`python -m k2c test unit` covers the pure parts (`tests/unit/test_net_framing.py`: join codes,
error mapping, control JSON, framing, split/reassembly boundaries and violations, URL forms;
the hardening cases: bounded JSON, bounded and growing reassembly, cleaned names, no credentials
in logged addresses, a fake relay sending an oversized text frame, bounded received data;
`test_mp_pairing.py`; `test_mp_build.py`: the relay and game-version build properties and
`build --relay`; the automation client's multiplayer commands in `test_automation.py`).

## Not verified

- Android/IL2CPP: the code is written for it and reviewed (below) but has not been run on a
  device or emulator yet: neither a relay session nor the panel with the soft keyboard
  and touch.
- Steam players and relay players together (different transports; not possible by design).
- `wss://` through a real TLS relay (tests use a local `ws://` relay).
- Saving and loading a co-op campaign, land travel by boat, and the crown being lost in a
  session were not exercised (the soak makes the idle monarchs invulnerable with the
  `rulers_invulnerable` test hook; nobody builds defences, so attacks would otherwise end the
  campaign within a few days).

## Android readiness (review, no device)

Read-only review of `port/mod/K2C.Mod/Net/**` and `ModEnv.cs` against the Android build
(`k2c/il2cpp.py`: class libraries `unityaot-linux`, UnityLinker `--rule-set=Conservative`, game
assemblies kept whole, the mod a root assembly). Unity's own class libraries were inspected in the
editor install (6000.3.8f1), and an existing linked build of the mod was checked.

| Topic | Finding |
|---|---|
| `Reflection.Emit`, `DynamicMethod`, expression compilation, `MakeGeneric*`, `Activator` | none in the mod |
| Generics under AOT | only closed instantiations visible at compile time (`BlockingCollection<Outgoing>`, `ConcurrentQueue<Item>`, `Task<WebSocketReceiveResult>`, `List`/`Dictionary` of reference types); nothing is instantiated by reflection |
| `ClientWebSocket` in `unityaot-linux` | the managed implementation (`WebSocketHandle` → `Socket` + `NetworkStream`, `SslStream` for `wss`, `ManagedWebSocket`); `CheckPlatformSupport` is empty; no `WebRequest` prefix lookup on this path (and `WebRequest.PopulatePrefixList` creates its creators directly, without configuration files) |
| TLS (`wss://`) | `SslStream` gets its provider from `MonoTlsProviderFactory`, whose default creates `Mono.Unity.UnityTlsProvider` directly (no type lookup by name) and needs the player's native unitytls (present in Android players); certificates are checked against the system store by unitytls. Untested here. |
| Stripping | in the linked build, `ClientWebSocket`, `ClientWebSocketOptions`, `WebSocketHandle`, `ManagedWebSocket`, `MonoTlsProviderFactory` and `UnityTlsProvider` are all present in the linked `System.dll`, and the mod's assembly metadata (`K2C.RelayUrl`, `K2C.ModVersion`, `K2C.OwnedDlc`) survived in `K2C.Mod.dll` (so `K2C.GameVersion`, added the same way, will too). **No `link.xml` entry is needed.** Should a later Unity version strip any of it, the entry would be `<linker><assembly fullname="System"><namespace fullname="System.Net.WebSockets" preserve="all"/><type fullname="Mono.Unity.UnityTlsProvider" preserve="all"/></assembly></linker>`, passed through `il2cpp.build(link_xml=[…])`. |
| Threads | two `System.Threading.Thread`s per session (receive, send) plus a 5 s close watchdog; they touch only queues and `Interlocked` counters and log through `Debug.LogWarning` (thread-safe). All game, UI and preference access is on the main thread (`Session.Tick`, the menu's handlers). |
| JSON | relay control frames: hand-written writer and parser. `JsonUtility` only in automation (`net_ui`), on `[Serializable]` classes of the root assembly with public fields. |
| `DllImport("libc", "__system_property_get")` | used for `debug.k2c.relay` (unchanged from before); `libc` resolves to Bionic's `libc.so` |
| Network permission, cleartext | the APK's manifest (`port/android-shell/AndroidManifest.xml`) has `INTERNET`. Android's cleartext-traffic policy applies to the Java HTTP stacks, not to native sockets, so `ws://` (unencrypted) works as well; `wss://` is recommended for a public relay. |
| Preferences | the player's relay goes to `PlayerPrefs` (via `Isolation.Prefs_*`), main thread only |
| Text entry | the field is a UGUI `InputField` (`contentType` Standard, `keyboardType` URL, single line), so the soft keyboard opens on touch; touch input in menus belongs to the touch work (`port/mod/K2C.Mod/Android/**`) |

Nothing needed a blind fix.

## Watching: a third participant

A second remote peer can join a hosted room with the same code and **watch**: it is in the
host's world (kingdom, both monarchs, day and night, coins, greed), cannot act on it, and its
state hash is compared with the host's at the same markers as the playing client's. The game
itself has exactly one remote party, so the watcher is built around it by the mod; the game on
the host never learns that a watcher exists.

### Feasibility (what the game allows)

The game's network layer has one connection and one client: `UNetRouter.connection`, and
`Server_HandleOnConnect` (`UNetRouter.cs:219-248`) rejects a second client with
`RejectClient(1)`. A second *game* client is therefore out of reach without rewriting the
router. A watcher that the host game never sees is feasible, with these constraints found in
the code (the game's code, macOS build):

| Fact | Where | Consequence |
|---|---|---|
| The host streams state only while its client has caught up: CRPCs (`CRPCHeader.CallMethodRemotely`), pool spawns/despawns, pool registration, position sync all check `HasClientCaughtUp` | `CRPCHeader.cs:148-161`, `NetworkPostbox.cs:865-887`, `Pool.cs:397`, `PositionSync.cs:192` | **There is no stream to watch without a playing client.** A watcher can wait in the room, but watching starts when a player has caught up. |
| Faking a caught-up client is not neutral: it activates player two in the host's world | `NetworkBigBoss.cs:550-580` (`Server_OnClientConnected`/`CaughtUp`: P2 shown, `P2StateChanged`), `UNetRouter.cs:992` (`CatchupPlayers` moves P2 next to P1) | Not done; this is why a watcher cannot watch a host playing alone. |
| The world sync freezes the host (`Time.timeScale = 0`) until the client's catch-up ends, and its acknowledgement state is one flag | `UNetRouter.cs:538-571`, `UNetRouter.cs:918-990` | The game's sync cannot be rerun for a watcher while the client plays; the mod answers the watcher's join requests itself. |
| The island state for a sync comes from `IslandSaveData.TrySaveToStream` (live objects with their network ids, gzip JSON); every catch-up sender (`SendPoolCatchup`, `SendEmblemData`, dates, red moon, rank, blender, quests, queued weather and music, `CatchupTech`, `CatchupMerchant`, region info) only reads state and calls `connection.Send` | `IslandSaveData.cs:682-720`, `UNetRouter.cs:918-1110`, `Director.cs:516-528,852-878`, `Kingdom.cs:2981-2995`, `QuestManager.cs:311` | The mod can take a complete snapshot in one frame by calling these with the connection's output redirected to the watcher. |
| On a client, `RecvSpawnP2` (static RPC 1003) gives the local player control of P2 (camera, input, local sync, authority), and the client's run start does the same again (`SendInputTo(P2)`, camera on P2, `Time.timeScale = 1`) | `Kingdom.cs:3287-3308`, `Game.cs:1935-1946` | On the watcher both are overridden by the mod: P2 stays remote, input goes nowhere, the camera follows P1. |
| Clients create the objects they own with ids ≥ 15000 and announce them (pool spawn 111, position sync as dynamic CRPC 100); the host never echoes them | `NetworkPostbox.cs:531-546` (`RefreshStorage`), `NetworkBigBoss.cs:597-607` | The host's mod forwards the playing client's own traffic to the watcher, in the order the host processed it. The watcher owns nothing, so the two id spaces it sees (host < 15000, player ≥ 16000) never collide. |

**Verdict: feasible as a watcher of a two-player session**, not as a watcher of a host playing
alone, and not as a second game client.

### Design

**Roles.** `Session.Role` is `Host`, `Client` (the playing client) or `Watcher`. Rooms are
created with `max_peers: 3` (host, player, watcher). After the relay's `joined`, the joining
side sends a ROLE frame (play or watch); the host answers with ROLE_REPLY:

| Host's situation | Asked to play | Asked to watch |
|---|---|---|
| no player | accepted as the player (the game's join flow starts, as before) | accepted as a waiting watcher |
| a player (joining or playing), no watcher | offer: "the room has its players, you can watch" | accepted as a watcher |
| player and watcher | the relay refuses the fourth peer (`room_full`) | same |

A joining player who gets the offer fails with `room_full` (automation `join` without
`watch`, so the existing two-player behaviour stays) or, in the network panel, is asked to
confirm watching and then sends ROLE again with "watch".

**Host side** (`Net/WatchFeed.cs`, called from `RelayConnection` and `Session`):

1. A watcher waits until the player has caught up (`Session.State == Connected`); then the
   host sends WATCH start and the watcher starts the game's own join flow as a client.
2. Its game messages never reach the host game. The mod parses them with the game's message
   classes and answers: handshake 40 → 41, the players' appearance (43, the router's own
   `SendPlayerData` redirected), world info 50; world-sync request 84 → **snapshot**; chunk
   acknowledgement 86 → next chunk; catch-up request 42 → the catch-up package and 45; ready 46
   → the post-catch-up package, then the live stream; heartbeat 30 → 31; static RPC requests
   1028 (director "playing" flag) and 1056 (map sync) → the host's own handler with its reply
   redirected to the watcher; everything else is dropped and counted.
3. The snapshot is taken in one frame: island bytes (`TrySaveToStream`, chunked as
   `WorldSyncMessage`s of 512000 bytes like the game), the catch-up package (pool catch-up per
   pool, emblem, dates, red moon and darkness, challenge rank, blender state, quests, queued
   weather and music, "no appearance choice", P2's spawn at P2's real position) and the
   post-catch-up package (emblem, stone/iron tech, merchant, region info, time scale). From that
   frame on, the live stream is queued for the watcher; it is released after its ready (46), at
   most 128 KiB per frame (the relay drops a receiver whose queue exceeds 1 MiB).
4. The live stream is every message the host game sends to its client, copied as serialized at
   `Send`, except the client's own join and catch-up traffic (22, 30, 31, 41, 45, 50, 60, 80-83,
   85, 110), plus the playing client's own messages (70, 90, 100, 111, 112) as the host
   dispatched them, plus the SAMPLE markers. So the watcher processes the same messages in the
   same order as the host's state evolved after the snapshot.
5. Endings: the player leaves, or the host changes land (51) → WATCH end to the watcher
   (`player_left` / `land_changed`); the watcher leaves → its state is dropped; the host leaves
   → the room closes (`host_left`).

**Watcher side.** The game's join flow runs unchanged (`JoinRemoteGame` or the title screen's
`JoiningGame`), as for the playing client, so the host's world is only loaded as a client world
(no campaign slot, no save of it). Hooks: `Kingdom.RecvSpawnP2` (prefix) places P2 without
taking control of it; once the game is playing, input is sent to nobody and the camera follows
P1 (`CameraMarshaller.RefreshCamTargets`, which picks P1 when P2 has no local authority);
P2's coin purse is hidden. The watcher's `RelayConnection` withholds every game message except
the join, catch-up and heartbeat codes and the two static RPC requests (40, 42, 46, 70 with
1028/1056 only, 84, 86, 30, 31); the host drops anything else anyway. While watching, the
watcher's game does not despawn objects of synchronised pools on its own (prefix
`Pool.FastDespawn` → `WatcherView.HoldsDespawn`); they go when a despawn (112) arrives in the
stream. Reason, found with a stack-trace probe: a client's game despawns some host objects
itself and tells the host, e.g. a coin the host says was sucked into player two's purse
(`Wallet.SuckCurrency` → `DroppableCurrency.Update` → `Pool.Despawn`). The watcher runs the
same animation and despawns the coin too, then gets the playing client's own despawn of it
forwarded, and the game pushes the coin into its pool a second time ("Trying to despawn object
… that is already in pool"; 34-51 per 1.5-3 minute run, `pool.Coin` going negative, every
watcher pair differing; 0 with the rule). With the rule the coin stays at the purse for the
client's round trip and leaves at the point of the stream where the host removed it (counter
`despawns_left_to_stream` in `net_state`). The watcher leaves through the game's own
disconnect, like a client that lost its host: the game reloads the player's own save and
returns to its title screen.

**Join orders:**

| Order | Result | Verified |
|---|---|---|
| watcher joins before the player | waits in the room (`Waiting`, panel: "WATCHING GAME … WAITING FOR ITS SECOND PLAYER"), joins the world once the player has caught up | `WatchSessions` |
| watcher joins after the player has caught up | watches as soon as its join flow completes | `WatchSessions`, `WatchSoak` |
| watcher joins while the player is still catching up | waits until the player is in (same path as the first row) | by design, not separately |
| a second *player* joins through the panel while a player is there | offered to watch (OK/Cancel); OK watches | `WatchSessions` (OK) |
| … and answers Cancel | leaves the room, keeps playing their own game | not run |
| a second player joins through automation `join` without `what:"watch"` | `room_full` (the two-player behaviour) | `MultiplayerSessions` (unchanged test) |
| a second watcher or a fourth peer | `room_full` (host's answer, or the relay's `max_peers`) | not run |
| watcher leaves, comes back | joins again with a fresh snapshot; host and player are not disturbed | `WatchSessions` |
| player leaves | the watcher is sent home (`player_left`); a player and a watcher can join again | `WatchSessions` |
| host leaves or stops hosting | everyone is sent home (`host_left`, a waiting watcher as well) | `WatchSessions` (watching watcher) |
| host travels to another land (message 51) | the watcher is sent home (`land_changed`); the player follows as before | not run (no land travel on the rig) |

### What a watcher can and cannot do

- **Can:** see the host's world as it runs (kingdom, both monarchs, day and night, weather,
  coins, greed, the player's actions), with the camera on the host's monarch; leave at any time
  through the network panel's disconnect, which returns it to its own campaign; join again.
- **Cannot:** control a monarch (input goes nowhere, player two stays the player's), pay,
  build or pick up anything (its game messages other than the join, catch-up and heartbeat ones
  are withheld at its own connection, and the host would drop them anyway: the counter
  `watcher_upstream_dropped` stays 0 in all runs); choose a camera target; save the host's world
  (the game never writes a client world; measured: the watcher's own save is written once when
  its game leaves its campaign to join, exactly as for a playing client, and not again; campaign
  count and seed unchanged).

### Limits of watching

- One watcher per room (`max_peers: 3`); a second watcher gets `room_full`.
- No watching a host who plays alone: the game streams nothing without a caught-up client
  ("Feasibility"). The watcher waits for the player.
- A land change ends watching (the game's re-sync cannot be repeated for a second party).
- The host's bandwidth roughly doubles while watched (each copied message is sent twice; in the
  15-minute soak the host sent 10.5 MB, 5.47 MB of it to the watcher). Joining costs a world
  snapshot (the same size as the player's world sync) taken in one frame on the host.
- The watcher sees the player's actions after the host has handled them, i.e. one relay hop
  later than the host.
- Hash exclusions on the watcher: none beyond the two-player list. In every soak the watcher's
  diagnostic disagreements with the host were exactly the client's (`pool.Beggar`,
  `set.beggars`, `pool.Ghost`, `pool.Grass`, `diag.clock_minutes`, for the reasons in "State
  hash"); no component was excluded for the watcher.
