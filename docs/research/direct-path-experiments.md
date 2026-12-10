<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# A direct path between players: experiments E1, E2, E3 and E5

Status: December 2026. E1 (build the native library from source), E2 (prove it on the desktop,
against itself and against Chrome) and E3 (the library inside the game: the Mono rig and the IL2CPP
Android build on the x86_64 emulator) have run on the development PC, and the first phase of E5
(the library behind emulated NATs, section 6). The arm64 library is built
and checked but has not run anywhere (section 4.6). The plan and the open questions are in
[direct-path.md](direct-path.md) (section 10); this document reports what was done and what it
showed. Markers as there: **[V]** verified here, **[D]** documented upstream, **[U]** unverified.

## 1. What was built, and how to repeat it

```
python -m k2c rtc build                     # fetch, build all three targets, check, write work/rtc/lib/rtc.json
python -m k2c rtc build --target windows-x64
python -m k2c rtc check                     # check the libraries already built
python -m k2c test rtc                      # E2 (needs the Windows library, .NET 8, Chrome)
```

| Target | Toolchain | Output | Stripped size |
|---|---|---|---|
| Windows x64 | MSVC 14.51 (Build Tools 2026, found with vswhere), Ninja, `/MT` | `work/rtc/lib/windows-x64/k2c_rtc.dll` | 2,230,784 B |
| Android arm64-v8a | NDK r27c (27.2.12479018), `android-25`, `c++_static` | `work/rtc/lib/android-arm64-v8a/libk2c_rtc.so` | 2,461,104 B (27.5 MB before stripping: the NDK's toolchain file adds `-g`) |
| Android x86_64 | the same | `work/rtc/lib/android-x86_64/libk2c_rtc.so` | 2,519,488 B |

A clean build of all three takes about 4 minutes with 4 compiler jobs (98, 83 and 53 s on this
busy PC). One CMake project of
ours (`port/native/rtc/CMakeLists.txt`) adds Mbed TLS and libdatachannel as subprojects and links them
statically, with libjuice, usrsctp and plog, into one shared library together with our shim
(`port/native/rtc/k2c_rtc.c`, `k2c_rtc.h`). The command (`k2c/rtc.py`) finds CMake, Ninja, the NDK the
way the APK build does (`AndroidSdk.locate().ndk("27.2.12479018")`) and the newest Visual Studio with
the x64 compiler (`vswhere`, then `vcvars64.bat`'s environment); it never installs anything. Build
logs go to `work/rtc/build-<target>.log`; build trees are deleted afterwards unless `--keep-trees`.

### 1.1 What is fetched, from where

Only by `python -m k2c rtc build` / `fetch`, into `tools/src/rtc/` (git-ignored), never committed.
Git sources are fetched at one commit (`git fetch --depth 1 <url> <commit>`) and checked twice: the
commit id, and a SHA-256 over every file checked out (path and content hash, in path order; the
value is pinned in `k2c/rtc.py`). The archive is checked against the SHA-256 Mbed TLS publishes
beside the release.

| Project | From | Pin | Licence (file on disk after fetching) |
|---|---|---|---|
| libdatachannel v0.25.0 | `https://github.com/paullouisageneau/libdatachannel.git` | `af4d275e6a61ba3da7ed83dec8d2edb63f51a2bc` | MPL-2.0 (`tools/src/rtc/libdatachannel/LICENSE`) |
| libjuice (libdatachannel's submodule at v0.25.0) | `https://github.com/paullouisageneau/libjuice.git` | `9924b454794e00237192c799b7d07d9c7b00af2e` | MPL-2.0 (`…/libdatachannel/deps/libjuice/LICENSE`) |
| usrsctp (libdatachannel's submodule at v0.25.0) | `https://github.com/paullouisageneau/usrsctp.git` | `6a768c4618ca2442cfda21064075f84ff94c1863` | BSD-3-Clause (`…/libdatachannel/deps/usrsctp/LICENSE.md`) |
| plog (libdatachannel's submodule at v0.25.0) | `https://github.com/SergiusTheBest/plog.git` | `94899e0b926ac1b0f4750bfbd495167b4a6ae9ef` | MIT (`…/libdatachannel/deps/plog/LICENSE`) |
| Mbed TLS 3.6.8 (LTS) | `https://github.com/Mbed-TLS/mbedtls/releases/download/mbedtls-3.6.8/mbedtls-3.6.8.tar.bz2` | SHA-256 `bc54b818e87f49c0b3281dd85d24adaede0e63b4e822e3fbd49c005a38b9595b` | Apache-2.0 OR GPL-2.0-or-later (`tools/src/rtc/mbedtls/LICENSE`) |

Not fetched: libdatachannel's other submodules, libsrtp and nlohmann/json, which only media and
the examples need. About 170 MB on disk.

**usrsctp is libdatachannel's fork, not sctplab's.** The research document named
`sctplab/usrsctp`; libdatachannel v0.25.0 pins `paullouisageneau/usrsctp`, whose commit is not on
sctplab's master (14 commits ahead, 1 behind [V, GitHub compare]). The fork carries what this use
needs: fixes for a use-after-free on socket close and on partial delivery, freeing a pending message
on abort, and the CMake 4 fix (this PC has CMake 4.3). The pin follows upstream libdatachannel.

**Licences** of what is linked are all compatible with AGPL-3.0-or-later: MPL-2.0 (AGPL-3.0 is one
of its "Secondary Licenses", direct-path.md 3.1), BSD-3-Clause, MIT, Apache-2.0 (Mbed TLS is taken
under Apache-2.0, which is compatible with GPLv3 and so with AGPLv3). Also linked: the NDK's libc++
(Apache-2.0 WITH LLVM-exception) into the Android libraries, and MSVC's static C runtime (`/MT`)
into the Windows DLL, which is the compiler's runtime (a "System Library" in AGPL-3.0's sense) and
in any case is only used by the desktop test rig, never shipped to players (D23). An APK built
`--with-rtc` carries these licence texts in `assets/licenses/libk2c_rtc-NOTICES.txt` (4.1).

### 1.2 What it took (failures and fixes)

| Problem | Fix |
|---|---|
| `install(EXPORT "LibDataChannelTargets" …) includes target "datachannel" which requires target "k2c_mbedtls" that is not in any export set` | libdatachannel is added with `BUILD_SHARED_LIBS` on: its never-built `datachannel` target is then shared, its private link to Mbed TLS is not exported; its dependencies stay static (its own rule), and we link `datachannel-static`. |
| `MBEDTLS_TLS_SRTP_AES128_CM_HMAC_SHA1_80: undeclared identifier` in `dtlstransport.cpp` | libdatachannel configures the DTLS-SRTP extension even without media. Mbed TLS gets `MBEDTLS_SSL_DTLS_SRTP` through `MBEDTLS_USER_CONFIG_FILE` (`port/native/rtc/config/k2c_mbedtls_config.h`); everything else stays at Mbed TLS's defaults (no threading layer: libdatachannel then serialises its PSA calls itself, `src/impl/tls.cpp:104`). |
| Mixed `/MT` and `/MD` in subprojects with old `cmake_minimum_required` | `CMAKE_POLICY_DEFAULT_CMP0091 NEW` (and CMP0063 for visibility) before the subprojects. |
| The library's ELF note says API 24, not 25 | The NDK treats `android-25` as an alias of 24 (no new functions in 25). API 24 ≤ the app's minimum 25, so the check accepts it. |

No fallback was needed: Mbed TLS built with CMake for all three targets, so neither OpenSSL nor
str0m (direct-path.md section 10, kill criterion E1) came into it.

### 1.3 Checks (run by the build, `k2c/rtc.py` `check_target`) [V]

| Check | Windows x64 | Android arm64-v8a | Android x86_64 |
|---|---|---|---|
| Exports | exactly the 13 `k2c_rtc_*` functions | the same | the same |
| Needs | `KERNEL32.dll`, `WS2_32.dll`, `bcrypt.dll` (no C runtime DLL) | `libc.so`, `libm.so`, `libdl.so`, `liblog.so` | the same |
| C++ symbols imported | – | none (libc++ is inside, hidden) | none |
| PT_LOAD alignment | – | 0x4000 (16 KiB) | 0x4000 |
| `.note.android.ident` | – | API 24, NDK r27c (12479018) | the same |

Exports are limited three ways: our functions are the only ones marked visible, everything is
compiled with hidden visibility, and the Android link uses a version script (`k2c_rtc.map`,
`k2c_rtc_*` global, the rest local) plus `--exclude-libs,ALL`.

## 2. The shim (port/native/rtc/k2c_rtc.h)

The header documents the interface; in short:

- `k2c_rtc_create(stun, bind, port_min, port_max, flags)` → handle. STUN list (at most 4, `stun:`
  only, `turn:` refused), optional bind address (`127.0.0.1` in the tests: the only host candidate
  then), port range.
- `k2c_rtc_offer(h)` / `k2c_rtc_set_remote(h, sdp, "offer"|"answer")`: no trickle; the local
  description arrives as one event, complete, when gathering has ended (`k2c_rtc_flush_description`
  hands it out early for a gathering that hangs on an unreachable STUN server).
- One channel: ordered, reliable, negotiated, stream 0, created by the shim on both sides.
- `k2c_rtc_send`, `k2c_rtc_buffered`, `k2c_rtc_set_low_threshold`, `k2c_rtc_next(h, buf, cap,
  &size, &code)` (events: description, open, message, closed, error, buffered-low, state),
  `k2c_rtc_selected_pair`, `k2c_rtc_close`, `k2c_rtc_destroy`, `k2c_rtc_version`, `k2c_rtc_limits`.

**No call into managed code, ever.** libdatachannel calls back on its own thread pool; each
callback takes the connection's lock, appends an event and returns. Calls that may wait for
libdatachannel's threads (close, delete) are made without the lock, on the caller's thread.
`k2c_rtc_destroy` returns after `rtcDeletePeerConnection`, which waits for running callbacks
[D, DOC.md]; slots are never freed (fixed table), so a late callback can never touch freed memory,
and handles carry a generation, so a stale handle is refused [V, test `connection-limit`].

**Bounds against a hostile peer or a caller that stops polling** (all compile-time constants,
reported by `k2c_rtc_limits`):

| What | Bound | Beyond it |
|---|---|---|
| Connections | 8 | `create` refused |
| One message | 65536 B both ways | send refused; a larger incoming one dropped, reported once |
| Reassembly of one incoming message inside libdatachannel | 65537 B: it truncates at its configured maximum (`sctptransport.cpp:520-524`) [V, source]; we configure 65536 + 1 so that a truncated message is recognisably too large and dropped | |
| Events not taken | 32 MiB of message data, 8192 events | connection faulted: error + closed events, the rest dropped, connection closed at the caller's next call |
| Send buffer | `send` refused above 16 MiB buffered | caller paces with `buffered` / buffered-low |
| Remote description | 16 KiB | refused |
| Channels the peer opens | each closed at once; the 5th faults the connection | |
| Error and closed events, and the buffered-low wake-up | at most one of each kind queued, always queued even when full (the wake-up since 3.1) | |

Why callbacks and our own queue rather than libdatachannel's polling (`rtcReceiveMessage`): its
receive queue holds 1024 messages and its `push` **blocks** the library's worker thread when full
(`src/impl/queue.hpp:91-99`, `RECV_QUEUE_LIMIT` in `internals.hpp:46`) [V, source]. A game that
skips a few frames would stall the shared thread pool; our queue never blocks a library thread.

**Closing.** libdatachannel's `rtcClosePeerConnection` shuts SCTP down without resetting the
channel's stream first; Chrome then keeps its `RTCDataChannel` open (its connection only goes to
"disconnected") [V, E2 first run]. The shim therefore resets the stream first (as
`RTCDataChannel.close()` does) and shuts SCTP and DTLS down a second later, at the caller's next
call from then on. A faulted connection does the same (reset at once, nothing more taken from the
peer, shutdown a second later): shutting down right after the reset raced Chrome's half of the
reset and left its channel open in one run of five [V]. With that, Chrome's channel closes 1–8 ms
after `k2c_rtc_close` or a fault, in every run since [V].

## 3. E2: results [V]

`python -m k2c test rtc`, Windows 11, Chrome 158.0.8127.108, .NET 8 (roll-forward), loopback only:
every connection binds to `127.0.0.1` with no STUN server, and Chrome's descriptions are cut to
their `127.0.0.1` candidates before the native side sees them. The C# side is
`port/native/rtc/cs/RtcNative.cs` compiled unchanged into `tests/rtc` (`K2C.Rtc.Tests.csproj`). Full
output: `work/rtc/test-output.txt`. 19 tests, all passed (20 since `buffered-low-at-the-bound`, 3.1) (66–94 s per run; ranges below are over the
runs made while writing this, on a PC busy with other work):

| Test | Result |
|---|---|
| limits, refusals | ABI 1; bad handles, a fifth STUN server, `turn:`, unknown flags, reversed port range, an answer before an offer, send before open, 0 or 65537 bytes, a 16 KiB + 1 description, an unknown type, a garbage offer, a second offer, a destroyed handle: all refused with the documented codes |
| connection-limit | 8 at once, the 9th refused; a reused slot gets a new handle, the old one is refused |
| open-native | open 6–16 ms after the answer was applied; offer 528 B, answer 527 B, one host candidate each, `127.0.0.1`; `a=max-message-size:65537` |
| transfer-native | **100 MiB each way at once in 1600 messages of 64 KiB, 3.2–5.0 s (19.8–31.5 MiB/s each way)**, every message compared, checksums equal; backpressure at 1 MiB buffered |
| close-native | `k2c_rtc_close`: the other side's closed event 6–81 ms later (reason "channel"; the closing side "local") |
| destroy-native | `k2c_rtc_destroy` returns at once (0 ms); the other side's closed event 16 ms later |
| overflow-bytes | 48 MiB sent to a side that is not polled: it keeps exactly 32 MiB (512 messages, intact), then error "overflow" and closed "overflow"; the process grew 32–33 MiB; the sender sees its closed event at once once the receiver calls again |
| overflow-events | 9192 messages of 16 B to a side that is not polled: 8192 queued, then overflow |
| kill-native-peer | 1 MiB echoed by a second process, which is then killed: **closed event (reason "failed") after 30.0 s**, no "disconnected" state before it |
| chrome-open (native offers) | open 5–18 ms after the answer; Chrome's answer about 1.16 KB with one loopback candidate kept, six others dropped; **DTLS 1.2 (`FEFD`), `TLS_ECDHE_ECDSA_WITH_CHACHA20_POLY1305_SHA256`**, Chrome the DTLS client; Chrome reads our `max-message-size` as 65537 |
| chrome-transfer | **100 MiB each way at once in 64 KiB messages, 2.9–4.6 s (21.7–34.5 MiB/s each way)**, every message compared on both sides, checksums equal; native backpressure at 1 MiB, Chrome's at 4 MiB with `bufferedamountlow` |
| chrome-text | a string from Chrome arrives as a message with code 1 |
| chrome-native-closes | Chrome's channel fires `close` 1–8 ms after `k2c_rtc_close` (the time includes a DevTools round trip) |
| chrome-offers | Chrome offers, the native side answers: open 11–65 ms after Chrome took the answer; 8 MiB each way, checksums equal |
| chrome-foreign-channels | Chrome opens 6 channels of its own: the native side closes all 6 and at the 5th faults the connection (1–8 ms); Chrome's own channel closes 1–7 ms later |
| chrome-closes | `RTCDataChannel.close()` in Chrome: the native closed event (reason "channel") 0–2 ms later |
| chrome-killed | Chrome's processes killed: closed event after 29.8–29.9 s (reason "failed", ICE consent lost) in most runs; in two runs "disconnected" and the channel's close after 19.6–20.1 s instead |

Notes:

- **A dead peer is noticed by the library only after about 30 s**: libjuice's consent freshness
  timeout (`CONSENT_TIMEOUT 30000`, `deps/libjuice/src/agent.h:47`). This confirms that the link
  layer needs its own liveness check (direct-path.md 6.2, step 3: 4 s without anything received);
  the shim's closed event is only the backstop.
- The throughput is a loopback figure on a busy PC, far above what the game needs (a few KiB/s in
  play, 512000-byte world-sync chunks). It varies by half between runs (the test pumps both native
  ends from one thread and backs off at only 1 MiB buffered; other programs used the CPU). Not tuned.
- **Chrome lists loopback, and more than one interface, only for a page with media permission.**
  Without it, it gathered one host candidate (the default route's address); with
  `--allow-loopback-in-peer-connection` alone still no loopback. The test starts Chrome with
  `--use-fake-ui-for-media-stream --use-fake-device-for-media-stream` and the page asks for a fake
  microphone once (`tests/rtc/peer.html`), plus `--disable-features=WebRtcHideLocalIpsWithMdns`
  for plain addresses. This matters for T6/T7 (browser tests) and for the same-LAN case of
  direct-path.md 7.3: a real player's browser offers one mDNS-named host candidate.
- Chrome is started with background networking, component updates, sync and similar switched off;
  the tests themselves send nothing off the machine (no ICE servers on either side, loopback
  candidates only).

### 3.1 The chrome-transfer that did not end (2026-12-06, 00:58)

**What happened.** `python -m k2c test rtc` ran while the PC was heavily loaded (2.4 GB of memory
free, an emulator test and another suite running). `chrome-launch` and `chrome-open` passed;
`chrome-transfer` (100 MiB each way) had not ended after 8 minutes and the program was killed. Two
later runs took about 6 s for it.

**What the run itself could tell: nothing either way.** The transfer loop's own limit was 600 s,
so a run killed at 480 s never reached it, and the program printed nothing before a test ended.
A slow transfer and one that would never end looked the same. That is fixed first (below).

**Reproduction, on purpose** (`K2C_RTC_TEST_DISTURB`, applied when a quarter of the transfer has
passed; all on loopback, each run against headless Chrome 158) [V]:

| Disturbance | Outcome |
|---|---|
| CPU load: 32 busy processes at normal priority on 24 logical CPUs, two runs | passed, 4.6 and 5.3 s |
| page's main thread blocked 10 s (`k2c.block`) | passed, 14 s: resumes at once |
| page slowed 50× (`Emulation.setCPUThrottlingRate`) | passed, 60 s |
| page frozen 45 s (`Page.setWebLifecycleState frozen`: tasks held, DevTools still answers) | passed, 48 s: resumes when unfrozen; with the 30 s stall check it fails as "stalled" with a diagnosis that shows exactly this (page waiting for `bufferedamountlow` with its JS view of `bufferedAmount` frozen, `onmessage` silent, the native side done) |
| every Chrome process suspended 10, 13, 16, 18 s | passed, 14–22 s |
| every Chrome process suspended 20 s | **failed in 21 s**: SCTP gives up (libdatachannel sets RTO max 10 s, 5 retransmissions), native EV_CLOSED reason 1 |
| Chrome suspended 300 ms of every 600 ms (and 900/1800) for 40 s | passed, 7–8 s |
| the whole native test process (library threads too) suspended 5 s, 15 s | passed, 10 and 20 s |
| the native side's poll loop sleeping 20 ms per round | passed, 3.5 s |
| the native side's poll loop stopped 3 s or 10 s (library threads running) | **failed at once**: the shim's receive queue reaches its 32 MiB bound within about a second at full rate, faults the connection (overflow) by design |
| 12 undisturbed runs in a row | all passed, 3.8–5.6 s |

None of these produced a transfer that sits still without failing: every one either recovered when
the disturbance ended or failed within about 20 s with a closed connection. Reading the code paths
for a lost wake-up found:

- **the test's native side** paces by polling `k2c_rtc_buffered` every round, not by events: it
  cannot miss one. libdatachannel's own send and receive wake-ups (`enqueueFlush`/`enqueueRecv`
  with their pending counters, `doRecv` draining to `EWOULDBLOCK`, `SCTP_SENDER_DRY_EVENT` as a
  backstop flush) decrement before they work, so a wake-up during the work queues another.
- **the shim had a real one** [V]: `EV_BUFFERED_LOW` was queued like a message, so with the event
  queue exactly at its bound (8192) it was dropped, and libdatachannel reports a crossing only
  once: a caller waiting for it after `E_FULL` would wait for good. Fixed (queued like errors and
  the close, at most one at a time); test `buffered-low-at-the-bound` fails with the old library
  and passes with the new one. The E2 test does not use this event, so it was **not** the cause of
  the stalled run; the game's link layer will use it.
- **the test page had one in principle**: a throw from `dc.send()` inside the `bufferedamountlow`
  handler would end its pump with nothing left to wake it (the buffer then drains past the
  threshold without another crossing). As far as is known Chrome throws there for a channel that
  is not open or a full send queue (16 MiB), neither of which the page reaches (it checks
  `readyState` and stops at 4 MiB) [U]; the page now counts such an error and tries again 50 ms
  later, and the diagnosis shows the count.
- headless Chrome keeps the page `visible` and focused (now in the `chrome-launch` line), so
  background throttling and freezing by Chrome itself do not apply.

**Verdict: starvation, not a stall that never ends** — as far as can be shown after the fact. No
mechanism that stops the transfer for good was found in the shim's data path, the binding, the
page or the test loop, and the run's failure mode (no error, no close, more than 8 minutes) matches
only a side that ran far slower than normal: a renderer or test process starved of CPU and memory
(the page frozen above gives the same picture and resumes). **[U]** for the run of 00:58 itself,
which left no diagnosis; any repeat now leaves one.

**What changed so that a stall can never again look like a slow run** (`tests/rtc/Program.cs`):

- every test has a time limit of its own (10 s to 620 s); a wait loop that passes it fails with a
  diagnosis: what the test waited for and, for every live side, what it had sent, received and
  buffered, which event or condition its sender waited for and since when, its last events. The
  Chrome page is described through a second DevTools connection, so the description comes even
  while the first is busy; a page that does not answer within 5 s is reported as such (main
  thread blocked or Chrome stopped), and a page waiting for `bufferedamountlow` while its
  `bufferedAmount` is already at or below the threshold is called out as a lost wake-up;
- a test that never comes back to a wait loop (stuck inside a call) is reported by a watchdog
  thread 20 s after its limit, with the same diagnosis, and the program exits with code 1;
- transfers (native pair, Chrome, the game's echo) fail as **stalled** when no byte has moved in
  either direction for 30 s (`stall=` changes it), long before their limit;
- the second process of `kill` ends by itself after 10 minutes.

## 4. E3: the library inside the game [V]

### 4.1 What was added (all off unless asked for; today's builds unchanged)

- **The binding in the mod**: `port/mod/K2C.Mod/K2C.Mod.csproj` compiles `port/native/rtc/cs/RtcNative.cs`
  through a `<Compile Include … Link>`: the same file the desktop tests compile, no copy.
- **Test commands** (`port/mod/K2C.Mod/Rtc/RtcCommands.cs`), registered by the bootstrap only when the
  automation channel is on (desktop: `K2C_AUTOMATION`; Android: `debug.k2c.automation`, settable
  only through adb), so a player's build never reaches them. The library is loaded by the first
  `rtc_open`, not before. One connection, polled once per frame on the main thread; nothing touches
  `Session`, `RelayConnection` or the network panel.

  | Command | Does |
  |---|---|
  | `rtc_open {role, sdp, bind, stun, port_min, port_max, wait}` | `role: "answer"` takes the offer in `sdp` and replies with the complete answer; `role: "offer"` replies with an offer. Replies once the local description is complete (no trickle). A library that does not load fails here with the exception's type and text |
  | `rtc_answer {sdp}` | the answer to our offer |
  | `rtc_echo {value}` | 1 (default): every message is sent back in the frame it is taken; 0: stop |
  | `rtc_status` | `loaded`, `abi` (proof that `DllImport` resolved), `open`, `closed`, `closed_code`, `state`/`states`, bytes and messages each way, `events`, `low_events`, `buffered`, `errors`, `selected_pair`, `create_ms`, `open_ms`, and the process's `threads_before`/`threads`, `new_threads` (by name, Linux), `rss_kb`, `cpu_ms` |
  | `rtc_close` | close, take the closed event, destroy; replies with the final status |

- **The PC's side**: `tests/rtc` in mode `remote <offer|answer> <address|-> <MiB>` (descriptions
  in base64 over stdin/stdout; it echoes on the caller's "echo", checks every message and the
  checksum, waits for the game's close on "close-wait"). `k2c.rtc.echo_with_game` drives both.
- **Tests**: `tests/integration/test_rig_rtc.py` (part of `python -m k2c test rig`) and the suite
  `device-rtc` (`k2c/suites/devicertc.py`). Both skip with the reason when the library has not
  been built; `device-rtc` also skips on a phone (it would need the LAN) and without an APK built
  `--with-rtc`. Reports: `work/reports/rig-rtc.json`, `work/reports/device-rtc-<serial>/report.json`.
- **Notices**: an APK built `--with-rtc` now carries `assets/licenses/libk2c_rtc-NOTICES.txt`
  (68,307 B: the full texts of MPL-2.0 for libdatachannel and libjuice, BSD-3-Clause for usrsctp,
  MIT for plog, Apache-2.0 for Mbed TLS, read from the fetched sources at the pinned versions, plus
  a note on the NDK's libc++, whose LLVM exception needs no notice for embedded object code). The
  APK had **no notices file before**; `package.assemble` takes extra entries for it, and the build
  report lists them under `"notices"`.

### 4.2 Desktop rig (Unity's Windows player with Mono, headless)

`python -m k2c test rig` (`test_rig_rtc`), loopback, the game bound to `127.0.0.1`:

| | PC offers | game offers |
|---|---|---|
| library loaded | `k2c_rtc.dll` from `KingdomTwoCrowns_Data/Plugins/x86_64/`, ABI 1 | (already loaded) |
| `k2c_rtc_create` in the game | 1.1–1.2 ms (the first) | 0.0–0.1 ms |
| open after the remote description (PC's view / game's view) | 10–12 ms / 16 ms | 8–20 ms / 9 ms |
| 10 MiB echoed (160 × 64 KiB, each compared, checksums equal) | 0.44–0.45 s (22 MiB/s each way) | 0.44–0.60 s (17–23 MiB/s) |
| close from the game | PC's EV_CLOSED 0–12 ms later; game's reason 3 (local) | the same |

So the Mono player finds the library where the rig puts it; no `DllNotFoundException` or
`EntryPointNotFoundException` in the player log. Unity's Mono reports 0 for the process's threads
and working set, so `rtc_status` gives -1 there; the cost is measured on the device instead.

### 4.3 Android build on the emulator

`python -m k2c build --abi x86_64 --with-rtc` (2.87 GiB APK, 313 s on the busy PC), installed on
an x86_64 emulator (Android 16, API 36, 6 vCPUs, headless), `python -m k2c test device-rtc`; three runs, all passed, the game at its title screen:

- **Loading** [V]: `nativeloader: Load …/base.apk!/lib/x86_64/libk2c_rtc.so using class loader ns
  clns-9 … : ok`, then `rtc_status` ABI 1. IL2CPP's `DllImport("k2c_rtc")` found the library
  straight from the APK (stored uncompressed and 16 KiB aligned, `extractNativeLibs="false"`), in
  the app's own linker namespace. No `DllNotFoundException`, `EntryPointNotFoundException`,
  `MarshalDirectiveException`, `SIGSEGV` or `SIGABRT` in the log. **No `link.xml` was needed**
  (the mod is kept whole), and **the static-linking fallback (`__Internal`) was not needed and not
  built**: section 4.5 keeps its recipe.
- **ICE through the emulator's NAT** [V], as predicted: the PC's candidates went out as
  `10.0.2.2`; the device's checks reached the PC from `127.0.0.1:<QEMU's port>`, and both sides
  ended on peer-reflexive candidates (PC: `10.0.2.2:p prflx | 127.0.0.1:q prflx`; device:
  `127.0.0.1:q prflx | 10.0.2.2:p host`). Works in both roles.

| | PC offers | game offers |
|---|---|---|
| `k2c_rtc_create`, the first in the process (thread pool and ECDSA certificate) | 7.3, 8.2, 14.1 ms | – |
| `k2c_rtc_create` later | – | 0.4 ms |
| open after the remote description (PC's view / game's view) | 48–86 ms / 83–156 ms | 184–191 ms / 176–193 ms |
| 10 MiB echoed, each message compared, checksums equal | 19.3–47.6 s (0.2–0.5 MiB/s each way) | 13.7–32.6 s (0.3–0.7 MiB/s) |
| close from the game | PC's EV_CLOSED 0 ms later; game's reason 3 | the same |

The echo is 40–100 times slower than on the rig with the same code (section 4.4).

### 4.4 What the library costs on the device [V for the emulator; U for a phone]

Measured from the PC through `/proc/<pid>/task/*/stat` (CPU time of the library's own threads,
by name; USER_HZ 100) and `dumpsys meminfo`, at each stage of the third run:

- **Threads**: the first connection starts 9: `RTC worker` ×6 (libdatachannel's pool, one per
  core: 6 vCPUs here, so 8 on an 8-core phone unless `rtcSetThreadPoolSize` is used), `SCTP
  iterator`, `SCTP timer` (usrsctp) and `juice poll` (libjuice, one per connection, gone with the
  connection). The 8 others stay for the life of the process after the last connection is
  destroyed (the process had 70 threads before the library, 79 with a connection open).
- **CPU, channel open and idle**: 180 ms over 11.7 s and 110 ms over 11.3 s: **about 1–1.5 % of
  one core** (the window includes the status queries; ICE consent checks and SCTP heartbeats).
- **CPU while echoing at 0.5–0.6 MiB/s each way**: 20.3 s over 20.6 s and 16.1 s over 17.9 s:
  **90–98 % of one core**, mostly the `RTC worker` threads, some `juice poll`. That is far more per
  byte than on the desktop (the same echo runs at 22 MiB/s on the rig). Why is **[U]**: candidates
  are QEMU's user-mode network (per-packet cost, drops that make SCTP retransmit), vCPUs shared
  with the game (1.5–2 cores at its title screen) on a PC busy with other work, and Mbed TLS's
  portable code on this target. The game itself needs a few KiB/s in play, where this cost scales
  down; but the 512000-byte world-sync chunks and a phone's battery make a **measurement on a real
  phone necessary before the link layer counts on throughput**.
- **Memory**: native heap 26.6 MB before the library, 27.2 MB with a connection open (**+0.65 MB**),
  33.2 MB after 10 MiB echoed with 1 MiB in flight each way (about +6 MB, partly kept by the
  allocator: 33.3 MB after a second connection and echo). The library's code is 2.52 MB mapped from
  the APK. The app's PSS moved by 100–200 MB in the same minutes because the game loads its title
  screen; it cannot be pinned on the library.
- **APK**: +2.52 MB (`libk2c_rtc.so`, x86_64; 2.46 MB arm64) and the 68 KB notices file.

### 4.5 Fallback kept for reference: static linking (`__Internal`)

Not needed for x86_64. If a phone's loader refuses the shared library: build a static archive of
the shim with all its dependencies (a CMake `STATIC` target plus an `ar` merge of
`datachannel-static`, `juice-static`, `usrsctp`, `mbedtls`, `mbedx509`, `mbedcrypto`), compile the
binding with `K2C_RTC_INTERNAL` defined (it then binds to `"__Internal"`), and give the archive to
the native link of `libil2cpp.so`: this Unity's `il2cpp.exe` accepts
`--additional-libraries=<path>` and `--additional-link-directories` [V, `il2cpp.exe --help`],
which `k2c/il2cpp.py` `compile_native` would pass.

### 4.6 Not verified

- **The arm64-v8a library has not run anywhere**: no emulator on this PC runs arm64 code, and no
  phone was used. It is built from the same source with the same checks (exports, `DT_NEEDED`,
  16 KiB alignment, API note); loading on a phone (which may differ from the emulator's linker
  namespace handling), ICE on a real network and the CPU cost above are open until it runs on one.
- Two instances of the rig talking to each other (the plan's wording) were not run: the rig test
  pairs the game with the PC's own process instead, which proves the same plugin path.
- The `bufferedamountlow`-style wake-up (`EV_BUFFERED_LOW`) is not used by the echo; it is covered
  by the desktop test `buffered-low-at-the-bound` only.

## 5. The research document's unverified claims

Settled:

| Claim (direct-path.md) | Now |
|---|---|
| 3.1 Size "about 1.5–3 MB stripped per ABI" [U] | 2.46 MB arm64, 2.52 MB x86_64, 2.23 MB Windows x64 [V] |
| 3.2 the whole build "[U] until E1" | builds from source on this Windows PC for all three targets with CMake + Ninja (NDK r27c, MSVC); two fixes needed (1.2) [V] |
| 3.2 Mbed TLS "release tarballs or the 3.6 LTS line avoid" Perl and Python [U] | the 3.6.8 release archive builds with `GEN_FILES` off, no Perl, no Python [V] |
| 3.4 Symbol clashes: "static libc++ and hidden symbols; only `k2c_rtc_*` exported" [U] | 13 exports, no imported C++ symbols, `DT_NEEDED` only libc, libm, libdl, liblog [V]; runs next to libunity and libil2cpp in the game's process on the x86_64 emulator (E3) [V] |
| 3.4 16 KiB pages | PT_LOAD alignment 0x4000 on both ABIs [V] |
| 3.4 "Java classes: none" | the library needs nothing outside bionic and liblog at link time [V], and nothing else at run time on the emulator (E3) [V] |
| 4 DTLS "1.2 with ECDSA certificates on both sides" [U] | Chrome 158 against Mbed TLS 3.6: DTLS 1.2, ECDHE-ECDSA with ChaCha20-Poly1305 [V]. Mbed TLS 3.6 has no DTLS 1.3; Chrome falls back without trouble. |
| 4 Message size, interop | Chrome reads our `max-message-size` (65537) and 64 KiB messages pass both ways [V]; the 256 KiB and "default without the attribute" claims were not tested |
| 3.3 "Under desktop Mono, native threads calling a marshalled delegate are attached" [U] | moot: nothing calls managed code |
| 11 "which thread runs its callbacks (not documented)" | the library's worker threads (several thread ids in one connection's log) and, for `DataChannel::close()`, the caller's own thread: it fires the closed callback synchronously (`src/impl/datachannel.cpp:97-113`) [V]. The shim holds no lock while calling into the library, so either is safe. |
| 9.3 "Channels the peer opens: only the negotiated id 0; any other is closed by the shim" | done and tested against Chrome [V] |
| 9.3 "Data received and not yet taken: 32 MiB" | done and tested (bytes and events) [V] |
| 3.1 the dependency is sctplab's usrsctp [D] | it is libdatachannel's own fork (1.1) [V] |

New findings and unknowns:

- libdatachannel's peer-connection close does not reset open channels, and Chrome does not close
  a channel when SCTP shuts down: our shim resets first (section 2). **The browser side's jslib must
  likewise call `RTCDataChannel.close()` before `RTCPeerConnection.close()`**, or the native side
  learns of it only through its 30 s consent timeout [U for that direction: only the native-closes
  and Chrome-`dc.close()` cases were tested].
- A dead peer costs the library 30 s to notice (3, notes); the 4 s liveness check of the link
  layer is needed, not optional.
- Chrome without media permission offers only the default route's host candidate (3, notes).
- libdatachannel's thread pool defaults to one thread per core; on a phone a smaller pool
  (`rtcSetThreadPoolSize`, before the first connection) may be better. Not measured.
- Settled by E3 (section 4): loading under IL2CPP (x86_64), the rig's `Plugins/x86_64` path under
  Unity's Windows Mono player, ICE inside the emulator's NAT, threads and memory on the device.
  Still open: the arm64 library on a phone, its CPU cost there (on the emulator: about 1 % of a
  core idle, a whole core at 0.5 MiB/s each way, 4.4); and for later: mDNS candidates on Android,
  Chrome's limit on queued bytes (we stayed at 4 MiB).
- A sender of the shim that waits for `EV_BUFFERED_LOW` could miss it with the event queue at its
  bound; fixed (3.1).

## 6. E5: the direct path behind emulated NATs [V]

Until now every connection used loopback or LAN host candidates, so nothing had shown that the
stack gets through a NAT with STUN alone, or what it does when it cannot. Phase 1 builds the
user-space NAT emulator of direct-path.md 8.2 (level T3) and measures the success matrix of 7.1
with two real ends of the native library. Phase 2 puts the game itself, three desktop rig
instances, behind the same emulator (6.5).

```
python -m k2c test nat                     # the matrix and the faults below (about 3.6 minutes)
python -m k2c test multiplayer-nat         # phase 2: the game (about 7 minutes)
python -m k2c natlab types                 # the NAT types
python -m k2c natlab serve --side a=port-restricted --side b=symmetric --watch-stdin
python -m k2c natlab call 127.0.0.1:<port> '{"op": "link", "from": "a", "to": "b", "blackhole": true}'
```

### 6.1 The emulator (`k2c/natlab.py`)

Python's standard library only, one thread, one `selectors` loop. Unit tests with hand-made UDP
and STUN packets: `tests/unit/test_natlab.py` (28 tests, about 12 s, in `python -m k2c test
unit`): STUN answers, each mapping and filtering behaviour, hairpin, limits, mapping expiry, loss,
delay and jitter (order kept), blackhole one way and both ways (packets in flight included), a peer
that went away (Windows' ICMP "connection reset" on the next receive is swallowed), the control
channel, and that `stop()` leaves every port free.

**Addresses.** Every party has an IPv4 address of its own inside 127.0.0.0/8 (Windows binds any of
them without configuration [V]):

| Who | Address |
|---|---|
| side *i* (a, b, ...), private: the peer binds it; its only host candidate | `127.10.<block>.<i+1>` |
| side *i*, public: its NAT's address, one UDP socket of the emulator per mapping | `127.20.<block>.<i+1>`, port chosen by the system |
| the STUN server (the emulator) | `127.30.<block>.1`, port chosen by the system |

`block` (0-255) lets several emulators run at once (the suite runs six). Because the NATs and the
STUN server have addresses of their own, "same address" and "same address and port" differ exactly
as on the internet: an address-restricted side admits the other side's second mapping (same public
address, another port) and a port-restricted one does not; the unit tests check both. Sides are told
apart by the source address of what reaches the emulator, so a peer must bind its side's private
address (not `127.0.0.1` or every interface).

**What it does.** Per side, RFC 4787 behaviours: mapping endpoint-independent, address-dependent or
address-and-port-dependent; filtering endpoint-independent, address-dependent or
address-and-port-dependent. The four classic names: full cone (EI/EI), address-restricted (EI/A),
port-restricted (EI/AP), symmetric (AP/AP). A STUN Binding Request to the server is answered with
the sender's mapping toward the server (XOR-MAPPED-ADDRESS only, like `services/stun/`). A packet from side
X to a public port of side Y goes through X's mapping for that destination (created on first use,
remembering the destination), then the path X>Y (loss, delay with jitter, blackhole), then Y's
filtering for the receiving mapping **when it arrives**, and is delivered to the owner of that
mapping from X's mapping's socket, so the receiver sees X's public address and port. With host
candidates removed, the peers never learn an address that is not the emulator's: peer-reflexive
candidates are emulator addresses too.

**Paths**, per direction (`a>b`, `b>a`), changeable at any time over the control channel: loss
(independent per packet), delay plus a uniform jitter that never reorders (a packet waits at least
until the previous one of its path), blackhole from now on. The STUN server's own traffic is not
subject to them.

**Bounds**: 6 sides, 64 mappings (sockets) per side, 1024 remembered destinations per mapping, a
delay queue of 16384 packets / 32 MiB, 4 control connections with lines up to 64 KiB; beyond them
packets are dropped and counted. `serve` ends at `stop`, Ctrl-C, `--lifetime` (default an hour) or,
with `--watch-stdin`, when its parent goes away.

**Not modelled, so not shown by these results**: hairpinning (dropped, counted), port preservation
and port ranges, two hosts behind one NAT, NAT in NAT (CGN), mapping refresh by inbound packets,
ICMP, MTU and fragmentation, bandwidth limits and queueing delay (the only cost of a packet is the
configured delay; the Python loop forwards 1 MiB echoes at 19-29 MiB/s, about what loopback without
it gives, 3), IPv6, and a real kernel's timing. Mappings never expire unless `mapping_timeout` is set.
The emulator says what a NAT with these rules does to libjuice; it does not say which rules real
routers and carriers follow (direct-path.md 7.2, 7.3).

### 6.2 The test (`tests/rtc/NatProgram.cs`, `k2c/suites/nat.py`)

`K2C.Rtc.Tests nat <stunA> <bindA> <stunB> <bindB> <open s>`: two ends in one process, each created
with its side's private address as `bind` and the emulator as its only STUN server. End a offers,
end b answers; the test removes every `typ host` candidate from both descriptions before the other
end sees them (the mod is not involved). Then, by commands from the suite: echo 1 MiB (a sends 64
KiB messages, b echoes, every message compared, checksums), send 10 MiB one way, or watch both ends
after the suite has cut the path. Each cell gets a fresh emulator and process; a cell that does not
open is given 60 s so that the library's own verdict is recorded.

### 6.3 The matrix

Two runs of `python -m k2c test nat`, Windows 11, the PC busy with other work; both passed, 16 of 16
cells as theory. Rows: end a (offers); columns: end b (answers). Time from the answer applied at a to
both ends open (run 1 / run 2); the selected pair as a's local | remote candidate type. Every cell
that opened echoed 1 MiB with every message equal and equal checksums (19-29 MiB/s).

| a \ b | full cone | address-restricted | port-restricted | symmetric |
|---|---|---|---|---|
| full cone | yes, 15/15 ms, srflx\|prflx | yes, 15/15 ms, srflx\|prflx | yes, 14/15 ms, srflx\|prflx | yes, 15/16 ms, srflx\|prflx |
| address-restricted | yes, 78/77 ms, srflx\|srflx | yes, 78/77 ms, srflx\|srflx | yes, 80/76 ms, srflx\|srflx | yes, **580/591 ms**, srflx\|prflx |
| port-restricted | yes, 77/78 ms, srflx\|srflx | yes, 93/78 ms, srflx\|srflx | yes, 79/79 ms, srflx\|srflx | **no**: both ends closed "failed" after 39.5-39.6 s |
| symmetric | yes, 77/78 ms, prflx\|srflx | yes, 92/77 ms, prflx\|srflx | **no**, 39.5-39.6 s | **no**, 39.5-39.6 s |

**Against direct-path.md 7.1: no difference.** Every pair connects except symmetric with symmetric
and symmetric with port-restricted, either way round, including the two cells 7.1 marked [U]
(symmetric with address-restricted). Details the table of 7.1 did not say:

- **Failure is silent for 39.5 s.** In the three cells that cannot connect, each side sent 7 checks
  and all 7 were dropped by the other side's filtering (emulator counters); neither end ever left
  "connecting" until libjuice gave up at `ICE_PAC_TIMEOUT` (39.5 s, `deps/libjuice/src/agent.h:43`),
  and the shim then reported EV_CLOSED reason 2 (failed). For the game this is harmless (the relay
  carries the session all along), but nothing earlier says "this pair will not go direct".
- **Address-restricted offerer with a symmetric answerer opens in about 0.58 s, not 0.08 s**: the
  answerer starts its checks first (it has the offer before the offerer has the answer); its checks
  come from new mappings, which the offerer's NAT drops because the offerer has not yet sent anything
  to that address; the offerer's own first check is dropped by the symmetric side's filtering but
  opens the offerer's NAT to the symmetric side's address; the symmetric side's retransmission
  (libjuice's 500 ms, `MIN_STUN_RETRANSMISSION_TIMEOUT`) then gets through. With the roles swapped
  (symmetric offers) it opens in 77-92 ms. Over the relay, where the answer takes a round trip of
  its own, this timing will differ.
- A full-cone offerer opens in 15 ms; every cell where the offerer's NAT filters takes about 60 ms
  more, presumably one round of libjuice's check pacing (`STUN_PACING_TIME` 50 ms) after the
  answerer's first checks were filtered [U: not traced].
- Where a side is symmetric its own end of the pair is peer-reflexive (its mapping toward the other
  side is learnt from the other side's answer), as expected.

### 6.4 Faults on an open connection

Both sides port-restricted (the common home router), connection open, 1 MiB echoed first.

| Fault | Run 1 | Run 2 |
|---|---|---|
| blackhole both ways, channel idle | a and b closed "failed" (reason 2) after 29.8 / 29.9 s | 29.9 / 29.9 s, reason 2 |
| blackhole both ways, a sending at full speed (b receiving) | a and b closed reason 1 ("channel": SCTP gave up) after 19.7 / 19.7 s | a reason 1 after 19.6 s; b reason 2 after 29.9 s |
| 10 MiB a to b, 2 % loss and 80 ms ± 20 ms each way | 175.4 s, **0.057 MiB/s** (58 KiB/s); every message equal, checksums equal | 174.3 s, the same rate |

- **No end ever reported "disconnected" before it closed**, in any run: libjuice goes from connected
  straight to failed. A silent path costs 30 s when idle (consent freshness, as with the killed
  peer of section 3) and about 20 s for a side with data in flight (usrsctp's retransmission limit;
  the same 20-21 s as the suspended Chrome of 3.1). The receiving side of a busy channel noticed
  after 19.7 s in one run and 29.9 s in the other; why its SCTP gave up in run 1 is [U]. A third
  run (during phase 2) had one idle end close after 19.6 s (the other after 29.8 s), so an idle
  end also sometimes goes at about 20 s, presumably when SCTP had something unacknowledged at the
  cut (a heartbeat or the last echo's tail) [U]. This
  confirms once more that the link layer's own 4 s liveness check (direct-path.md 6.2) is what
  decides, not the library.
- **Loss and delay**: the emulator dropped 167-175 of about 9,400 packets a>b and 119-126 of about
  6,150 b>a (1.8-2.0 %). The rate is what a TCP-friendly congestion control allows: the Mathis
  estimate MSS/RTT × 1.22/√p with about 1,190-byte packets, an RTT of 160-200 ms (the jitter that
  keeps order adds up to 20 ms per direction for back-to-back packets) and p = 0.02 gives 50-64 KB/s
  [U: estimate, matches]. The game needs a few KiB/s in play, so play is unaffected; a 512,000-byte
  world-sync chunk would take about 9 s on such a path. Whether the relay would do better on the
  same network is not measured here (its TCP sees the same loss on the player's access link). The
  transfer never stalled (the 30 s stall check never fired).

### 6.5 Phase 2: the game behind the emulator

**Setup** (`tests/integration/test_multiplayer_nat.py`, suite `multiplayer-nat`). A local relay and
three rig instances (host, client, watcher), each behind its own NAT of one emulator (block 41):

| Instance's option | Value |
|---|---|
| `K2C_DIRECT_BIND` (new, the only mod change of this phase: `DirectSetting.cs`, docs/port/multiplayer.md's test options) | its side's private address, `127.10.41.<n>` |
| `K2C_STUN` | the emulator, `stun:127.30.41.1:<port>` |
| `K2C_DIRECT_SRFLX_ONLY=1` | no host candidate offered |
| `K2C_DIRECT_LOOPBACK=1` | loopback candidates (all of 127/8) accepted |

The relay is reached over loopback TCP, not through the emulator: only the direct path sees NATs
and faults, so in case 4 the relay is a clean path beside a lossy direct one (a real lossy access
link would hurt both). The emulator gained one operation for this, `{"op": "nat"}` / `set_nat`: a
side gets another NAT type at run time and its mappings are forgotten (a router restart). One
session at normal game speed, the host streaming state hashes every 2 s, the client walking and
paying (traffic both ways), each instance's `net_path status` and `net_state` read 1-5 times a
second. The emulator runs inside the test process; the same thing as a separate process is
`python -m k2c natlab serve --side host=... --side client=... --block 41 --watch-stdin`, which prints
each side's `bind` and `stun` for these options.

**Results**, two runs (run 1 / run 2), the PC busy with an Android emulator and APK builds:

| | Run 1 | Run 2 |
|---|---|---|
| suite | PASS, 441.7 s (7 tests) | PASS, 407.5 s (7 tests) |
| hash pairs host-client / host-watcher, mismatches | 167 / 22, 0 | 166 / 21, 0 |
| exceptions, messages dropped, links ended | 0, 0, none | 0, 0, none |

**1. Symmetric with symmetric (cannot connect), 100 s of play.** Both sides stayed on the relay the
whole time (`send_path` relay in every sample, the panel's label `(RELAY)`: `shows_direct` false),
heartbeat age at most 0.7 s on the host and 0.2 s on the client (no stall). The host made **2
attempts** in the 100 s: the first when the session began, the second 30 s after the first ended;
each ended after **15 s** with `open_timeout` (the link layer's `DirectOpenTimeoutMs`, before
libjuice's own 39.5 s verdict of phase 1), `last_end` `local:failed#2`; then `next_attempt_in_ms`
read about 600,000 (two attempts in a row that never opened: one every 10 minutes from then on,
docs/port/multiplayer.md "Attempts"). The emulator dropped every one of the 10 checks each way at the
other side's filtering. Run 2 the same: 2 attempts, each over after 15 s (`open_timeout`), heartbeat age at most 0.8 s, 10 checks each way all filtered.

**2. Both made port-restricted, the host retries** (`net_path retry`). Direct on both sides
**0.52 s** after the retry (run 2: 0.26 s), the channel open after 357 ms (run 2: 205 ms) in the game's own count;
each side offered exactly one candidate, its server-reflexive one (`127.20.41.1 srflx`,
`127.20.41.2 srflx`, `withheld_why` `host_off:1`), and the selected pair is server-reflexive on
both ends. The link's RTT on the clean direct path: 26 ms median (loopback; the probe RTT is
counted in game frames). The game ran on it, the panel showed `(DIRECT)`.

**3. Silent blackhole on the open direct path** (the emulator's link fault, held 12 s, then lifted):

| Fault | Back on the relay (host / client) | End reason (host / client) | Direct again after the lift | Link retransmissions after the switch (host / client) |
|---|---|---|---|---|
| both directions | 4.07 / 4.07 s (run 2: 4.06 / 4.06 s) | silent / silent | 22.2 s (run 2: 22.6 s), by the host's schedule | 151 / 45 frames (run 2: 155 / 43) |
| host>client only | 4.08 / 4.08 s (run 2: 4.06 / 4.06 s) | closed / silent | 52.4 s (run 2: 52.3 s), by the schedule | 157 / 8 frames (run 2: 153 / 12) |

That is the link layer's rule: 4 s of silence on the direct path while the relay shows the peer
alive (`DirectSilenceMs`, `RelayEvidenceMs`), measured from the moment the fault was applied with
samples every 0.2 s; the 20 s hard limit never came into it. With one direction cut, the client
(which hears nothing) declares the path dead; its close reaches the host over the relay, so both
switch at the same sample. The return times are the host's own retry schedule: 30 s after the
first death, 60 s after the second (`RetryWaitsMs`), counted from the death, not from the lift;
nothing had to be retried by hand. Nothing was lost or repeated at the game's level: every hash
pair matched across both switches, no message dropped, no link ended; the frames resent after a
switch are the link's own retransmission of what the dead path had not acknowledged.

**4. 2 % loss and 80 ms ± 20 ms delay on every path**, 60 s of play, then the watcher joins and 30
s more:

| | Run 1 | Run 2 |
|---|---|---|
| path carrying host-client, samples | direct 120 of 120 (both sides) | direct 120 of 120 (both sides) |
| link RTT on the direct path, median / p90 / max | 206 / 384 / 640 ms (clean: 26 ms) | 206 / 456 / 585 ms (clean: 25 ms) |
| link-layer retransmissions, path deaths | 0, 0 | 0, 0 |
| emulator: packets lost host>client / client>host | 133 of 7970 / 102 of 7173 (whole run) | 122 of 7840 / 103 of 6999 |
| watcher's join (world sync) | 4.6 s; its direct path to the host open after 830 ms; the watcher took 3,762 data frames on the direct path and 4 on the relay; at most 77 KB in flight on the direct path; relay send queue at most 76,669 B / 3 frames, unchanged by the join | 3.0 s; direct open after 1,816 ms; 2,712 frames direct, 105 on the relay (the start of the sync, before the switch); relay send queue at most 65,537 B / 2 frames, unchanged |
| the game's heartbeat RTT (host / client), median / max | not recorded in run 1 | 224 / 476 ms and 231 / 702 ms (clean direct path: 38 / 50 ms and 42 / 64 ms) |
| each side's RTT to the relay, median | not recorded | 0.8 / 1.0 ms (loopback TCP, untouched by the emulator) |

**Finding: the link layer keeps a clearly worse direct path while the relay is better.** At 2 %
loss the direct path never died (SCTP below it retransmits; the link's 4 s silence rule never
fires, and the link itself resent nothing), so the game stayed on it with a link RTT of about 206
ms median and up to 585-640 ms, eight times the clean path's, and a game heartbeat RTT of 224-231
ms median (up to 702 ms) against 38-42 ms on the clean direct path, while the relay beside it
answered in about 1 ms. The link layer has no rule that compares the two paths; it leaves the direct path only when
the direct path goes silent. Whether that matters in play is open: the game's hashes matched and
nothing stalled, and in reality the relay would share the player's lossy access link. Not changed
in this phase.

**5. Three NATs**: the watcher was a third side (port-restricted) and its direct path to the host
came up through two NATs under loss and delay (0.8-1.8 s to open), its world sync ran over it
once it was up (what came before went on the relay, and the switch lost nothing), and its 21-22
hash pairs matched the host's. The watcher was not put through the blackholes.

### 6.6 Not verified

- Real NATs: the emulator follows the textbook rules; routers that change behaviour under load,
  CGNs, port-preserving NATs and NAT64 are not covered (direct-path.md 8.4's Docker matrix, T7, is
  the next step there).
- A browser behind the emulator; an Android build behind it (the emulator's addresses are this PC's
  loopback, which the Android emulator cannot bind).
- Symmetric NATs on the watcher's side, faults on the watcher's path, and a lossy relay.
- Long idle periods with expiring mappings (`mapping_timeout` exists and is unit-tested, but no
  measurement with the library was made; libjuice's consent checks every 4-6 s should keep any
  mapping of 30 s or more alive [U]).
