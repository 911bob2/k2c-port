# The network overlay

What was built from `docs/port/network-overlay-plan.md`. It shows the connection while playing
online: the path (peer-to-peer or the relay), the ping, and in its detailed form every peer, a
one-minute graph and the traffic. It is display only. It reads the session's own counters, never
game objects beyond the heartbeat fields `Session.Stats` already reads, and never an address.
`QolCoopHashes` (`tests/integration/test_qol.py`) plays with it Detailed on one side and Off on
the other, and every paired state hash matches.

## The setting

Key `net.overlay`, choice "Network info": **Off** (default), **Compact**, **Detailed**.

- It is registered by `Hud/NetOverlay.cs` right after "Connect directly", so it sits next to it on
  the Mod page.
- The description: "Ping and path (direct or server) while online. Detailed adds each player, a
  one minute graph and traffic. No addresses."
- A change takes effect at once. Off destroys the overlay's objects.

## What it shows

**Compact**: one line with a 5 x 5 path mark before it.

- `P2P 23 MS` while the game's peer is reached directly; `RELAY 48 MS` otherwise.
  - The path word comes from `Session.ShowsDirect`, the panel's own steadied label, so the two
    never disagree.
  - The direct mark is a straight line between two dots, in green. The relay mark is a line bent
    through a middle dot, in the game's selection orange.
- The number is the game's heartbeat round trip, end to end on the path in use. When the heartbeat
  has not answered for 3 s and the direct link's probes do not answer either, the line shows
  `--- MS`.
- A host without a player shows `RELAY SERVER 24 MS`: the round trip to the relay.
- A watcher's line starts with `WATCH`.
- In a browser there is no direct path, so the line always says RELAY.

**Detailed**: a small panel on a dark backdrop.

```
HOST  2 PEERS: 1 PLAYING, 1 WATCHING
SERVER RELAY.EXAMPLE.ORG  24 MS
MOD 0.1.0  NET M1  PC
PLAYER ANNA  P2P  23 MS
  [graph: the last 60 s of round trips, a column per second, green direct, orange relay]  TOP 50 MS
  MIN 19  AVG 24  MAX 61  VAR 4
  OUT 4.1 KB/S  IN 3.8 KB/S  RESENT 0
  DIRECT, IPV4, THROUGH THE ROUTER
  SWITCHES 2/1  LAST 0.1 S
  MOD 0.1.0  NET M1  ANDROID
WATCHER WALT  RELAY  --- MS
  ...
```

- The relay is shown by its host name only: no scheme, key, port or path.
  - A relay given as an IP literal shows as `IPV4 SERVER` / `IPV6 SERVER`.
  - An address that cannot be read shows as `SERVER`.
- Per peer the panel shows:
  - the path. ` IN RELAY` / ` IN P2P` is added when the peer sends on the other path;
  - the round trip: the heartbeat for the game's peer, else the direct link's probes, else `---`;
  - the minute's minimum, average and maximum, and the variation (the mean difference between
    neighbouring seconds);
  - the send and receive rates and the resends in the minute;
  - the connection in words;
  - `TRYING DIRECT` or `DIRECT ENDED <reason>` while that applies;
  - the switches each way and the age of the last frame received;
  - the peer's patch version, net version and platform from its INFO frame (`MOD ?` until it arrives).
- The connection in words comes from `Net/Direct/PairInfo.cs`. It gives the candidate types and the
  address family, and how the two candidates relate:
  - "on this device" for loopback;
  - "same network" for private, link-local or mDNS addresses;
  - "through the router" for server- or peer-reflexive candidates;
  - "through a TURN server" for relayed candidates;
  - "open internet" otherwise.

## No address, anywhere

- The selected candidate pair (`DirectPeer.LastPair`) is reduced to a `PairSummary` (types,
  family, words) when the path opens. Only `net_path`'s diagnostic `selected_pair` still carries
  the raw text, for the existing direct-path tests.
- The log line "direct path up" now prints the summary, not the pair.
- The overlay's text functions take only enums, numbers and the cleaned name. As a second guard,
  every line goes through `NetOverlayText.Guard`, which replaces anything that looks like an IPv4
  address, an IPv6 group run or a `:port` with `#` and counts it (`scrubbed` in `mod_netinfo`; the
  tests require 0).
- A name that is itself an address shows as `#`.

## The sampler

- `Net/Direct/LinkSampler.cs` samples once a second during every session, whatever the setting, so
  turning Detailed on shows the last minute at once.
- Per peer it keeps 60-second rings of these values:
  - the round trip;
  - the path;
  - the bytes out and in per second, from the link's wire counters. `PeerLink` now also counts
    received bytes per path (`RelayWireBytesIn`, `DirectWireBytesIn`), the probes sent and
    answered, and the age of the last frame received;
  - the resends.
- A total that went down (a new link) counts from zero.
- `NetLinks.PathChanged` (peer, direct) fires when a link changes path. The overlay redraws at
  once then; otherwise it redraws at 2 Hz (Compact) or 1 Hz (Detailed).

## Drawing and placement

The overlay is drawn the way the coin and stamina numbers are:

- a screen canvas of its own at sorting order -99, under the game's menus;
- no raycaster, a CanvasGroup that neither blocks raycasts nor takes input, and texts that are not
  raycast targets, so a touch or a click always reaches the game;
- the game's menu font with a one-pixel black shadow, and rich text off;
- no image assets: the mark and the graphs are small point-filtered textures made in code. A
  graph is 60 x 16 texels and is uploaded once a second.

Placement:

- It sits at the top right of `Screen.safeArea`, two game pixels in, with one text pixel per game
  pixel.
- Detailed is kept to a third of the screen's width and half its height; the scale is lowered to
  fit.
- If it would cover either monarch's coin pouch or the coin and stamina numbers beside it, it
  moves down below them.
- The pause corner (top left) and the touch controls (drags anywhere) are not affected.
- It shows only during a session, in play, and not while the menu covers the game.

## Automation: `mod_netinfo`

Reply fields:

- `level` and `shown`;
- `hidden_why`: "off", "no session", "not in play" or "menu";
- `compact` and `compact_direct`;
- `lines`: the detailed lines as drawn, with `[graph N MS]` for a graph;
- `rect` and `screen`, in screen pixels;
- `scale`, `peers` and `scrubbed`;
- `compact_now` and `detailed_now`: made from the session at the time of the request, shown or not.

## Tests

- `tests/unit/test_net_overlay_units.py` builds `tests/unit/netinfo` and covers:
  - the rings and their statistics, including wrap, unknown seconds and variation;
  - the sampler's rates, counter resets and peer turnover;
  - a table of candidate pairs (IPv4, IPv6 with zones, mDNS, loopback, reflexive, relayed,
    malformed, over-long). It asserts that no digit-dot-digit, hex-colon-hex or `::` can come out;
  - the link's received-byte counters;
  - the compact and detailed lines, the units, the relay host name, the scrubber and the graph
    cells.
- `tests/integration/test_net_overlay_paths.py` (rig, loopback direct paths) checks:
  - Compact shows RELAY while the client has "Connect directly" off, then P2P once it is on, then
    RELAY again after a forced close;
  - the client's Detailed view names the host with its patch and platform;
  - there is no address anywhere;
  - the position is top right and within the size bounds.
- `QolCoopHashes` in `tests/integration/test_qol.py` checks the state hashes with names and the
  overlay on one side.

## State

- 2026-12-08: built and tested on the desktop rig.
- Not yet seen on a phone or in a browser:
  - whether the top right is clear of a phone's cut-out and of the pouch on narrow screens;
  - the browser's RELAY-only line.
