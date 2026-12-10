# Network information overlay: what exists, what is missing, a design

**Superseded:** the overlay is built as described in [network-overlay.md](network-overlay.md); this plan is the study before it.

Study (2026-12-08) for an option on the Mod page that shows, while playing
online, the ping, the connection type and above all whether the game runs peer-to-peer or
through the relay, with an optional detailed view and graphs. Read-only research; nothing was
built or run.

**Which copy.** Code references are to the project's code as of 2026-12-08 (line numbers are
that state's and may have moved since). The browser build's code
was compared file by file: `Net/Links/*` and `Net/Direct/*` are **identical** there. What
differs there and matters here: `Net/DirectSetting.cs` adds `Available` (false in a browser:
no direct path at all, the "Connect directly" row is not shown), `RelayClient` is split into
`ThreadedRelayTransport` (desktop, Android) and `PolledRelayTransport` (browser, pumped once
per frame), and `Session.NewClient` picks one. Player names are not repeated here; see
`docs/port/coop-saves-and-players.md` section 6 (every copy is "Player" today).

## 1. What the mod already knows at run time

Topology first: the relay is a star. The host has one link per peer (the player, and a watcher
if any); a client or a watcher has exactly one link, to the host (peer 0). A client knows
nothing about the watcher and the other way round.

### Round-trip times (three different things)

| Measure | Source (file:line) | What it measures | Updates | Where available |
|---|---|---|---|---|
| **Relay RTT** | `RelayClient.RttMs` (`Net/RelayClient.cs:145-152`), set from the relay's `pong` (`:399-409`), ping sent by the send thread every `PingIntervalMs` = 2000 (`:60`, `:467-475`); exposed as `SessionStats.RelayRttMs` (`Net/Session.cs:58`, `:294`) | This device to the relay server and back (JSON `ping`/`pong`, `backend/PROTOCOL.md` 6.1). Not the peer. Measured on the socket threads with a `Stopwatch`, so not tied to the frame rate (a ping can wait behind one large frame being sent). | every 2 s; last value only | Every role. Android and rig: threads. Browser: `PolledRelayTransport` sends the ping from its per-frame `Pump` (browser copy, `PolledRelayTransport.cs:162-165`), so the value includes up to a frame of waiting. |
| **Game heartbeat RTT** | The game's own `UNetRouter`: a heartbeat (message 30) once per second (`UNetRouter.cs:396-405`), answered with 31 (`:1237-1242`), `lastHeartBeatRTT = Time.unscaledTime - sent` (`:1244-1251`). The mod copies it into `SessionStats.HeartbeatRttMs` and `HeartbeatAge` (`Net/Session.cs:308-313`) | End to end, game to game, over **whatever path the link uses at that moment** (relay or direct). It includes frame timing on both sides: the time is the frame's start time, the answer is sent from the peer's poll and flushed after it. So it reads up to about one frame per side above the network time (16-33 ms at 30-60 fps). | 1 Hz | Client and watcher (to the host); host (to the **player only**; the host's router knows only one client). A watcher's beats are answered by the host's `WatchFeed` (`Net/WatchFeed.cs:451-461`), not by the host's game. All three platforms. |
| **Link RTT** | `LinkStats.LastRttMs` (`Net/Links/PeerLink.cs:52`), set when a `PROBE_REPLY` arrives (`:508-519`); probes are sent on the **direct path only** (`SendProbe`, `:368-373`; every `ProbeIntervalMs` = 1000, `Net/Links/LinkConfig.cs:76`; `TickDirect`, `PeerLink.cs:749`); a peer answers at most every 250 ms (`ProbeReplyMinGapMs`, `LinkConfig.cs:78`) | The direct data channel's round trip, link to link. Taken from the links' common millisecond clock in `Tick`, which runs once per frame (`RelayConnection.cs:354`, `:375`), so it is frame-quantised like the heartbeat. Keeps its last value after the path dies (stale). | 1 Hz while a direct path is attached (Confirming or Up) | Host and joiner, per peer (the host also to the watcher). Android and rig only (needs `k2c_rtc`); never in a browser. Read today only through `net_path` (`rtt_ms`, `Net/Direct/DirectPeer.cs:613`). |

The game itself also has `UNetRouter.GetRTT()` (heartbeat RTT, 1000 when no answer for 3 s,
`UNetRouter.cs:1305-1316`) and `GetPacketLoss()`, which always returns 0 (`:1318-1321`). Its
own latency icon (`OnlinePerformanceIcons.cs:83-113`) is coloured by that RTT, blinks on a
client above 400 ms and otherwise shows only while the menu is open; where it sits is in the
menu asset (not determined).

No history is kept anywhere: every RTT above is "last value". The averages in
`docs/port/multiplayer.md` ("relay RTT mean 1.5 ms, max 26 ms") were computed by the test harness
polling `net_state`.

### Which path is in use, and how a switch is signalled

- Per peer, this side's choice: `PeerLink.SendPath` (`Relay` or `Direct`, `PeerLink.cs:131`);
  `NetLinks.SendsDirect(peer)` (`Net/Direct/NetLinks.cs:234-238`). The peer's choice as it last
  announced it: `PeerLink.PeerOnDirect` (`:132`). The two can differ for a moment after a switch
  (each side switches on its own evidence).
- State of the direct attempt: `PeerLink.DirectState` (`None`, `Opening`, `Confirming`, `Up`,
  `Dead`, `PeerLink.cs:25-37`) and `DirectPeer.State` (`Phase`, attempt number, attempts
  started/opened/never opened, `LastEnd`, `LastError`, `LastOpenMs`; `DirectPeer.cs:40-78`).
- A switch is a `PATH` link frame sent on the relay: to direct in `OnDirectConfirmed`
  (`PeerLink.cs:752-759`, after the first probe reply), back to relay in `DirectDead`
  (`:761-783`, on close, `open_timeout`, `unconfirmed` or `silent`: 4 s silence with relay
  evidence, 20 s without, `LinkConfig.cs:88-90`). Counters `SwitchesToDirect`,
  `SwitchesToRelay`, `DirectAttached`, `DirectDeaths` (`PeerLink.cs:47`). No C# event is raised;
  a reader polls. `Trace` logs `link:`/`direct:` lines.
- Smoothed label for people: `Session.ShowsDirect` (`Net/Session.cs:953`), fed each frame by
  `UpdatePathLabel` (`:956-962`) for **the game's peer only** (a joiner's host, the host's
  player; not the watcher), through `PathLabel` (a new path shows after it held 3 s, at most one
  change per 10 s; `Net/Direct/PathLabel.cs:17-18`). The network panel prints it as "DIRECT
  CONNECTION" / "CONNECTED THROUGH THE SERVER" (`Net/Ui/NetPanel.cs:586`).
- Browser: always relay (no library; `DirectSetting.Available` false, browser copy).

### Candidate types of a direct path

- `DirectPath.SelectedPair` (`Net/Direct/DirectPath.cs:56`, read once at `EvOpen`, `:87`) and
  `DirectPeer.LastPair` (`DirectPeer.cs:69`, `:429`) hold the native library's
  `k2c_rtc_selected_pair` text: **two full SDP candidate lines, local and remote, with IP
  addresses and ports** (`port/native/rtc/k2c_rtc.h:188-190`). From them the type (`typ host`,
  `srflx`, `prflx`; `relay` never, no TURN), the family (IPv4/IPv6) and the address kind can be
  derived. `OwnCandidates.Classify` (`Net/Direct/OwnCandidates.cs:219-258`) already maps an
  address to `Public`, `Private`, `GlobalV6`, `Mdns`, `Loopback`, `LinkLocal`, `Shared`,
  `UniqueLocal`, `Tunnel`, `Name`, `Special` (`:203-216`); the candidate parser itself is a
  private nested class (`:284-322`).
- Nothing parses the pair today; it is logged raw (`DirectPeer.cs:430`) and returned raw by
  `net_path` (`selected_pair`, `:570`). The pair is not re-read if ICE changes it later
  (whether libjuice ever renominates during a session was not determined).
- What this side offered: `DirectPeer.Offered` (`OwnCandidates.Report`: offered, withheld,
  `WithheldWhy`, `OfferedList`, `DirectPeer.cs:73`). `OfferedList` also carries addresses.

### Bytes, frames, retransmits, queues

| Fact | Source | Scope |
|---|---|---|
| Socket totals: bytes and frames sent and received | `RelayClient.BytesSent/BytesReceived/FramesSent/FramesReceived` (`RelayClient.cs:140-143`) via `Session.Stats` | All peers together, control JSON and pings included. All roles and platforms. |
| Game messages and packets sent, received, dropped, withheld (watcher) | `RelayConnection.MessagesSent` etc. (`Net/RelayConnection.cs:85-87`) via `Session.Stats` (`Session.cs:299-307`) | Game connection (the player link); all platforms. |
| Per peer, per path, **sent**: wire bytes and frames on relay and on direct, data payload and header bytes, control frames | `LinkStats.RelayWireBytes`, `DirectWireBytes`, `RelayFrames`, `DirectFrames`, `DirectDataFrames/Bytes`, `DataPayloadBytes`, `ControlFrames/Bytes` (`PeerLink.cs:42-49`; counted in `Transmit` `:298-344`, `SendControl` `:346-363`) | Per peer link, every role, every platform with links (the browser numbers its links too; a peer that never sent LINK_CAPS stays "plain" and only `PlainSent`/`RelayFrames`/`RelayWireBytes` move). |
| Per peer, **received**: data frames per path, frames delivered, duplicates | `DirectDataReceived`, `RelayDataReceived`, `FramesDelivered`, `PlainDelivered`, `DuplicatesReceived` (`PeerLink.cs:42-49`) | Frame **counts** only: received **bytes per path are not counted** in the link. `DirectPath.BytesIn/MessagesIn/BytesOut/MessagesOut` (`DirectPath.cs:57`) count the current attempt only and start at 0 with each new attempt. |
| Retransmits | `RetransmittedFrames/Bytes` (`PeerLink.cs:43`, counted at `:331-335`): frames put on a path a second time, which happens only when a direct path died with frames unacknowledged and they are sent again on the relay (`DirectDead`, `:776-781`) | Not "loss" in the usual sense; 0 on a relay-only session. |
| Loss | none | Both paths are reliable and ordered (WebSocket over TCP; the data channel is created reliable and ordered, `port/native/rtc/k2c_rtc.c:488-490`). Network loss shows up as delay, not as missing frames. |
| Queues | `PeerLink.UnackedBytes/Frames`, `ReorderBytes/Frames`, `OutputBytes/Frames`, `RelayInflightBytes/Frames`, `DirectInflightBytes` (`PeerLink.cs:137-152`), maxima in `LinkStats` (`:50-51`); `DirectPath.Buffered` (native send buffer, `DirectPath.cs:146-154`); `RelayClient.Pending` (inbox items) and `PendingBytes` (`RelayClient.cs:155`, `:174`); `WatchFeed` watcher queue (`Queue`, `QueuedBytes`, `MaxQueueBytes`, `WatchFeed.cs:57-84`) | Per peer / per session. The relay client's **send** queue (`_outbox`, `RelayClient.cs:71`) has no public count. |

### Time since the last frame

- Game level: `SessionStats.HeartbeatAge` (seconds since the last heartbeat answer,
  `Session.cs:311`); -1 outside a connected game. On the host it covers the player only.
- Link level: `PeerLink._lastAnyRx`, `_lastRelayRx`, `_lastDirectRx` (`PeerLink.cs:96`) exist
  but are **private**. The relay client keeps no last-receive time.

### State hashes

Each side only computes its own hash, and only when asked: `Session.RequestSample` (host,
`Session.cs:323`) sends a SAMPLE marker; `SamplePoint` fires on each side; the automation
command `hash_stream` drives it and emits `hash` events (`Automation/NetCommands.cs:367-410`).
**Pairing and mismatch counting happen in Python** (`tests/integration/mp_support.py:62`
`pair_samples`; `k2c/mobilesession.py:144-154`). A playing build without automation never
samples. So the game cannot show "pairs / mismatches" today, and adding it would need a new
frame carrying the client's hash back plus periodic `StateHash.Compute` on both sides. Not
recommended for the overlay (section 2).

### Role, peers, versions, relay

- `Session.Role` (Host, Client, Watcher), `State`, `PeerCount` (0/1, the player),
  `WatcherCount`, `WatcherPhase`, `IsWatching`, `RemoteName` (`Session.cs:137-177`);
  `NetLinks.Peers` (`NetLinks.cs:68`); host: watcher names `WatchFeed.Watcher.Name`
  (`WatchFeed.cs:58`).
- `Session.RelayUrl` (`Session.cs:391`, `RelayClient.SafeUrl`: credentials removed, host and
  path kept) and `Session.NetTag` (game version, game network protocol, mod net version,
  `Session.cs:199`). The relay admits only peers with the same tag, so game version and
  protocol are equal on all sides by construction.
- This build: `ModEnv.ModVersion`, `ModEnv.GameVersion` (`ModEnv.cs:63-78`).
- The peer: HELLO carries its mod net version byte and its name (`Framing.Hello`,
  `Net/Framing.cs:111-129`); `Session.OnHello` only logs the version (`Session.cs:727-756`),
  it is not stored. LINK_CAPS carries link version 1 and flags (1 direct, 2 browser;
  `DirectPeer.PeerFlags`, `DirectPeer.cs:42`; `DirectWire.FlagBrowser`). **The peer's mod build
  version and platform are not sent** (only "browser or not", and only from a peer that
  announces links).

### Summary matrix

| Fact | Host | Client | Watcher | Android | Rig | Browser |
|---|---|---|---|---|---|---|
| Relay RTT (own leg) | yes | yes | yes | yes | yes | yes (frame-quantised) |
| Heartbeat RTT | to player only | to host | to host | yes | yes | yes |
| Link RTT (probes) | per peer, while direct | while direct | while direct | yes | yes | never |
| Path per peer | per peer | to host | to host | yes | yes | always relay |
| Smoothed path label | player only | host | host | yes | yes | relay |
| Candidate type / family | per peer (raw text) | yes | yes | yes | yes | n/a |
| Sent bytes/frames per path | per peer | yes | yes | yes | yes | relay only |
| Received bytes per path | no (counts only) | no | no | | | |
| Retransmits (after path death) | per peer | yes | yes | yes | yes | 0 |
| Queues | yes | yes | yes | yes | yes | yes |
| Last frame age | heartbeat (player) | heartbeat | heartbeat | yes | yes | yes |
| State hash pairs | automation + Python only | | | | | |
| Peer mod version / platform | no | no | no | | | |

## 2. Not measured today, and where to measure it

| Missing | Natural place | Notes |
|---|---|---|
| **History** (RTT over the last minute, min/avg/max) | A new pure sampler, fed once per second from `Session.Tick` (after `UpdatePathLabel`, `Session.cs:561`) | Ring buffers of 60 samples per peer and metric. No Unity types, so it compiles into `tests/unit/direct`. |
| **Jitter** | The sampler, from consecutive RTT samples (mean absolute difference, RFC 3550 style, over the window) | Source: link RTT when direct, heartbeat RTT otherwise. Both are frame-quantised; at 30 fps the noise floor is tens of ms, so call it "variation" and show it only in the detailed view. |
| **Send/receive rate** (bandwidth over time) | The sampler: per-second deltas of the link counters | Needs **received wire bytes per path** in `LinkStats` (add `RelayWireBytesIn`, `DirectWireBytesIn`, counted at the top of `OnRelayFrame`/`OnDirectFrame`, `PeerLink.cs:410`, `:461`). Socket totals per second are available already. |
| **Loss / health on the direct path** | `PeerLink`: count `ProbesSent` and `ProbeReplies` per direct generation, and "late" replies (none within 1.5 s) | The channel is reliable, so true packet loss is hidden in usrsctp. libdatachannel's C API (the shim uses it) has no RTT or retransmit call; its C++ `PeerConnection` has `rtt()` (SCTP RTT), `bytesSent()`, `bytesReceived()` (`tools/src/rtc/libdatachannel/include/rtc/peerconnection.hpp:130-132`, the locally fetched copy). Exposing them means a small C++ file in `port/native/rtc` and a library rebuild for every ABI: optional, later. SCTP retransmission counts are not exposed by libdatachannel at all. |
| **Link-level last-receive age** | `PeerLink`: public `LastReceiveAgeMs` from `_lastAnyRx` | Gives the watcher's freshness on the host, which the heartbeat does not. |
| **End-to-end RTT to the watcher on the relay path** | New session frames `ECHO`/`ECHO_REPLY` (proposed `0x1A`/`0x1B`) sent through `Session`/`RelayConnection.SendTo`, so they ride the link's current path | Link probes cannot be used: a PROBE on the relay is a rule violation that ends the link of an older peer (`PeerLink.cs:456`). Unknown session kinds are skipped by older builds (`RelayConnection.cs:489-490`). For the player the heartbeat already gives this, so ECHO is optional. |
| **Peer's mod version and platform** | New session frame `INFO` (proposed `0x19`: `u8` version, `u8` platform 1 Android / 2 browser / 3 rig, mod version ASCII at most 32 bytes), sent once after HELLO; stored per peer with the HELLO version | HELLO cannot be extended (the name runs to the end of the frame). `0x19` to `0x1F` are unused in every copy checked. Older peers ignore it; the overlay then shows "OLDER BUILD". |
| **Candidate summary without addresses** | New pure `Net/Direct/PairInfo.cs`: parse both lines of the selected pair into type, family and `OwnCandidates.Kind`, return only those | Refresh it from `k2c_rtc_selected_pair` every few seconds while Up (`DirectPath.Poll`), in case the pair changes. |
| **Relay send-queue depth** | `RelayClient`: public `OutboxCount` (`_outbox.Count`) | Detailed view only. |
| State-hash pairs and mismatches in game | Not proposed | Would need a new frame and periodic hashing; the overlay is for network facts. |

## 3. How the HUD numbers are drawn (the pattern to copy)

- **Mechanism** (`Hud/HudNumbers.cs`). One `GameObject` "K2C HUD" with
  `DontDestroyOnLoad`, a `Canvas` in `ScreenSpaceOverlay`, `sortingOrder = -100` (under the
  game's menus), `pixelPerfect` (`EnsureCanvas`, `:512-537`). No `GraphicRaycaster`; each label
  has a `CanvasGroup` with `interactable = false`, `blocksRaycasts = false` (`:370-382`), and
  each `Text` has `raycastTarget = false` (`:448`), so it never takes a tap. Texts use the
  game's menu font found on the menu's own `Text` objects (`FindMenuFont`, `:638`) or Unity's
  built-in font ("Clear", `FindClearFont`, `:656`), colour (233, 233, 233), one black `Shadow`
  one game pixel down-right (`AddShadow`, `:476-488`). The menu font has no `%`, so a `%` is a
  5 x 5 pixel pattern in a `Texture2D` made in code (point filter, `RawImage`;
  `PercentTexture`, `:490-506`; pattern in `Hud/HudLayout.cs`). Scale: whole multiples of the
  game's pixel (screen height / interface target height), capped by `HudLayout.Scale`
  (`ApplyScale`, `:602-635`), re-read every 0.25 s. Placement rule `HudLayout.Place` is pure C#
  with unit tests (`tests/unit/ui`).
- **Driven** from `SettingsRuntime.LateUpdate` (`Settings/SettingsRuntime.cs:69-73`, step
  "hud", after the game moved its cameras), registered from `SettingsRuntime.Install`
  (`:32`), which `Bootstrap` calls on every platform (`Bootstrap.cs:70`).
- **Setting, stored and live.** `ModSettings.RegisterToggle`/`RegisterChoice`
  (`Settings/ModSettings.cs:144`, `:159`) with an `onChanged` that sets a static field
  (`HudNumbers.Register`, `:80-97`); the stored value is read once at registration with
  `GetBool`/`GetInt`. Values live in the player's preferences as `K2C.Mod.<key>`
  (`PlayerPrefs` on a device, `prefs.json` on the rig). `Tick` reads the fields each frame:
  both off means the canvas is destroyed (`Clear`, `:212-220`) and the per-frame cost is two
  field reads (`:171-175`). Hidden outside play and while the menu is really on screen
  (`MenuOnScreen`, `:205-210`).
- **Kept out of simulation state.** It only reads (`Player.coins`, `Steed.Stamina`, ...), writes
  nothing to the game, the save or the network, does not use `UnityEngine.Random`, and its
  objects are not in any pool or kingdom set that `StateHash.Compute` hashes (pools, sets and
  counters, docs/port/multiplayer.md "State hash"). D18 makes this the rule for every extra.
- **Tested.** `tests/integration/test_qol.py` `QolCoopHashes` (`:414-520`): two rig instances
  through a local relay, host with the numbers on and the top zoom, client with everything off,
  8 hash pairs at 0.5 s that must all match; then the other way round. `mod_hud state`
  (`Settings/SettingsCommands.cs:193-240`) reports what is drawn and where, which the QoL tests
  compare against the game. `tests/unit/test_ui_rules.py` checks every Mod page description
  (at most 125 letters, no letter the menu font lacks: `% $ & { } ~ ' " ...`).

The overlay reads only the mod's own network counters (not even game objects, apart from the
heartbeat fields `Session.Stats` already reads), so it is even further from the hashed state.

## 4. Design

### The setting

- Key `net.overlay`, a choice "Network info": **Off** (default), **Compact**, **Detailed**.
  Registered by the overlay's own `Register`, called from `Bootstrap` right after
  `DirectSetting.Register()` (`Bootstrap.cs:71`), so it sits next to "Connect directly" and
  before the debug console.
- Description (menu font letters only, under 125): "Ping and path (direct or server) while
  online. Detailed adds each player, a one minute graph and traffic. No addresses."
- Live: `onChanged` sets a static level; Off destroys the canvas as `HudNumbers.Clear` does.
- **Page room**: `docs/port/mod-settings.md:119` says the page fits about seven entries. With both
  numbers on, Android and the rig would show eight rows (coins, stamina, size, font, zoom,
  connect directly, network info, debug console). The browser has no "Connect directly" row,
  so seven there. Check with `mod_ui fit`/`dump` at 1280 x 720 and on the phone; if it does not
  fit, the size and font rows could share a row or the page needs a second column (not
  determined).

### When it shows

Only during a session (`Session.Busy`), in play, not while the menu is on screen (as the
numbers; the network panel in the menu already names the path). The overlay never shows a
peer's or this device's IP address, port, `OfferedList` or `LastPair` text: the formatter takes
only enums and numbers, so an address cannot reach it.

### Compact (one line)

`[mark] P2P 23 MS` or `[mark] RELAY 48 MS`

- Path word from `Session.ShowsDirect` (the same smoothed label as the panel, so the two never
  disagree). Mark: a 5 x 5 pixel glyph drawn like the `%` (a straight line between two dots for
  direct, a line bent through a middle dot for relay), tinted soft green for direct and the
  game's selection orange (240, 160, 90) for relay.
- Number: heartbeat RTT (end to end on the current path). Host with no player yet (hosting,
  or only a watcher): `RELAY SERVER 24 MS` from the relay RTT. Heartbeat answer older than 3 s
  (the game's own `GetRTT` rule): `P2P --- MS` and the mark blinks. Watching: prefix `WATCH`.
- Text updated at 2 Hz.

### Detailed (a small panel)

Header lines:

```
HOST  1 PLAYER 1 WATCHING     RELAY.EXAMPLE.ORG
MOD 0.9.3  NET M1  SERVER 24 MS
```

The relay's **host name** only (no scheme, port or path). If the relay was given as an IP
literal (a home relay may be someone's own address), show `IPV4 SERVER` / `IPV6 SERVER`
instead.

Then one block per peer (the host shows the player and the watcher; a client or watcher shows
the host):

```
PLAYER  ANNA            P2P   23 MS  [graph 60 s]
  MIN 19 AVG 24 MAX 61  VAR 4
  OUT 4.1 KB/S  IN 3.8 KB/S  RESENT 0  SWITCHES 2/1
  IPV4  SAME NETWORK  HOST TO HOST    LAST 0.1 S
  MOD 0.9.3  NET V1  ANDROID
```

- Path per peer from `SendPath` (raw, not smoothed) and, when it differs, `IN RELAY` from
  `PeerOnDirect`. While an attempt runs: `TRYING DIRECT`; after an end: `DIRECT ENDED SILENT`
  (from `DirectEndReason`); browser peer or side: `SERVER ONLY`.
- RTT now: heartbeat for the game's peer; link RTT for the watcher when direct; ECHO when
  added; otherwise `---`.
- Graph: the last 60 one-second RTT samples, with direct seconds and relay seconds in the two
  path colours, so a switch is visible as a colour change.
- `RESENT`: `RetransmittedFrames` delta (and probe replies missing once added). No "loss %"
  claim: the paths are reliable.
- Rates from the sampler (received bytes need the new counters).
- Candidate summary from `PairInfo`: family (`IPV4`/`IPV6`), words for the pair (`SAME
  NETWORK` for private or loopback host candidates, `THROUGH NAT` for server- or
  peer-reflexive, `PUBLIC` for public host, `LOOPBACK` in tests), the two types in capitals.
- `LAST`: link last-receive age.
- Name (see coop-saves-and-players.md section 6), the peer's HELLO net version, and its mod
  version and platform from `INFO` (or `OLDER BUILD`).
- Text updated at 1 Hz (when the sampler takes a sample).

### Graphs with what the mod already draws with

A `RawImage` per peer showing a `Texture2D` made in code, exactly as the `%` glyph is
(`RGBA32`, `FilterMode.Point`, `HideFlags.DontSave`), 60 x 16 texels, one column per second,
drawn at the overlay's text scale so it is as crisp as the pixel font. Once per second the 60
columns are written with `SetPixels32` into a reused `Color32[]` and uploaded with
`Apply(false, false)` (3.8 KB). Scale: the column height is RTT over a rounded top (50, 100,
200, 400, 800 ms) shown as a number at the graph's right. No assets, fonts or shaders are
added. (Alternative without texture upload: 60 `Image` bars; more objects, no gain.)

### Where it sits

- **Phone (landscape)**: top right, inside `Screen.safeArea` (the mod uses no safe area
  today; cut-outs sit on the short edges in landscape), two game pixels from the edges. The
  pause corner is the top-left 156 x 156 game-pixel square (`docs/port/android-input.md:34-42`), so
  the right side keeps clear of it. The coin pouch and its numbers are placed by the game and
  `HudLayout`: the overlay gets their rectangles (`HudNumbers.LabelOnScreen` gives both) and
  moves below them if it would overlap (only on very narrow screens). Walking and paying are
  drags anywhere and read raw touches (`TouchBridge`), and the overlay takes no raycasts, so it
  never blocks input; detailed mode only hides a corner of the world. Detailed width at most a
  third of the screen, height at most half; the text scale is lowered to fit, as
  `HudLayout.Scale` does for the numbers.
- **Desktop (browser on a PC, and the rig)**: the same top-right corner.
- The game's notification popup (used for the debug-console notices) and the menus are not in
  that corner; the game's own latency icon's position was not determined.

### Update rate and cost

- Sampler: one sample per second during a session (about 20 counters per peer, a few hundred
  bytes of ring buffers). It runs whether or not the overlay is shown, so turning Detailed on
  shows the last minute at once and `net_state` can report the same numbers; if "nothing at all
  while off" is preferred, start it with the overlay instead.
- Off: one int compare per frame, no objects (as the numbers).
- Compact: a field read and an alpha check per frame; one `Text` change at 2 Hz.
- Detailed: about 12 text lines and 1-2 texture uploads at 1 Hz; a few small strings per
  second of garbage. On a phone at 30 fps this is far under a millisecond per second.
- Network: nothing for the overlay itself. Optional `INFO` once per session (about 40 bytes);
  optional `ECHO` 1 Hz, about 12 bytes each way per peer.

## 5. Effort

### Files

New:
- `port/mod/K2C.Mod/Net/Direct/LinkSampler.cs` (pure): per-peer ring buffers, min/avg/max,
  variation, per-second rates. Compiled into `tests/unit/direct` by its existing glob.
- `port/mod/K2C.Mod/Net/Direct/PairInfo.cs` (pure): pair text to type/family/kind; never returns an
  address. Reuses `OwnCandidates.Classify`.
- `port/mod/K2C.Mod/Hud/NetOverlayText.cs` (pure): the compact line and detailed lines from a
  snapshot struct, number and rate formatting, menu-font-safe letters. Added to
  `tests/unit/ui/K2C.Ui.Tests.csproj`.
- `port/mod/K2C.Mod/Hud/NetOverlay.cs` (Unity): `Register`, `Tick`, canvas, texts, mark glyphs,
  graph textures, placement.

Changed:
- `Net/Links/PeerLink.cs`: received wire bytes per path, probes sent/answered, public
  last-receive age.
- `Net/Direct/DirectPath.cs`, `DirectPeer.cs`: refresh the selected pair while Up; keep a
  `PairInfo`.
- `Net/Session.cs`: store each peer's HELLO version; per-peer info list; sampler tick; relay
  host name helper; `SessionStats` gains the new totals.
- `Net/RelayClient.cs` (and `ThreadedRelayTransport`/`PolledRelayTransport` of the browser
  build): `OutboxCount`.
- `Hud/HudNumbers.cs`: make the font lookup, shadow and glyph texture helpers `internal` (or move
  them to a shared `Hud/HudText.cs`) so the overlay draws identically.
- `Settings/SettingsRuntime.cs` (LateUpdate step "netinfo"), `Bootstrap.cs` (register),
  `Settings/SettingsCommands.cs` (automation `mod_netinfo state`: level, shown text, rects,
  per-peer fields).
- Optional: `Net/Framing.cs` + `RelayConnection`/`Session` for `INFO` (0x19) and `ECHO`
  (0x1A/0x1B); `port/native/rtc` C++ accessor for SCTP RTT.
- Docs: `docs/port/mod-settings.md` (table, section, co-op), `docs/port/multiplayer.md` (Stats, frames),
  `docs/port/automation.md` (`mod_netinfo`).

The overlay works in the Android and the browser build; the browser build
differs in `RelayClient`/transports, `DirectSetting`, `HudNumbers`/`HudLayout` and `ModPage`,
so the overlay code should not depend on the direct path being present.

### Tests

- Unit, `tests/unit/direct`: the sampler (ring wrap at 60, empty and partial windows, min/avg/max,
  variation, rates across counter resets when a new direct attempt starts); `PairInfo` over a
  table of pair lines (host/srflx/prflx, IPv4/IPv6, loopback, mDNS) asserting the output never
  contains a digit sequence of the input address; the new `PeerLink` counters in the in-memory
  switch tests.
- Unit, `tests/unit/ui`: `NetOverlayText` (compact strings for every role and state, `---` when
  stale, rate units, no letter the menu font lacks, width bounds); `test_ui_rules.py` checks the
  new description automatically.
- Rig, `tests/integration/test_multiplayer_direct.py` (new class beside `DirectSwitching`, with
  `K2C_DIRECT_LOOPBACK=1`): overlay Compact on both sides; start with "Connect directly" off on
  the joiner, expect `RELAY`; switch it on, expect `P2P` within 15 s (the label's 3 s hold and
  10 s gap); `net_path close` on the host, expect `RELAY` within 15 s and before the next
  attempt (30 s later); Detailed on one side, the peer block's path follows each step; every
  overlay text read through `mod_netinfo` checked against an IP/port pattern and against this
  machine's addresses.
- Rig, `tests/integration/test_qol.py` `QolCoopHashes`: the same two halves with `net.overlay`
  Detailed on the host only, then on the client only; every paired hash must match. Defaults
  test: `net.overlay` is Off.
- Device: `k2c/touch.py` `touch_mod_settings` taps the new row's arrows (and checks the page
  still fits); one screenshot in Compact during `device-coop`.

### Size

**Medium: about 3-4 days** for the core (sampler, pair summary, link counters, compact and
detailed overlay with graphs, automation command, unit and rig tests, docs), including a run of
the rig suites and one device check. Adding the `INFO`/`ECHO` frames is about one more day
(protocol tables, compatibility tests both ways). The SCTP RTT accessor in `port/native/rtc`
(C++ shim, rebuild for every ABI and the rig) makes it **large (a week or more)**; it is not
needed for the requested view.

## Could not determine

- Whether eight rows fit on the Mod page on a phone and at 1280 x 720 (needs `mod_ui fit`).
- Where the game's own latency icon and the coin pouch sit exactly on each screen shape (asset
  layout; the overlay should read the pouch rectangle at run time rather than assume).
- Whether ICE changes the selected pair during a session (libjuice behaviour).
- The browser's frame-quantisation of the relay RTT in practice (no browser run was made).
