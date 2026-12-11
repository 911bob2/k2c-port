# Decisions

Each entry: what was decided, why, and what would make us revisit it. Newest last.

## D1. Source build and approach: macOS Steam depot bytecode, compiled with IL2CPP for arm64

**Decision.** The port is built from the Steam **macOS** depot (701162), which is a Mono build: the game
logic ships as .NET bytecode (`Data/Managed/*.dll`). The pipeline feeds those assemblies to Unity's own
UnityLinker and IL2CPP for Android arm64 and pairs the result with Unity's stock Android player for the
same engine version (6000.3.8f1).

**Why.**
- The Steam Windows build is IL2CPP: machine code for x86-64. Getting that onto arm64 needs binary
  translation, which is slow (best published static translators report about 2.5x native run time and
  do not handle C++ exceptions) and was ruled out by the performance requirement.
- The macOS depot is the same game version as Windows (2.5.0) and the same engine version as the
  official Android release, and its bytecode is complete (26,512 method bodies in `Assembly-CSharp.dll`,
  plus the pre-generated `Haglet-Assembly-CSharp-02.dll`).
- IL2CPP ahead-of-time compilation is how Unity itself produces Android arm64 builds, so the output is
  native code, not an emulation or translation layer.
- The game selects platform behaviour at run time (`Application.platform`, `Input.touchSupported`), so
  desktop-compiled bytecode takes the mobile and touch paths on an Android engine.
- There is public precedent for this exact route (portmaster-unity, MIT), used here as a reference
  recipe, not as a dependency.

**Revisit if.** IL2CPP for 6000.3.8f1 cannot be driven outside the Unity Editor, or the desktop bytecode
depends on behaviour that cannot be patched for Android.

## D2. The official Android APK is a benchmark baseline only

**Decision.** The Play Store build is never unpacked, inspected, modified or used as a source of code or
data. It is installed unmodified on the test device and measured from the outside (frame timing, memory,
start-up time) for the performance comparison.

**Why.** It carries Google Play's PairIP protection; the project does not touch it. All code and data
for the port come from the user's own PC copy.

**Consequence.** Android-format game data cannot be taken from the APK, so the pipeline has to convert
desktop player data for the Android player (see D4). Earlier exploratory artifacts derived from the APK
(under the gitignored `game/android/` and `analysis/android/`) predate this rule and are not used.

## D3. Multiplayer transport: the game's own netcode over a WebSocket relay with join codes

**Decision.** Keep the game's host-authoritative netcode and its Unity Transport connection untouched,
bound to loopback. An in-process bridge forwards those datagrams over a WebSocket to a small relay
service; the host receives a short join code, and clients join with it.

**Why.**
- The game already contains a direct-IP transport (`CustomNetworkConnection`, UDP port 37200) that needs
  no platform service. Reusing it avoids re-implementing gameplay synchronisation.
- Phones on mobile data sit behind carrier NAT, so both sides must connect outwards to a relay.
- The relay has to work behind Nginx Proxy Manager, which proxies HTTP and WebSocket; a WebSocket relay
  needs nothing but an ordinary proxy host with WebSocket support enabled.
- WebSocket is ordered and reliable, so the game's own reliability layer simply never has to retransmit.

**Revisit if.** Head-of-line blocking over TCP makes play noticeably worse than UDP; then add an
optional UDP path for networks that allow it.

## D4. Game data comes from the desktop build and is converted for the Android player

**Decision.** Use the desktop player data from the user's Steam copy and convert it at build time
(build-target field, graphics API list, shader programs, texture formats where needed). Which desktop
depot supplies the data (Windows, macOS or Linux) is decided by which graphics APIs its shaders cover;
this is being researched and will be recorded here.

**Why.** D2 rules out the APK's data. The engine version matches exactly, which is the main requirement
for a player to accept data built for another target.

## D5. Tooling languages

- **Orchestration and tests:** Python (standard library first), one entry point `python -m k2c`.
- **Bytecode patching:** C# with Mono.Cecil, built with the .NET SDK. Mod code is original C# compiled
  against the user's own assemblies at build time; no game code is stored in the repository.
- **Relay backend:** Go (static binary, small container image, standard-library HTTP).

## D6. Repository hygiene is enforced, not trusted

**Decision.** A guard (`python -m k2c guard`) runs as a pre-commit hook and in the test suite. It rejects
game binaries, extracted assets, built APKs, signing keys and decompiled source by path, extension,
file signature, size, and similarity to the text taken from the game that is on the machine.

The similarity check covers text files of every kind, not only C#. A file is refused when most of its
significant lines are found in an index of game text, built from three local places: the decompiled
source and other dumps (`analysis/`), the shader text extracted and translated from the game's shader
data (`work/shaders/`), and the plain text inside the game's own data files (text assets and
configuration in `*.assets`, `level*`, `StreamingAssets`). The index is cached in
`work/guard-index.bin` and rebuilt when one of those files changes. Three formats that only exist as
tool output made from the game are refused by their first lines: IL2CPP's C++, Unity assets in text
form, and decompiler output. On a machine without a game copy the index is empty and only the other
rules apply. The folders `analysis/android` and `game/android` are never read (see the constraint on
the official Android package).

Exceptions are listed in `.k2c-guard-allow` with the file's hash and the reason. There is one: the
Metal programs written for the shader tests use the declarations that Unity's shader compiler
prescribes, which are the same in every shader, the game's included.

**Why.** The repository is meant to be shared publicly and must contain only original code.

## D7. Player count: two monarchs, plus a third participant who watches

The game is built for two monarchs (host plus one remote player). A host plus up to two others was the
aim. Reading the game's code shows every layer assumes exactly one remote peer: the transport
accepts one connection, the router rejects a second client, object ids are split into a host half and a
client half, and players, cameras, statistics and the save format all have exactly two slots (about a
hundred source files). A real third monarch is therefore a rewrite of the game's co-op, not a patch.

What the netcode allows, and what the port now does: a third participant joins with the same code and
**watches**. The host's game never learns of it; the mod answers its join itself with a snapshot of the
world and then sends it the same message stream the playing client gets, plus the playing client's own
messages. The watcher sees the kingdom, both monarchs, day and night, coins and enemies; it has no monarch
and cannot act. It can only watch a session that has a playing client, because the game streams nothing
until a client has caught up (docs/port/multiplayer.md, "Watching"). The watcher is additive and off the
two-player path (rooms simply allow a third peer).

Proof: a three-instance soak (host, playing client that rides and pays, watcher) compares both remote
peers' state hashes with the host's for 15 minutes: 450 pairs each, 0 mismatches.

## D8. IL2CPP build: Unity 6000.3's own tools, low stripping, NDK r27c

- The editor install's `il2cpp.exe` and `UnityLinker.exe` for 6000.3 are ordinary .NET programs that run
  from the command line on Windows without starting or licensing the editor. The prior-art project had
  to mix in an older converter because it builds on Linux hosts; that is not needed here.
- Assemblies: the game's own and its packages' from the macOS build, the UnityEngine modules from the
  Android player (not the desktop ones), the `unityaot-linux` class libraries (what an Android IL2CPP
  build uses) instead of desktop Mono's.
- UnityLinker runs with the conservative rule set and every non-class-library assembly as a root, so
  game code is kept whole (it resolves types from strings) and only unused class-library code is removed.
- NDK r27c (27.2.12479018): the stock `libunity.so` carries a note saying it was built with it.
- Checked without a device: metadata version 39, all 234 `il2cpp_*` functions the stock player looks up
  are exported, only system libraries are needed, load segments are 16 KiB aligned.
- Result on this machine: 135.6 MB `libil2cpp.so` in about 4 minutes (24 threads).

## D9. Packaging: one APK, written by our own zip writer, no Gradle, no OBB

- The converted data is about 2.6 GB, so the APK is about 2.9 GB. Android does not read zip64 APKs, but a
  classic zip may be almost 4 GiB. Python's `zipfile` refuses to write a classic zip past 2 GiB and
  `zipalign` is unreliable there, so `k2c/zipwriter.py` writes the archive, streaming, with the entry
  alignment `zipalign` would produce. `apksigner` signs it (v2 and v3) with the alignment preserved.
- Verified on the Android 16 emulator: the 2.94 GB APK installs, and the stock player reads the game
  data and the native libraries straight from it.
- One file is what a user without a PC can install. An OBB would need a second file in a folder that
  recent Android versions do not let file managers write to.
- The Java side is three things: Unity's `classes.jar` and stock activity from the user's Unity install
  (the activity is compiled at build time), and the port's own small activity. `javac`, `d8` and `aapt2`
  build them; there is no Gradle project.
- If a device turns out to reject an APK above 2 GiB, the fallback is compressing textures or split APKs.

## D10. Data files: own layout-preserving rewriter, UnityPy only for type layouts

- `k2c/sfile.py` reads and rewrites Unity's serialized files. Writing an unmodified file back is
  byte-identical for all 19 data files of the game; that is the basis for trusting edits.
- UnityPy (MIT) is used only as the database of class layouts for this Unity version. Each typed edit
  first re-encodes the untouched object and refuses to continue unless the bytes match, so a layout that
  does not fit is reported instead of corrupting data. (That check already caught one: PlayerSettings is
  four bytes off in the database, and the converter therefore never edits it.)
- The macOS data is the base because it is the data that matches the macOS assemblies; the Windows
  build's data contains objects for console scripts that the macOS assemblies do not have.

## D11. Shaders: translate the Metal programs to OpenGL ES 3 (unless the Linux depot makes it unnecessary)

The macOS build carries Metal programs only and the Windows build Direct3D programs only; Android needs
OpenGL ES or Vulkan. The Metal programs are source text produced by Unity's own cross-compiler, so they
are translated to GLSL ES program by program, keeping variants and keywords as they are. Unity's own
resources, which contain the same shaders compiled for both APIs, serve as the reference for the
translator. If the Steam Linux depot turns out to contain OpenGL or Vulkan programs, those replace the
translation: the question is open until that depot is checked (D16 later made it unnecessary).

## D12. Multiplayer transport, revised: the game's connection interface directly over the relay

D3 planned to keep the game's UDP transport and bridge it to the relay. Reading the game's code showed a
better seam: the router talks to a small connection interface (send a coded message, poll, register handlers,
connect and disconnect events), and the implementation the PC game ships with is the message-based Steam one.
The UDP implementation appears unused and has a suspect chunk size. The port therefore implements that
interface directly on the relay's WebSocket: no local UDP sockets, no second reliability layer, large
messages split and reassembled by the transport itself. Rooms are created for two peers (D7).

## D13. Saves travel as an archive of the game's own files; export and import live outside the game

The game's save is one gzip-JSON file with nothing device-specific in it, and the port runs the PC build's
code, so nothing needs converting: a `.k2csave` archive is the save files unchanged plus a manifest with a
checksum per file (docs/port/saves.md). Export and import are a small native screen with its own launcher entry
rather than entries in the game's menu: it works when the game is not running, it uses the system document
picker (no storage permission), it can stop the game before replacing files, and it does not depend on the
game's UI code. The same archive code exists in Python for the PC side; the two are tested against each
other on a desktop JVM. The game does not re-check DLC ownership for a campaign that is already under way,
so the mod's `CampaignGuard` consults the same owned list when a save is loaded. It does not migrate
saves or grant campaign progression.

## D14. Mobile code paths missing from the desktop bytecode are restored in the mod

The desktop build was compiled without the mobile branches (the biome select switches its touch buttons off
unconditionally, the network panel is never configured, the render scale and touch setup that remain are
run-time checks). Rather than looking for the official Android build's code, which is off limits, the port
restores the behaviour in its own mod from what the desktop code still contains: touch handlers, touch
buttons and scroll handlers exist in the scenes and classes, only the switches are gone. The game's own
"direct connect" panel (text field, connect button, "allow joining" toggle) becomes the join-code UI.

## D15. Device tests drive the game through its own input path and count real time

One in-game day is four real minutes. The device run therefore uses a time lapse for the "five nights"
check and a 30-minute soak at normal speed that itself spans seven more nights. Scripted riding goes
through the game's on-screen-controls input device, not by moving objects. For the unattended soak the
monarchs are made invulnerable with the game's own debug switch; without it an idle monarch loses the crown
within a few nights and the run would test the game-over screen instead of 30 minutes of play.

## D16. Graphics path: OpenGL ES 3 today, Vulkan programs being added; what the emulator numbers mean

**Observed (2026-12-05, from outside only).** Android keeps per-app driver statistics
(`adb shell dumpsys gpu`). For the official game they show a Vulkan device and swapchain and no
OpenGL ES context; for the port an OpenGL ES context and no Vulkan. So the official game renders
with Vulkan and the port, with the programs of D11, with OpenGL ES 3.

**Why that matters on the emulator.** The SDK emulator sends OpenGL ES calls to the host through a
transport named in the AVD's `config.ini` (`hw.gltransport`). With the default `pipe` every batch of
calls is a kernel round trip; the port's render thread spent its time there. In the same scene, on
the same host load:

| | median frame | 1% low |
|---|---|---|
| port, GL ES over `pipe` | 86.7 ms (11 fps) | 6.7 fps |
| port, GL ES over `asg` | 30.9 ms (39 fps) | 18.9 fps |
| official game (Vulkan) | 16.7 ms (locked at 60) | 43.4 fps |

The test AVDs are therefore run with `hw.gltransport=asg`. The remaining factor of two is OpenGL ES
through the emulator's host translator against Vulkan; it says little about a phone, where both
drivers are native and this game's load (about 120 draws a frame) is small.

**Decision.** The acceptance benchmark is the one on the physical device (both games on
the same device); the emulator numbers are kept as a development aid, not as evidence. Because the
official game is on Vulkan, the port has Vulkan programs as well: the translated programs are
compiled to SPIR-V and stored the way Unity's own Android resources store theirs (the layout was
derived from those resources; details in `docs/port/shaders.md`). The build lists Vulkan first and
OpenGL ES 3 as the fallback, which is the order Unity itself uses on Android; this is the default
of the normal build (`--graphics gles3` builds for OpenGL ES 3 only, and the app can be
started with OpenGL ES forced for a comparison).

**Result on the emulator (2026-12-05, same scene, runs back to back).** Port on Vulkan: median
18.0 to 18.4 ms. Official game: 19.3 to 20.8 ms. Port on OpenGL ES from the same APK: 49.5 ms.
The Steam Linux depot is no longer needed for this (D11); it would only be a reference to compare
against.

**Limit kept.** Looking at the official game stops at what the system reports about it (driver
statistics, frame timestamps, memory, its own screen). Its package is never opened.

## D17. The automation gate on a device holds a hash, and unauthenticated clients get almost nothing

A security review pointed out that `debug.*` system properties can be set only through adb but read by
every app, and that every app can connect to a loopback port. The property therefore holds
`<port>:sha256=<hash of the token>`; the client presents the token (`port/mod/K2C.Mod/Automation/Gate.cs`,
`port/android-shell/java/org/k2c/port/AutomationGate.java`, `k2c.automation.gate_value`). The plain form is refused
on Android and remains for the desktop rig, where the value is an environment variable of the game
process. The saves screen's test actions need the token too, a fresh one per call. Before a client has
shown the token the server reads one short line from it, gives it ten seconds and one of four waiting
places (`Server.cs`). Details in `docs/port/automation.md`.

## D18. Optional extras live behind toggles on a "Mod" page in the game's own options

The extras: coin and stamina numbers, a zoom setting, and a cheat console that only a host can
enable and that marks the campaign as cheated. It is called the "debug console" (as other ports of
games call theirs); that is what the game and the docs call it,
while the code and the network frames keep the word "cheat". Where to put their
switches was open (a launcher screen before the game, or inside the game).

**Decision.** Inside the game: a "Mod" page in the options menu, built from the game's own menu
pieces like the network panel. It applies settings live, is the same on PC and phone, and needs no
second app screen. Every extra is off by default, so an untouched installation looks and plays like
the stock game. Extras must be local display or go through the host's authority, because online
co-op compares state hashes. They do not configure DLC ownership.

Settled while building them (2026-12-05):

- **Numbers.** Coins (and gems) and the steed's stamina are drawn under the coin pouch, read from
  the local monarch only. Drawn at the size of the game's own pixels they were about 1 mm high on a
  phone, so their size is a setting of its own ("Number size").
- **The pouch itself.** It looks small on a phone. The official mobile game draws it at the same
  place and size (compared on the emulator, both at 2400 x 1080), so the port matches the official
  look and a bigger pouch would be a further option, not a missing mobile feature.
- **Debug console: who.** The host's switch ("Debug console" on the Mod page, not saved, it belongs
  to the campaign being played) allows the console for the two monarchs. A watching third participant cannot use it: a
  room code should not be enough to change, and mark, someone else's campaign. The host runs every
  command, so the game's own replication carries the result and the hashes keep matching.
- **Debug console: the mark.** The game's save has no field for it, and the save has no stable campaign
  identity to key a separate file on. The mark is an entry in a list of keys the campaign already
  carries (the oracle hints it has shown), which the game only adds to and looks keys up in; it
  travels with the campaign through every save, export and platform. It is a record, not a
  protection: anyone can edit their own save file.
- **Debug console: what.** A closed list (coins, gems, invulnerable, infinite money, skip to dawn or
  dusk).
- **Versions.** The network tag stays `m1`: a peer built before the cheat frames ignores them and
  never sees the console allowed. The one cost, documented in docs/port/debug-console.md: under "infinite money" an
  older client still pays from its own purse.

## D19. The official game stays unmodified, also for testing

The question was whether the official Android game could be patched (its protection bypassed) to hook
it for tests, benchmarks and tracing.

**Decision.** No. A build with its protection removed is no longer what players run, so it is not a
baseline; removing a third party's tamper protection is not clearly lawful and is not something this
project does; and it is not needed. What was missing is covered from outside: `bench compare
--by-hand` for bringing the official game into a campaign, Android's system tracing for where its
frame time goes, and injected touch events for driving it. The port keeps its own test hooks (the
automation channel).

## D20. Timing on an emulator is recorded with the PC's state, and the benchmark takes turns

Three suites failed while a 3D game ran on the same PC (2026-12-05): the touch
start (`device`), the soak's frame pacing (`device-soak`) and the benchmark's 1% low (`bench`). The
question was whether that was the PC or the port.

**What was measured** (`k2c/hostload.py` beside the frame times, one sample a second; the PC: 12 cores,
32 GB of memory, one large graphics card):

| The PC | The port on the emulator |
|---|---|
| a 3D game in a menu: graphics card 24 % busy, 2.7 GB of memory free | 50 fps, median frame 17.1 ms |
| a 3D game in a match: card 86 to 94 % busy, 1.3 to 2.0 GB free, about 100 hard page faults a second | 22 to 30 fps, median 31 to 40 ms, from the second the match began |
| card free again (23 %), but 0.4 to 0.7 GB free and 1,300 to 2,600 hard page faults a second | about 21 fps, at one point 3 to 15 |

- **It is the PC, not the port.** The unmodified official game, which holds a median frame of
  16.9 ms on the quiet PC, ran at 11 to 27 fps (median 17.8) in six 25-second captures under this
  load. (The port's captures of that run do not count as a comparison: it had come back from
  behind the other game showing its pause menu, see below.)
- **The graphics card.** The emulator draws on the PC's card. A game in a match keeps it about 90 %
  busy, and the emulator's frames wait for it; nothing else changed in the second the frame rate
  halved.
- **Memory.** 57 of 59 GB of commit were in use. The WSL/Docker virtual machine went from 4.5 to
  9 GB and back within minutes; each time it grew, Windows took memory from everything else (the
  emulator's share in memory fell from 3.7 to 2.5 GB), and what was taken has to be fetched back.
- **Not the processor.** About half of it was busy. Raising the emulator's processor and
  graphics-card priority changed nothing measurable; pinning it to the cores the other game did
  not use helped until Windows parked those cores, then made it worse. Neither is kept.
- **One fault of the test routine**, which the stutter exposed: its swipe over the biome carousel
  was exactly two steps long (one turn on a smooth device, two on a stuttering one), and a swipe
  that falls into one long frame is not seen by the game at all. Either way the carousel left the
  intended base biome; recovery now uses the reported biome index rather than depending on a promotion.

**Decision.**

- Every timing measurement is stored with what the PC was doing meanwhile, and its report says so
  in a line: processor, parked cores, memory, hard page faults, graphics card and who uses it, the
  emulator's own share. A failure can then be read instead of guessed at.
- The benchmark measures the two games in turns (six rounds, who goes first alternating), both
  in memory throughout. A load that comes and goes then lands on both, and the comparison, which
  is what the acceptance rule is about, does not depend on which minute each game happened to
  get. The same goes for a phone that warms up during the run. Two things this needs: the port
  saves and shows its pause menu when it is sent behind another app (its own design for leaving
  the game, port/mod/K2C.Mod/Android/AppLifecycle.cs) while the official game resumes straight into
  its scene, so before each of the port's turns that menu is closed with the back key; and
  frames are counted from when the game in front draws again, not from when it was asked to.
  With an emulator, a round during which something pressed on the PC is set aside and another
  one measured in its place, up to three times the rounds asked for, so a match on the PC costs
  time instead of deciding the result. If the PC was busy almost throughout, all rounds count
  and the report says that the numbers are the PC's: under a load as heavy as the one above the
  1% lows of both games are a few frames a second and their ratio is mostly chance.
- The soak looks at the frames five times instead of once. Every look taken while nothing pressed
  on the device has to be on time. A look taken while another program had the PC's graphics card
  or its memory is listed but does not count against the game; if every look was like that, one
  of them on time still passes, and none on time fails with what the PC was short of. On a
  physical device no look is ever set aside.
- The touch routine swipes one and a half steps, slowly enough to span several frames, swipes
  again when the game did not react, treats two turns from one swipe as a failure, and turns the
  carousel back to the first biome before it chooses.
- One test run per device at a time. A soak lost its connection after thirty minutes because a
  second test run had picked up the same emulator, set the automation gate to its
  own token and stopped the port; nothing reported that as a collision. A suite that drives a
  device now holds a lock for it in the per-user folder all checkouts share, and a second run
  says who has the device and waits (`k2c/devicelock.py`).
- Nothing on the PC is changed for the tests: no priorities, no affinities, no settings of
  Windows, WSL or Docker. What helps is up to whoever runs the tests: a frame-rate cap in other
  games (leaves the card room), less memory for WSL or fewer things open, or the emulator on the
  PC's second (integrated) graphics adapter through Windows' per-program graphics setting.
- The numbers that count are a phone's, where none of this applies.

## D21. Superseded

D21: superseded by the public design (D34, the open relay; D35, the browser game from a file the
player picks; D39, optional accounts for cloud saves).

## D22. A direct path between players: planned for a public release, the relay stays the way in

**Question** (2026-12-05): is the multiplayer peer to peer, and should it try that first and fall back
to the relay?

**Today.** No. Every packet goes through the relay (D3, D12). For players near the server that costs a
few tens of milliseconds, and the game sends only a few KiB a second. For players far from it the
detour is the whole delay: two players in Australia would send every packet to a server in Europe and
back, when they could be 20 ms apart.

**Status.** Planned for a public release when this was written, then taken up; it needs a UDP port
on the server (D24). Research: docs/research/direct-path.md.

**Direction (not built).** Players connect through the relay as now and play at once. The relay passes
their connection offers along, the game moves to a direct connection when one comes up, and it stays
on the relay when none does (carrier NAT on mobile data, networks that block UDP). Not "direct first,
then fall back": every join would wait for an attempt that often fails, and the relay is needed for
the introduction anyway.
- The direct path has to be WebRTC data channels. It is the only direct connection a browser can make,
  and it brings encryption and NAT traversal with it. A reliable ordered channel behaves like the
  WebSocket, so the game's connection interface (D12) stays as it is.
- To find out before building: a WebRTC implementation that works in the IL2CPP build on Android (a
  native library has to be built from source; a managed one is unproven under ahead-of-time
  compilation); the move from one path to the other without losing or repeating a message; a STUN
  service (a UDP port on the server, or someone else's server); how to test NAT behaviour unattended.
- What it costs: players see each other's address (the relay hides it today), two paths have to be
  kept in step, and the watcher (D7) needs its own direct link to the host.
- Distance alone is also solved by relays in more places, or by a group running its own (one
  `docker compose up`).

## D23. Two builds: Android and the browser; the desktop program is a test rig only

There are two builds, browser and Android; a player on a PC uses the browser; no PC build with our join codes is needed. The Steam game itself cannot join: its connection is
Steam's lobbies and transport.
- Nothing for the PC is shipped or described to players. The patched game on Unity's desktop player
  ("the rig") stays what it was built as: the way the tests run two or three games on one machine.
- Saves made by the Steam game are still imported; that is a file, not a build.
- Android and the browser run the same game code and mod and are let into one room when the game
  version and the network version match; the platform is not asked. Proven so far: rig with rig, and
  the port on the Android emulator joining a rig. To prove: browser with rig, Android with browser.

## D24. STUN: a small server of our own, shared, on a published UDP port

STUN needs one published UDP port on the server, so the service has to be safe on its own; one STUN
service can serve several applications.

- **Own responder (`services/stun/`), not coturn.** Answering "which address do you see me as" is about 150
  lines; coturn is a TURN server with accounts, relaying and a large surface, and none of it is
  wanted. No TURN at all: when two players cannot connect directly, the relay carries the game.
- **What makes the open port safe** is in the program and its container: only requests are answered
  (never responses, so two servers cannot be set against each other), an answer is at most 44 bytes
  for a request of at least 20, one source gets 30 answers at once and 5 a second, all sources 2000 a
  second, requests "from" a system port get none, the limiter's memory is bounded, no address is
  logged; scratch image, non-root, read-only, no capabilities, 64 MB, on no other service's network.
- **Shared by design.** STUN has no accounts and no state and cannot tell applications apart; each
  application lists the same `stun:<host>:3478`. Distance does not matter: it is asked once or twice
  per connection.
- **IPv4 only.** Docker forwards IPv4 datagrams with the sender's address intact but hands IPv6
  through a proxy process, and the server would report the proxy's address. A device with only IPv6
  has no NAT to look through.
- **Checked from outside** (2026-12-05): asked by address and by name it reports the public address
  of the asking network; Chrome 156 gathers a server-reflexive
  candidate through it; of 200 requests sent at once 30 are answered; junk, a response and a request
  without the magic cookie are not answered.

## D25. On the emulator the two games are compared as the same kind of machine code

**Found** (2026-12-06). The test emulator's system image is x86_64 and runs arm64 apps by
translating their code as it runs (`ro.product.cpu.abilist` is `x86_64,arm64-v8a`, the bridge is
`libndk_translation`). The official game ships arm64 code only, so it has always run translated
there, while the port's emulator build is x86_64 and runs natively. Every comparison on the
emulator until this day (the numbers in D16 and D20, and the `bench` suite's) therefore flattered
the port. Memory shows it most plainly: 767 MB against 1,030 MB with the x86_64 build, 1,038 MB
against 1,027 MB with the arm64 build.

**Decision.**
- The benchmark records which machine code each game runs (`primaryCpuAbi` of its package, asked
  from outside) and says when they differ; the verification report does not count such a
  comparison (`k2c/bench.py` `code_note`, `k2c/report.py`).
- On the emulator the comparison is made with the port's arm64 build, installed with
  `adb install --abi arm64-v8a`: both games then pay for the same translation. This is also the
  only way to run the phone build without a phone, and it passes the `device` suite there.
- The x86_64 build stays the one for the other device suites on the emulator: it is faster, and
  the soak's frame-pacing check expects a game that can hold the display's rate.
- The phone remains the acceptance device (D16): there both games are native arm64 code.

**First like-for-like run** (2026-12-06, on a loaded PC: 15 of 18 rounds counted,
both games measured in turns under the same load): median frame 22.8 ms against 31.3 ms, 1% low
6.3 against 5.9 fps, memory 1,038 against 1,027 MB, cold start 1.08 against 3.01 s. Every limit of
the acceptance rule is met, with numbers that say more about the busy PC than about either game; it
is to be repeated on a quiet PC.

## D26. Withdrawn

D26: not used.

## D27. The public tree

**Decision** (2026-12-07). The repository holds the port, the two patchers, the relay and a public
site.

**Why.** A public release serves no game files at all; each player builds from their own copy.

*Amended 2026-12-09 by D39: optional accounts for cloud saves.*

## D28. The monorepo layout

**Decision** (2026-12-07). One repository with `apps/` (the phone patcher
app, the site), `port/` (what becomes the game: the mod, the patch tool and its on-device twin, the
Android shell, the browser shell, the native library), `services/` (relay, STUN), `k2c/` (the
pipeline, at the root so that `python -m k2c` keeps working), `design/`, `tests/`, `docs/`. The
folder `patcher/` became `port/patch-tool/`, because "patcher" now means the apps players run.
`k2c/layout.py` names every folder; tests and tools take paths from it.

**Why.** The patchers build the port, the port talks to the relay, the site serves the release
file the patchers and the game read: they change together, and one test command
(`python -m k2c test`) covers all of them.

**Revisit if.** One part needs its own release cycle and licence boundary (for example the relay
packaged for other projects).

## D29. The game's code is compiled on the player's device

**Decision** (2026-12-07, `docs/patchers/`). The patchers run the same build as the developer's
pipeline (D1) on the player's own device: Unity's UnityLinker and il2cpp convert the game's
bytecode to C++, clang compiles it for arm64, and the APK is packed and signed there. The phone
patcher does this on the phone; the PC patcher on Windows. No interpreter or translation layer
runs the game's code instead, and no compiled game code ever leaves the player's device.

**Why.** We may not hand out the game, so whatever turns it into an Android game has to run where
the player's copy is. Compiling keeps the speed of D1. Measured on the emulator's low-end profile
(4 GB, 4 cores, desktop cores): a whole build inside the app in 517 s with full generic sharing,
peak memory 2,400 MiB, 8.93 GiB of storage in the app's sandbox at the peak
(`docs/patchers/phone-patcher-app.md`); on a PC 727 s (`docs/patchers/pc-patcher.md`). The
converter (2.4 to 2.6 GiB) is the memory ceiling and cannot be split.

**Revisit if.** A class of phones cannot finish the converter; those players then use the PC
patcher. The first whole build on a real phone (arm64, 15 GB) took 376 s of active time
(`docs/patchers/phone-patcher-app.md`, "A real phone").

## D30. Our own native build driver

**Decision** (2026-12-07, `docs/patchers/phone-patcher-tools.md`, `phone-patcher-build.md`).
il2cpp runs in convert-only mode, and `k2c/nativebuild.py` compiles and links its output: a few
files at a time, holding a file back while the running compilers' estimated memory is over the
budget, resumable from the last finished object, with the one oversized file
(`Il2CppInvokerTable.cpp`) compiled alone without debug information on small devices. The C++
runtime archives are named by path, and `link-native` refuses a library that does not name
`libc.so`, `libm.so`, `libdl.so` and `liblog.so`.

**Why.** Unity's build driver (`bee_backend`) is a desktop program and does not run on Android.
With Unity's flags the invoker table alone needs over 2.5 GiB and did not fit a 4 GB device;
with `-g0` it needs 2.1 GiB. The C library check came from a real fault: a static `libc.a` linked
into `libil2cpp.so` stopped the game at start.

**Revisit if.** Unity's driver runs on the player's device, or a new Unity version changes what
il2cpp leaves to its driver.

## D31. Unity's parts fetched by byte range on the player's device, after consent

**Decision** (2026-12-07, `docs/patchers/phone-patcher-unity.md`). The 147 MiB of Unity's files a
phone build needs are fetched from Unity's own server onto the device that builds:
`k2c/unityfetch.py` reads the table of contents of Unity's Windows installers and asks only for
the wanted files by byte range (about 50 MB in 16 requests instead of 5.7 GB), checks each file
against a tracked list of names, sizes and SHA-256 sums, and keeps nothing else. The download
starts only after the player ticks "I agree" under "These files come from Unity under Unity's
terms." with a link to the terms (`K2C_UNITY_CONSENT=1`; without it the stage stops with exit
code 6). The project never ships Unity's files.

**Why.** We may not redistribute Unity's files; the Windows installers are the only ones whose
files can be read one by one.

**Unity's terms.** Read on 2026-12-07 (`phone-patcher-unity.md`, "Unity's terms"): several clauses
of the Terms of Service (17.2 g, h, l, gg) and the Editor Software Terms (2.1, use for "your
Projects") read against fetching parts by a third party's tool for a game that is not the
player's own project. This is a legal question, not a technical detail; asking Unity is the
clean way to settle it. On a PC an install through Unity Hub or Unity's command line interface
under the player's own Unity account, then `--installed`, is the route the terms name.

**Revisit if.** Unity answers, or the project decides against the fetch on phones.

## D32. Steam: normal sign-in in the phone patcher, and "download it yourself"

**Decision** (2026-12-07, `docs/patchers/phone-patcher-steam.md`, `phone-patcher-flow.md`).
- The phone patcher signs in to Steam as an ordinary client (JavaSteam 1.8.0, MIT): account name,
  password and Steam Guard. The password goes to Steam only and is not stored; the refresh token
  is sealed with an Android Keystore key and deleted by "Sign out of Steam". The account's
  licences say whether it owns the game and which of the game's DLC; the build enables exactly
  those (`owned.json` → `K2C.OwnedDlc`).
- "I want to download it myself" is the route for players who would rather not type their Steam
  password into the app: they download the Mac depot with the Steam console on a computer, zip
  it, and pick it on the phone; every file is checked against the hashes shipped for the
  supported version. Nothing in those files says which DLC an account owns, so this route builds
  the base game. The screen says: "DLC ownership can't be verified this way.
  You won't be able to access DLC content. To play with your DLC, go back and sign in with
  Steam." There is no list where a player declares DLC by hand.
- The PC patcher takes the copy Steam already has on the computer or the same "download it
  yourself" folder; Steam sign-in on the PC is not built.

**Why.** DLC may be enabled only for an account that owns it, and the licence list is the only
proof. A player who does not trust the app with a password still gets the base game.

**Revisit if.** A sign-in with a real account stops working (a sign-in with a real account
passed on 2026-12-10), or Steam
restricts accounts that use such clients.

## D33. One patcher, signed patch bundles, and a version check

**Decision** (2026-12-07, `docs/patchers/patcher-versions.md`). Compilers and runtimes stay in the
patcher; a patch (the prebuilt mod, the patch plans, the port's classes and resources, the build
scripts) travels as a bundle of a few megabytes, signed with the project's release key (ECDSA
P-256, detached signature in `release.json`; `k2c/patchbundle.py`). The patcher holds the public
key and uses no bundle whose signature does not verify. `release.json` is asked at most once a
day with the stored ETag; the request carries no identifier; a switch on the patcher's Advanced
page and one on the game's Mod page turn it off. The check only tells: the game never downloads
anything, the patcher downloads a bundle only when the player taps Update (the PC patcher too,
since 2026-12-10, with the same bundle: `docs/patchers/patcher-versions.md`, "Patch bundles in the
PC patcher"). A built game is
called `GAME-PATCH` (`2.5.0-0.1.0`) and its Android version code rises with every patch.

**Why.** A new patcher for every fix would cost each player a 100 to 190 MB download and a
reinstall. The signature matters because a bundle's scripts run in the patcher and its code is
built into the game; a forged `release.json` can then show a false notice and nothing worse.

**Revisit if.** A patch needs a new compiler or stage: the bundle's `min_patcher` then asks for a
new patcher.

## D34. The relay's open mode and its limits

**Decision** (2026-12-07, `docs/services/relay.md`). The
public relay has no accounts: anyone may host or join with a 6-character code. Abuse is bounded
by limits per address and for the whole server, among them 16 connections and 8 live rooms per
address (room for carrier-grade NAT), 30 rooms created per hour after a burst of 10, 10 failed
joins a minute, rooms closed after 10 minutes idle and after 24 hours in any case, 1 MiB/s per
connection after a 16 MiB burst and 2 MiB/s per address after 32 MiB (the sender is read more
slowly, nothing is dropped), and 256 MiB queued over the whole server. A self-hoster may close a
server with one shared key (`K2C_RELAY_KEY`), which players type as `KEY@host`; it travels in the
handshake, never in a URL, and is never logged. `/healthz` tells the patchers whether an address
is a K2C Port relay, its protocol and whether it is open. Addresses are logged masked to /24 or /48;
join codes, keys and payloads never.

**Why.** A public server cannot ask players to register, and the public tree (D27) has no
account system. Byte rates cover a join (a few MiB at once) without a wait and make the relay useless as a
bulk tunnel.

**Limits of the decision.** The byte rates are estimates: one real join's bytes are to be
measured with `K2C_RELAY_METRICS=1` before release. With 1,000 addresses and 100 live rooms an
attacker expects to land in a random room about every five hours; hosts can lock and kick.

**Revisit if.** Abuse is seen on the public server, or the measured join needs more burst.
*D39 (2026-12-09) adds optional accounts for cloud saves; the relay stays open and asks for none.*

## D35. The browser game runs from a file the player picks

**Decision** (2026-12-07, `docs/port/browser-bundle.md`). A browser build travels as one file,
`.k2cweb` (a zip with every entry stored, the manifest first; 1.66 GB for game 2.5.0). The site's
Play page reads the picked file in place and a service worker answers the unchanged game page's
requests from it, in a frame at `/play/game/`; nothing is uploaded and the server holds no game
files. "Keep on this computer" copies the file into the browser's own storage. Saves stay in the
browser, under a folder that does not change between files and patches.

**Serve Play from its own host name.** A bundle is code that runs with every right of the Play
page's origin; anyone can make one. On its own origin (for example a host name of its own,
a second proxy host to the same container) a hostile file cannot reach the
main site's pages or the patcher links. Saves live per origin, so this is to be decided before
the first release.

**Why.** A public site serves no game files. A file chooser works in every browser and needs no account.

**Revisit if.** Tests in Firefox and Safari (not run yet) show the route fails there. *D39
(2026-12-09): the Play page offers optional cloud saves; it stays on the site's host, and the Play host is optional. The service worker gave way to a sandboxed game
frame with an opaque origin, the Play page its host (`docs/port/browser-bundle.md`, "The game
frame").*

## D36. Kotlin and Compose for the phone patcher's screens

**Decision** (2026-12-07, `docs/patchers/phone-patcher-flow.md`). The screens are Kotlin
with Jetpack Compose and Material 3, built with Gradle; the engine under them (service, pipeline,
signing key, Steam) stays in Java. Gradle comes as a pinned distribution, with no wrapper jar in
the repository, and every artifact it downloads is checked against
`apps/android-patcher/gradle/verification-metadata.xml`.

**Why.** The aim is the feel of the Morphe project's manager app (Material 3, a home card, one
progress ring, nothing to configure by default). Its behaviour is rebuilt in this app's own code;
its name, logo, colours, text and code are not taken. The About page and the notices credit it:
inspired by the Morphe manager, no code of theirs included. The earlier no-Gradle rule belonged to
the game's Java shell, not to this app.

**Revisit if.** A file of Morphe's is ever adapted: it then keeps their licence and notice and is
marked as modified.

## D37. Full generic sharing as a build option

**Decision** (2026-12-07, `docs/patchers/phone-patcher-build.md`, `phone-patcher-app.md`). il2cpp's
full generic sharing (`--generics full`) is an option of both patchers. The phone patcher uses it
by default; the PC patcher's default is Unity's default sharing. The Advanced page offers
Automatic, Full sharing and Default with the line "Full sharing is faster to build and needs less
memory; default can run a little faster."

**Measured** (emulator, low-end profile, the same build both ways): the build 591 s instead of
858 s; generated C++ 702 MiB in 647 files instead of 1,246 MiB in 954; the compile 264 s instead
of 513 s, its largest compiler 402 MiB instead of 720; `libil2cpp.so` 74.9 MB instead of 137.2 MB;
the APK 3,021 MB instead of 3,083. Both passed the play part of the `device` suite (10 of 10);
cold start 297 ms against 260 ms. With default generics the converter left a 4 GB device with no
available memory and 527 MiB of swap, which is why the phone default is full sharing.

**Revisit if.** A run on a real phone shows the game slower with full sharing than the cold-start
difference suggests, or a scene fails only with it (no soak or late-game scene was run with it).

## D38. The game's version is the one the game shows

**Decision** (2026-12-08, `k2c/gameversion.py`, `docs/patchers/patcher-versions.md`). The game
version in build names, the co-op compatibility tag, the release file and every message is the
constant the game itself shows in its menu (`BuildInfo.version` in `Assembly-CSharp.dll`), read
from the copy with a small metadata reader of our own. The Mac app's `Info.plist` is used only for
a copy whose assembly cannot be read.

**Why.** The project called the supported game 2.4.7 for its first weeks, because that is what
the Mac app's `Info.plist` says. The game's builds do not keep that field up to date: the same copy
shows "2.5.0 (R25916)" in its menu, Steam's news call it 2.5.0, and the next build (2.5.1, on
Steam since 2026-12-07) would have been told apart from it by file sums only. A player comparing
the patcher's words with the game's menu must see the same number.

**What does not change.** A patch is still made for exact copies: Steam's manifest and the list of
expected file sums decide whether a copy fits, never the version text.

**Revisit if.** A game update moves or renames the constant: the reader then answers with the
plist's value. After every game update, compare the version a build reports (`game_version` in
its report) with the game's menu.

## D39. Optional accounts, for cloud saves only

**Decision** (`docs/services/accounts.md`, `docs/port/cloud-saves.md`).
- A K2C Port server may keep accounts, for one purpose: cloud saves. They are off unless the server has
  a data folder (`K2C_RELAY_DATA`); then the relay's Go program also serves the account API, with
  one SQLite file. Nothing else needs an account: the patcher downloads, `release.json`, the Play
  page and the relay stay open to everyone (D34 unchanged).
- Optional on the player's side too. The account page offers **Sign in**, with **Create an
  account** and **Play without an account** under it (one panel, no separate choice on the home
  page); the last choice is kept in the browser and nothing
  is sent. A game or Play page that was never linked to an account makes no account request.
- Two roles: **Admin** (cloud saves and the Users page) and **External user**
  (cloud saves). No game file is served to anyone, whatever the role.
- Visitors register themselves while an admin keeps registration open; admins list, search and
  filter users, create them (External user by default), reset a password with a one-time link
  shown once, disable and enable, change roles, sign a user out everywhere, and delete (typing the
  exact name). An admin cannot do these to their own account, and the last enabled admin is
  protected. The first admin comes from a command on the server; there is no default account or
  password.
- Security: argon2id, same-origin JSON requests only, limits and lockout per address and
  per name with no captcha, quotas per account and for the server. The game never sees a
  password: the Android app links with a one-time code typed on its saves screen and gets a token
  that reaches the saves and nothing else; the Play page on the site's host uses the site's
  sign-in, and one on a Play host links through the site (`connect.html`) and gets such a token.
- The Play page stays at `/play/` on the site's host, and players stay signed in so that saves can
  be backed up (a per-tab page key was rejected for that reason). So a picked browser file never
  runs in the site's origin: the game page runs in an `<iframe sandbox>` without
  `allow-same-origin` (and with the same sandbox in its policy header), which gives it an opaque
  origin; the Play page hands it the file's parts, keeps its saves and does the cloud sync, by
  checked `postMessage` only. The session is an ordinary persistent cookie, `__Secure-k2c`,
  `Path=/api/v1/`, `HttpOnly`, `Secure`, `SameSite=Strict`; the API refuses browser and cookie
  requests that are not same-origin (`Origin`, `Sec-Fetch-Site`) and changes without JSON, so the
  frame's requests (`Origin: null`, cross-site, no cookie) reach nothing. Account pages keep no tie
  to a window that opens them. What remains (phishing inside the frame, the game's own saves, a
  flaw in the Play page's host part or the browser's sandbox) is written down in
  `docs/services/accounts.md`, "The Play page on the same host". A Play host of its own stays an
  optional extra. The relay accepts a WebSocket with `Origin: null` when it serves the Play page:
  the game frame's.
- Admin-created accounts and admin resets get a one-time link (the admin never sees or picks a
  password); a visitor who registers picks their own password.
- Stored: the account's name, role and password hash, its sessions and linked devices (hashes of
  their tokens, names such as "Chrome on Windows", dates) and its saves. No e-mail address, no IP
  address, no device identifier, no analytics. Deleting an account deletes all of it at once.

**Why.** Kingdoms follow a player between phone and browser without a cloud drive. Keeping it optional and off by default keeps a player who does not want it, and a
self-hoster who does not run it, exactly where D27 and D34 left them.

**Amends.** D34's "a public server cannot ask players to register" (it still does not: play
needs none); D35's Play page gains **Use cloud saves**, on the same host.

**Revisit if.** A self-hoster needs e-mail resets or a second factor; an admin needs to see save
contents (they are not shown today, only sizes and dates); or the same-host risks in
`docs/services/accounts.md` are met in practice (then a Play host of its own becomes the rule); a
browser in use turns out not to isolate sandboxed frames.
