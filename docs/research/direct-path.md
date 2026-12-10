<!-- SPDX-License-Identifier: AGPL-3.0-or-later -->
# A direct path between players (D22): research

Status: research, December 2026. Nothing here has been built or run. It answers the questions of
D22 ("To find out before building") and proposes a design and an order of experiments.

Markers:

- **[V]** verified by reading this repository or this machine (file and line given where useful).
- **[D]** documented at the URL given next to it (read for this document).
- **[U]** unverified: inference, memory, or an estimate. Each one is something an experiment in
  section 10 settles.

## 1. Recommendation in short

- **Native stack: libdatachannel** (C/C++, MPL-2.0) with libjuice for ICE, usrsctp for SCTP and
  Mbed TLS for DTLS, built from source with CMake: NDK r27c for Android arm64 and x86_64, MSVC
  for Windows x64. One shared library per platform (`libk2c_rtc.so` / `k2c_rtc.dll`) that also
  holds a small C shim of our own.
- **No callbacks into managed code.** The shim takes libdatachannel's callbacks on its threads
  and queues them; C# polls the queue once per frame on the main thread, exactly as the browser
  build already polls its WebSocket (`port/web-shell/lib/k2c_ws.jslib` on the web branch). The same C# code
  then runs on the Mono rig, under IL2CPP and (with a jslib instead of the shim) in the browser.
- **Browser: the page's own `RTCPeerConnection`** behind a polled jslib (`k2c_rtc.jslib`) with
  the same event model.
- **One negotiated, ordered, reliable data channel** (id 0) per peer pair. The host offers. Offer
  and answer travel as opaque binary frames through the relay; the relay does not change.
- **The switch lives one layer below `RelayConnection`**, not in it: a per-peer link layer that
  takes over the two calls everything uses today (`RelayClient.SendBinary(peer, …)` and
  `RelayClient.TryDequeue`). It numbers every frame, acknowledges, keeps unacknowledged frames
  and resends them on the relay when the direct path dies. The game's `INetworkConnection`
  implementation stays as it is.
- **The relay stays the anchor.** Membership, `peer_left`, kicks and room closure still come only
  from it; losing the relay still ends the session.

## 2. Today's code, as far as it matters here

| Fact | Where | Consequence |
|---|---|---|
| Every binary frame to a peer goes through `RelayClient.SendBinary(peer, payload)`: game packets from `RelayConnection.Flush`/`SendControl`, HELLO and ROLE_REPLY and the cheat frames from `Session`, WATCH and the watcher's stream from `WatchFeed` | [V] `RelayConnection.cs:484,498`, `Session.cs:710,894,957,1054,1068,1076`, `WatchFeed.cs:169,185,316` | Three senders share one per-peer order (a SAMPLE marker must stay between the same game messages; WATCH start must precede the stream). A switch inside `RelayConnection` alone would break that order. The seam is the per-peer frame, below all three. |
| Everything received comes out of `RelayClient.TryDequeue` as `Item`s (control items and `Binary` items with `Peer` and `Data`), drained by `RelayConnection.Pump` on the main thread | [V] `RelayConnection.cs:329-361` | A link layer that hands out the same `Item`s in the same order needs no change in `RelayConnection`, `WatchFeed` or `Session` beyond the type they hold. |
| Relay payloads are at most 65536 bytes; `Framing.Split` takes the limit as a parameter; batches flush at `MaxPayload - 1024` | [V] `RelayProtocol.cs:24`, `Framing.cs:78`, `PacketBatch.cs:21` | A 5-byte sequence header fits if fragments are cut at 65531 bytes instead of 65536. |
| Unknown frame kinds: a client ignores them; an older **host** counts an unknown frame **from a watcher** as a framing error | [V] `RelayConnection.cs:417-418`; `docs/port/multiplayer.md` "Compatibility tag" | New frames must be sent by the host first and by a joiner only after the host has shown it knows them. |
| The relay has no flow control: a receiver whose queue passes 1 MiB or 1024 frames is dropped | [V] `services/relay/PROTOCOL.md` section 9 | Resending a backlog on the relay after the direct path dies must be paced (section 6.5). |
| Unknown JSON fields in relay replies are ignored by clients | [V] `services/relay/PROTOCOL.md` section 3; `RelayClient.OnText` reads named fields only | The relay can announce the STUN server in `hosted`/`joined` without breaking older clients. |
| The browser build already abstracts the relay socket (`IRelayTransport`: threads on desktop and Android, a per-frame pump over the page's WebSocket in the browser) | [V] `port/mod/K2C.Mod/Net/PolledRelayTransport.cs`, `…/ThreadedRelayTransport.cs`, `port/web-shell/lib/k2c_ws.jslib` | The link layer sits above `RelayClient` on both branches; the direct path gets the same polled shape. |
| The APK's manifest has `INTERNET` and `ACCESS_NETWORK_STATE`; min SDK 25, target SDK 36 | [V] `port/android-shell/AndroidManifest.xml:13-14`, `k2c/androidshell.py:24-25` | No new permission is needed for UDP. |
| Native libraries per ABI are a list in the build | [V] `k2c/build.py:151-152` | Adding `libk2c_rtc.so` is one entry per ABI. |
| The rig takes no `Plugins` folder from the game | [V] `k2c/rig.py:48` | The rig build has to put `k2c_rtc.dll` into `KingdomTwoCrowns_Data/Plugins/x86_64/` itself. |
| A stand-alone .NET 8 test program compiles the mod's network files without Unity | [V] `tests/unit/net/K2C.Net.Tests.csproj` | The link layer and the native path can be tested there first, on Windows and in Linux containers. |
| Build tools used: CMake, Ninja, LLVM clang, MSVC Build Tools 2022 and 18, NDK 27.2.12479018 (and 28.2), Go, Perl (Git's), Docker Desktop, WSL | [V] `command -v` | Everything section 10 needs to build is present; nothing was built for this document. |

## 3. Question 1: the WebRTC implementation for Android IL2CPP and the Windows Mono rig

### 3.1 Comparison

| | libdatachannel | com.unity.webrtc | SIPSorcery | Google libwebrtc | pion (Go) | str0m (Rust) |
|---|---|---|---|---|---|---|
| Licence | MPL-2.0 since v0.18 [D] [repo](https://github.com/paullouisageneau/libdatachannel) | Unity Companion Licence [D] [LICENSE.md](https://raw.githubusercontent.com/Unity-Technologies/com.unity.webrtc/main/LICENSE.md) | BSD-3-Clause **plus an "Additional Use Restriction"** (geographic and purpose limits, stated to take precedence) since May 2025 [D] [LICENSE.md](https://raw.githubusercontent.com/sipsorcery-org/sipsorcery/master/LICENSE.md) | BSD-3-Clause [U] | MIT [U] | MIT or Apache-2.0 [D] [repo](https://github.com/algesten/str0m) |
| AGPL-3.0-or-later compatible | Yes: AGPL-3.0 is an MPL "Secondary License" and a Larger Work may be under other terms (MPL 2.0 sections 1.12, 3.3) [D] [MPL 2.0](https://www.mozilla.org/en-US/MPL/2.0/) | No (licence tied to Unity use; not a free licence) [U] | Current versions: no, a use restriction cannot be passed on under the AGPL [U, legal reading]. Releases before May 2025: BSD-3 only [U] | Yes [U] | Yes [U] | Yes [U] |
| Dependencies | libjuice (MPL-2.0, ICE, no required deps [D] [libjuice](https://github.com/paullouisageneau/libjuice)), usrsctp (BSD-3 [D] [usrsctp](https://github.com/sctplab/usrsctp)), plog, a TLS library: OpenSSL (default), GnuTLS or Mbed TLS (Apache-2.0 OR GPL-2.0-or-later [D] [mbedtls](https://github.com/Mbed-TLS/mbedtls)); libsrtp only with media; `NO_MEDIA` and `NO_WEBSOCKET` remove those parts [D] [BUILDING.md](https://github.com/paullouisageneau/libdatachannel/blob/master/BUILDING.md) | libwebrtc M116 [D] [README](https://raw.githubusercontent.com/Unity-Technologies/com.unity.webrtc/main/README.md) | BouncyCastle (DTLS), its own SCTP and ICE in C# [U] | its own BoringSSL, usrsctp/dcsctp, gn/ninja toolchain [U] | none outside Go [U] | aws-lc-rs by default, other crypto back ends selectable [D] [repo](https://github.com/algesten/str0m) |
| Build from source for Android on Windows | CMake with the NDK's toolchain file; no Android-specific instructions upstream [D] [BUILDING.md](https://github.com/paullouisageneau/libdatachannel/blob/master/BUILDING.md); Android is a listed platform [D] [repo](https://github.com/paullouisageneau/libdatachannel) | Only through libwebrtc (below) | No native part | "Android development is only supported on Linux" [D] [webrtc.org](https://webrtc.github.io/webrtc-org/native-code/android/) | `GOOS=android -buildmode=c-shared` with the NDK's clang [U] | cargo with the NDK linker; arm64 Android "compiled but not tested" upstream [D] [repo](https://github.com/algesten/str0m) |
| Windows x64 | CMake + MSVC (NMake or Ninja) [D] [BUILDING.md](https://github.com/paullouisageneau/libdatachannel/blob/master/BUILDING.md) | prebuilt in the package | managed | Windows build exists [U] | yes [U] | tested upstream [D] |
| Size per ABI | about 1.5–3 MB stripped with `NO_MEDIA`, `NO_WEBSOCKET` and Mbed TLS [U, estimate; measured in E1] | tens of MB with media [U] | managed DLLs plus BouncyCastle, several MB [U] | about 10 MB or more [U] | about 10 MB or more (Go runtime) [U] | a few MB [U] |
| Calling it from C# under IL2CPP | P/Invoke on a plain C API (`rtc.h`, `int` handles) [D] [rtc.h](https://github.com/paullouisageneau/libdatachannel/blob/master/include/rtc/rtc.h) | the package's own C# (needs a Unity project) | ordinary managed code; AOT behaviour unproven | JNI through `AndroidJavaObject`, or a C++ wrapper of our own | P/Invoke on cgo exports | P/Invoke on a C ABI we would write in Rust |
| Android side | none beyond `INTERNET` [U] | IL2CPP, arm64 only, no x86_64 [D] [requirements](https://docs.unity3d.com/Packages/com.unity.webrtc@3.0/manual/requirements.html) | none | Java classes, `PeerConnectionFactory` initialisation with a context [U] | none | none |
| Maintenance | active: v0.25.0 and v0.24.9 on 29 Nov, v0.24.8 on 22 Nov, v0.24.7 on 21 Nov [D] [releases](https://github.com/paullouisageneau/libdatachannel/releases) | **"com.unity.webrtc is deprecated"** [D] [README](https://raw.githubusercontent.com/Unity-Technologies/com.unity.webrtc/main/README.md) | active [U] | active, but no current official Android AAR (JCenter is gone) [U] | active [U] | active [D] |
| Browsers | "compatible with browsers Firefox, Chromium, and Safari" [D] [repo](https://github.com/paullouisageneau/libdatachannel) | yes | yes [U] | reference implementation | yes [U] | yes [U] |
| Known problems on Android or IL2CPP | none found for the C API; Android not mentioned in the last five release notes [D] [releases](https://github.com/paullouisageneau/libdatachannel/releases) | WebGL not supported; arm64 only [D] | AOT unproven; managed DTLS and SCTP on a 5-fps phone host [U] | Linux-only Android build, huge | Unity's tracker: Go plugins not supported, Go's signal handlers confuse the GC and corrupt the heap [D] [Unity issue](https://issuetracker.unity3d.com/issues/any-inverse-pinvoke-will-cause-the-process-to-crash); Go issue 19472: crashes only with Unity on Android 7+ [D] [golang/go#19472](https://golang.org/issue/19472) | no C API; we would write and maintain one |

Others considered: Microsoft's MixedReality-WebRTC (archived, built on libwebrtc, Windows/UWP focus
[U]); libpeer (C, embedded-oriented, Mbed TLS, usrsctp; smaller community [U]); webrtc-rs
(Rust, MIT/Apache, async runtime inside [U]). None beats libdatachannel on the points that matter
here.

**Verdict.** libdatachannel. It is the only candidate that is free and AGPL-compatible, has a C
API made for foreign callers, builds with CMake for every target from this Windows host, has no
runtime of its own inside our process, and is actively maintained. Unity's package is deprecated
and licence-incompatible; SIPSorcery's current licence is incompatible and its AOT behaviour
unknown; libwebrtc cannot be built for Android on Windows; pion brings a second runtime into a
process that Unity's own tracker says it does not support.

### 3.2 Build from source

All [U] until E1 has run; the tools are present [V].

| Target | How |
|---|---|
| Android arm64-v8a, x86_64 | CMake + Ninja with `<ndk>/build/cmake/android.toolchain.cmake`, `ANDROID_ABI=arm64-v8a` / `x86_64`, `ANDROID_PLATFORM=android-25`, `ANDROID_STL=c++_static`, `-DNO_MEDIA=ON -DNO_WEBSOCKET=ON -DNO_EXAMPLES=ON -DNO_TESTS=ON -DUSE_MBEDTLS=ON`, Mbed TLS built first with the same toolchain. Link flags `-Wl,-z,max-page-size=16384` (D8's stock libraries are 16 KiB aligned [V, D8]) and `-Wl,--exclude-libs,ALL`, a version script exporting only `k2c_rtc_*`. |
| Windows x64 | the same CMake project with MSVC (`-G Ninja` from a developer prompt), `/MT` so the DLL needs no extra runtime. |
| Linux x64 (tests in containers only) | the same project with gcc or clang inside a container. |

Why Mbed TLS and not the default OpenSSL: OpenSSL's Android build runs its Perl `Configure` and
`make`, which wants a Unix shell; Mbed TLS is a CMake project [D] [mbedtls](https://github.com/Mbed-TLS/mbedtls),
so one CMake toolchain builds everything. It also gives the same DTLS code on rig and phone.
Mbed TLS 4.x includes TF-PSA-Crypto and its development branch needs Perl and Python to generate
sources [D]; release tarballs or the 3.6 LTS line avoid that [U]. libdatachannel v0.25.0 added
Mbed TLS 4.1 support [D] [releases](https://github.com/paullouisageneau/libdatachannel/releases).

Sources are fetched at a pinned tag and commit by the build (the way the pipeline fetches its other
tools), never committed: the repository keeps only our shim, the CMake glue and the pin.

### 3.3 Calling it from C#

**The shim.** About 300 lines of C, ours (AGPL), compiled into the same shared library:

```
int  k2c_rtc_create(const char *stun_list, int port_min, int port_max, int flags); // -> handle
int  k2c_rtc_offer(int h);                       // gather, then an event carries the full SDP
int  k2c_rtc_set_remote(int h, const char *sdp, const char *type); // offer or answer
int  k2c_rtc_send(int h, const void *data, int len);   // 1 queued, 0 not open, -1 too large
int  k2c_rtc_buffered(int h);                    // bytes libdatachannel still holds to send
int  k2c_rtc_next(int h, int *kind, int *code, void *buf, int cap); // oldest event, or 0
void k2c_rtc_free(int h);                        // closes and forgets; no event after it
```

Events (`kind`): local description complete, connection state (connected, disconnected, failed,
closed), channel open, message, channel closed, error, selected candidate pair (types only). The
shim creates the channel itself (`rtcCreateDataChannelEx` with `negotiated`, stream 0) and closes
any other channel the peer opens. It bounds its queue (bytes and events) like `K2C_WsOpen`'s
`maxQueued` [V, web branch `k2c_ws.jslib` header] and refuses messages above the agreed size.

**Why no managed callbacks.** libdatachannel delivers everything through callbacks on its own
thread pool (the C API has setters for local description, candidates, state, gathering state,
open, close, message [D] [rtc.h](https://github.com/paullouisageneau/libdatachannel/blob/master/include/rtc/rtc.h));
the docs do not say which thread runs them, and `rtcDeletePeerConnection` waits for scheduled
callbacks [D] [DOC.md](https://github.com/paullouisageneau/libdatachannel/blob/master/DOC.md).
Messages can be polled instead (`rtcReceiveMessage`, only while no message callback is set [D]
DOC.md), but there is no getter for connection or gathering state [D] rtc.h, so some callbacks
are unavoidable. Taking them in C removes the managed side's exposure:

- Under IL2CPP a callback must be a static method marked `[MonoPInvokeCallback]` [D]
  [Unity manual](https://docs.unity.com/en-us/engine/6000.3/manual/programming-environment/plug-ins/native/invoke/managed).
  IL2CPP's generated reverse-P/Invoke wrappers attach an unknown thread for the call and detach it
  afterwards: the code generator in this Unity install contains `ScopedThreadAttacher
  _vmThreadHelper;` [V] (`tools/unity/6000.3.8f1/Editor/Data/il2cpp/build/deploy/Unity.IL2CPP.dll`),
  and `ScopedThreadAttacher` attaches when `Thread::Current()` is null and detaches in its
  destructor [V] (`…/il2cpp/libil2cpp/vm/ScopedThreadAttacher.cpp:7-18`). So it would work, at
  the cost of an attach per callback and of delegates that must never be collected.
- Under desktop Mono, native threads calling a marshalled delegate are attached by Mono [U].
- In the browser there are no threads at all, so the jslib queues and the game polls [V, web
  branch design].

With the shim all three builds share one C# `IDirectPath` with a `Poll()` per frame. Polling once
per frame adds at most one frame of delay, the same as the relay today (its inbox is drained by
the same pump [V] `RelayConnection.cs:329`).

**Loading.** C# declares `[DllImport("k2c_rtc")]`. IL2CPP's POSIX loader tries the name with the
prefixes and suffixes `""+".so"`, `"lib"+".so"` and others [V]
(`…/libil2cpp/os/Posix/LibraryLoader.cpp:37-44`), so `libk2c_rtc.so` in the APK's `lib/<abi>/` is
found by `dlopen` [U on a device]. On the rig, Unity's Windows player looks in
`<Data>/Plugins/x86_64/` [U for this rig]. Fallback if dynamic loading fails under IL2CPP: link
the static archive into `libil2cpp.so` through the IL2CPP native link step and use
`[DllImport("__Internal")]` [U]; Unity documents `__Internal` for statically linked plug-ins
[D] [forum summary](https://discussions.unity.com/t/dynamic-c-library-not-found-dllnotfoundexception-by-c-external-method-on-android/858716).

### 3.4 Android specifics

| Topic | Finding |
|---|---|
| Permissions | `INTERNET` is enough for UDP sockets; it is already there [V]. No multicast lock: we do not do mDNS ourselves. |
| Java classes | none. libjuice enumerates interfaces with the C library [U]. |
| Network change (Wi-Fi to mobile data) | ICE breaks; our liveness check notices within 4 s (section 6) and the relay carries on. Today the relay's own TCP connection breaks as well on such a change [U], so this is no worse. No ICE restart is needed: each attempt is a fresh peer connection. |
| 16 KiB pages | link with `max-page-size=16384` like the stock libraries [V, D8]; the APK writer already aligns stored `.so` entries [V, D9]. |
| Symbol clashes | static libc++ and hidden symbols; only `k2c_rtc_*` exported [U]. |
| Power | one probe a second on the direct path while it is up; negligible next to rendering [U]. |

### 3.5 Fallbacks

1. **libdatachannel loads but misbehaves only under IL2CPP's loading**: link it statically into
   `libil2cpp.so` (`__Internal`).
2. **libdatachannel itself fails on Android** (ICE gathering, SCTP, crashes we cannot fix):
   **str0m** behind a C ABI we write in Rust. It is sans-I/O (no threads of its own; the caller
   moves datagrams and time) [D] [repo](https://github.com/algesten/str0m), which fits the
   polled design even better, at the price of a Rust toolchain and our own binding.
3. A managed stack (SIPSorcery from before the licence change) only if both fail: unproven under
   AOT, heavy (BouncyCastle), and slow on a phone host [U].

## 4. Question 2: the browser side

**What the build needs.** A jslib `k2c_rtc.jslib` beside `k2c_ws.jslib`, with the same rules
[V, web branch]: integer handles, events queued in JavaScript and taken by C# once per frame, no
call back into C#. Functions mirror the shim: create (ICE servers as JSON), offer, set remote,
send (bytes copied out of the heap), buffered amount, next event, free. Inside:
`new RTCPeerConnection({iceServers})`, `pc.createDataChannel('k2c', {negotiated: true, id: 0})`,
`binaryType = 'arraybuffer'`, wait for `icegatheringstate` `complete` (capped at 5 s) before
handing out `pc.localDescription.sdp`.

**Interoperability with libdatachannel.**

| Topic | Finding |
|---|---|
| Browsers | Firefox, Chromium and Safari are named as compatible [D] [libdatachannel](https://github.com/paullouisageneau/libdatachannel). |
| Ordered reliable channel | the default of `createDataChannel`; libdatachannel's `rtcReliability` defaults to reliable and ordered [D] [rtc.h](https://github.com/paullouisageneau/libdatachannel/blob/master/include/rtc/rtc.h). Negotiated id 0 on both sides avoids the in-band open handshake. |
| Message size | SDP `a=max-message-size` sets the limit; without it the default is 64 KiB (RFC 8841) [U]. Chrome is reported to fail above 256 KiB whatever the peer announces [D] [adapter PR](https://github.com/webrtcHacks/adapter/pull/702). Browser behaviour around `maxMessageSize` still differs in 2026 [D] [W3C list](https://lists.w3.org/Archives/Public/public-webrtc/2026Apr/0029.html). **Our messages stay at most 65536 bytes** (the relay's own limit, header included), well inside every limit. libdatachannel reports the negotiated value (`rtcGetRemoteMaxMessageSize`) [D] rtc.h; the shim checks it and refuses the path if it is below 65536. |
| SCTP fragmentation | messages above one packet are fragmented by SCTP; Firefox handles explicit end-of-record since 57 [D] [Mozilla blog](https://blog.mozilla.org/webrtc/large-data-channel-messages). Without message interleaving a 64 KiB message holds the channel for its duration; with one ordered channel that costs nothing. |
| Backpressure | browser: `bufferedAmount` and `bufferedamountlow`; libdatachannel: `rtcGetBufferedAmount`, `rtcSetBufferedAmountLowThreshold` [D] rtc.h. The link layer's own window (section 6) keeps the buffer far below the point where Chrome refuses `send` [U: 16 MiB]. |
| Host candidates | browsers publish `.local` mDNS names instead of LAN addresses; libdatachannel lists mDNS candidates as supported [D] [repo](https://github.com/paullouisageneau/libdatachannel); whether it resolves them on Android is [U]. Across the internet it does not matter (server-reflexive candidates carry the public address). |
| DTLS | DTLS 1.2 with ECDSA certificates on both sides [U]. If browsers ever require DTLS 1.3 only, the native side would need it too [U, not announced]. |

**Page and site.** No new server and no header change: `RTCPeerConnection` is not
governed by `connect-src` [U]. The STUN host must be reachable over UDP from the browser.

## 5. Question 3: signalling through the relay

### 5.1 Principles

- **The relay does not change.** Offers and answers are binary frames like any other
  (`[dst][payload]`); the relay routes them without reading them, as it routes game data
  [V] `services/relay/PROTOCOL.md` section 4. It can read them (it can read everything today), but it
  learns nothing it could not already: it sees both public addresses on its sockets. New to it
  are LAN addresses in host candidates (section 9).
- **The host offers**, to each peer whose place is settled (the player after HELLO, the watcher
  after its HELLO). Only one side ever offers, so offers never collide. A joiner that wants a new
  attempt asks for one (`RTC_END` with "retry", below); the host decides when.
- **No trickle in version 1.** Each side waits until gathering is complete (or 5 s) and sends one
  description with all its candidates. The game is already playing over the relay, so the second
  or two this costs is invisible, and one frame each way is easier to bound and to test. Trickle
  can come later with the reserved kind `0x2A`.

### 5.2 Frames (mod frame kinds, inside the relay payload)

| Kind | Name | Payload | Who, when |
|---|---|---|---|
| `0x20` | LINK_CAPS | `u8` link version (1), `u8` flags: 1 direct allowed here, 2 browser, `u16` max message size accepted | host to each joiner after ROLE_REPLY (player or watcher); the joiner answers with its own only after receiving the host's. An older joiner ignores it [V] `RelayConnection.cs:417`; an older host never receives one. |
| `0x21` | LDATA | `u32` seq, then the frame as today (`0x01`-`0x18`) | every per-peer frame of a side once both CAPS are exchanged; on either path |
| `0x23` | ACK | `u32` highest seq delivered in order | receiver, section 6 |
| `0x24` | PROBE | `u32` nonce, `u32` sender's milliseconds | direct path only, once a second |
| `0x25` | PROBE_REPLY | the PROBE's eight bytes | direct path only |
| `0x26` | PATH | `u8` 1 relay, 2 direct; `u32` first seq sent on it | informational, on the relay; for logs and tests |
| `0x28` | RTC_OFFER | `u16` attempt, SDP (UTF-8) | host to joiner, relay only |
| `0x29` | RTC_ANSWER | `u16` attempt, SDP | joiner to host, relay only |
| `0x2A` | RTC_CANDIDATE | reserved for trickle | |
| `0x2B` | RTC_END | `u16` attempt, `u8` reason: 1 failed, 2 not now (relay only switched on), 3 limit, 4 retry please, 5 closed | either side, relay only |

Kinds `0x20`-`0x2B` must be added to `Framing.IsControl` handling so they bypass the hold queue
the way HELLO does [V] `Framing.cs:154`, `RelayConnection.cs:339`. Signalling, ACK and PROBE are
link control: never wrapped in LDATA, never numbered. The network version can stay `m1`: the
exchange is opt-in on both sides, as the watcher's frames were [V] `docs/port/multiplayer.md`
"Compatibility tag".

### 5.3 Limits (enforced by the receiving mod; the relay cannot see them)

| What | Limit | Beyond it |
|---|---|---|
| SDP size | 16 KiB | framing error of that peer (three end the peer, as today [V] `RelayConnection.cs:30`) |
| SDP content | exactly one `m=application` section, `a=fingerprint:sha-256`, no audio or video | attempt refused (`RTC_END` 3) |
| Candidates in one SDP | 16; UDP only; port 1024 or above; no loopback, multicast, broadcast or unspecified addresses (loopback allowed by a test knob) | the rest dropped before the SDP is applied |
| Offers taken from the host | one attempt at a time; at most 1 per 10 s and 10 per session | ignored, counted |
| `RTC_END` "retry please" from a joiner | at most 1 per 30 s | ignored |
| Attempt time | 15 s from offer to an open channel | `RTC_END` 1, peer connection freed |

The relay's own limits stay as they are; a signalling frame is a few KiB once per attempt.

### 5.4 STUN address per deployment

1. **The relay announces it.** New optional field in `hosted` and `joined`:
   `"ice":{"stun":["stun:k2c.example.org:3478"]}`, from the relay's environment variable
   `K2C_RELAY_STUN` (comma-separated, at most two). Older clients ignore it [V] (unknown fields).
   This keeps the STUN server tied to the deployment that runs it (`services/stun/` sits beside the relay
   [V] `services/stun/README.md`), needs no setting in the game, and the host and its joiners get the same
   list.
2. **Test override.** Environment `K2C_STUN` on desktop, system property `debug.k2c.stun` on
   Android, page config in the browser, like `K2C_RELAY` [V] `docs/port/multiplayer.md` "Setup".
   `none` means host candidates only.
3. **No built-in public default.** Without an announced server the game uses host candidates
   only (same LAN, or IPv6 end to end). Asking a third party's STUN server would tell it who plays
   with whom; that is the operator's choice, not the game's.

Accepted values: scheme `stun:`, a host name or IPv4 literal, an optional port; `turn:` is refused
(no TURN, by decision).

### 5.5 As built (E6)

Where the wiring (docs/port/multiplayer.md, "Direct path") differs from 5.2-5.4:

- **Not through `Framing.IsControl`.** `RelayConnection.Deliver` takes `0x20` and `0x28`-`0x2F`
  aside before the hold queue, the watcher feed and `HandleBinary`, and hands them to the
  signalling (`NetLinks.OnSignal`). The effect is the one asked for (never held, at any time)
  without touching the session frames' path.
- **SDP is ASCII**, not UTF-8: an SDP is ASCII by its grammar, and a byte above `0x7F` is a
  malformed frame (framing error).
- **Offers beyond the limit** (sooner than 10 s after the previous one, or the eleventh) are
  answered with `RTC_END` 3 "limit" and counted, not silently ignored, so the host stops waiting
  for an answer at once instead of after its 15 s.
- **LINK_CAPS again** when a side's flags change (the Mod page switch, the library): the update is
  always applied; an attempt it makes possible starts no sooner than 2 s after the previous
  LINK_CAPS, so a switch toggled quickly costs no attempts.
- **STUN** as 5.4, with the relay checking `K2C_RELAY_STUN` at start (at most two, `stun:` only)
  and the mod checking the announced list again (`RelayProtocol.GetStun`); `K2C_STUN=none` and no
  announced server both mean host candidates only.
- **Test knobs** beside `K2C_STUN`: `K2C_NET_LINKS=0` (this side behaves like a build without
  links), `K2C_DIRECT_LOOPBACK=1` (bind 127.0.0.1, accept and offer loopback candidates) and
  `K2C_DIRECT_SRFLX_ONLY=1` (offer server-reflexive candidates only, 8.2); Android properties
  `debug.k2c.net_links`, `debug.k2c.direct_loopback`, `debug.k2c.direct_srflx_only`.

## 6. Question 4: moving between the paths without losing, repeating or reordering

### 6.1 Where it lives

A new class, here called `PeerLinks`, owned by the session next to `RelayClient`:

```
RelayConnection, WatchFeed, Session
        |  Send(peer, frame)          TryDequeue(out Item)
     PeerLinks  -- per peer: seq/ack state, retransmit buffer, reorder buffer, path state
        |                    \
   RelayClient (as today)   IDirectPath (native shim via P/Invoke, or the browser jslib)
```

It replaces the direct `_client.SendBinary` calls (section 2, eleven call sites) and the
`_client.TryDequeue` in `RelayConnection.Pump`. It passes relay control items through in their
relay order. The game's `INetworkConnection` (`RelayConnection`) does not change. This refines
the expectation of "one transport under the game's connection interface": the transport that owns
both paths has to sit under all three senders of per-peer frames, not inside the one that
implements the interface. It runs on the main thread only; the relay's threads and the shim's
threads only fill queues.

### 6.2 The protocol (each direction on its own)

Sender, per peer:

1. After both LINK_CAPS, every frame gets the next `seq` (starting at 1) and is sent as LDATA on
   the sender's **current path**. A copy stays in the retransmit buffer until acknowledged.
2. The current path is the relay, until the direct channel is open **and** one PROBE has come
   back on it (a round trip proves both directions). Then the sender sends PATH(direct, seq) on the
   relay and all new frames on the direct channel.
3. On **direct death** (channel closed, ICE failed, or nothing received on it for 4 s while
   PROBEs go out every second): the sender frees the peer connection, sends PATH(relay, seq), and
   resends every unacknowledged frame **on the relay, in seq order, paced** (6.5), then carries on
   there.
4. Acknowledged frames leave the buffer. If more than 8 MiB stays unacknowledged, the peer is
   treated as lost (player: `connection_lost`; watcher: sent home "failed"), like a relay that
   drops a slow consumer.

Receiver, per peer:

1. Keeps `next` (the next seq to deliver). An LDATA with `seq == next` is delivered (as the same
   `Item` the relay would have produced), and so is everything buffered after it in order.
   `seq < next`: a duplicate, dropped and counted. `seq > next`: held in the reorder buffer.
2. The reorder buffer holds at most 8 MiB or 8192 frames; beyond that the peer is faulted (as
   for broken framing).
3. Sends ACK(`next - 1`) every 100 ms while new frames arrive, after every 64 KiB, and at once
   after a PATH frame; on the direct channel while it is healthy, else on the relay.
4. Accepts frames from both paths at any time. Before the first LDATA of a peer, plain frames
   from the relay are delivered as today; after it, a plain data frame from that peer is a framing
   error.

Why nothing is lost, repeated or reordered:

- Lost: a frame stays buffered until the receiver has delivered it and everything before it
  (cumulative ACK). Every path death resends all of them on the relay, which is reliable while
  it is up. If the relay goes too, the session ends as it does today.
- Repeated: delivery is by `seq == next` only; a copy that arrives twice (late on the dead path,
  and again from the resend) is below `next` the second time.
- Reordered: delivery is strictly in seq order across both paths. Frames sent on the direct path
  that overtake frames still in the relay's queue wait in the reorder buffer.

Who decides: each sender, for its own direction, from what it observes. No agreement is needed
for correctness; the two directions may use different paths for a moment. The host alone decides
when to **attempt** (offers).

### 6.3 The four cases

| Case | What happens |
|---|---|
| Start on the relay | as today; seq numbering starts after the CAPS exchange, which is during the join (before or during the world sync). |
| Move to direct | per direction, after the first PROBE round trip; the receiver holds direct frames until the relay's in-flight ones arrive. In flight on the relay is about one relay round trip of traffic (a few KiB in play; up to one 512000-byte world-sync chunk and its batch, which the game paces by acknowledgement [V] `docs/port/multiplayer.md` "Limits"). |
| Direct dies mid-game | 4 s without anything on it (or an explicit close/failure, usually faster); unacknowledged frames are resent on the relay. The game sees a stall of up to about 4 s plus a relay round trip, well inside its 60 s heartbeat limit [V] `docs/port/multiplayer.md` "Slow games". |
| Direct comes back | the host offers again after 30 s, then 60, 120, 240 s, then every 5 minutes; at most 10 attempts per peer per session; two attempts in a row that never connect (no candidate pair worked) stop the retries for that peer, except one every 10 minutes. A success switches as in "Move to direct". |

Flapping guard: after a direct death the sender stays on the relay until a new attempt has
succeeded; a path is never resumed, only replaced.

### 6.4 Sizing

| Quantity | Value | Basis |
|---|---|---|
| Frames per second in play | about one game packet per poll, so up to the frame rate (60), plus markers | [V] `RelayConnection.Flush` per poll |
| Overhead | 5 bytes per frame (kind + seq), an ACK of 5 bytes every 100 ms, a PROBE pair a second: under 0.5 KiB/s | arithmetic |
| Unacknowledged in play | one round trip plus 100 ms: a few KiB | arithmetic, "a few KiB per second" [V] D22 |
| Unacknowledged in a world sync | about one 512000-byte chunk plus a batch; up to the watcher's paced stream (128 KiB per frame [V] `docs/port/multiplayer.md` "Design" step 3) | game paces by acks |
| Retransmit buffer cap | 8 MiB per peer | 8 times the largest expected |
| Reorder buffer cap | 8 MiB / 8192 frames per peer | same |
| `seq` space | `u32`: at 60 frames a second it wraps after about two years | no wrap handling |

### 6.5 Two flow-control points that are new

- **Resending on the relay.** Dumping a 1 MiB backlog on the relay at once can overflow the
  receiver's relay queue (1 MiB or 1024 frames) and get it dropped [V] `services/relay/PROTOCOL.md`
  section 9. The sender therefore keeps at most 512 KiB and 512 frames unacknowledged *on the
  relay*; it resends the rest as ACKs come back.
- **The watcher's feed.** `WatchFeed` drains up to 128 KiB per frame because the relay would drop
  a watcher whose queue passes 1 MiB [V] `docs/port/multiplayer.md`. On the direct path the limit is
  the SCTP buffer instead. `PeerLinks` should expose unacknowledged bytes per peer, and
  `WatchFeed.Drain` should stop above 1 MiB. That also bounds the watcher on the relay better
  than today.

### 6.6 The watcher (D7)

The host keeps one `PeerLinks` entry per peer, so the watcher has its own seq space, buffers,
peer connection and attempts, independent of the player's. The host has at most two peer
connections. The watcher's stream (snapshot and live copy) benefits most from a direct path: it
roughly doubles the host's upload [V] `docs/port/multiplayer.md` "Limits of watching". Nothing in
`WatchFeed`'s ordering changes: its frames go through `PeerLinks.Send(peer, …)` like the
player's. Player and watcher never talk to each other (the relay is a star [V]
`services/relay/PROTOCOL.md` section 1), and neither do their direct paths.

### 6.7 What the relay still decides

`peer_left`, kicks and `room_closed` end that peer's link at once (peer connection freed, buffers
dropped). Frames arriving on a direct path after `peer_left` are dropped. The relay's guarantee
that a client's frames reach the host before its `peer_left` [V] `services/relay/PROTOCOL.md` 6.2 holds
only for relay frames; anything sent directly and still in the reorder buffer at that moment is
dropped, which matches "the peer left". Losing the relay socket ends the session as today;
keeping a session alive on the direct path alone would need membership without the relay and is
left out.

## 7. Question 5: what direct connections will achieve

### 7.1 What STUN alone can do

With only STUN, two peers connect when at least one side's NAT keeps the same public port for
all destinations (endpoint-independent mapping) and the other side's filtering lets the first
side's probes in once it has sent its own (RFC 4787 terms; ICE sends from both sides at once).

| Side A \ Side B | full cone | address-restricted | port-restricted | symmetric |
|---|---|---|---|---|
| full cone | yes | yes | yes | yes |
| address-restricted | yes | yes | yes | yes [U] |
| port-restricted | yes | yes | yes | **no** |
| symmetric | yes | yes [U] | **no** | **no** |

[U] as a table (standard reasoning about hole punching, not a measurement).

### 7.2 Published measurements

| Source | Population | Finding |
|---|---|---|
| callstats.io via webrtcHacks, 2016 | billions of minutes, mixed | about 22% of conferences needed TURN, so about 78% connected without it [D] [summary](https://sover-docs.pages.dev/annex-webrtc-p2p-direct-connection-rates-mobile-home-nat), original [webrtcHacks](https://webrtchacks.com/usage-stats/) |
| Twilio product page | unpublished | about 85% direct [D] same summary |
| Trautwein et al., 2025 (libp2p, not WebRTC) | 4.4 million attempts, 85,000 networks, 167 countries | hole punching succeeded about 70% ± 7.1%; UDP and TCP the same [D] [arXiv 2510.27500](https://arxiv.org/abs/2510.27500) |
| Richter et al., IMC 2016 | CGN deployment | CGN in 17–18% of eyeball networks and over 90% of cellular ones [D] [arXiv 1605.05606](https://arxiv.org/abs/1605.05606); cellular CGNs bimodal: about **40% symmetric**, 20% full cone; 11% of non-cellular CGN networks symmetric at best; 74% of NATs expire idle UDP state within a minute; cellular median 65 s [D] [ar5iv](https://ar5iv.arxiv.org/html/1605.05606) |

No published measurement separates phone-on-mobile-data from home connections for WebRTC with
STUN only [D, the summary above says so explicitly].

### 7.3 Expectations for this game's players

| Pair | Expectation |
|---|---|
| Two home connections (consumer routers) | mostly direct [U]; consumer routers are mostly endpoint-independent mapping [U]. |
| Same LAN, two native builds | direct over host candidates [U]. |
| Same LAN, browser and native | the browser hides its LAN address behind an mDNS name; works if libdatachannel resolves it (Windows resolves `.local` natively [U]; Android [U]) or the router hairpins; otherwise relay. |
| Phone on mobile data and a home | direct when the carrier's CGN is not symmetric; with about 40% of cellular networks symmetric and home routers usually port-restricted, a large share stays on the relay [U, estimate from 7.2]. |
| Two phones on mobile data | often relay [U]. |
| Both sides with IPv6 | no NAT; stateful firewalls on both ends open for the simultaneous checks; likely direct [U]. Our STUN server is IPv4 only, which is fine: IPv6 host candidates already carry the public address [V] `services/stun/README.md`. |
| IPv6-only carrier with NAT64 (Android uses 464XLAT) | the phone has a translated IPv4 interface; its STUN answer shows the NAT64's address, whose mapping behaviour is unknown [U]. To an IPv6-capable peer it can connect over IPv6 [U]. |
| Networks that block UDP (some corporate or public Wi-Fi) | relay; no TURN, by decision. |

**Bottom line:** expect roughly 70–85% of sessions to go direct overall [U, from 7.2], higher
between homes, much lower on mobile data. The design costs nothing when it fails (the game was
on the relay all along). Section 10's E0 measures real home and mobile networks before anything is
built.

## 8. Question 6: testing without people

### 8.1 Levels

| Level | Peers | NAT | Runs on | Proves |
|---|---|---|---|---|
| T1 link layer alone | two `PeerLinks` in the .NET 8 test program over two fake paths (in memory, with delay, loss of a whole path, reordering between paths) | none | Windows, `python -m k2c test unit` | exactly once, in order, under random switches, deaths and returns; buffer limits; pacing on the relay |
| T2 real stack, no game | the .NET 8 program with the native shim, two instances, real local relay | none (loopback host candidates) | Windows | the shim, the P/Invoke layer, offers through the relay, switching with real data channels |
| T3 NAT emulator | as T2, host candidates stripped (test knob), all traffic through a user-space NAT emulator | full cone, restricted, port-restricted, symmetric, per side | Windows, Python standard library | the success matrix of 7.1; loss, delay, a silent blackhole mid-transfer |
| T4 rig with rig | two (and three, with a watcher) rig instances, the existing soaks | loopback or T3's emulator | Windows | game-level: state hashes match across forced switches |
| T5 emulator with rig | Android x86_64 emulator (headless, silent) and a rig | the emulator's own user-mode NAT | Windows | the IL2CPP build loads the library and connects; the path switch on Android |
| T6 browser with rig | headless Chrome (already driven over DevTools on the web branch [V] `docs/port/web-port.md`) and a rig | loopback | Windows | jslib, interop with libdatachannel |
| T7 NAT matrix with browsers | Linux builds of the .NET program, headless Chrome and Firefox, each in its own network namespace behind a router container with nftables | all four types | Docker Desktop | browser interop across real kernel NAT; Firefox and Chromium |

### 8.2 The user-space NAT emulator (T3, T4)

Every peer binds to `127.0.0.1` (libdatachannel `bindAddress`, `portRangeBegin/End` [D]
[DOC.md](https://github.com/paullouisageneau/libdatachannel/blob/master/DOC.md)) and the mod's
test knob removes host candidates from the descriptions it sends. The emulator is the STUN server
the peers are given and the only address in their candidates:

- Each public port is one UDP socket of the emulator. A STUN request from peer A creates A's
  mapping (one port for all destinations, or one per destination for "symmetric") and is answered
  with that port.
- A packet from A arriving at public port X (B's mapping) is sent on, **from** A's public port for
  that destination, to B's real address, if B's filtering allows it (any source; same address;
  same address and port; based on what B has sent before).
- Loss, delay, jitter, and "blackhole from now on" (the path dies without a close) are per
  direction and can be changed by the test at any time over a control socket.

This is how pion's virtual network tests NAT types in-process [U]; here it is a small Python
program so the real game on Windows sits behind it. [U] until built (E5).

The knob that removes host candidates is built: `K2C_DIRECT_SRFLX_ONLY=1`
(`debug.k2c.direct_srflx_only`), with `K2C_DIRECT_LOOPBACK=1` and
`K2C_STUN=stun:127.0.0.1:<port>` [V] (`tests/integration/test_multiplayer_direct.py`
`DirectAddresses`, two rig instances against a STUN responder on 127.0.0.1; `tests/unit/direct`
over the real library). The description then holds the server-reflexive candidates only, `c=IN
IP4 0.0.0.0` and `m=` port 9.

### 8.3 The soak with forced switches (T4)

A new automation command `net_path` (only with the automation gate, like `perturb` [V]
`docs/port/multiplayer.md` "State hash"): `status`, `relay_only`, `allow_direct`, `kill_direct`
(close it), `blackhole_direct` (drop everything it receives, silently). The existing
`MultiplayerSoak` and `WatchSoak` get a variant that, every 20–60 s at random, kills or blackholes
the direct path on either side and lets it come back, and asserts what they assert today (every
hash pair matches, no dropped messages, heartbeat under 10 s) plus: at least N switches each way,
no duplicate delivered (counter), reorder and retransmit buffers under their limits, and the
direct path in use for most of the run. A second variant runs through the emulator with 2% loss
and 80 ms ± 20 ms delay on the direct path.

As built (E6): `net_path` has `status`, `close`, `blackhole` with a direction (`in`, `out`,
`both`: one way or both ways), `restore`, `retry` (host: attempt now; joiner: "retry please") and
`close_on_burst` (close once N bytes wait unacknowledged on the path, for the world-sync case);
`relay_only`/`allow_direct` are the Mod page switch (`mod_settings set net.direct`). The soaks
are `tests/integration/test_multiplayer_direct.py` (`DirectSwitching`, `DirectSoak`), a seeded
schedule that holds the direct path 5-30 s, applies one of seven faults, holds the relay 3-20 s
and brings the path back, at normal game speed. The emulator variant with loss and delay is not
built (it needs E5's NAT emulator).

### 8.4 What Docker Desktop on this PC can and cannot do

| Can | Cannot |
|---|---|
| Linux containers in their own networks; a router container with `NET_ADMIN` and nftables (masquerade gives endpoint-independent mapping with port-dependent filtering in most cases; `masquerade random-fully` gives a new port per destination, i.e. symmetric; full cone and address-restricted need explicit static rules or sets) [U] | put the Windows rig or the Android emulator behind those routers: the rig is a Windows program and the emulator needs the host's hypervisor |
| headless Chrome and Firefox in Linux containers, peers built for Linux, the relay and the STUN server in containers | test the game itself there, unless the Steam Linux depot gives a Linux player (open question in D11 [V]) |
| loss and delay with `tc netem`, if the WSL2 kernel has it [U] | trust traffic between Windows and containers to show anything but Docker's own NAT |

So: the game is tested behind the user-space emulator on Windows (T3-T6); the NAT matrix with
real browsers runs in Docker (T7).

The emulator (T5) and the rig: the Android emulator reaches the PC through its user-mode network
(QEMU's), which behaves like a NAT [U]. A direct connection there proves loading and the switch on
Android, not NAT traversal. Start it headless and silent.

## 9. Question 7: privacy and security

### 9.1 Addresses

A direct path shows each player the other's public address (and LAN addresses in host
candidates, and an IPv6 address that may be stable). Today the relay hides it. Proposal:

- A toggle on the Mod page (D18): "Connect directly to other players (faster; they can see your
  internet address)". The host's and the joiner's settings both count: if either is off, the
  pair stays on the relay. A player who switched it off simply sends no "direct allowed" flag in
  LINK_CAPS; nothing tells the other side why.
- The network panel's status line shows the path ("DIRECT" or "VIA RELAY") for the player's
  peer.
- Default: on is what makes the feature useful; off is the private choice. Either default is
  defensible [open].
- Optional: leave out private IPv4 host candidates unless both sides report the same public
  address (same LAN); this costs LAN connections behind routers without hairpinning [U].

As built (E6): **Connect directly** (`net.direct`), on by default through one constant
(`DirectSetting.DefaultOn`). The status line ends in `(DIRECT)` or
`(RELAY)`.

As built (what a side offers): a side's own offer or answer passes `OwnCandidates.Filter`
(`port/mod/K2C.Mod/Net/Direct/OwnCandidates.cs`) before it is sent; the table is in
docs/port/multiplayer.md, "What a side offers". What the library put in a description on a test PC
before (addresses replaced by examples): `c=IN IP4 192.168.1.20` and six host candidates on one
port, a VPN overlay's IPv6 (fc00::/7) first, then three RFC 1918 addresses (LAN, virtual switches),
the VPN overlay's 100.101.102.103 (100.64/10) and a virtual switch's 172.x; with a STUN server one
`srflx` candidate with `raddr 0.0.0.0 rport 0` [V]. After: the four RFC 1918 hosts and the
`srflx` one; both VPN addresses withheld; `c=`/`m=` unchanged (the default was a LAN
address) [V] (`DirectAddresses`, and the native test of `tests/unit/direct` on this PC).

- **Withheld**: addresses nobody outside can reach or that only identify the device: 100.64/10
  (carrier NAT and VPN overlays; the VPN address chosen for a pair in `device-coop` was the
  reason), fc00::/7, link-local, loopback (unless the test knob), Teredo and 6to4, 192.0.0/24
  (Android's 464XLAT CLAT interface), 198.18/15, multicast and the rest; relay, peer-reflexive
  and TCP candidates (none is ever gathered: no TURN, no ICE-TCP).
- **Server-reflexive kept**, its related address blank. libjuice already writes `raddr 0.0.0.0
  rport 0` for every `srflx` [V] (`ice.c`, "needed for compatibility with Firefox"); the filter
  rewrites any other related address to that form, or adds it. libjuice parses the candidate
  with `sscanf` and ignores the related address [V] (`parse_sdp_candidate`), and libdatachannel
  keeps the tail as text [V] (`candidate.cpp`); a native pair connects on such candidates alone
  [V] (unit test). Chrome writes the same blank form for its own `srflx` when it hides local
  addresses, so it should read it too [U: not run against Chrome here; the browser tests have no
  STUN server, so no `srflx` candidate].
- **Private IPv4 hosts kept, at most 4**: two devices behind one router need them when it does
  not hairpin. A cheap way to offer them only to a peer in the same home network: each side
  learns its public IPv4 from STUN before it sends, and the receiving side keeps private
  candidates only when the peer's `srflx` address equals its own. That needs no protocol change
  if the *receiver* drops the peer's private candidates (it has both descriptions), but it fails
  open (no STUN, no `srflx`: nothing to compare) and does not stop the sender from showing them;
  hiding them from the sender's side needs the peer's public address before the offer is built,
  i.e. a new frame or an answer-first exchange. Not built; the private addresses tell little
  beyond the router's numbering.
- **Global IPv6 hosts kept, at most 2.** Windows and Android give an interface a stable address
  and temporary ones per prefix [U on this PC: it has no global IPv6]; libjuice says in
  `udp_get_addrs` that it cannot tell them apart and keeps the system's order; a description
  cannot tell either. **Open**: a stable IPv6 address may be offered. Telling them apart needs
  the system's address flags (Windows `GetAdaptersAddresses` suffix origin `Random`; Linux and
  Android `IFA_F_TEMPORARY` over netlink), outside libjuice.

The switch's description now reads "... the other player then sees this device's internet address
and its address in the local network".

### 9.2 DTLS identity

Each side's certificate fingerprint is in its SDP (`a=fingerprint`); DTLS checks the peer's
certificate against it, so the channel belongs to whoever wrote the SDP. The SDPs travel through
the relay. A malicious relay could replace both fingerprints and candidates and sit in the
middle of the "direct" path. That gives it nothing new: it already reads and can change every
frame of the relay path, in plain text inside TLS that ends at the relay. Two things it newly
could do: learn LAN addresses (9.1), and put chosen addresses into candidates so that a peer sends
ICE checks to a third party; the candidate limits in 5.3 (16, UDP, port ≥ 1024, no special
addresses) and ICE's own pacing [U] keep that to a few small packets. libdatachannel's
`disableFingerprintVerification` [D] rtc.h must stay off.

Doing better than today would need a secret the relay never sees, for example a longer join code
whose extra characters are kept by the players and used to authenticate the fingerprints (and
then both paths). That is a separate decision and is not proposed here.

### 9.3 A hostile peer on the data channel

The peer on the direct path is the same peer the mod already treats as hostile on the relay
[V] `docs/port/multiplayer.md` "Hardening"; the same limits apply to what it delivers, because
`PeerLinks` hands out the same `Item`s. New limits for the new surface:

| What | Limit | Beyond it |
|---|---|---|
| One message on the channel | 65536 bytes (announced as our `maxMessageSize` [D] rtc.h; checked again in the shim and the jslib) | dropped, counted as a framing error |
| Data received on the channel and not yet taken | 32 MiB, like `RelayClient.MaxPendingBytes` [V] | path closed, peer faulted |
| Reorder buffer, retransmit buffer | 8 MiB each per peer (6.4) | peer faulted / lost |
| Frame kinds on the channel | LDATA, ACK, PROBE, PROBE_REPLY only | framing error |
| Channels the peer opens | only the negotiated id 0; any other is closed by the shim | |
| Audio or video in an SDP | refused | attempt refused |
| Signalling | section 5.3 | |

The parsers that see a peer's bytes before our checks are libjuice (STUN), Mbed TLS (DTLS) and
usrsctp (SCTP, only after DTLS has authenticated the peer). Keeping them current matters:
libdatachannel's recent releases fix use-after-free and missing size checks [D]
[releases](https://github.com/paullouisageneau/libdatachannel/releases). The build pins a version
and the plan should include updating it.

## 10. Question 8: plan

Cheapest first. Durations are estimates [U].

| # | Experiment | Proves | Time |
|---|---|---|---|
| E0 | **Value check on real networks**: a single static HTML page, two browsers, STUN only (our server), offer and answer pasted by hand; two homes, a phone on mobile data, a phone on Wi-Fi. Report the selected candidate pair. Needs two people for ten minutes. | whether real pairs go direct at all | 2 h to write, 10 min to run |
| E1 | **Build the native library** (libdatachannel + Mbed TLS + usrsctp + libjuice + shim) from source for Android arm64, Android x86_64 and Windows x64; check exports, 16 KiB alignment, size | it builds here, the size | 1 day |
| E2 | **Native to Chrome**: the .NET 8 test program on Windows with the DLL, headless Chrome with a test page, local relay for signalling; 100 MiB both ways in 64 KiB messages | the shim, P/Invoke on desktop .NET, browser interop, message size, backpressure | 0.5–1 day |
| E3 | **The first thing that could kill it: the library inside our IL2CPP Android build.** `libk2c_rtc.so` added to the APK (`k2c/build.py`), a gated automation command that opens a channel from the emulator to a T2 peer on the PC and echoes 10 MiB. Also the same command on the Mono rig. | loading under IL2CPP, P/Invoke, UDP and ICE on Android, no crash from foreign threads, the rig's plugin folder | 1–2 days (one APK build) |
| E4 | **PeerLinks** with fake paths and its property tests (T1) | the switching protocol, before it touches the game | 1–2 days |
| E5 | **NAT emulator** (T3) and the success matrix with T2 peers | the matrix of 7.1; loss and blackhole behaviour | 1–2 days |
| E6 | **In the mod**: `PeerLinks` wired in, signalling, the Mod page toggle, `net_path`; the soaks with forced switches (T4), two and three instances | game-level correctness | 3–5 days |
| E7 | **Emulator with rig** (T5) and **browser with rig** (T6, needs the web build to reach play: it is blocked at the first scene today [V] `docs/port/web-port.md` line 150) | the three builds together | 1–2 days each, after their builds work |
| E8 | **Docker NAT matrix** with Chrome and Firefox (T7) | browser interop behind real NAT | 1–2 days |

Kill criteria:

- **E0** finds that typical pairs (for example a phone on mobile data) never go direct:
  the feature is worth little now. It stays planned for a public release (D22).
- **E3** fails in a way that `__Internal` static linking (3.5, fallback 1) does not fix: move to
  str0m (fallback 2) and repeat E1-E3 with it.
- **E1** cannot build the TLS library for Android on Windows: try OpenSSL under MSYS2 or WSL, then
  str0m's Rust crypto.

E3 is the earliest technical risk and costs a day or two; E0 is the earliest value risk and costs
almost nothing. Do both first.

## 11. What this document could not find out

- Whether libdatachannel resolves browser mDNS candidates on Android, and which thread runs its
  callbacks (not documented).
- The size of the stripped library with Mbed TLS (E1).
- Whether Unity's Windows Mono player resolves a `DllImport` from `<Data>/Plugins/x86_64/` in the
  rig's layout (E3).
- Current mapping behaviour of NAT64 gateways and of common mobile carriers (E0).
- Chrome's current limit on queued data-channel bytes and the effect of the
  `WebRtcHideLocalIpsWithMdns` switch in today's Chrome; the documented route for tests is the
  `WebRtcLocalIpsAllowedUrls` policy [D] [Samsung policy page](https://developer.samsung.com/browser/policy/web-rtc-local-ips-allowed-urls.html),
  [Edge policy](https://learn.microsoft.com/en-us/deployedge/microsoft-edge-browser-policies/webrtclocalipsallowedurls).
- A WebRTC success-rate measurement that separates mobile data from home connections (none
  published, 7.2).
- When exactly SIPSorcery's licence changed per release (only "May 2025" from a mirror [U]).
