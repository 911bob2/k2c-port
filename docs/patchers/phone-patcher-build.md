# The build on the phone: stages, contract, numbers

The earlier work showed that each tool of the per-user
build runs on Android by itself ([phone-patcher-tools.md](phone-patcher-tools.md),
[phone-patcher-python.md](phone-patcher-python.md)). This page is the whole build on the device: from
the game's depot folder and Unity's parts to a signed APK that installs and boots, every step run on
an Android 16 emulator. The code is `k2c/phonebuild.py`; it imports the PC build's modules and
changes none of them.

Everything here ran as the adb shell user in `/data/local/tmp/k2c/e2e/`, not inside an app. Starting
the same tools from the patcher app's own storage is covered in phone-patcher-app.md.

## The stages

`python -m k2c.phonebuild plan --config <config.json>` prints this list as JSON (`id`, `title`,
`weight`, `resumable`, `needs`). Getting the game (`source`) and Unity's parts (`unity`) comes before
these stages and is the app's work.

| id | What it does | Tool | Reads the result of |
|---|---|---|---|
| `patch` | writes the user's values (owned DLC, relay, game version, release-file address) and the patch version and co-op protocol of `k2c/version.py` into the prebuilt mod (`--patch-version`, `--protocol`: the tool refuses a protocol other than the prebuilt mod's) and applies the patch plans to the game's assemblies | `k2c-phonepatch` (.NET) | |
| `link-managed` | prepares Unity's .NET tools for this device, stages the assemblies as `k2c.il2cpp.stage` does, runs UnityLinker | UnityLinker (.NET) | `patch` |
| `convert` | il2cpp, conversion to C++ only | il2cpp (.NET) | `link-managed` |
| `compile` | compiles the generated C++ and il2cpp's runtime sources, a few files at a time | clang, through `k2c.nativebuild` | `convert` |
| `link-native` | links `libil2cpp.so`, copies the metadata | lld | `compile` |
| `shaders` | translates the shader programs (and compiles them to SPIR-V for Vulkan) | Python, glslang | |
| `data` | converts the game data for the Android player | Python | `link-native`, `shaders` |
| `java` | compiles Unity's activity, merges it with Unity's classes and the port's own dex | Eclipse compiler, d8 | |
| `package` | checks `parts/shell.json` (the version name `GAME-PATCH` and the version code linked into `shell.apk`) against the build's patch version and protocol, and the game version it names against the copy's once more ("The copy's version" below), then writes the unsigned APK | Python (`k2c.zipwriter`) | `data`, `java`, `link-native` |
| `sign` | makes the signing key when there is none, signs (schemes v2 and v3), checks alignment and signature, writes the build report (with `copy_check`: `ok`, or `bypassed` for a copy of another game version built with `use_anyway`) | apksigner, KeyGenEnv | `package` |

Before any stage's work (after "already done" and the order check), the stage compares the copy's
game version with the parts' ("The copy's version" below); a copy of another version stops there.

## The copy's version

The parts are made for one game version: the one `parts/shell.json` names (`game_version`;
`phonebuild.parts_game_version`, which also refuses parts whose list of expected files,
`game-<version>.json` on the PC, names other versions only). The copy's version is the one
`game_version(find_data(depot))` reads. Every stage that runs compares the two
(`Build.copy_check`, `version.check_copy_version`) before its work, so a wrong copy stops in
`patch`, seconds into the build, not after 10 to 40 minutes of compiling at `package`; `package`
checks it again through the shell's record (`shell_versions`, `version.check_shell_record`).

- Another version, or one that is not known on either side, is an error that names both and what to
  do: "This game copy is version 2.5.0; these parts are for 2.5.3. Download version 2.5.3, or build
  with the copy anyway (the game may not work, and co-op players with 2.5.3 will refuse it)."
- With `"use_anyway": true` in the configuration the build goes on, and the log says "warning: this
  game copy is version 2.5.0; these parts are for 2.5.3. Building with it anyway, as asked: the game
  may not work, and co-op players with 2.5.3 will refuse it." `patched.json` and the build report
  say `"copy_check": "bypassed"`. The app is still named for the parts' version (`GAME-PATCH` of
  the shell), which is why co-op peers with that version refuse a game built this way.
- A shell of another patch, version code or protocol is never bypassed: the parts and the build's
  Python would not be one patch.

The browser build's stages (`k2c/phoneweb.py`) follow the same rule whenever a `depot` is given
(the same `use_anyway` key, the same `parts/shell.json`; `patched.json` and `site.json` carry
`copy_check`). Before patch 0.2.1 a copy of another version was only a note at `package`: an app
that kept a 2.5.0 copy after an update to 0.2.0 would have built it and named it 2.5.3-0.2.0.
Tests: `tests/unit/test_phonebuild.py` (`CopyVersionTests`), `tests/unit/test_phoneweb.py`,
`tests/unit/test_versions.py`.

## The contract with the app

```
python -m k2c.phonebuild plan  --config <config.json>
python -m k2c.phonebuild stage <id> --config <config.json>
```

- `stage` runs **one** stage and exits 0 on success. An error is one `error: ...` line on standard
  error and exit code 1; the tool's own output is in `<work>/logs/` or beside the step's files.
- A stage prints `@progress <done> <total> <text>` lines and plain log lines on standard output.
  `compile` prints one line per file; `package` one per entry; `java` and `sign` a few; the
  others one at their start (`0 1`) and one at their end (`1 1`). `convert` has no count to give:
  it prints a plain line every 15 seconds with the number of files written so far.
- **Idempotent.** A finished stage leaves `<work>/stages/<id>.json`. Run again, it prints
  "already done", `@progress 1 1 already done`, and exits 0. It runs again by itself when its
  settings changed, when a stage it reads ran again with other settings, or when its output is gone.
- **Order is checked.** A stage whose inputs are not finished refuses to start and names the
  stage to run first.
- **Resumable.** `compile` goes on where it stopped (the driver keeps every finished object). The
  other stages start again from their beginning; none of them is long.
- **A crashed tool is started again.** When a tool on the .NET runtime (the patch tool, the
  converter, and the browser build's linker, converter and table writer) dies from a fault of its
  own (SIGSEGV, SIGABRT, SIGBUS, SIGILL), the stage runs it again, up to three runs in all
  (`nativebuild.CRASH_TRIES`), and prints one line saying so; the crashed run's output is kept as
  `<log>.crash<N>`. A tool that was stopped, or that ended with an error of its own, is not run
  again. The reason: on a real phone on 2026-12-08, il2cpp's conversion died with SIGSEGV inside
  the runtime in its first seconds, in a run whose other .NET steps worked, on a phone where the
  same conversion had worked before. The cause is not known; the Android build's UnityLinker step
  does not have this yet.
- Each marker records the stage's time, its peak memory (the most in use at once by the stage and
  everything it started, and the largest single process), the bytes it wrote, and the free
  storage before, at the lowest point, and after. `python -m k2c.phonebuild status --config ...`
  prints them. (`all` runs every stage that is not done; it is a convenience for a shell.)

## The configuration

One JSON object. Nothing is searched for: every input is named.

| Key | Meaning |
|---|---|
| `depot` | the game's macOS build: the folder that holds `<name>.app/Contents/Resources/Data` (or that `Data` folder itself). The game version is read from the game's assembly, else from the app's `Info.plist` (`k2c.gameversion`), and must be the parts' ("The copy's version" above) |
| `unity` | Unity's parts with the sub-paths of the editor's `Data` folder: `il2cpp/` (all of it but `build/deploy/bee_backend`), `MonoBleedingEdge/lib/mono/unityaot-linux/`, and under `PlaybackEngines/AndroidPlayer/`: `Variations/il2cpp/Managed/`, `Tools/AndroidNativeLink.xml`, `Variations/il2cpp/Release/StaticLibs/<abi>/baselib.a`, `.../Libs/<abi>/libunity.so` and `libmain.so`, `.../Classes/classes.jar`, `Source/com/unity3d/player/UnityPlayerActivity.java`, `Data/Resources/unity default resources`. 168 MiB |
| `tools.dotnet` | `runtime/` and `host/`: Microsoft's `linux-bionic` .NET runtime pack and host pack, unpacked. (A folder that already is a finished layout, with `il2cpp.dll` in it, is used as it is.) |
| `tools.clang` | a clang that runs on this device: `bin/clang++`, `bin/ld.lld`, `lib/` (its shared libraries, and a real OpenSSL for Unity's tools), `lib/clang/<version>/include` |
| `tools.sysroot`, `tools.rt` | the NDK's sysroot, and per architecture `libclang_rt.builtins-<arch>-android.a` and `libunwind.a`. Default: `sysroot/` and `rt/` inside `tools.clang` |
| `tools.python` | the Python bundle the stages run under (for the app; the stages do not read it) |
| `tools.java` | `d8.jar`, `ecj.jar`, `apksigner.jar`, `keygen.jar` (as dex, for Android's own runtime) and `android.jar`: the platform's API by signature. The patcher ships a 0.6 MB jar with the 411 classes the Java stage refers to, not the SDK's 28 MB file ([phone-patcher-bundle.md](phone-patcher-bundle.md)) |
| `tools.dotnet_host` | optional, a list of one word: the app's own .NET starter. When it is given, `UnityLinker` and `il2cpp` in the prepared tool folder are links to it and no starter program is written into the work folder (an app cannot start a program from its storage). Without it, as under adb shell, Microsoft's `apphost` is copied there |
| `tools.java_vm` | the words that start a Java program. Default `["dalvikvm"]` |
| `tools.phonepatch` | the patch tool's folder. Default `phonepatch/` inside `tools.dotnet` |
| `tools.glslang` | a `glslangValidator` for this device; needed for `"graphics": "vulkan"` |
| `parts` | what the patcher ships: `mod/K2C.Mod.dll` (prebuilt), `mod/plan.json`, `mod/plan.d/*.json`, `java/own.dex`, `shell.apk` (manifest and resources, linked with the version name `GAME-PATCH` and the patch's version code) and `shell.json` (what was linked into it, with the game version the parts are for; `k2c/version.py` `shell_record`), `apk/` (files that go into the APK under the same names: the licence notices), `lib/<abi>/libk2c_rtc.so` (optional) |
| `work`, `out` | folder for intermediate files; folder for the APK and its report |
| `abi` | `arm64-v8a` or `x86_64` |
| `dlc` | owned DLC as Steam app IDs (from the user's Steam licences) |
| `relay` | relay address baked into the build, or `null` for the mod's default; never with a key (a closed server's `KEY@host` is typed in the game) |
| `release_url` | optional: the release file the game's patch notice reads; `null`: the game asks the relay's host for `/release.json` |
| `jobs` | compilers at a time |
| `memory_mb` | the compile holds files back so the estimated memory of the running compilers stays under this |
| `low_memory` | `true`: the one oversized generated file is compiled without optimisation, and the linker runs on one thread |
| `generics` | `default`, or `full` (il2cpp's full generic sharing: less C++, a smaller library) |
| `key` | the signing key (PKCS#12). Made on first use. Its password comes from `K2C_KS_PASS`, else from the `.pass` file beside the key (made with it, owner-only) |
| `graphics` | `vulkan` (default, with OpenGL ES 3 as the fallback) or `gles3` |
| `keep_intermediates` | `false`: the generated C++ and the objects are deleted once the library is linked, and the converted data once the APK is packed. Default `true` |
| `use_anyway` | `true` only when the player chose to build with a game copy that did not pass the check: a copy of another game version than the parts' then gives a warning instead of stopping the build ("The copy's version" above). Default `false`; anything but `true` or `false` is refused. The app writes it; the PC patcher writes it from `--use-anyway` or the window's "Use these files anyway" |

## What the phone does differently from the PC

None of the PC build's modules was edited. `k2c/phonebuild.py` wraps or replaces these:

| Module | On the PC | On the phone | To merge |
|---|---|---|---|
| `k2c/build.py`, `build()` | finds a Steam library, an editor, an SDK and an NDK; one process for all steps | everything comes from the configuration; one process per stage | a build entry that takes its inputs as arguments, which both callers use |
| `k2c/unity.py`, `deploy_tool()` | returns `il2cpp.exe`, `UnityLinker.exe` | `PhoneEditor` returns a .NET host made for the device | let the editor object be told its tool folder |
| Unity's tool folder | used where Unity installed it | merged with the device's .NET runtime into `<work>/il2cpp-tools/build/deploy`, the rest of `il2cpp/` linked beside it. The tools find their link descriptions by walking up to the folder that holds `il2cpp_root`, so the layout must keep that shape | none; it is `phonetools.dotnet_layout` |
| `k2c/mod.py`, `build_patched()` | compiles the mod, runs the patcher | runs `k2c-phonepatch patch` on a prebuilt mod; the files that differ from the depot's are the overrides, as on the PC | none |
| `k2c/il2cpp.py`, `link()` | starts the tool with the process's environment | the stage sets `LD_LIBRARY_PATH` (OpenSSL), `HOME`, `TMPDIR` and its working folder first | an `env` argument |
| `k2c/nativebuild.py`, `convert()` | `--directory=<linked>` | `named_assemblies=True`: one `--assembly=` per file, sorted without regard to case, which gives the PC's bytes on any file system | make it the default on every host |
| `k2c/nativebuild.py`, link | `-static-libstdc++` | `Toolchain.cxx_runtime` names `libc++_static.a` and `libc++abi.a` by path (`static_cxx_runtime`); `Toolchain.link_extra` adds the unwinder's folder. Done in this stage | done |
| `k2c/nativebuild.py`, `build()` | compile and link in one call | `steps=("compile",)` and `steps=("link",)`; the report is written when the link fails too. Done in this stage | done |
| `k2c/androiddata.py`, `_place()` | hard link, else copy | **symbolic link, else copy** (`phonebuild._place_by_link`): the 2.6 GB that go into the APK unchanged are not copied; the packer reads through the links | try `os.symlink` between the hard link and the copy |
| `k2c/androidshell.py`, `build_dex()` | `javac`, `d8` from the SDK | Eclipse compiler and d8 on Android's runtime; the port's own classes arrive as a dex file | none |
| `k2c/androidshell.py`, `link_shell()` | aapt2 | `parts/shell.apk`, made on a PC | none |
| `k2c/package.py`, `sign()`, `verify()` | `apksigner` from the SDK, key from keytool | apksigner and the key maker (`KeyGenEnv`, password in `K2C_KS_PASS`) on Android's runtime; the v4 side file is off | none |
| `k2c/build.py`, `notice_assets()` | made from the repository's licence inventory | `parts/apk/`, made on a PC | none |
| `k2c/rtc.py` | builds `libk2c_rtc.so` when it is missing | `parts/lib/<abi>/libk2c_rtc.so`, or relay only | none |

## Measured: the low-end profile

Device: emulator AVD `test_patcher` as the low-end profile: x86_64, Android 16 (API 36), 4 cores,
4 GB RAM (`MemTotal` 3.83 GiB, zram swap 2.87 GiB), 4 KB pages. Target ABI `x86_64`, so the game
runs natively there. Configuration: `jobs` 3, `memory_mb` 1800, `low_memory` true, graphics
`vulkan`, the DLC the test copy's own Steam manifest lists (rule 2 of `CONTRIBUTING.md`; test builds
are the base game), no relay address baked in.

**The emulator's cores are the PC's** (a 12-core desktop CPU) at full speed. The times say what the
steps cost relative to each other and nothing about a phone's processor. The memory and storage
figures are the ones that carry over. Other test runs used the same emulator meanwhile; steps over
about 1 GB ran under a shared lock, the rest did not.

Every file was compiled on the emulator: 954 generated files and 409 runtime sources, 1,363 in all
(with full generic sharing 647 and 409, 1,056).

| Stage | Time | Peak memory, everything at once | Largest single process | Written |
|---|---:|---:|---:|---:|
| `patch` | 9 s | 401 MiB | 375 MiB | 15 MiB |
| `link-managed` | 24 s | 911 MiB | 892 MiB | 63 MiB |
| `convert` | 128 s | 2,605 MiB | 2,609 MiB | 1,246 MiB |
| `compile` (3 at a time, 1,395 processor-seconds) | 513 s | 1,160 MiB | 720 MiB | 474 MiB |
| `link-native` | 7 s | 1,164 MiB | 1,140 MiB | 153 MiB |
| `shaders` | 36 s | 567 MiB | 312 MiB | 2 MiB |
| `data` | 3 s | 244 MiB | 244 MiB | 306 MiB |
| `java` | 5 s | 212 MiB | 205 MiB | 0.3 MiB |
| `package` | 45 s | 25 MiB | 25 MiB | 2,940 MiB |
| `sign` | 85 s | 250 MiB | 384 MiB | 2,940 MiB |
| **whole build** | **858 s (14.3 min)** | **2,605 MiB** (`convert`) | | APK 3,083,165,873 bytes |

(Times are the stage's own; the test runner, timing from the PC, adds under a second each. An
earlier run of the same build took 923 s, with `convert` at 189 s and 2,328 MiB: the device had
less memory to spare then and swapped more.)

What the numbers say:

- **The converter is the memory ceiling, and it is tight on 4 GB.** While it ran, the device's
  available memory fell to 11 to 31 MiB and its free swap to 0.44 to 0.57 GiB of 2.87. It finished
  both times. Nothing else of ours needs over 1.2 GiB.
- **Compiling is where the time goes** (60 % here), and it is the stage that can be stopped and
  continued. With three compilers the stage stayed under 1.2 GiB; the largest single compiler was
  il2cpp's invoker table at 720 MiB, compiled without optimisation (`low_memory`). Compiled with
  optimisation that file needs over 2 GiB by itself (phone-patcher-tools.md).
- **The data stage copies nothing now**: 14 files (2.6 GB) go into the APK by link, 18 are
  rewritten (306 MiB), and the stage takes 3 seconds instead of 85 to 250.
- **Packing and signing** are the cost of a 2.9 GB APK: both write it once.

### Full generic sharing (`"generics": "full"`)

The same build with il2cpp's `--generics-option=EnableFullSharing`:

| | Default | Full sharing |
|---|---:|---:|
| `convert` | 128 s, 2,605 MiB | 83 s, 2,419 MiB |
| generated C++ | 954 files, 1,246 MiB | 647 files, 702 MiB |
| `compile` | 513 s (1,395 processor-seconds), largest compiler 720 MiB | 264 s (756 processor-seconds), largest compiler 402 MiB |
| `link-native` | 7 s, 1,164 MiB | 2 s, 734 MiB |
| `libil2cpp.so` | 137.2 MB | 74.9 MB |
| APK | 3,083 MB | 3,021 MB |
| whole build | 858 s | 591 s |

A third less time, and the compile's memory nearly halves. The converter's peak does not move
much: it stays the ceiling.

## Does the result run?

Yes, both variants. The APK built on the emulator was installed there from the device's own
storage (`pm install`, signature scheme 3, ABI `x86_64`) and put through the play part of the
repository's `device` suite.

| Check | Default generics | Full sharing |
|---|---|---|
| touch alone: first-run screens, a new campaign, riding, paying, the pause menu, the back key | 27 of 27 steps | 27 of 27 steps |
| the game runs and its automation channel answers | yes (Android, Unity 6000.3.8f1, mod 0.1.0) | yes |
| 5 nights pass, the day counter moves one day at a time | day 1 to 6 | day 1 to 6 |
| still playing, no exceptions | 0 exceptions | 0 exceptions |
| save, kill the app, start again, continue | day 6, same progress, same place | day 6, same progress, same place |
| crash log | 0 lines, 0 markers | 0 lines, 0 markers |
| **result** | **PASS, 10 of 10** | **PASS, 10 of 10** |
| cold start | 260 ms | 297 ms |

A first play run of the
default variant, made while the other variant was being packed and signed on the same emulator,
failed one touch step of 27 ("one swipe turned the carousel 2 times") and passed everything else;
alone on the emulator it passed all 27. Both builds were uninstalled afterwards.

One bug was found this way and fixed. The first build linked without an error and the game
stopped at start: `dlopen failed: TLS symbol "gwp_asan::getThreadLocals()::Locals" ... using IE
access model`. The link had been given the sysroot's `usr/lib/<triple>` folder to search for the
C++ runtime archives; that folder also holds a static `libc.a`, the linker took it for `-lc`, and
the C library ended up inside `libil2cpp.so` (which then named only `liblog.so`). The archives are
now named by path (`nativebuild.static_cxx_runtime`), and `link-native` refuses a library that does
not name `libc.so`, `libm.so`, `libdl.so` and `liblog.so`.

## Storage

Measured from what the stages wrote (the device's free space was also sampled, but other work on
the same emulator moved it by gigabytes).

| | Size |
|---|---:|
| The game's data (`.../Resources/Data`; the rest of the depot is not read) | 2.6 GiB |
| Unity's parts | 0.18 GiB |
| Tools (compiler 562 MiB, sysroot and runtime archives 92, Python 128, Java tools and `android.jar` 36, .NET packs 80, patch tool 30) | 0.9 GiB |
| The build's own files at their peak, during `sign`: the unsigned and the signed APK (2.87 GiB each) and 0.23 GiB of results | **6.0 GiB** with `keep_intermediates` false |
| The same with the generated C++ (1.2 GiB), the objects (0.5 GiB) and the converted data (0.3 GiB) kept | 8.0 GiB |
| After the build: the APK, and 0.23 GiB of results | 3.1 GiB |
| Installing: the system's own copy of the APK | 2.9 GiB more |

So a phone needs about **10 GiB free for the build** besides the patcher itself (inputs 3.7, the
build 6.0), and 2.9 more to install unless the game's data is deleted first. The first run, with
`keep_intermediates` false, saw the device's free space fall by 7.35 GB at the lowest point.

Where it could shrink: signing in place instead of into a second file would take 2.9 GiB off the
peak (apksigner cannot; a signer of our own could, since only the signing block and the tail of
the archive change). Full generic sharing takes 0.7 GiB off the kept intermediates.

## Not done, not verified

- **Inside the app** the same ten stages run from the patcher's stage list; what that needed and
  what it measured is in [phone-patcher-app.md](phone-patcher-app.md). The figures on this page
  are from runs as the adb shell user.
- **x86_64 only.** The arm64 target was not built here (its flags are the driver's first and
  best-tested set, but with this toolchain on a device only single files were compiled for it).
  The tools themselves were x86_64 builds; their arm64 twins were not run.
- **A PC made the inputs that a phone cannot make**: the prebuilt mod, `own.dex`, `shell.apk`, the
  notices, `libk2c_rtc.so`. The game copy and Unity's parts were pushed from the PC; fetching them
  on the device is the app's work.
- **Run-time checks are short**: the play part (start by touch, five nights, save, restart). No
  soak, no co-op, no late-game scenes. The oversized file compiled without optimisation is in
  both variants that passed.
- **The signing key's password** goes to the key maker in its environment (`K2C_KS_PASS`, the
  variable apksigner reads it from), never on a command line: `org.k2c.phone.KeyGenEnv new <store>`
  (`apps/android-patcher/keygen/`), a second entry point of the same key maker.
- **Times on a phone** are unknown. On these cores the compile is 1,395 processor-seconds
  (756 with full sharing); a phone's cores are several times slower and get hot.
- The Vulkan shader programs differ from the PC's in their SPIR-V bytes (another glslang version,
  see phone-patcher-python.md); the build is otherwise the PC's, stage by stage.

## Reproduce

```
python -m unittest tests.unit.test_phonebuild tests.unit.test_nativebuild
# on the device, under the bundled Python (docs/patchers/phone-patcher-python.md):
sh <python>/run -m k2c.phonebuild plan   --config config.json
sh <python>/run -m k2c.phonebuild stage patch --config config.json     # ... one stage after the other
sh <python>/run -m k2c.phonebuild status --config config.json
```

