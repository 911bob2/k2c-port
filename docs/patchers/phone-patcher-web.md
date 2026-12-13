# The browser build on a phone

The phone patcher makes the browser file `game.k2cweb` on the phone itself, alone ("Browser build")
or after the Android game ("Both"). The stages are `k2c/phoneweb.py`'s, run inside the app as
`web-<id>` (`@phoneweb:<id>` in `pipeline.json`); the app is described in phone-patcher-app.md,
the tools it carries for this in phone-patcher-bundle.md. The app offers the two targets when it
was built with the browser switch, which is on by default (`python -m k2c patcherapp`, and
`python -m k2c release` passes `--browser`/`--no-browser` through).

All figures below are from the test emulator's low-end profile: x86_64, Android 16 (API 36),
4 cores, 4 GB RAM (`MemTotal` 3.83 GiB), 3 compilers at once, a file-backed heap. **The
emulator's cores are the PC's** (a 12-core desktop CPU): the times say what the stages cost relative to
each other, the memory and storage figures are the ones that carry over to a phone.

## What runs

| Stage | Does | Needs |
|---|---|---|
| `web-patch` | our patch tool puts the browser mod (`parts/web/mod`) into the game's assemblies, with the copy's DLC, version and relay | the patch tool (.NET) |
| `web-link-managed` | UnityLinker for `WebGL` | .NET |
| `web-convert` | il2cpp to C++ only (`--platform=WebGL`), full generic sharing | .NET |
| `web-compile` | every generated file, il2cpp's runtime, zlib and the collector to wasm objects; resumable | clang; the file heap for the invoker table |
| `web-registration` | class registration, stubs, Unity's internal-call table | .NET, clang |
| `web-link` | Emscripten 3.1.39's link at `-O1`: `build.wasm`, `build.js` | Python, node, `wasm-ld` |
| `web-optimize` | `wasm-opt` read and write (`roundtrip`), no passes | binaryen, the file heap |
| `web-framework` | `Build/k2c.framework.js` and `Build/k2c.wasm` | |
| `web-data` | data pack, ASTC texture pack, audio, shaders (`webgame.build_data`) | UnityPy, Pillow, the ASTC encoder, FMOD's setup headers read from Unity's `libunity.so`, threads |
| `web-site` | the code under hashed names with gzip copies, the game page, `k2c-build.json` with the relay | Python |
| `web-bundle` | `game.k2cweb`, read back whole | Python |

Step 3 fetches, for these targets only, Unity's WebGL player with Emscripten (from Unity's server,
by byte range out of its installer, `unityfetch`). The programs (`libk2cnode.so`,
`libk2cwasmopt.so`), their libraries and the allocator's source are in the app.

## Measured inside the app

### Browser build (2026-12-08)

One run by touch, steps 1 to 5, the game copy already in `Download/K2C_Patcher/game` (2.7 GiB).
Step 3: 81 s (tools 13.9 s, Unity's parts 56.5 s, webtools 7.8 s); on the device Unity's parts
571 MiB, webtools 54 MiB, the tools 388 MiB. Step 5 ended "Your browser build is ready." after
**767 s** of build (12.8 min), no resumes, with `game.k2cweb` (1,687,848,544 bytes) in
`Download/K2C_Patcher/`. The estimate on screen said "about 30 to 60 minutes" (from the shell
measurements of before); `estimate.json` now has this run's figures.

| Stage | Time | Peak memory (sum over the stage's processes) |
|---|---:|---:|
| `web-patch` | 13.5 s | 413 MiB |
| `web-link-managed` | 27.7 s | 905 MiB |
| `web-convert` | 67.2 s | 2,457 MiB |
| `web-compile` | 278.5 s | 1,266 MiB |
| `web-registration` | 4.0 s | 111 MiB |
| `web-link` | 8.4 s | 1,624 MiB |
| `web-optimize` | 24.0 s | 1,734 MiB |
| `web-framework` | 1.2 s | 23 MiB |
| `web-data` | 286.3 s | **2,511 MiB** |
| `web-site` | 6.5 s | 123 MiB |
| `web-bundle` | 32.5 s | 46 MiB |

**Storage.** Free on `/data` before step 3: 14.49 GiB; when step 5 started: 13.54 GiB; lowest,
during `web-data`: 9.61 GiB; after the run: 11.97 GiB. The build itself therefore needed
**3.9 GiB** at its peak on top of the game copy and step 3's 1.0 GiB, and leaves the 1.57 GiB
file. From nothing: game copy 2.7 + step 3 1.0 + build 3.9 = 7.6 GiB; `device_classes.json` asks
for 10 GiB free for "Browser build".

**The file works on the PC** (pulled from the device):
`tests/integration/test_web_bundle.py` and `test_site_relay.py` class `RealGame`
(`K2C_BUNDLE_FILE`, `K2C_BUNDLE_BUILD` = the file unpacked with its game page): 13 tests, OK.
The web play check (`tests/integration/test_web_game.py`, `K2C_RUN_WEB=1`, headless Chrome on the PC): 9 of 9, a new campaign starts, the monarch rides, a
night passes, sound loads from the clip files, the save survives a reload.

### Both (2026-12-08)

One run by touch right after the browser build, same device, game copy and tools already there.
Step 3 fetched Unity's parts for both targets and the browser tools again: 102 s, 0.6 GiB. The
build took **1,459 s** (24.3 min), no resumes: the Android half 638 s (patch 17.8, link-managed
29.4, convert 79.9, compile 346.6, link-native 5.0, shaders 40.7, data 3.1, java 5.7, package 29.4,
sign 55.9, finish 24.2), then the browser half 803 s (web-patch 17.6, link-managed 28.0, convert
74.6, compile 319.4, registration 5.2, link 13.6, optimize 24.7, framework 0.6, data 285.4, site
7.0, bundle 26.9). Peak memory 2,508 MiB (`web-data`); the Android half's peak 2,393 MiB
(`convert`). The result screen showed both ("Your game is ready.", "Your browser build is
ready."); `Download/K2C_Patcher/` held `k2c-port-2.5.0-0.1.0.apk` (3,021,226,512 bytes) and
`game.k2cweb` (1,687,848,544 bytes, `webbundle verify` ok). Install from the result screen: Android's installer took it in 80 s (`versionName` 2.5.0-0.1.0, x86_64); the game started to its campaign choice (`PortActivity`, Unity's log running, the DLC campaigns locked: no DLC on the own-files route).

**Storage.** Free when step 5 started: 13.40 GiB; lowest, during `web-data` with the APK already
in `Download`: 6.62 GiB; after the run: 9.10 GiB. The build needed **6.8 GiB** at its peak and
leaves 4.4 GiB (APK and file). From nothing: game copy 2.7 + tools 0.4 + Unity's parts and the
browser tools 0.6 + build 6.8 = 10.5 GiB; `device_classes.json` asks for 15 GiB for "Both" (it must
stay above the Android game's 14, which is itself generous: the Android build from nothing
measured 9.4 GiB).

The estimate shown at step 5 was "about 6 to 10 minutes": the speed factor the app learned at the
end of the browser build (0.35) came from the old browser figures in `estimate.json`. With this
run's figures the factor learned after it is 1.29.

## The data half

The phone's data half equals the PC's when both build from the same mod: the data pack has the
same name and the same uncompressed bytes (only the gzip bytes differ, another zlib); the ASTC pack
has the same 31 files, 15 bytes of 96,857,333 differ (astc-encoder's SSE4.1 module on the device);
3,598 of 3,647 audio files were identical when this was measured; the other 48 were the low-rate
clips the PC then decoded with FMOD and encoded again. The PC now reads the same setup headers from
the game copy's own `UnityPlayer.dylib` and keeps FMOD's own stream too: an export of the 2.5.0
copy with the PC's library and with the phone's `libunity.so` gives 3,652 of 3,652 files
byte-identical. The Vorbis setup headers come from the FMOD code inside Unity's `libunity.so`, which
step 3 fetches for the Android build anyway; the audio export uses threads (Android's Python has no
process pools). Pillow's core module is compiled into the app's Python for the ASTC check.

## The memory tricks

**The heap in a file.** An app cannot add swap. `libfileheap.so` (from
`apps/android-patcher/native/fileheap.c` and Emscripten's `dlmalloc.c`, compiled on the device in
step 5) is preloaded into one tool, maps a sparse file and serves `malloc` from it, so the heap's
pages are file pages the kernel can write out and drop. Without it clang on il2cpp's invoker table
(one 38 MB source) was killed at 3.7 GiB and `wasm-opt` stopped at 2.5 GiB with "Can't populate
more pages for size class" (Android's allocator gives each size class a fixed region). With it
both finish with next to no anonymous memory. It needs free storage as large as the heap grows
(2 to 3 GiB) and is deleted afterwards.

### Link at -O1 and optimise separately

Emscripten's `-O2` link runs `wasm-opt`'s passes inside the link: 5.9 GiB on the PC. The phone
links at `-O1` (`wasm-ld` alone needs about 1.5 GiB) and runs `wasm-opt` as its own stage, read
and write only (`roundtrip`): the module shrinks by its name section and a tighter encoding, but
gets none of binaryen's optimisations. Earlier shell runs (default generics) gave 140.9 MB here
against the PC's 94.9 MB; with full generic sharing the app's module is 79.5 MiB. The `-O2` pass
set was started once on the device with a file heap and one core; after about 45 minutes of passes
it was stopped by mistake while writing.

**Also:** the invoker table is compiled without optimisation (`low_memory`), il2cpp uses full
generic sharing (as for the Android build), the linker runs with one thread.

### Unity's files

Unity's engine is delivered as WebAssembly object archives built against Emscripten 3.1.39, with
its system libraries prebuilt. The phone keeps that Emscripten's driver, JavaScript and libraries
(`emcc.py` runs under the app's Python 3.14, its JavaScript under Termux's node 24) and only the
programs underneath are its own (clang and `wasm-ld` 21 of the Android toolchain, binaryen 134).
`unityfetch`'s `webgl` component reads the 1,756 needed files (about 95 MB) out of the WebGL Build
Support installer (`k2c/data/unity-manifest-webgl-6000.3.8f1.json`; `web_rules()` leaves out
Unity's Windows programs).

Unity's internal-call table comes out in another order on the device than on Windows (its writer
sorts type names by the system's text rules; the device's .NET has no ICU). The registrations are
the same; a check that compares the file across hosts must compare it sorted.

## How to run it without the app

```sh
python -m k2c.phoneweb plan  --config config.json
python -m k2c.phoneweb stage patch --config config.json     # then link-managed ... bundle
```

The configuration names Unity's parts (`unity`, `webgl`), ours (`parts`), the game copy (`depot`),
`dlc`, `relay`, `bundle`, `work`, `out`, the programs (`tools`: `dotnet`, `llvm`, `python`, `node`,
`binaryen`, `fileheap`, `library_path`, `icall_writer`), and `jobs`, `memory_mb`, `low_memory`,
`generics`, `link_opt` (`O1`), `optimize` (`roundtrip`), `astc`, `keep_intermediates`, `use_anyway`.
Inside the app `phoneweb` works it out from the app's `phonebuild.json` (`from_app`).

Before any stage works, the copy's game version must equal the one the parts were made for
(`parts/shell.json`), as in the APK build ([phone-patcher-build.md](phone-patcher-build.md), "The
copy's version"): another or an unknown version stops the stage, unless `use_anyway` is true (the
player chose to build with that copy), which writes a warning and `"copy_check": "bypassed"` into
`patched.json` and `site.json`. Unit tests: `tests/unit/test_phoneweb.py`.

## Not proven

- **Nothing on arm64 and nothing on a real phone** for the browser target since it runs in the app:
  every figure above is the x86_64 emulator's. A test phone ran an earlier "Both" whose
  browser half failed (exit 7, phone-patcher-app.md); that version had no browser stages in the app.
- **Play beyond the web play check**: online co-op with the phone's file, a phone's browser, play
  speed without binaryen's passes.
- **The middle and high device classes** (more compilers, no file heap) for the browser stages.
- Stopping and resuming a browser build by killing the app was run only with the stand-in stages.
- `-O2` on the device (above).
