<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# A direct path between players: the link layer (experiment E4)

Status: December 2026. Built and tested on simulated paths; **not wired into the game**. This is
experiment E4 of [direct-path.md](direct-path.md) (section 10): the per-peer layer that moves a
session between the relay and a direct data channel without losing, repeating or reordering a
frame. The native library it will drive is [direct-path-experiments.md](direct-path-experiments.md)
(E1, E2). Markers as there: **[V]** verified (here: by the tests named), **[U]** unverified.

| What | Where |
|---|---|
| The code (no Unity, game or other K2C Port types) | `port/mod/K2C.Mod/Net/Links/`: `PeerLink.cs` (the protocol), `PeerLinks.cs` (one link per peer), `LinkWire.cs` (frames), `LinkConfig.cs` (every bound and timeout), `ILinkPath.cs` (a path; `QueuedPath` for the relay), `LinkBuffers.cs` |
| The tests | `tests/unit/links/` (a .NET 8 program; `lib/K2C.Links.csproj` compiles the sources above with the mod's settings: netstandard2.1, C# 9, warnings as errors), run by `tests/unit/test_links.py` in `python -m k2c test unit` |

## 1. What it does

A `PeerLink` is given two paths to one peer, each an `ILinkPath` (send a frame, take the frames
that arrived, is it up, how much is buffered, close): the relay for the whole session, and at times
one direct data channel (one negotiated attempt; a new attempt is a new path object). It gives the
caller one ordered, reliable, exactly-once stream of frames each way. The caller calls
`Tick(now)` once per frame with a millisecond clock; there are no threads, no timers and no clock
inside. After its buffers have grown it allocates nothing per frame (measured: 0 bytes for 60000
frames, test "steady state allocates nothing per frame") [V].

The protocol in ten lines:

1. After both sides exchanged LINK_CAPS (`EnableNumbering`), every frame a side sends gets the next
   sequence number and goes out as LDATA; a copy stays until the peer acknowledges it.
2. ACKs are cumulative (`delivered up to n`) and also report how many LDATA frames arrived through
   the relay, which is what the relay window counts.
3. The receiver delivers by sequence number only: early frames wait, copies below the next one are
   dropped; each path must carry increasing numbers, so a duplicate can only come from a resend.
4. Each sender chooses its own path. It goes direct after one PROBE round trip on the new channel
   (announced by PATH on the relay) and never resumes a path that died; a new attempt is a new path.
5. A direct path dies when it closes, after 4 s of silence while the relay shows the peer alive
   (20 s if the relay is silent too), when it breaks order, or when a PROBE shows a frame it lost.
6. On a death the sender announces PATH(relay) and resends everything unacknowledged on the relay,
   paced by the relay window; the receiver drops what it has and acknowledges at once.
7. The relay window keeps a sender's data in the receiver's relay queue under 512 KiB / 512 frames
   (host) or 256 KiB / 256 (joiner); the direct window holds unacknowledged bytes under 2 MiB.
8. Every buffer is bounded; a bound hit by the peer ends the link with a reason (sent to the peer as
   LEND), one hit by this side's own caller ends it with "backlog".
9. Plain (unnumbered) frames before numbering go on the relay as today; only the relay marks the
   boundary, so numbered frames that arrive directly first wait for the plain ones still queued.
10. A hostile peer can make the link end, never allocate without bound or spin: every frame is
   checked before it is kept, at most 2048 frames per path per tick are read.

## 2. Wire format

Integers little-endian, as `Framing`. The kinds sit beside the mod's own (`0x01`-`0x03` game data,
`0x10`-`0x18` session control, [multiplayer.md](../port/multiplayer.md) "Transport") and the signalling
kinds of direct-path.md 5.2 (`0x20` LINK_CAPS, `0x28`-`0x2B` RTC_*; `0x2C`-`0x2F` reserved).
`0x22` stays free.

| Kind | Name | Bytes | Payload | Path |
|---|---|---|---|---|
| `0x21` | LDATA | 5 + frame | `u32` seq, then the frame as today (`0x01`-`0x18`) | either |
| `0x23` | ACK | 9 | `u32` delivered up to, `u32` LDATA frames received through the relay | either |
| `0x24` | PROBE | 17 | `u32` nonce (attempt << 16 \| count), `u32` sender's ms, `u32` first and `u32` last seq this side put on this path (0 = none) | direct |
| `0x25` | PROBE_REPLY | 9 | the PROBE's nonce and ms | direct |
| `0x26` | PATH | 6 | `u8` 1 relay / 2 direct, `u32` seq: direct, the first sent there; relay, the first resent | relay |
| `0x27` | LEND | 2 | `u8` reason (table in `LinkWire`) | relay |

A frame handed to `Send` is at most `LinkWire.MaxFrame` = 65531 bytes, so an LDATA fills at most
one relay payload (65536). Signalling frames pass through unnumbered both ways (`SendSignal`; on
receipt they are handed out like plain frames, at any time).

**Overhead** [V, soak, section 6]: 5 bytes per frame; an ACK of 9 bytes at most every 100 ms per
path that carries data (or after 64 KiB); one keepalive ACK a second on the relay when nothing else
went there; a PROBE and a PROBE_REPLY (26 bytes) a second each way on the direct path. In the soak
with this game's traffic: **243 B/s on the host's side (1.47 % of its payload: 156 B/s headers,
87 B/s ACK, PROBE and PATH), 162 B/s on the joiner's (4.77 %: its frames are small)**.

## 3. State machines

### 3.1 The link

`Plain` (before `EnableNumbering`: frames go on the relay unchanged; plain frames from the relay
are handed out) → `Numbering` (this side numbers; the receiving side switches when the relay shows
the peer's first LDATA or PATH) → `Ended` (a reason; buffers dropped; frames already delivered stay
takeable, so what came before a `peer_left` still reaches the game). Link frames (ACK keepalives
included) flow only once a side numbers or has received an LDATA, so an older build that never
exchanged LINK_CAPS never sees one.

### 3.2 One direct path (per attempt)

| State | Leaves when | To |
|---|---|---|
| `Opening` (attached) | the channel is up; or 15 s pass | `Confirming` (a PROBE goes out); `Dead` "open_timeout" |
| `Confirming` | a PROBE_REPLY of this attempt arrives | `Up`; the sender sends PATH(direct, next seq) on the relay and its new frames directly |
| `Confirming`, `Up` | the channel closes | `Dead` "closed" |
| | silent ≥ 4 s and the relay carried the peer's frames over ≥ 2 s since the last direct one; or silent ≥ 20 s | `Dead` "silent" ("unconfirmed" before the first reply) |
| | an LDATA out of order on it (a gap, a repeat, a step back) | `Dead` "out_of_order" |
| | a PROBE says frames were sent before it that never arrived (its first, or its tail) | `Dead` "lost" |
| | a new attempt is attached | `Dead` "replaced" |
| `Dead` | never: the path is closed (`ILinkPath.Close`: the shim frees the peer connection) and never resumed | |

On `Dead` while sending directly: PATH(relay, oldest unacknowledged) on the relay, then every
unacknowledged frame again on the relay from the oldest, paced by the relay window.

### 3.3 Who decides what

| Decision | Who | Why it cannot deadlock |
|---|---|---|
| When to attempt a direct path | the host (signalling, not this layer; direct-path.md 5, 6.3) | only one side offers |
| Which path carries a direction's frames | that direction's sender, from what it sees | the receiver takes either path at any time and orders by sequence number; no agreement is needed |
| That a direct path is dead | either side, alone | it closes the path and stops sending on it: the other side sees the close or, at the latest, silence plus the relay's keepalives, within about 4 s more (test "case 3c": both sides back on the relay within 6 s of a one-way blackhole [V]) |
| Resending | the sender, only after a death | the relay is reliable while the session lives; resends start from the receiver's acknowledged point |
| Where ACKs go | the receiver: on the path the data came on (both, if both) | a direct path dead in one direction cannot swallow the acknowledgements of relay traffic; a lost ACK is repeated by the next one or by the relay keepalive within 1 s |
| Membership, kicks, the session's end | the relay (direct-path.md 6.7) | `peer_left` ends the link after the relay's frames before it are read (`PeerLinks.Remove(peer, drainFirst: true)`) |

The guarantee behind "no deadlock": whenever the relay works, every unacknowledged frame reaches
the peer on it within one direct-death detection (at most 20 s, usually 4 s) plus the relay's own
delay; the property tests check that acknowledgements always move again (section 5).

## 4. Bounds and timeouts

All in `LinkConfig` (`Validate` refuses values that cannot work together, e.g. a reorder buffer
smaller than the peer's retained bound).

| What | Value | Beyond it | Why this value |
|---|---|---|---|
| Retained (sent or waiting, not acknowledged) | 8 MiB payload, 8192 frames | link ends "backlog" (LEND) | 8 times the largest burst (direct-path.md 6.4); the caller paces on `UnackedBytes` long before (WatchFeed: 1 MiB) |
| Relay window: LDATA on the relay not yet reported arrived | host 512 KiB / 512 frames, joiner 256 KiB / 256 | the sender waits | the relay drops a receiver above 1 MiB / 1024 frames (services/relay/PROTOCOL.md 9). A joiner's queue has one sender (the host): half. The host's has up to three (max_peers 3): a quarter each, room left for ACKs. Counted by arrival, not acknowledgement: precise, and duplicates count too |
| Direct window: unacknowledged wire bytes while sending directly | 2 MiB; nothing handed to the channel while it buffers more than 1 MiB | the sender waits | keeps the shim's 16 MiB send bound (E2) far away and the receiver's reorder small; ≥ 10 MiB/s at 200 ms round trips, far above the game |
| Reorder buffer | 8 MiB payload, 8192 frames, and no sequence number 8192 or more ahead | link ends "reorder_bytes" / "seq_ahead" | at least the peer's retained bound, so an honest peer can never reach it: it cannot send further ahead than it retains |
| Duplicates per resend round (a relay round after PATH(relay), or one direct path) | 8192 | relay: link ends "dup_flood"; direct: the path dies | one round resends at most what the peer retains |
| Delivered, not yet taken by the caller | 4 MiB, 4096 frames (soft: one reorder flush may pass it) | the link stops reading its paths; the peer's windows fill | the same role as `RelayClient.MaxPendingBytes`, but as back-pressure, not an end |
| Frames read from one path per tick | 2048 | the rest waits for the next tick | a flood cannot hold the frame |
| One frame | 65536 bytes on the wire | link ends "frame_too_large" | relay payload, shim message limit (E2) |
| `QueuedPath` (the relay's per-peer queue) | 32 MiB | the path faults; link ends "relay_lost" | as `RelayClient` |
| ACK pacing | at most every 100 ms per path, at once after 64 KiB or a PATH | | direct-path.md 6.2 |
| Keepalive | an ACK on the relay after 1 s without anything sent there | | lets the peer tell a dead direct path from a stalled game (below) |
| PROBE | every 1 s on the direct path; replies at most every 250 ms | further PROBEs ignored (counted) | a PROBE flood gets ≤ 4 replies a second |
| Direct silence | 4 s with ≥ 2 s of the peer's relay traffic since its last direct frame; else 20 s | path dies "silent" | libjuice needs 30 s (E2); 4 s as in direct-path.md 6.3. The relay condition keeps a path whose peer only stalled (a scene load: both paths fall silent together) |
| Direct open | 15 s | path dies "open_timeout" | direct-path.md 5.3 attempt time |
| Acknowledgement wait | 60 s for the oldest unacknowledged frame | link ends "ack_timeout" | the game's own heartbeat limit (multiplayer.md "Slow games"); catches a peer that never acknowledges |
| Peer silence | 60 s without any frame from the peer (it sends a keepalive every second) | link ends "peer_silent" | the same; also ends a link whose peer ended without its LEND arriving |
| Sequence space | `u32` | link ends "seq_exhausted" | 2 years at 60 frames a second |

Memory per link at rest: about 70 KiB (a 64 KiB ring and small tables). The ring grows to what is
retained (at most 8 MiB plus two frames) and shrinks back once empty if it grew past 1 MiB.

**Checks on what the peer sends** (each ends the link with LEND, reason in brackets, except where a
direct path is named): frames larger than 65536 (`frame_too_large`); shorter than their kind needs,
an empty LDATA (`malformed`); sequence number 0, a relay that skips a frame the receiver lacks or
repeats one, relay data after the peer said it sends directly (`bad_seq`); further ahead than the
window (`seq_ahead`); ACKs beyond what was sent, or a relay count beyond what was sent (`bad_ack`);
PATH(direct) twice or for more attempts than this side attached, PATH(relay) without PATH(direct)
or resending from beyond what this side has (`bad_path`); PROBE or PROBE_REPLY on the relay; PATH,
LEND, signalling or game frames on the direct path (`foreign_kind`); an unnumbered game frame on the
relay after the boundary (`plain_after_numbered`). An older ACK after a newer one, a reply of an
earlier attempt, and PROBE floods are ignored. Order breaks on the direct path cost only that path.

## 5. Tests and their numbers

`python -m k2c test unit` runs `tests/unit/test_links.py`, which builds the program and runs
`K2C.Links.Tests unit`: **51 tests, about 12 s** on this PC [V]. Other modes: `tables`,
`property <honest> <broken> [seed]`, `replay honest|broken|tight <seed>` (prints the event log),
`soak [hours]`.

### 5.1 Fakes

A clock the test moves; one-direction channels with a delay range, FIFO or not, loss and
duplication per frame, and blackholes (everything vanishes from a moment on, nothing closes); path
ends that open at a set time, fail (each end seeing it at its own time; frames arriving after that
are lost: a dying channel's tail), and tell the other end of a `Close` after a delay; a raw path
through which a test plays a hostile peer byte by byte; a pooled loopback for the allocation test.

### 5.2 Table tests (47)

- **Wire** (4): kinds beside the mod's own; plain before numbering, LDATA after (exact bytes); ACK,
  PROBE, PROBE_REPLY, PATH, LEND (exact bytes); overhead per frame and second.
- **The four cases of direct-path.md 6.3** and three more (9): start on the relay (plain frames,
  then numbering on each side at its own time); move to direct (relay 300 ms, direct 10 ms: the
  switch comes within the open time plus one PROBE round trip, direct frames wait in the reorder
  buffer for the relay's, nothing sent twice); direct fails mid-game (back on the relay in the
  first frame after the close, the frames in flight resent); direct goes silent (noticed after
  4.0-5.2 s on both sides; the game sees a stall of at most 5.4 s); silent one way (both sides on
  the relay within 6 s); direct comes back (a new attempt switches again, the dead path is
  refused); a peer whose game stalls 10 s keeps the direct path; a 4 MiB backlog resent on the
  relay never puts more than the window in the relay's queue; and case 1b below.
- **Bounds** (12): retained bytes and frames ("backlog"); relay window in frames and bytes; direct
  window and the channel's buffer; reorder bytes and the sequence window; a caller that takes
  nothing; the relay path's own queue; config that cannot work; a dead path never resumed; a path
  that never opens.
- **Hostile or broken peer** (21): ACKs of what was never sent (both counters); older ACKs
  accepted; sequence numbers far ahead (relay and direct, up to `u32` max); sequence 0; a relay gap;
  a direct gap, a lost tail, a lost first frame (path only); duplicate floods on one path; duplicates
  through claimed resend rounds; frames larger than allowed (both paths); five malformed frames;
  eight kinds on the wrong path; plain after numbering (signalling passes); six PATH misuses; a PROBE
  flood (≤ 5 replies in a second for 10000 PROBEs); a PROBE_REPLY of another attempt; never
  acknowledging (ends at 60 s, not before); silence (60 s); LEND; per-tick budget; relay lost.
- **Allocation** (1): two links exchanging 60000 frames of 200 bytes over pooled paths allocate
  0 bytes after warm-up.

### 5.3 Property tests (12000 schedules in the unit run)

Each schedule comes from one 64-bit seed: the base seed (fixed, `0x4B32432026120601`, or
`K2C_LINKS_SEED`, or the `property` mode's argument) plus its index, mixed. It draws 8-40 s of
traffic (small frames at up to the frame rate, medium ones, bursts up to 1.5 MiB in 64 KiB frames
paced on 1 MiB unacknowledged like WatchFeed), relay delay 2-550 ms, direct delay 1-140 ms, frame
rates 5-60 per side, game stalls up to 12 s, callers that stop taking frames for a while, when
each side starts numbering, and a succession of direct attempts with a fate each: fail, silent
both ways, silent one way, slowed to seconds, replaced while working, never opening, attached on
one side only, or living on. In 8 % of them the relay dies. A failure prints the seed, the scenario
and the replay command; `replay` prints every event.

| Kind | Schedules | Property checked | Result (unit run) [V] |
|---|---|---|---|
| honest | 5000 | each side is handed exactly the frames sent, in order, once, contents checked; no link ends (if the relay dies, both end "relay_lost" at their next frame); acknowledgements move again within 45 s whenever something waits; retained, reorder, output within bounds; the relay never holds more of a sender's data than its window nor more than 1 MiB / 1024 frames | all held: 4627 delivered everything, 373 ended with the relay; 3.6 million frames, 5.0 GiB, 9614 attempts, 24345 switches; longest acknowledgement wait 22.4 s, largest relay queue 524288 bytes of data |
| broken | 5000 | as honest, with paths that lose, duplicate or reorder frames mid-stream. A broken **direct** path must cost only the path (the full honest property); a broken **relay** may end the links, then both must end within 75 s and everything handed out before must be exact | all held: 3488 delivered everything; the 1512 that ended had a broken or dying relay |
| tight | 2000 | honest, with the smallest windows, buffers and per-tick budgets the config allows (relay window 1-31 frames, output 1-63 frames, 1-63 frames read per tick, ACK pacing 0-300 ms) | all held |

Also run by hand while writing this, all held [V]: 40000 honest + 40000 broken + 10000 tight from
the default seed (2 minutes), 30000 + 30000 + 7500 from base seed `0x1234ABCD`.

The property tests found three faults, now fixed and pinned by table tests:

- **Plain frames overtaken** (tight schedules): a side's last plain frames still in a slow relay's
  queue, its first numbered ones sent directly and arriving first. The receiver took the direct
  LDATA as the boundary, so the plain frames looked like a protocol breach and would otherwise have
  been delivered late. Now only the relay marks the boundary (test "case 1b").
- **A lost first frame on a direct path** (broken schedules): no gap check can see it, since the
  receiver does not know where the path's numbering starts. PROBE now carries the first and the last
  sequence number put on that path (test "a lost first frame is noticed by the next PROBE").
- The control buffer was one byte too short for the longer PROBE (every direct test failed at once).

### 5.4 Soak

Six simulated hours in the unit run (24 hours by hand: held, 2.5 s) [V]: host at 60 frames a
second, joiner at 30; ~30 packets a second each way of 20-300 bytes (5 KiB/s from the host,
3.3 KiB/s from the joiner), some up to 8 KiB, the host's bursts of 200-800 KiB every ~45 s (world
sync, a watcher's snapshot) in 64 KiB frames, the joiner's every ~10 minutes; a game stall of
2-8 s every ~5 minutes per side; relay 30-150 ms, direct 5-40 ms; each direct path lives 2-10 s
and dies (fails, goes silent both ways or one way, slows down, is replaced, never opens), the next
attempt 1-4 s later.

| | Host (A) | Joiner (B) |
|---|---|---|
| Frames sent / payload | 672589 / 342 MiB (16.2 KiB/s) | 323807 / 70 MiB (3.3 KiB/s) |
| Switches to direct / back / direct deaths | 1546 / 1545 / 1737 | 1546 / 1545 / 1649 |
| Overhead | 243 B/s = 1.47 % (156 headers, 87 control) | 162 B/s = 4.77 % |
| Resent after deaths | 94340 frames, 50 MiB | 44737 frames, 11 MiB |
| Largest retained | 1105503 B / 374 frames | 854922 B / 219 frames |
| Largest reorder | 529877 B / 10 frames | 305240 B / 14 frames |
| Largest delivered, not yet taken | 802700 B | 818883 B |
| Largest relay in flight | 524288 B / 317 frames (window 512 KiB) | 262144 B / 153 frames (window 256 KiB) |
| Largest direct in flight | 1104461 B (window 2 MiB) | 853857 B |
| Longest acknowledgement wait / delivery to it | 10.8 s / 13.1 s (with stalls) | 9.9 s / 12.1 s |

The relay's queue to one receiver held at most 311 frames and 524297 bytes, of which 524288 data.
The resent share is high only because the paths die every few seconds; in play a switch is rare.

## 6. Where it departs from direct-path.md section 6, and why

| Section 6 said | Built | Why |
|---|---|---|
| ACK: `u32` highest seq delivered (5 bytes) | plus `u32` LDATA frames received through the relay (9 bytes) | the relay window needs to know what left the relay's queue; "unacknowledged on the relay" overstates it while a hole waits and understates it when a frame arrived directly first and its relay copy is still queued |
| Relay pacing only for the resend after a death; 512 KiB / 512 frames | every LDATA on the relay is paced; host 512 KiB / 512, joiner 256 KiB / 256 | a burst on the relay can overflow the queue as well as a resend; the host's queue is shared by up to three senders |
| Direct sending "limited by unacknowledged bytes" | 2 MiB window plus nothing more to the channel above 1 MiB buffered | the number was open |
| PROBE: nonce and time (9 bytes) | plus the first and last seq sent on that path (17 bytes) | a direct channel that loses its first or its last frames is otherwise only found by the 60 s acknowledgement wait (found by the property tests) |
| Direct death: closed, failed, or 4 s without anything | 4 s only if the relay showed the peer alive over 2 s meanwhile, else 20 s; plus "out_of_order" and "lost"; and a keepalive ACK on the relay every second | a peer whose game stalls (loading) is silent on both paths; with a plain 4 s rule every scene load would cost the direct path and one of the 10 attempts |
| A breach on the direct channel is a framing error of the peer (9.3) | an order break (gap, repeat, reorder, loss) costs only the path; malformed, oversized, wrong-kind frames end the link | the relay can carry on and a resend repairs the hole; whatever a channel does to order cannot invent data |
| Receiver step 4: plain frames until the peer's first LDATA, then a plain frame is a framing error | the boundary is the first LDATA **or PATH on the relay**; direct LDATA before it waits | as written, the first LDATA could arrive directly ahead of plain frames still queued on the relay (found by the property tests) |
| ACKs on the direct channel while healthy, else the relay | on the path the data came on, both if both | one-way death: ACKs for relay data sent directly into a path that no longer delivers |
| Reorder buffer 8 MiB / 8192 frames | the same, plus: no seq 8192 or more ahead; each path strictly increasing (skipping only delivered frames); PATH alternating and only for attached attempts; duplicates per round bounded | turns "hostile peer" into exact checks instead of only a memory cap; a duplicate flood ends at its first frame |
| A peer that does not acknowledge 8 MiB is lost | also: 60 s without any acknowledgement progress, 60 s without any frame, and LEND so both sides end together | at a few KiB/s, 8 MiB takes half an hour |
| (not covered) | delivered frames the caller has not taken: above 4 MiB the link stops reading | back-pressure instead of growth |
| `seq` space: no wrap handling | ends "seq_exhausted" | defined outcome |
| — | LEND (`0x27`) | the other side ends at once instead of after 60 s |

Unchanged: kinds `0x21`, `0x23`-`0x26`, 5 bytes per frame, cumulative ACKs every 100 ms or 64 KiB,
PROBE every second, 4 s as the usual detection time, resend everything unacknowledged on the relay
after a death, a dead path never resumed, the host alone deciding when to attempt, the relay
deciding membership.

## 7. The wiring step (planned here; as built in 7.1)

Section 6.1 counted eleven `SendBinary` call sites and one `TryDequeue`; at the time of writing
they are (line numbers of this branch):

| Call site | Today | Then |
|---|---|---|
| `RelayConnection.cs:329` `Pump` | `_client.TryDequeue(out item)` | items from a merged source: relay control items as they come; each binary item goes to `PeerLinks.Route(peer, data)` (false: no link for it, drop as today); after the relay items, `PeerLinks.Tick(now)`, then each peer's `TryTake` produces binary items in its order. `PeerJoined` (host) and `Joined` (joiner, peer 0) → `PeerLinks.Add`; `PeerLeft` → `PeerLinks.Remove(peer, drainFirst: true)` first, its frames handed out, then the item; `RoomClosed`/`Closed` end all links |
| `RelayConnection.cs:484` `Flush`, `:498` `SendControl` | `_client.SendBinary(_peer, frame)` | `links.Get(_peer).Send(frame)` |
| `Session.cs:710` (HELLO to a watcher), `:894` and `:957` (ROLE_REPLY), `:1054`, `:1068`, `:1076` (cheat frames) | `_client.SendBinary(peer, frame)` | the same through the peer's link. `:894` and `:957` may go to a peer whose link is still plain: fine, `Send` then sends it plain |
| `WatchFeed.cs:169` (WATCH start), `:185` (WATCH end), `:316` (`Send`) | `_client.SendBinary(w.Peer, frame)` | through the watcher's link; `Drain` also stops while `UnackedBytes` of that link is above 1 MiB (direct-path.md 6.5) |

What else must change:

- **Item shape.** A delivered frame is `(array, offset, count)`: the LDATA header stays in front.
  Either `RelayClient.Item` gets `Offset`/`Count` and `RelayConnection.HandleBinary`, `Hold`,
  `Feed.Receive` and the `Framing` readers use them (they already take offset and count), or the
  pump copies (one allocation per frame, as `RelayClient` already does).
- **Fragment size.** `Framing.Split` must cut at `LinkWire.MaxFrame` (65531) instead of 65536
  (`PacketBatch.TakeFrames`, WatchFeed's batches). Safe for older peers too: the reassembler takes
  pieces of any size.
- **LINK_CAPS** (signalling, direct-path.md 5.2): the host sends it after ROLE_REPLY; the joiner
  answers and then calls `EnableNumbering`; the host calls it when the joiner's CAPS arrives. Send
  CAPS with `SendSignal`; signalling frames come out of `TryTake` like plain frames, at any time:
  `Framing.IsControl` must include `0x20` and `0x28`-`0x2F` so they bypass the hold queue, and
  `HandleBinary` must hand them to the session's signalling, not drop them.
- **Configs.** `LinkConfig.ForHost()` on the host's links, `ForJoiner()` on the joiner's.
- **Clock.** One monotonic millisecond clock (a `Stopwatch`), the same for every link of a session.
- **Link end** (`Ended`, `EndReason`): host: as a peer fault today (`OnPeerFault(peer, "link:" +
  reason)`: refuse and kick, or send a watcher home "failed"); joiner: the session ends,
  `connection_lost` for backlog, ack_timeout, peer_silent and relay_lost, `protocol_error` for the
  rest.
- **The direct path** as an `ILinkPath` over `RtcNative` (E2) and later the jslib: `IsUp` from the
  open and closed events, `Buffered` = `k2c_rtc_buffered`, `Send` = `k2c_rtc_send` (false when
  refused), `TryReceive` copies each message event into a new array, `Close` = `k2c_rtc_close` and
  destroy. One object per attempt; `AttachDirect` when the signalling of an attempt completes;
  after `DirectState` turns `Dead`, the attempt schedule of direct-path.md 6.3 decides the next.
- **`net_path`** (direct-path.md 8.3): `kill_direct` closes the path object; `blackhole_direct`
  needs a test switch in the `ILinkPath` implementation (drop what it sends and receives).

Open questions for that step:

- Pump order between peers: the link hands out each peer's frames in order, but frames of
  different peers are no longer interleaved in relay arrival order. Nothing today depends on that
  (each peer's frames go to its own handler) [U: to check in `Session` while wiring].
- `peer_joined` precedes any binary frame of the new client (services/relay/PROTOCOL.md 3) [V], so every
  binary item has a link to go to; a binary item from the host before `joined` cannot happen.
- Whether the 1 frame/s keepalive per link should pause while a peer is plainly idle (it costs
  ~10 B/s per link on the relay).
- How many PATH switches the network panel should count as "flapping" for the status line.

### 7.1 As built (E6)

The wiring is done (`port/mod/K2C.Mod/Net/Direct/NetLinks.cs`, `RelayConnection.Pump`/`SendTo`,
docs/port/multiplayer.md "Direct path"). Where it went otherwise than the list above:

- **Item shape**: the pump copies (one array per numbered frame, as `RelayClient` makes one per
  received frame); `RelayClient.Item` is unchanged.
- **Signalling frames**: `Framing.IsControl` is unchanged. `RelayConnection.Deliver` takes
  `0x20` and `0x28`-`0x2F` aside before anything else (before the hold queue, the watcher feed
  and `HandleBinary`) and gives them to `NetLinks.OnSignal`; a malformed one counts as a framing
  error of the peer. Changing `IsControl` would have sent them through `HandleBinary`'s session
  path, which an older build's copy of that code also runs.
- **Link end, joiner**: `relay_lost` (and `closed`, `peer_ended:closed`) needs nothing: the
  relay's own end follows and ends the session with its own error. `backlog`, `ack_timeout`,
  `peer_silent` and every `peer_ended:<x>` other than closed end with `connection_lost`, the rest
  with `protocol_error`.
- **Session end**: `NetLinks.Shutdown(tellPeers: true)` before the connection is dropped: every
  native connection is freed, each link sends LEND "closed".
- **`net_path`**: `close`, `blackhole` with a direction (`in`, `out`, `both`), `restore`, `retry`,
  `close_on_burst`, `status` (docs/port/automation.md). The switch is in `DirectPath`, the `ILinkPath`
  over the binding, so the link itself is not touched by tests.

Answers to the open questions:

- **Pump order between peers**: nothing depends on it. Each peer's frames go to their own
  handler (the game's connection for the player, `WatchFeed.Receive` for a watcher, the session
  frames by peer number); `DeliverLinks` empties the links peer by peer, each in its order. The
  only cross-peer order that matters, a control item after the binary items the relay delivered
  before it, is kept: the links are emptied before every control item is handled.
- **`peer_joined` before binary frames**: held in the runs; a binary item without a link is
  dropped and counted in `messages_dropped`, which stayed 0 in every run.
- **Keepalive**: kept at one per second while numbering. 10 B/s per link on the relay is far
  below the game's own heartbeat traffic, and pausing it would weaken the "peer alive on the
  relay" evidence the direct death rule uses.
- **Flapping**: not counted in switches. The panel shows a path only after it lasted 3 s, and the
  label changes at most once per 10 s (`PathLabel`); a path that comes and goes reads as the relay.
- Also new: the host's per-peer `LinkConfig.ForHost()` relay window keeps a world-sync burst
  that loses its direct path from overfilling the relay's queue for that receiver: in the rig
  test the relay's fullest send queue stayed at one 64 KiB frame while a watcher's world sync was
  moved from a closed direct path back onto the relay (`DirectSwitching`).

## 8. What is unverified

- Everything with real paths: not run against the shim, a browser, the relay, or a real network.
  The simulated relay is a FIFO with a delay range; the real one adds TCP behaviour and its
  1006 drop. Detection times (4-5 s silence, one frame after a close) are simulated [U].
- Inside the mod build: the sources compile with the mod's language level and target
  (netstandard2.1, C# 9, warnings as errors) in `tests/unit/links/lib`, but the mod itself was not
  built (it needs the game's assemblies); IL2CPP was not run. The code uses no reflection, LINQ or
  expression compilation; its only generics are `Func<>` delegates and a `Dictionary<int, …>` [U on
  device].
- CPU on a phone: measured only on this PC (about 1 µs per tick with nothing to do; the 24-hour
  soak of 4 million frames ran in 2.5 s).
- The wiring's open questions above (answered in 7.1).

Since E6 the link runs inside the mod on the Windows rig, over the real library on loopback and
the local relay (docs/port/multiplayer.md, "Direct path", "Tests"); the points above about real
networks, browsers, IL2CPP and phones still stand.
