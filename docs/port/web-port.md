# Web port: the game in a browser

How the browser build works, what was decided and why, what was measured and what is not
verified. What the browser build aims for: one command builds it from the player's own game copy
and one serves it; it plays in desktop Chrome and Chrome on Android with keyboard, gamepad and
touch, sound and saves; co-op with the other builds through the relay with matching state hashes;
60 fps on a mid-range device and at least 30 on a low-end one; the extras and the debug console as
on Android; a `web` test suite.

## What was measured (2026-12-06)

Build under test: `dist/web`, made by
`python -m k2c build --target web`.

| # | Item | State |
|---|---|---|
| 1 | One-command build and serve | **proven twice.** `python -m k2c cleanbuild --target web` clones the repository (tracked files, nothing else) and runs `python -m k2c build --target web` in the clone. A first run: 354 tracked files, 17.7 min, exit 0, and `web` passes on that output. The final one with `--relay wss://<site>/v1/ws`: 365 tracked files, 17.4 min, exit 0. Its compiled code, both data packs and the sound index are byte for byte those of the build under test (same names, which carry their hash, and same contents); the page files differ only by the line ends the clone's git gives them. `python -m k2c web serve` serves the build; every browser suite below goes through it |
| 2 | Plays in desktop Chrome and Chrome on Android | **proven on the stand-ins.** Desktop Chrome 158: `web` 9 tests (boot, new campaign, riding, a night, frames, sound, a save that survives a reload), `web-input` 31 tests (keys, touch on a phone-sized screen, gamepad), `web-saves` 13 tests (a PC save continues in the browser, a browser save continues on the PC, an archive written by the Android app's archive code continues in the browser, backup on import). Firefox 161: `web-firefox` 6 tests (1 skipped, a test of the tooling). Chrome 133 on an Android emulator (Android 16, 4 GB): `K2C_DEVICE=<serial> python -m k2c test web-android`, 10 tests in 307 s (boot, phone paths, new campaign, riding and paying by touch, a night, sound, a save across a reload, no exceptions); the page took the ASTC pack by itself there. Not checked by touch there: gallop, the pause-menu corner, the back key. Safari and iOS: not run (no Apple device) |
| 3 | Co-op through the relay, hashes compared | **proven.** `web-coop`, 2 tests in 480 s: a browser joins a desktop-rig host (91 state-hash pairs, 0 mismatches, days 1 to 9) and a rig joins a browser host (91 pairs, 0 mismatches, days 1 to 8), through the local relay, no exceptions; the browser took the relay's address from the page setting `K2C_RELAY_DEFAULT`, as a build made with `--relay` does |
| 4 | Benchmark, device classes | **measured on stand-ins; the acceptance run on a real phone is described below ("Open: a real phone").** Desktop holds 60 fps. The mid-range stand-in holds 60 fps in the final run and missed it in an earlier one (45 fps) at a stronger throttle: it sits at the edge. The low-end stand-in reaches 13 fps, not 30. Table below |
| 5 | Extras, debug console | `web-extras`, 51 tests in 481 s (Mod page, numbers, zoom, console, cheats, host-gated cheats) |
| 6 | `web` test suites, existing suites | **proven.** `python -m k2c test guard unit web-tools web web-input web-saves web-firefox web-extras web-coop web-textures web-site`: 11 passed (`web-site` was a suite since removed), 0 failed, 0 skipped (`unit` 477 tests). `web-android` on the emulator: passed. The suites from before that need no device, `backend integration rig saves multiplayer extras`: 6 passed, 0 failed (with `K2C_DEVICE=none-for-web-port`, so the device part of `saves` is skipped). Not run here: `device*` and `bench` (they need a device) |
| 7 | Documentation | this file; `README.md` ("In a browser", the test table); `docs/port/automation.md` (`memory`, `save`, `new_game`), `docs/port/multiplayer.md` (the browser's relay default), `docs/port/android-input.md` and `docs/port/patches.md` (gamepad) |

Benchmark on the final build (`python -m k2c web bench`; the test PC scored 4,171 on the
calibration benchmark; 110.0 MiB on the wire with the plain pack; a 60 s ride in a new campaign):

| Class | Throttle (score reached) | Frame interval, median | Mean rate | 1% low | Processor time per frame (99th) | Page to running | New campaign | Tab |
|---|---|---|---|---|---|---|---|---|
| desktop, the test PC | none | 16.7 ms (the display's cap) | 59.9 fps | 52.5 fps | 3.7 ms (8.4) | 3.0 s | 29.3 s | 3,128 MiB (renderer 1,307, GPU process 1,821, heap 817) |
| mid-range stand-in | 2.46 (1,274 for 1,250) | 16.7 ms | 59.9 fps | 51.9 fps | 9.4 ms (22.8) | 5.7 s | 38.2 s | 3,130 MiB: desktop Chrome with the plain pack, says nothing about a phone |
| low-end stand-in | 6.86 (434 for 420) | 66.8 ms | 13.0 fps | 6.3 fps | 63.4 ms | 22.8 s | 80.4 s | the same |
| Chrome on the Android emulator (no acceptance result: its processor and GPU are the PC's) | none (scored 648) | 50 ms (the emulator's display) | 13.7 fps | | 19.7 ms (56.7) | 29.8 s | 144.9 s | 1,044 MiB with the ASTC pack (all of Chrome 1,154; heap 573); 1,319 with the plain pack |

An earlier run on a quiet PC (score 4,403) settled on stronger throttles: mid at 3.68 gave
45 fps (1% low 18.5), low at 9.33 gave 6 fps. See "Frame time" for why the mid class is at the
edge either way and why the stand-in may be too harsh.

### Memory

Measured on the clean-clone build (desktop Chrome, in a campaign, plain pack): tab
3,020 to 3,130 MiB
(renderer 1,300 to 1,410, GPU process 1,716); before the sound change 4,035. One clip decoded at
campaign start, 43 after 40 s of riding (22 MiB held). The WebAssembly heap is 817 MiB while the
engine reports 220 MiB allocated and 250 reserved (managed heap 32 MiB): the rest is the peak left
from loading (the inlined texture data of a whole preload batch is in memory before it is uploaded),
and a WebAssembly heap never shrinks. ASTC 4x4 trial on seven atlases (`astc-encoder-py`, quality
98 and 100, alpha-weighted; error as seen, colour times alpha): environment, cave, effects and
interface atlases have 0.01 to 0.15% of drawn pixels off by more than 16 levels; ruler and character
atlases 2 to 3% (they would stay RGBA). Sent size is the same as RGBA (9.3 against 9.7 MiB for the
seven: clear areas compress either way); encoding takes about a second per atlas.

Measured with the extended `memory` command on a rebuild: 308 of the
655 textures are loaded in a first campaign and the graphics driver holds 599 MiB of pixels for
them (571 MiB RGBA8; the largest are the two interface atlases the build decodes from DXT5, 64 and
32 MiB, and the cave atlases). Desktop Chrome's GPU process is 1.7 GB for that. The heap reaches
720 MiB in the 2.5 s between Play and the first frame, with 567 MiB read from the pack: the first
scene's shared assets are read whole, texture pixels included, before anything is uploaded; it ends
at 817 MiB when the campaign plays (1,047 MiB read). A phone therefore needs about 0.6 GB for
textures plus the 1.3 GB tab measured on the emulator; smaller texture data lowers both parts.

What was done about it, and where it stands on the final build:

- Decoded sound was about 1 GB of the tab: the game loads about 1,800 clips when a campaign starts
  (3,652 exist, 11.7 GB if all were decoded) and Unity's loader decodes each at load. Now a clip is
  decoded when it is first played and kept within a budget (W8). Desktop tab 4.0 GB before, 3.1 GB
  after.
- Textures: 655, of which 1,000 MiB are RGBA32 sprite atlases (eleven are 4096 wide). The second
  pack (W9) holds 260 of them as ASTC 4x4: all pixels 1,166 MiB in the plain pack, 524 MiB in the
  ASTC one. In a first campaign on the Android emulator the driver holds 308 MiB of texture pixels
  (ASTC 100, RGBA8 180, other 27) against 599 MiB with the plain pack.
- The WebAssembly heap: its size is the peak of loading (above), which the ASTC pack lowers as well:
  477 MiB at the first screen instead of 720, 573 MiB in a campaign instead of 817.
- Budgets of W7 against the emulator's tab with the ASTC pack, 1,044 MiB: inside the mid class's
  1,500 MiB, over the low class's 800 MiB. A real phone's GPU memory is not in that figure.

### Frame time (profiled on a link that keeps function names)

Stand-in runs on an earlier build: mid class 18.1 ms median (throttle 2.8), low class 168 ms
(throttle 8.33); both miss. Two things about the stand-in itself: under those throttles Chrome scored
992 and 242 on the calibration benchmark, not the classes' 1,250 and 420 (the DevTools throttle
overshoots, more at high factors), so `web bench` now searches for the throttle that gives the class's
score (`settle_throttle`); and at frames longer than the game's 20 ms fixed step, physics and fixed
updates run several times per frame (the game allows up to 0.333 s of catching up), which is why the
low class collapses instead of scaling.

Learned after that:

- Frame intervals in headless Chrome follow the test PC's monitor: the first desktop run read 2.0 ms
  (a high-refresh screen, not an unlimited loop), later runs 16.7 ms (the screen at 60 Hz). So the
  benchmark now also records the processor time of each frame (`k2c.work`: the page's frame
  callbacks, added up per frame), and a rate counts as held only when the mean reaches 95% of the
  target as well as the median.
- One campaign, phone-sized canvas, throttle varied: at 1.0 the frame callbacks take 27% of
  the main thread at 60 fps; 46% at 1.5; 72% at 2.0; 91% at 2.65 (56.7 fps); then the rate falls:
  43 fps at 3.5, 22 at 5, 13.5 at 7. Fitted: about 3.7 ms per frame plus about 100 ms per second of
  game time on the test PC unthrottled. By that, 60 fps needs a processor at most about 3 times slower
  than this one (a 12-core desktop CPU) and 30 fps at most about 4.7 times; the classes are 3.0 to 3.5 and
  8.3 to 8.9 times slower (by the calibration benchmark and by Geekbench 6 single-core). So the mid
  class sits at the edge and the low class is out of reach by a factor near two, unless real
  phones run this workload better than the throttle predicts. The throttle slows the game more
  than it slows the calibration benchmark (at 2.0 the frame work grew 2.67 times), so it may be
  pessimistic; only a phone can tell.
- The throttle factor depends on what the PC is doing when it is calibrated: 2.65 and 6.99 at
  23:49 (host score 3,742), 3.68 and 9.33 at 00:00 (4,403). Compare runs by the score, not the factor.

Where a frame goes (shares of the main thread at a 3 times throttle, 22 ms frames; the unthrottled
profile has the same structure):

| Share | What |
|---|---|
| 43% | the game's own scriptable render pipeline (`KingdomRenderPipeline`): 21% issuing sprite draws (the scene, then the reflection layers again), 8 to 10% culling for three cameras, 3.5% about fifteen full-screen blits (emissive glow, water, overlay), 3% interface and menu cameras |
| 13% | animation: state machines and playable graphs of every animator, most of them writing no pose |
| 10 to 12% | script updates, a long tail (input library 2.5%, the game's event scripting 1.1%, the mod 1.05% of which half is the test channel) |
| 6% | 2D physics and fixed updates, at about 1.1 steps per frame |
| 9% | the browser itself |

Of the render time about 9.5% of the frame is WebGL calls from JavaScript (`bufferSubData`,
`bindBuffer`, `uniform4fv`): one small vertex upload per unbatched sprite and per blit.

Candidates that cannot change the simulation (co-op compares state hashes), none applied yet:
the game's own reduced path without emissive glow (`Rendering.renderEmissive`, which the game forces
on old Android versions; about 2% of CPU and about nine GPU passes), no reflection-layer sprites
(`renderReflections`; gain unmeasured), `Camera.eventMask = 0` (0.4%), skipping redundant clears and
the overlay blits at zero density (under 1%). Nothing large is there on the CPU side: the cost is the
game's draw submission, animation and scripts themselves. What a phone's GPU makes of about ten
full-canvas passes per frame cannot be measured here.

### The relay setting

`--relay` is a page setting in `k2c-build.json` (`K2C_RELAY_DEFAULT`), not compiled in, so the same
compiled game serves any relay.

### Interface review (2026-12-06)

- The Android build's direct path (a native WebRTC library) does not exist in a browser, so its
  switch is not shown there (B5).
- **Review**: desktop Chrome at 800x600, 1024x768, 1280x720, 1366x768 at 1.25,
  1920x1080 and 2560x1080, and phone sizes 915x412 at 2.625, 800x360 at 2 and 412x915 upright;
  the title, the pause menu, the Mod page, the Multiplayer panel and its dialogs, the debug console
  typed into with key events as a real keyboard sends them, the HUD numbers, and what only the
  browser has: the page's cover, loading and error screens, its menu, save import and export, the canvas's scaling and pixel ratio. 20 findings (B1 to B20: 1 must, 9
  should, 10 minor), all fixed, in the game's screens and in the page. The worst:
  letters typed into the debug console also counted as a second player's keys and opened the
  game's split-screen question behind it (B1); the page's menu let the game run and take the keys
  behind it (B7); the error screen stopped at a percentage with the raw URL twice (B10); a phone held
  upright cropped the title (B2, now a "turn your phone" sheet). The page now takes the design
  system's look (its colours, fonts and plank buttons, copied into `k2c-page.css` so that the page
  works on its own), the menu pauses the game (`pause` command, answer `paused`), and on phones the
  drawing buffer is the device's pixels divided by a whole number, so the pixel font stays sharp
  (B13).
- **Three save bugs** (a timing change brought them to light; nothing in them
  was wrong, and the second and third were in the browser layer from the start):
  1. The mod asked for a store when `Game.SavingEnabled` came back on, but in a browser the save's
     write runs inside the mod's own task pump, so a save could start and end between two looks at
     the flag and was stored only when the page was left (seen in a suite since removed). A first fix subscribed to `Filer.OnFileSaved`; with a subscriber the
     game itself clears its save buffer after each save (`Game.HandleAsyncSaveCompleted`), and saves
     went missing in between. The fix kept wraps the completion callback of
     `GlobalSaveData.SaveAsync` at the game's five call sites (`port/mod/plan.d/web.json`) and asks for
     a store once the game's own callback has run; off the browser the call is unchanged.
  2. A reload still lost a day in `web-firefox` (day 2 saved, day 1 after the restart). Cause: the
     game's save agent copies its file into place (`File.Copy`), which keeps the file's time in
     whole seconds, and Emscripten's IndexedDB layer stores a file only when its time differs from
     the stored copy's. The engine stores the dawn save by itself; the save made in the same second
     after it had the same time and was never stored. Fix: before each store the bridge gives a file
     whose contents changed while its time did not move forward the current time
     (`K2C.freshen` in `port/web-shell/lib/k2c_bridge.jslib`, counted in `Module.k2cStorage().freshened`;
     unit-tested in `tests/unit/web/bridge_harness.js`).
  3. Now and then (in a suite since removed, 2 runs in 3) the stored copy had no save
     right after a reload, although the game ran on it. Cause: when the engine loads the stored
     files at start, each file loaded counts as a write for its "store after a write"
     (`autoSyncPersistentDataPath`), which starts a store on a zero timer; when that timer ran
     before the loading was done, the store saw only the files loaded so far and deleted the
     others from IndexedDB. Fix: the bridge holds every store asked for during a load and runs it
     when the load is complete (`K2C.loading` in the same file, counted in
     `Module.k2cStorage().held`, unit-tested there too).
- **The tutorial ghost showed no hints** (reported in play: the ghost waved but showed nothing to
  do). The texts were there: a new automation command, `texts` (docs/port/automation.md),
  reported the ghost's "Stand here" text with its words, full alpha, a supported shader
  (`Custom/PowerFont`) and a renderer in view. They were not drawn. WebGL 2 refuses a draw whose
  fragment shader has no output for one of the framebuffer's draw buffers, and the game draws
  into two (picture and emissive light) with 78 shaders that write only the first. Every other
  graphics API allows that, so only the browser was affected; the Android build needs no change.
  Fix: the browser build's shader translation gives every fragment stage the missing outputs and
  writes transparent black to them (docs/port/shaders.md, "Fragment outputs in a browser";
  `WEBGL_OUTPUTS`, unit-tested in `tests/unit/test_shader_glsl.py`). The console's
  `GL_INVALID_OPERATION` lines (about 250 per load, B-review) are gone; only the engine's six
  `getInternalformatParameter` probes at start remain.
- **Results** (`K2C_DEVICE=none-for-web-port`,
  `--no-record`): `unit` 701 tests OK; `web-tools`, `web` (9), `web-input` (31), `web-saves` (13),
  `web-extras` (54), `web-textures` (8), `web-coop` (2) passed in one run; `web-firefox` failed in that run and passed when run again (6 tests, 1 skipped). Its
  failure was not the build's: headless Firefox now and then never opens the page at all (no
  request reaches the local server in 75 to 300 s). That happened in 3 of 5 starts of a probe run
  by hand, while the other two booted the game in about
  4 s. The suite has no retry for that yet.
- **B9 checked**: two browsers without a player name, joined through a local relay. The host's Multiplayer panel
  says "PLAYER 2 IS PLAYING", the client's "PLAYING WITH THE HOST"; the review had seen "PLAYING
  WITH PLAYER".

## Code map

Each part and its files:

| | Package | Files |
|---|---|---|
| T | Test infrastructure: WebSocket client and server on the standard library, Chrome DevTools driver, static server with the right headers, `automation.Client.accept` for a game that dials out, instances of the build in Chrome and Firefox | `k2c/websocket.py`, `k2c/cdp.py`, `k2c/webserve.py`, `k2c/automation.py`, `k2c/webrun.py`, `k2c/webfirefox.py` |
| A | Native build: UnityLinker and il2cpp for WebGL, registration sources, the emcc link, data conversion for the WebGL player (textures inline, settings the player lacks removed) | `k2c/webbuild.py`, `k2c/webdata.py`, edits in `k2c/il2cpp.py`, `k2c/unity.py` |
| R | Mod runtime in a browser: page config, task and timer redirection, saves, page visibility, menus, screen, touch and mobile layout | `port/mod/**` except `Net/` and `Automation/`, `k2c/mod.py`, `port/web-shell/lib/k2c_bridge.jslib` |
| N | Transports: relay client and automation channel over a browser WebSocket | `port/mod/K2C.Mod/Net/**`, `port/mod/K2C.Mod/Automation/**`, `port/web-shell/lib/k2c_ws.jslib` |
| D | Data and audio delivery: pack writer, audio export, file-system node and audio loader in JavaScript | `k2c/webpack.py`, `k2c/webaudio.py`, `k2c/fsbvorbis.py`, `port/web-shell/lib/k2c_fs.jspre`, `port/web-shell/lib/k2c_audio.jslib` |
| P | The page: loader, progress, config, Play, pixel-ratio cap, test hooks, its menu, the save archive in JavaScript | `port/web-shell/page/**` |
| B | Benchmark and suites | `k2c/webbench.py`, `k2c/suites/web.py`, `tests/integration/test_web_*.py`, `web_support.py` |
| G | Gamepad: the browser's pads as a Rewired custom platform | `port/mod/K2C.Mod/Browser/WebGamepad*.cs`, `port/mod/K2C.Mod/Web/PadNative.cs`, `port/web-shell/lib/k2c_pad.jslib` |
| M | Chrome on Android: suite and benchmark on a device | Android parts of `k2c/webrun.py`, `k2c/cdp.py`, `k2c/webbench.py`, `tests/integration/test_web_android.py` |
| X | ASTC data pack | `k2c/webtextures.py`, parts of `k2c/webgame.py`, `tests/integration/test_web_textures.py` |

The upstream top level, `python -m k2c build --target web`, is `k2c/webgame.py`: native steps, audio
export, shader translation, data conversion, both packs, the page and `k2c-build.json`; every step is
skipped when what it depends on is unchanged (a build with nothing changed takes 45 s).
`python -m k2c cleanbuild --target web` runs the upstream build in a fresh clone and keeps the log.

Disk: 1.4 GB for the audio, 0.2 GB for the two packs, 0.13 GB for the code, about 3 GB of IL2CPP
intermediates and 0.3 GB of encoded textures in the build's work folder.

## The one-command build (2026-12-05, `python -m k2c build --target web --jobs 12`)

| Step | Time | Peak memory |
|---|---|---|
| patch the game code, build the mod | 5 s | |
| UnityLinker (155 assemblies kept) | 14 s | |
| il2cpp: C++ conversion, 12 compilers | 342 s | 7.0 GiB |
| emcc link `-O2` (90.2 MiB wasm, 276,913 functions) | 168 s | 5.5 GiB |
| audio (already exported: 3,652 clips checked) | 1 s | |
| shaders, data conversion, pack | 10 s | 0.5 GiB |
| compress the code (gzip and brotli 11) | 152 s | |

Output: wasm 90.2 MiB (22.9 MiB gzip, 15.2 MiB brotli), JavaScript 0.4 MiB, pack 107 MiB in 7 parts
(80 MiB as sent), audio 1,401 MiB in 3,646 files fetched clip by clip. A first load is 103 MiB with
gzip and 95 MiB with brotli. A second run skips every step whose inputs are unchanged. (The mod
assembly used to carry the git commit in its version text, which made every commit throw the compiled
game code away; that is switched off in `K2C.Mod.csproj`.) The `-O1` link of the same code is 194 MiB
in 10 s: the optimiser halves the code.

## First boots of the game (2026-12-05; link `-O1`, headless Chrome 158, a desktop GPU)

`dist/web` assembled from the linked code with the port's page, pack and audio: 133 MiB for a first
load with gzip (code 44 MiB, pack 88 MiB), 125 MiB with brotli. What happened, read from the console,
from wrapped file-system calls and from DevTools debugger pauses (the link kept function names):

- The page downloads code and pack, mounts the pack and instantiates the wasm in about a second (all
  from this machine). The engine creates a WebGL 2 context, reads `globalgamemanagers`,
  `sharedassets0.assets`, `level0`, the built-in resources, the IL2CPP metadata: all through the pack's
  file-system node, with seek and read in 7,168-byte pieces. Nothing is memory-mapped.
- Sound: the engine reads 16 bytes per clip from `k2c-audio.resource` and the markers reach the port's
  `JS_Sound_Load` unparsed (W4's open question is answered: yes). The first version answered length 0
  for a clip not yet decoded (176 warnings); fixed, the clip list answers until the file is decoded.
- **Blocker: the first scene never finishes loading.** The main thread stays in `main` ->
  `RunWebGLPlayer` -> `PlayerLoadFirstScene` -> `RuntimeSceneManager::LoadScene` ->
  `PreloadManager::WaitForAllAsyncOperationsToComplete` -> `TimeSliceAwakeFromLoadQueue::IntegrateTimeSliced`
  and the page stops answering. Just before, every texture of the scene reports `The image data of
  Texture ... has an unexpected size (expected N, got 0)`, raised inside `Texture2D::Transfer`. The
  engine never looks up, stats or opens any `.resS` file: this player takes a texture's pixels from
  the object itself, not from a loose stream file. **Fixed**: the data conversion writes
  the pixels of all 599 streamed textures into their objects (`webdata.inline_textures`; 1,048 MiB
  move from `.resS` files into `resources.assets` and `sharedassets0.assets`, which the pack serves
  in compressed pieces as before). With that the first scene loads: the page is running 3.4 s after
  the load starts, the wasm heap is 755 MiB at the first screen (to be looked at for phones).
- `globalgamemanagers`: `UnityConnectSettings` has another layout in the WebGL player (its
  `UnityAdsSettings` part read a string past the object's end: "Position out of bounds", 240 of 352
  bytes read). **Fixed**: the WebGL player has no `InsightsSettings` member in that object; the data
  conversion removes it (`webdata.WEBGL_ABSENT_MEMBERS`).
- `PlayFabMultiplayerManager` in the first scene has no script (warning only).
- The same texture and settings errors appear with Unity's own loader and a plain data file, so they
  are in the data conversion, not in the pack or the page.
- A save made through the automation channel right before a reload was lost once: the engine stores
  a written file in IndexedDB when the file is closed, a moment later, and the reload came first. The
  bridge now counts every write to IndexedDB (`Module.k2cStorage()`), and the test waits for the
  game's own write, as a player's reload a second later would find it done. Nothing in the game asks
  for that write; it is the engine's (`autoSyncPersistentDataPath`).
- The test runner has to pass over connections the game gave up on: the game hangs up when no token
  line comes within ten seconds and dials again (`automation.Client.accept`).

## Facts gathered so far

- Game data in the macOS depot: 2.7 GB. `resources.resource` 1,438 MB and two smaller `.resource`
  files (audio), `resources.assets.resS` 682 MB and `sharedassets0.assets.resS` 417 MB (texture
  pixels), the rest (scenes, objects) about 160 MB. A browser cannot take this as one in-memory file:
  the data strategy (audio format, texture format, what is loaded when) decides whether a phone
  survives.
- Texture census (own script over the data files, 2026-12-05): 655 textures. 587 are uncompressed
  RGBA32 (1,000 MiB), 37 Alpha8 (34 MiB), 18 RGB24, and 13 use desktop block formats (8 DXT5 with
  31 MiB, 4 DXT1, 1 BC7). 586 use point filtering, 9 have mip levels, 44 are readable from scripts
  (21 MiB). The largest are 4096 x 4096 (64 MiB each). `resources.assets` references 659 MiB (loaded
  on demand), `sharedassets0.assets` 410 MiB.
- The texture pixels compress to about 3 to 4 % of their size with zlib level 6 (sampled: 1,047 MiB
  to an estimated 34 MiB); the object files (`resources.assets`, `sharedassets0.assets`, the levels,
  `globalgamemanagers`) to about 30 MiB together. Everything except audio is therefore a download of
  well under 100 MiB when compressed in pieces.
- Audio census: 3,653 clips, all Vorbis inside FSB5 containers (one container per clip, FMOD codec
  15), 16 bit, about 540 minutes and 1.41 GiB in total, so around 420 kbit/s on average. By the
  clips' load type: "streaming" 2,243 clips with 1,225 MiB and 474 minutes (the music and ambience),
  "decompress on load" 1,214 clips with 165 MiB and 66 minutes, "compressed in memory" 196 clips with
  22 MiB. ffmpeg 8.1 does not read these containers; the Vorbis streams have to be rebuilt as Ogg
  first (the FSB5 form leaves out the codec's setup header and names it by a checksum).
- The setup headers can be regenerated instead of looked up in a table. The clips use 6 distinct
  headers. ffmpeg's libvorbis, asked to encode a moment of silence at the clip's channel count and
  rate, produces a setup header with the same CRC-32 for 3 of them (stereo 32 to 48 kHz at quality
  0.9 to 1.0; mono at 0.51 to 0.595 and at 0.46 to 0.495), which covers 3,604 clips and 1,344 MiB:
  those can be rebuilt as Ogg Vorbis bit for bit, without re-encoding. The other 3 headers (48 clips
  at 8 to 24 kHz, 69 MiB) are produced by no combination of channel count, rate and quality in a grid
  of 3,978 tries. (Later, FMOD's own table of setup headers was found inside Unity's players, and it
  has all 6: see the audio section below. No clip is decoded or re-encoded any more.)
- Unity's WebGL Build Support for 6000.3.8f1 installs without elevation (its manifest asks for
  "highestAvailable", so `__COMPAT_LAYER=RunAsInvoker` runs it as the current user) and into a folder
  of its own as long as that folder holds `Editor\Unity.exe`; without that file the silent installer
  exits with code 2. It installs to `tools/unity/webgl-6000.3.8f1/`
  (4.2 GB), beside the editor rather than inside it. The editor's own IL2CPP tools already carry the WebGL build logic
  (`Unity.IL2CPP.Bee.BuildLogic.WebGL.dll`, `Bee.Toolchain.Emscripten.dll`).
- Test machine: a 12-core desktop CPU (24 threads), 32 GB, a desktop GPU; Chrome 158, Edge 158,
  Firefox, Node 26, ffmpeg 8.1.

## Decisions

### W1. Route: Unity's own WebGL player, IL2CPP to WebAssembly, linked by this pipeline

The patched bytecode goes through UnityLinker and il2cpp for the WebGL platform, which gives a
static library; the pipeline then links it itself with Emscripten against the prebuilt engine
archives of Unity's WebGL Build Support (`BuildTools/lib/modules_wasm23/*.a`) and Unity's JavaScript
libraries, the way the editor's build program does (its code was read for the flags; nothing of it is
copied). No editor run, no project, no licence activation. Unity's module ships the whole toolchain
(Emscripten 3.1.39, clang 17, node, python, a prebuilt system-library cache).

Alternatives looked at:

| Alternative | Why not |
|---|---|
| The editor's build pipeline | Needs a Unity project with the game's source assets. There is only a built player. |
| Running Unity's `WebGLPlayerBuildProgram.exe` by hand | Possible in principle, but its input is about eight data classes the editor writes, with paths relative to a project; brittle. Kept as a fallback if the hand-written link fails. |
| Streaming the desktop game to a browser | Not a port: needs a PC running the game for every player, adds latency, and is not built by this pipeline. |
| The Android build inside a browser-hosted emulator | An emulation layer; fails the performance goal outright. |
| A reimplementation of the game for the browser | Months of work and a different project. |

No public project was found that links a Unity WebGL player outside the editor; this route is untried
until the first link succeeds.

### W2. Variant: the WebAssembly 2023 feature set, no threads

Native WebAssembly exceptions (the game's code throws and catches everywhere; the older scheme routes
every call that may throw through JavaScript), SIMD and BigInt. Floor: Chrome 91, Firefox 89,
Safari 16.4. No threads: managed threads do not exist in Unity's WebGL runtime in any variant, and the
threaded engine variant needs cross-origin isolation headers. Managed stripping as on Android
(conservative), engine stripping off, null and bounds checks on (a null read does not trap in
WebAssembly).

### W3. Data delivery: a pack of LZ4 pieces read through our own file-system node

Unity's loader fetches one `.data` file into one buffer and keeps all of it in memory; with 1.2 GiB of
texture and object data (2.7 GiB with audio) that cannot work on a phone. The engine reads its data
through Emscripten's file system, and the page is ours, so:

- the build cuts every data file into pieces of 256 KiB, compresses each with LZ4 (block format) and
  writes them into part files of at most 16 MiB (`data/pack.<hash>.NNN.bin`) with a JSON index;
- the server sends the parts with HTTP compression on top (the pixel art compresses to a few percent;
  LZ4 alone leaves more, the second layer takes most of the rest off the wire);
- the page downloads the parts before the engine starts and keeps them compressed (expected: around
  100 MiB in memory instead of 1.2 GiB);
- a file-system node of our own serves the engine's reads by decoding the pieces a read touches
  straight into the engine's buffer. Reads have to be answered synchronously, which is why everything
  is fetched before start and why the per-piece codec is LZ4 (a decoder in JavaScript runs at several
  hundred MiB a second; inflate would be about five times slower on the main thread).

Open until measured: whether the engine reads with plain `read` or maps files into memory (package A
checks), and the real sizes (the estimate above is from a zlib sample, not from LZ4).

### W4. Audio: one file per clip, fetched by URL when the game loads the clip

Unity's web player hands a clip's bytes to JavaScript (`JS_Sound_Load`), which either decodes them
fully with the Web Audio API or plays them through a media element. So audio does not need the file
system at all:

- each clip is written as a file of its own (`audio/<xx>/<hash>.ogg`): Ogg Vorbis rebuilt from the
  game's container without re-encoding, every one of the 3,652 clips with data. The codec setup
  headers the containers name only by checksum come from FMOD's own table of them, read out of a
  Unity player library that carries FMOD (`k2c/fsbvorbis.py`, `library_headers`): on the PC the game
  copy's own `KingdomTwoCrowns.app/Contents/Frameworks/UnityPlayer.dylib`, on the phone the Android
  player's `libunity.so`; both give the same 6 headers and byte-identical files. ffmpeg's libvorbis
  is asked only for a header a library lacks (it reproduces 3 of the 6), and a clip whose header
  neither gives stops the build with its checksum; nothing is decoded with FMOD. Until this change
  the PC decoded the other 48 clips with the FMOD library UnityPy brings (`fmod_toolkit`, Firelight's
  proprietary `fmod.dll`) and encoded them again; the packaged PC patcher no longer carries it.
  Measured on the 2.5.0 copy: 3,652 clips, 3,652 rebuilt, none re-encoded; the 3,604 clips rebuilt
  before are byte-identical, the 48 others are FMOD's own streams (73 MB instead of 41 MB re-encoded)
  and decode without errors in ffmpeg 8.1;
- each AudioClip in the data then points at a 16-byte marker (`K2CAUDIO`, the clip's index, its
  complement) instead of its real bytes, in a tiny resource file inside the pack;
- our replacement for `JS_Sound_Load` (linked after Unity's library) recognises the marker and makes
  the clip from its URL: clips up to 15 s are decoded into memory when they are first played (see W8),
  longer ones (music, ambience) are streamed by a media element, whatever the clip's own load type
  says, because decoded audio costs about 21 MiB a minute.

The 1.4 GiB of audio is then never downloaded as a whole; a session fetches what the game loads
(about 100 MiB in a first campaign). Chrome and Firefox decode Ogg Vorbis; Safari's support through
the Web Audio API is not confirmed (an AAC set would be a build option). The engine passes the
marker bytes through unparsed (shown by every suite that checks sound).

### W5. Tests reach the game through a WebSocket it opens, and drive Chrome over DevTools

A page cannot listen on a socket, so on the web the automation channel is turned around: the game
dials `ws://127.0.0.1:<port>` where the test runner listens; one WebSocket text message is one line
of the existing protocol, and the token exchange is unchanged (the page only ever holds the token's
hash, as on Android). Everything above the transport, on both sides, stays as it is. The endpoint is
loopback only, so a link to somebody's page cannot point their game at a foreign controller; a phone
reaches the runner through `adb reverse`. The browser itself (start, viewport, touch and key events,
CPU throttling, screenshots, console) is driven over the Chrome DevTools Protocol. Both are written
on the standard library (D5); no browser-automation package is added.

### W6. Settings reach the game through the page

The game reads its run-time settings (relay override, automation gate, player name, touch on or off)
through one function that asks the environment on the desktop and system properties on Android. On
the web it asks the page: `Module.k2cConfig`, filled from the build's defaults and, only when the page
is served from a loopback address, from `K2C_*` query parameters. A hosted page ignores the query, so a
crafted link cannot redirect somebody's relay or enable automation.

### W7. Device classes for the benchmark

| Class | Stands for | Target | Stand-in on the test PC |
|---|---|---|---|
| Mid-range phone | 2022 to 2024 phones around Snapdragon 778G / 7 Gen 1, Dimensity 7050, Exynos 1380: Geekbench 6 single-core about 1,000, 6 to 8 GB RAM | 60 fps (median frame at most 16.7 ms) | desktop Chrome with the main thread slowed by the CDP CPU throttle, the factor calibrated so that a fixed JavaScript benchmark scores what such a phone scores (the method Lighthouse uses for its device presets; on this CPU about 2 to 3 times) |
| Low-end phone | Snapdragon 680, Helio G85, Unisoc T606: Geekbench 6 single-core about 400, 3 to 4 GB RAM | 30 fps (median frame at most 33.3 ms) | the same with a factor of about 6 to 8, and a memory check against a budget of 800 MiB for the tab |

What the stand-ins cannot show: the GPU (Chrome has no GPU throttle; the test PC's GPU is far faster than
a phone's, and phone GPUs are tile renderers), thermal throttling, memory pressure from other apps.
The throttle slows only the page's main thread, which is where Unity's web player runs its whole frame,
so it is a fair stand-in for CPU time and nothing else. Chrome on the Android emulator is a second,
functional stand-in (real mobile Chrome, emulated GPU). The numbers that count are from a real
phone.

### W8. Sound is decoded when it is first played, within a budget (2026-12-05)

The game loads about 1,800 clips when a campaign starts and plays a few dozen in the first minutes.
Decoded at load, as Unity's library does and as this port first did, they were about 1 GB of the tab
(32-bit samples at the audio context's rate). Now a loaded clip is only an address: the engine is
told it is loaded, its length comes from the clip list, and its file is fetched ahead into the
browser's HTTP cache, three at a time. The first play fetches (from that cache) and decodes it; the
source node is made at once, but it is started only when the decode ends, with its buffer, so a
first play is late by one fetch and decode (a few milliseconds from the cache). It must not be
started earlier: a buffer source started without a buffer ends at once (Chrome: in its first render
quantum) and a buffer given to it afterwards is never played. And the engine pauses and resumes a
channel right after it starts a clip (`JS_Sound_SetPaused`); Unity's pause keeps the source's buffer
for the resume, which for a play still waiting is none, so the port's channels resume such a play
with the clip itself. Until 2026-12-09 the port started the source at once and handed it the buffer
later, so the first play of every clip, and every play of a clip whose sound had been let go, was
silent: short effects such as coins worked, stopped, and worked again. Measured by counting effect
plays at the Web Audio API while the monarch drops coins and picks them up for two minutes: before,
one play lost for every clip decoded (21 clips; with a 4 MiB budget, as after a long session, 92);
after, none (22 and 102 clips decoded, every play started with its sound). Decoded clips are kept up
to a budget (192, 96 or 48 MiB by `navigator.deviceMemory`; 96 where the browser does not tell) and let go least recently played first, never while playing; a
clip let go is decoded again when played again. Measured: 1 clip decoded at campaign start, about
40 after 40 s of riding (20 MiB), renderer memory down from 2.2 to 1.3 GB. Not possible this way:
`AudioClip.GetData` on a clip that has not played (the game does not use it).

### W9. A second data pack with ASTC textures, chosen by the page (2026-12-06)

A first campaign loads 308 textures, 599 MiB of pixels, nearly all uncompressed sprite atlases, and
the heap peaks while their bytes pass through it. Phone GPUs sample ASTC; desktop GPUs do not. So
the build writes two packs: the plain one, and one in which a texture is stored as ASTC 4x4 (a
quarter of the bytes) when that cannot be seen. "Cannot be seen" is measured per texture
(`k2c/webtextures.py`): encode the mip chain at the encoder's highest quality, decode it, compare
colour times alpha over drawn pixels (after a 2 x 2 blur for bilinear textures); accept when under
0.75% of drawn pixels are off by more than 16 levels, the rms is at most 3.4 and no 32 x 32 tile is
mostly off. On this game 260 textures pass, 126 do not (the ruler, character, steed and wildlife
atlases: small sprites with single-pixel detail, 2 to 7% off) and 269 are not tried (readable from
scripts, tiny, or in a format that cannot be decoded exactly). Result with the ASTC pack on a
renderer that has the extension (Chrome's software renderer): texture pixels in a campaign 299 MiB
against 599, heap 477 MiB against 720 at the first frame; the pack is 74 MiB as sent against 80.
The page asks its own WebGL 2 for `WEBGL_compressed_texture_astc` before it downloads anything and
takes the ASTC pack only then (`K2C_TEXTURES=plain|astc` forces a choice on loopback). Forced on a
browser without the extension the engine decodes the textures itself: the game runs, nothing is
saved. `--no-astc` builds without it. Not shown: a real phone's GPU.

Considered and left: ASTC for every texture (visible on characters); repacking atlases to drop their
empty area (54 to 85% of an atlas is clear, but every sprite's rectangle and mesh would have to be
rewritten); DXT5 or BC7 kept for desktop (desktops have the memory).

### W11. What the benchmark measures and how it judges (2026-12-06)

- Frame intervals as the page sees them, and beside them the processor time of each frame (all
  frame callbacks of one frame added up), because headless Chrome follows the test PC's monitor and an
  emulator's display caps at 20 Hz.
- A rate is held when the median interval is within 3% of the target's and the mean rate reaches 95%
  of the target.
- A phone class is a CPU throttle on desktop Chrome, found by running the calibration benchmark
  under the throttle until it scores what the class scores (the plain ratio of the scores is only
  the first guess), a phone-sized screen, and the page's phone paths. It says nothing about a
  phone's GPU or memory pressure.
- Memory is Chrome's private memory by process on the test PC, and `dumpsys meminfo` on Android.

## Formats (the contract between the build, the page and the game)

Output folder (`dist/web/`, never committed):

```
index.html, k2c-loader.js, ...        the page (copied from port/web-shell/page/)
k2c-build.json                         read first by the loader
code/k2c.<hash>.framework.js           Emscripten's JavaScript, with the port's libraries linked in
code/k2c.<hash>.wasm                   game code, il2cpp runtime and engine
data/pack.<hash>.json                  index of the data pack
data/pack.<hash>.NNN.bin.gz            parts, at most 16 MiB each, stored gzipped
data/pack-astc.<hash>.json, ...        the same with ASTC textures (W9), unless built with --no-astc
audio/audio.<hash>.json                clip list
audio/<xx>/<sha-256, 16 hex>.ogg       one file per clip (<xx> = first two hex digits)
```

Files whose name carries a hash never change and are served as immutable; text files also exist as
`.gz` (and `.br`) beside the original and the server picks by `Accept-Encoding`.

`k2c-build.json`: `{"format": 1, "game_version", "port_version", "unity", "framework", "wasm",
"wasm_bytes", "pack", "packs": {"astc": ...}, "audio", "memory": {"initial", "maximum"},
"config": {"K2C_RELAY_DEFAULT": ...}, "company", "product"}`; paths relative to the file. `pack` is the plain
pack; `packs` names the others the page may take instead.

Pack index: `{"format": 1, "piece": 262144, "parts": [{"name", "bytes"}], "files": [{"path", "size",
"part": [...], "offset": [...], "stored": [...]}]}`. A file has `ceil(size / piece)` pieces; piece `i`
is `stored[i]` bytes at `offset[i]` of part `part[i]`, an LZ4 block that decodes to `piece` bytes (the
last one to the remainder), or the raw bytes when `stored[i]` equals the decoded length. `path` is
the path the engine opens, relative to the file-system root.

Audio list: `{"format": 1, "clips": [{"file", "bytes", "seconds", "channels", "rate", "load"}]}`; the
position in the list is the index in the marker. Marker, 16 bytes: ASCII `K2CAUDIO`, the index as a
little-endian u32, then its bitwise complement.

Page and game: the page sets `Module.k2cConfig` (string values keyed by the names the desktop rig uses
as environment variables) and `Module.autoSyncPersistentDataPath = true` before the engine starts; it
talks to the running game with `Module.k2cPost(text)` and listens with `Module.k2cOnMessage`
(commands `save`, `freeze-saves`, `state`; defined in the header of `port/web-shell/lib/k2c_bridge.jslib`).
`Module.k2cStorage()` returns `{started, done, error, pending, freshened, held}` for the writes to
IndexedDB (`freshened`: files given a newer time before a store; `held`: stores that waited for the
stored files to finish loading; see the save bugs under "Second round"). Other
scripts of the page put promises into `k2c.before`; the loader waits for them before the engine
starts.

Settings the page understands (from the build's `config`, and from the query only on loopback):
`K2C_RELAY_DEFAULT` (the relay the build comes with: `--relay` writes it; the player's own choice in
the network panel wins over it, and the compiled game is the same for every relay), `K2C_RELAY`
(forces a relay over the player's choice; tests), `K2C_TEXTURES` (`plain` or `astc`), `K2C_PAD` (`0`
turns the gamepad off),
`K2C_AUDIO_DECODE_LIMIT` (seconds), and the test settings of the automation channel.

## Open: a real phone

1. **The acceptance run on a real phone** (item 4 cannot be closed without it; the stand-ins say a
   mid-range phone sits at the edge of 60 fps and a low-end one well under 30, and that may be too
   harsh). On the PC, with the phone connected by USB:
   1. Phone: Settings, Developer options, switch on USB debugging; connect; accept "Allow USB
      debugging". `adb devices` must list it as `device` (adb is in the Android SDK's
      `platform-tools`). Open Chrome on the phone once and get through its first-run screens.
   2. `python -m k2c web bench --android <SERIAL>` (the serial from `adb devices`). It serves the
      build to the phone through `adb reverse`, opens it in Chrome, goes to full-screen landscape,
      starts a campaign, rides for a minute and prints one table; the report is
      written under `work/reports/`. Keep the screen on (Developer options, Stay awake).
   3. Optional, the functional check: `K2C_DEVICE=<SERIAL> python -m k2c test web-android`
      (PowerShell: `$env:K2C_DEVICE = '<SERIAL>'; python -m k2c test web-android`).
   4. To play by hand instead: `python -m k2c web serve`, `adb -s <SERIAL> reverse tcp:8000 tcp:8000`,
      open `http://127.0.0.1:8000` in Chrome on the phone, tap Play, then the menu (bottom left) and
      "Full screen". Afterwards `adb -s <SERIAL> reverse --remove-all`.
   The report records the printed table and the phone's model, and says which class the phone
   falls into, the frame rate, the processor time per frame, the tab's memory and whether Chrome
   killed anything.
2. **If the phone run confirms the stand-ins**: which of the game's own reduced paths to switch on
   for phones (no emissive glow, as the game does on old Android versions; no reflection-layer
   sprites). They change the picture, so they are a design choice; they save a few percent of
   processor time and several full-screen passes on a phone GPU.
3. **The public site**: the Play page at `https://k2c.911bob.dev/play/`
   with a browser file, through the proxy (https, wss, the phone's own GPU and memory);
   `docs/release-checklist.md`, G and H.

## What is not verified

- A real phone, in every respect: frame rate, memory with the ASTC pack on a real GPU, touch on a
  real screen, heat. Chrome on the Android emulator shows that the build runs there by touch; its
  frame rate and memory are the PC's.
- ASTC on a real GPU: shown on Chrome's software renderer and in Chrome on the Android emulator,
  whose graphics translator decodes ASTC on the PC (the test PC's GPU has no ASTC).
- Safari and iOS: nothing was run (no Apple device); Ogg Vorbis through the Web Audio API is the
  known doubt there.
- The deployed site (https, wss, its proxy): the content security policy was tested on loopback
  only (`tests/integration/test_web_bundle.py`, `test_site_relay.py`).
- A second gamepad and split-screen co-op with it; gamepads the browser does not report in the
  standard layout are ignored.
- By touch in Chrome on Android: gallop, the pause-menu corner and the back key (ride and pay are
  checked).
- Sound is checked as loaded and playing without errors, not by listening.
- Video clips (six, 5.5 MiB) are left out: Unity's web player plays video from a URL only.
- An archive taken from a real run of the Android app on a device (the test uses the app's archive
  code on a desktop JVM).

## Approaches tried

| Approach | Outcome |
|---|---|
| il2cpp with `--architecture=wasm` | refused by Unity's il2cpp; `--platform=WebGL --architecture=EmscriptenJavaScript` is the WebGL target |
| Texture pixels in stream files (`.resS`) beside the data, as on desktop and Android | the WebGL player reads no texture streams ("unexpected size (expected N, got 0)") and the first scene never finishes loading; the pixels are put into the texture objects (`webdata.inline_textures`) |
| The desktop `UnityConnectSettings` object unchanged | "globalgamemanagers is corrupted": the WebGL player's type has no `InsightsSettings`; the member is removed in the conversion |
| The git commit in the mod assembly's version text | every commit changed the assembly and threw the compiled game code away (minutes of IL2CPP); the revision is left out of the version |
| Rewired's own WebGL platform for gamepads | it needs a native library the desktop depot does not have and there is no fallback controller definition; a Rewired custom platform fed from the page's Gamepad API is used instead |
| Decoding every clip when the game loads it (Unity's way) | about 1 GB of decoded sound in the tab at campaign start; replaced by W8 |
| The CPU throttle as the plain ratio of the calibration scores | overshoots when the PC is busy and varies with it (2.65 to 3.68 for the mid class in one evening); replaced by measuring under the throttle (W11) |
| Frame intervals as the only measure | capped by the test PC's monitor (2.0 ms one hour, 16.7 ms the next) and by the emulator's display (50 ms); the processor time per frame was added (W11) |
| Telling a written save by the file's time (`save` command) | file times have whole seconds in a browser: a second save in the same second read as not written; now time, length and bytes |
| ASTC 4x4 for every texture | 2 to 7% of drawn pixels visibly off on ruler, character and steed atlases; the rule of W9 keeps those as they are |
| Looking for a large visual-only CPU saving in the game's render pipeline | none: the cost is draw submission, culling, animation and scripts; the candidates (no emissive glow, no reflection sprites, no mouse events, fewer clears) add up to a few percent and are not applied |
