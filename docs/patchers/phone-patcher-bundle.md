# The patcher's tool bundle: the build tools inside the app

The earlier spikes ran every build tool on Android as the adb shell user
([phone-patcher-tools.md](phone-patcher-tools.md), [phone-patcher-python.md](phone-patcher-python.md)).
The shell user may start programs from `/data/local/tmp`; an app may not start anything from its
own storage. This page is about the same tools inside the patcher app's sandbox, started by the
app's own service: how they are packed (`k2c/patcherbundle.py`), what the app does with them
(`Tools.java`), what had to change against the adb-shell recipes, and what was measured
(2026-12-07, emulator `test_patcher` as the low-end profile: x86_64, Android 16 / API 36, target SDK 36,
4 cores, 4 GB RAM with 2.9 GiB zram).

**Result: every tool runs inside the app.** The .NET runtime with our patch tool and with
Unity's linker and converter, clang and lld, Python with our extension modules, glslang, the Java
tools through Android's own `dalvikvm`, and a library linked on the device and loaded into the
app. The outputs are the ones the adb-shell runs gave, byte for byte where that was compared.

## The rule the layout follows

An app that targets API 29 or later cannot start a program from its writable storage. It can
start programs from its installed native library directory, and only files named `lib*.so` are
unpacked there (with `android:extractNativeLibs="true"`). Shared libraries, managed assemblies,
Python modules, headers and a sysroot may live in the app's private storage and be loaded from
there. So a bundle has two halves:

| Half | Where it is in the APK | Where it is on the device |
|---|---|---|
| the programs | `lib/<abi>/libk2c*.so` | the native library directory (read-only, moves with every update of the app) |
| everything else, as one archive | `assets/tools-<abi>.k2cb.xz` (stored), with `assets/tools-<abi>.id` | unpacked once to `files/tools/` |

```
python -m k2c.patcherbundle build --abi x86_64       # work/patcher-app/bundle/x86_64/{lib/, tools-x86_64.k2cb.xz, bundle.json, NOTICES.txt}
python -m k2c.patcherbundle build --abi arm64-v8a    # the same recipe with the arm64 packages
python -m k2c patcherapp --tools --abi x86_64        # the APK with programs and archive
python -m k2c patcherapp --tools --no-archive --sideload emulator-5554   # test build: archive pushed, not in the APK
```

`patcherbundle build` takes two things it does not make. `python -m k2c release` makes both in its
own work folder; by hand, make them first:

```
python -m k2c.phonetools phonepatch --arch x64 --out work/patcher-app/phonepatch-x64   # the patch tool (arm64: --arch arm64, phonepatch-arm64)
python -m k2c.devicepy build --abi x86_64                                               # the phone Python, then its folder:
python -m k2c.devicepy bundle --abi x86_64                                              # tools/phone/python/bundle/x86_64
```

Without the patch tool, `build` reports `"missing": ["phonepatch"]`. The Python folder is shared
by every worktree and is not remade by itself: make it again whenever the package list in
`k2c/devicepy.py` changes. A folder from before Pillow was added let the Android build pass, but the
browser build failed in its `web-data` stage (`PIL.Image.frombytes: Pillow is not part of the phone
build`, 2026-12-12).

### Programs (`lib/<abi>/`)

| File | What it is | From |
|---|---|---|
| `libk2crun.so` | the launcher every tool is started through (dies with the app, prints `@pid`); looks a bare name such as `dalvikvm` up on `PATH` | ours, `apps/android-patcher/native/k2crun.c` |
| `libk2cdotnet.so` | starts a .NET program: `libk2cdotnet.so <app.dll> [arguments]`, or through a link called `<name>` with `<name>.dll` beside it | ours, `native/k2cdotnet.c` |
| `libk2cclang.so` | clang 21.1.8 (`clang-21`; 0.1 MB, the compiler itself is in `libclang-cpp.so` and `libLLVM.so`) | Termux |
| `libk2clld.so` | lld | Termux |
| `libk2cobjcopy.so` | llvm-objcopy, also llvm-strip | Termux |
| `libk2cpython.so` | the `python3` program around python.org's `libpython3.14.so` | `k2c/devicepy.py` |
| `libk2cglslang.so` | glslang | Termux |
| `libk2cnode.so` | node 24 (LTS), for Emscripten's JavaScript steps of the browser build (46.2 MB) | Termux `nodejs-lts` |
| `libk2cwasmopt.so` | binaryen's `wasm-opt` 134, the browser build's `optimize` stage (0.6 MB; the code is in `libbinaryen.so`, fetched in step 3) | Termux `binaryen` |
| `libk2cstandin.so` | the stand-in tool of the test pipeline | ours |

Android's own `dalvikvm` runs the Java tools; nothing of ours is needed for that.

### Unpacked to `files/tools/`

| Folder | Contents | Size |
|---|---|---:|
| `tc/lib/` | `libLLVM.so`, `libclang-cpp.so`, `libc++_shared.so`, zlib, zstd, libxml2, libffi, libiconv, glslang's two libraries, OpenSSL 3 (`libssl.so.3`, `libcrypto.so.3` and the names `libssl.so`, `libcrypto.so`), `clang/21/include` (clang's own headers), `clang/21/lib/linux` (the NDK's builtins and libunwind, where clang looks by itself) | 220 MiB |
| `tc/bin/` | links made by the app: `clang`, `clang++`, `ld.lld`, `llvm-objcopy`, `llvm-strip` | |
| `ndk/sysroot`, `ndk/rt/<arch>` | the NDK's headers, start files and stub libraries for API 24, 25 and 28, both architectures; builtins and libunwind again where `k2c/phonebuild.py` looks | 51 MiB |
| `dotnet/runtime`, `dotnet/host` | Microsoft's `linux-bionic` runtime pack and host pack in the shape of the unpacked NuGet packages (what `phonetools.dotnet_layout` merges with Unity's tool folder) | 28 MiB |
| `dotnet/phonepatch/` | our patch tool with Mono.Cecil; the runtime's 170 files are links into `dotnet/runtime`, so the folder is a self-contained .NET folder without a second copy; `k2c-phonepatch` is a link to the .NET starter, made by the app | 0.6 MiB |
| `python/` | `lib/` (libpython, its OpenSSL and SQLite, the standard library), `site/` (UnityPy, lz4, texture2ddecoder and the rest), `app/k2c/` (the build's Python, `phonebuild` and `unityfetch` included, with `data/` and in it the list of Unity's expected files; taken from the repository when the bundle is made), `fake/` (a stand-in `k2c.phonebuild` for tests) | 34 MiB |
| `java/` | `d8.jar`, `ecj.jar`, `apksigner.jar`, `keygen.jar`, as dex; `android.jar`, the API signature jar (below) | 8.5 MiB |
| `parts/` | what `k2c/phonebuild.py` calls the parts, made on a PC (below): `mod/K2C.Mod.dll` (prebuilt, no debug data), `mod/plan.json`, `mod/plan.d/`, `java/own.dex`, `shell.apk`, `apk/assets/licenses/` (the notices that go into the game's APK), `lib/<abi>/libk2c_rtc.so` for both ABIs | 5.4 MiB |
| `sample/calibrate.cpp` | what the `calibrate` stage compiles to measure the device ([phone-patcher-app.md](phone-patcher-app.md)) | |
| `parts/web/` | the browser target's parts: `mod/` (the browser mod and its plans), `lib/` (our five JavaScript libraries), `page/` (the game page) | 0.8 MiB |
| `native/fileheap.c` | the file-backed allocator's source; the browser build compiles it on the device with clang and Emscripten's `dlmalloc.c` (phone-patcher-web.md) | 7 KB |
| `webtools.json` | the two programs the `webtools` stage links and checks; its package list is empty, because their libraries are in `tc/lib` | 1 KB |
| `bin/` | links: `python3`, `glslangValidator`, `dotnet` | |
| `tools.json`, `NOTICES.txt` | links to make and the recipe of every tool; the licences | |

Unity's files and the game's are in neither half, and the SDK's `android.jar` is not either.

### The browser build's libraries

`node` and `wasm-opt` need four libraries more than the toolchain brings (`tc/lib` already has
libc++, OpenSSL and zlib, and Termux's node starts with them). They are in the APK, in `tc/lib`,
taken from the same Termux package index as the two programs, so the programs and their libraries
are always tested together. For a browser build (or "Both"), step 3 runs the built-in `webtools`
stage (`python -m k2c.webtools ensure`, `Pipeline.runWebTools`): it links
`files/webtools/bin/node` and `wasm-opt` to the two programs and starts each once with `--version`.
Nothing is downloaded on the phone for them.

| Package (x86_64) | Version | Download | Licence |
|---|---|---:|---|
| `binaryen` (only `libbinaryen.so`) | 134 | 4,504,924 bytes | Apache-2.0 |
| `c-ares` | 1.34.9 | 210,984 bytes | MIT |
| `libicu` | 79.1 | 10,409,436 bytes | Unicode-3.0 (ICU) |
| `libsqlite` | 3.54.1-2 | 722,508 bytes | public domain (SQLite blessing) |
| **total** | | **15,847,852 bytes** (54 MiB unpacked) | |

Measured in the app on the emulator: 9.5 s; node v24.23.0 and wasm-opt 134 started.

### The parts made on a PC

```
python -m k2c.patcherbundle parts        # work/patcher-app/parts/, read by the next `build`
```

A phone cannot make these, so the bundle's maker does, from a game copy and a Unity install on
the PC: the mod (compiled from a copy of the sources without debug data, 561 KB), the port's own
classes as `own.dex`, the four Java tools as dex, `shell.apk` (the game's manifest and resources),
the two notice files of the game's APK, `libk2c_rtc.so` for both ABIs, and `android.jar` as
described next. `parts.json` records sizes and counts. Nothing of the game's or Unity's is in
them: the mod and the dex are compiled *against* those files and hold only the port's code.

### `android.jar`: a jar of API signatures, not the SDK's file

The Java stage compiles Unity's one source file with the Eclipse compiler and merges the dex
with d8; both want to see the platform's API. The SDK's `android.jar` is 27.8 MB, Google's file
under the SDK's terms, and the earlier plan was to fetch it at run time. **Chosen instead: the
bundle ships a 0.6 MB jar with only the classes the Java stage needs** (411 of them).

- *How it is made* (`patcherbundle.android_stub_jar`): the constant pools of Unity's
  `classes.jar`, of Unity's activity as compiled on the PC and of the port's own classes are read
  for every class name; those found in the SDK's jar are taken with their superclasses,
  interfaces and enclosing classes, plus a short list a Java compiler always asks for. The two
  tools then run against the result, and classes they report missing are added (one extra round
  was needed).
- *Check:* the Java stage's `classes.dex` made with the small jar is byte-identical to the one
  made with the SDK's jar; `make_parts` refuses to finish otherwise.
- *Why this route:* the classes in `android.jar` are declarations only (every method body is one
  `throw`), the same public API that AOSP publishes under Apache-2.0, so a subset by name and
  signature is small and carries no Google implementation. It removes a 28 MB download from
  Google at run time, the consent step that would go with it, and a second fetch that can fail.
  A hand-written stub was the alternative; taking the class files as they are keeps generics and
  annotations exact, which is what makes the result identical.
- *Guard:* `collect()` refuses an `android.jar` over 4 MiB, so the SDK's file cannot slip into a
  bundle. A game or Unity update that touches new API classes shows up as a failed check on the
  PC, not on a phone.

### The patch inside the archive, and patch bundles

Of everything in the archive, two groups change when the patch changes and the compilers do not:
the build's Python (`python/app/k2c/`) and the `parts/` folder (the prebuilt mod, `own.dex`,
`shell.apk`, the patch plans, the notices, `libk2c_rtc.so`). `patcherbundle.patch_files()` names
them, and both makers use it: `collect()` puts them into the tool archive, so a patcher works
offline with the patch that was current when it was built, and `k2c/patchbundle.py` packs the same
files alone as a patch bundle (`patch.json`, `parts/`, `k2c/`; 3.0 MB for 0.1.x), signs it and
writes `release.json`. A bundle the app has checked lies in `files/patch/current/`; a build then
takes `parts` from there and puts that folder first on `PYTHONPATH`, ahead of the archive's copy
(`PatchOverlay.java`, `Pipeline.java`, `PhoneBuildConfig.java`). The stand-in build module is not
affected. See [patcher-versions.md](patcher-versions.md) and
[phone-patcher-app.md](phone-patcher-app.md).

### Sizes

| | x86_64 | arm64-v8a |
|---|---:|---:|
| programs | 6.7 MB, and 46.8 MB for node and wasm-opt (2026-12-08) | 6.3 MB (node and wasm-opt not built for arm64 here) |
| archive, xz | 85.7 MB; 86.6 MB with the browser target's parts, `webtools.json` and Pillow (2026-12-08) | 78.4 MB (before the parts were added) |
| unpacked | 372 MB in 4,060 files; 376.4 MB in 4,198 files with them | 356 MB (before the parts were added) |
| the APK with one ABI and the browser target's programs (debug build, 2026-12-08) | 130.5 MB | not built |
| the APK with one ABI (the app alone, built with Gradle: 18.8 MB, most of it Steam's libraries and Compose) | 112.4 MB | not built alone |
| the APK with both ABIs (before the screens were rebuilt; not built again since) | 187.9 MB | |
| unpacking on first start (emulator) | 19 to 23 s from xz, 12 s from gzip | not run |

The archive format is ours and small (`K2CB1`: a list of folders, files and links, read by
`Tools.java` in 60 lines); xz comes from the `xz` jar the Steam library already brings. Files are
unpacked read-only: from target API 37 Android refuses to load a writable library.

The arm64 bundle is the same recipe with Termux's aarch64 packages, Microsoft's arm64 runtime pack
and the arm64 Python build. It was built, not run: the emulator is x86_64.

## What differs from the adb-shell recipes

| Under adb shell | Inside the app | Why |
|---|---|---|
| programs lie anywhere under `/data/local/tmp` | programs are `lib/<abi>/libk2c*.so`; `files/tools/tc/bin/clang++` and the others are **links** to them | exec from app storage is refused; exec through a link to the native library directory is allowed (checked on API 36) |
| `clang++ ...` | `clang++ -no-canonical-prefixes ...`, started by the link's path | clang names its mode after the program's name and looks for its headers and for `ld.lld` beside itself. Through the link, with this option, "itself" is `files/tools/tc/bin`; without it, it is the native library directory, where the program is called `libk2cclang.so` and nothing else is |
| .NET tools started by Microsoft's `apphost`, copied beside the assemblies | `libk2cdotnet.so <folder>/<tool>.dll` | `apphost` must lie beside the assemblies, and that folder is storage. Our starter loads `libhostfxr.so` from the assembly's folder and hands over as `apphost` does |
| `LD_LIBRARY_PATH=<tc>/lib` gave .NET a real OpenSSL | the same, and the folder must hold the **unversioned** names `libssl.so` and `libcrypto.so` | .NET's Android build asks for `libssl.so`. Termux's prefix has that name as a link; a bundle with only `libssl.so.3` falls through to Android's own `libssl.so`, and UnityLinker aborts ("Cannot get required symbol a2d_ASN1_OBJECT from libssl") |
| `dalvikvm` by name | `dalvikvm` by name, looked up on `PATH` by the launcher (`execvp`) | it is in `/apex/com.android.art/bin`, not in `/system/bin`. An app may start it. `ANDROID_DATA` must name a writable folder with `dalvik-cache` in it |
| peak memory from a shell loop over `/proc` | the app reads `/proc/<pid>/status` of its own children | an app sees its own processes in `/proc`; that is enough for a tool's process tree |
| `HOME`, `TMPDIR` under `/data/local/tmp` | a work folder in `files/` | |
| the game's and Unity's files pushed to `/data/local/tmp` | pushed there, then copied into the app's storage with `run-as` (test build), or to the app's external files folder | the app cannot read `/data/local/tmp` |

Nothing else changed. In particular: loading libraries from app storage (`dlopen`, which is how
Python's extension modules, the .NET runtime and clang's libraries arrive) works on API 36 with
target SDK 36, a clang started from the native library directory may start `ld.lld` there itself,
and Python may start glslang and other children.

SELinux denials seen in `logcat` during all runs: one kind, harmless
(`denied { search } ... name="tests" ... shell_test_data_file`, a folder on the default `PATH`
that an app may not look into) and a property the test image's `dalvikvm` may not read.

## Environment of each tool

Written by the bundle into `tools.json` (`recipes`), read by `Tools.java`; `${tools}` is
`files/tools`, `${libs}` the native library directory, `${work}` a scratch folder.

| Tool | Starts as | Environment |
|---|---|---|
| `dotnet` | `${libs}/libk2cdotnet.so <app.dll> ...` | `LD_LIBRARY_PATH=${tools}/tc/lib` (OpenSSL), `DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1`, `DOTNET_CLI_TELEMETRY_OPTOUT=1` |
| `phonepatch` | `${libs}/libk2cdotnet.so ${tools}/dotnet/phonepatch/k2c-phonepatch.dll ...` | `DOTNET_SYSTEM_GLOBALIZATION_INVARIANT=1` |
| `clang++`, `clang` | `${tools}/tc/bin/clang++ -no-canonical-prefixes --sysroot=${tools}/ndk/sysroot ...` | `LD_LIBRARY_PATH=${tools}/tc/lib` |
| `ld.lld`, `llvm-objcopy` | `${tools}/tc/bin/<name> ...` | `LD_LIBRARY_PATH=${tools}/tc/lib` |
| `python` | `${libs}/libk2cpython.so ...` | `PYTHONHOME=${tools}/python`, `PYTHONPATH=${tools}/python/site:${tools}/python/app`, `PYTHONPYCACHEPREFIX=${work}/pyc`, `LD_LIBRARY_PATH=${tools}/python/lib:${tools}/tc/lib` (so its children find theirs), `K2C_GLSLANG`, `K2C_TOOLS`, `K2C_LIBS`, `PYTHONUNBUFFERED=1` |
| `glslangValidator` | `${tools}/bin/glslangValidator ...` | `LD_LIBRARY_PATH=${tools}/tc/lib` |
| `ecj`, `d8`, `apksigner`, `keygen` | `dalvikvm -Xmx768m -cp ${tools}/java/<tool>.jar <main class> ...` | `ANDROID_DATA=${work}/art` (with `dalvik-cache/` in it); **no** `LD_LIBRARY_PATH` of ours |
| all | | `HOME=${work}`, `TMPDIR=${work}/tmp` |

A .NET tool without a `.deps.json` (Unity's) must not be started with the current directory set
to its own folder (see phone-patcher-tools.md); the patch tool has one.

For the link of the game's library: `-fuse-ld=lld -nostdlib++ -l:libc++_static.a -l:libc++abi.a`
(Termux's clang answers `-static-libstdc++` with a shared library).

## Proofs inside the app

Started by the app's service (`DebugTool.java`, test build), each tool a child of the app's
process through `libk2crun.so`, as the pipeline starts them. Times are on desktop-speed cores;
the memory figures are the ones that carry over.

| Step | Result | Time | Peak memory | Against the adb-shell run |
|---|---|---:|---:|---|
| .NET starts (the patch tool's usage line) | works | 1.2 s | 22 MiB | |
| patch step on the real game assemblies (67 and the mod, 4 plans, 183 changes) | works | 15.6 s | 372 MiB | all 68 files identical (digest over their hashes) |
| UnityLinker, 358 staged assemblies | works | 23.3 s | 891 MiB | 157 files |
| il2cpp convert, the linked assemblies in fixed order | works | 124.9 s | 2,712 MiB | the 954 C and C++ files and `global-metadata.dat` identical |
| clang, `Assembly-CSharp__13.cpp`, arm64 target, Unity's flags with `-g0` | works | 2.3 s | 171 MiB | |
| the same, x86_64 target | works | 2.0 s | 170 MiB | |
| clang, `Unity.Mathematics__5.cpp`, arm64 | works | 2.4 s | 197 MiB | |
| clang driver linking a small C++ library with lld (x86_64, and arm64 as a cross link) | works; the driver starts `ld.lld` itself | 0.8 s | 137 MiB | |
| llvm-objcopy `--strip-all` | works | | | |
| `System.load` of that library from `files/`, marked read-only first | works; its `JNI_OnLoad` logged "linked on the device, sum 42" | | | |
| glslang, one vertex program to SPIR-V | works | 0.1 s | | |
| Python: `k2c.zipwriter`, `nativebuild`, `androiddata`, `shaders`, `package` imported; UnityPy, lz4, texture2ddecoder loaded | works | 0.6 s | 33 MiB | |
| Python zip writer, a 140 MB file three ways (stored and 16 KB aligned, stored, deflated) | works, alignment check passes | 6.2 s | 31 MiB | |
| the real `k2c.phonebuild` patch stage, with the configuration the app writes | works; a second call does nothing | 13.2 s | 394 MiB (Python and the tool) | the same 68 files |
| Python shader translation, OpenGL ES 3 (52 shaders of the files pushed) | works | 4.4 s | 291 MiB | |
| the same with Vulkan: Python starts glslang, 8 at a time | works, 9 processes | 37.9 s | 298 MiB (626 MiB all together) | |
| Eclipse compiler, Unity's activity | works | 1.8 s | 117 MiB | |
| d8: Unity's jar, that class, our prebuilt dex | works | 4.7 s | 215 MiB | |
| key generation | works | 0.5 s | 119 MiB | |
| apksigner sign (v2 and v3) and verify, small APK | works, "Verified using v2 scheme: true, v3: true" | 0.5 s | 115 MiB | |

The first try of UnityLinker failed with the OpenSSL message above; with the two unversioned
names in `tc/lib` it passed. Everything else passed as first written.

## Child processes

Android 12 and later stop "phantom" processes: children an app starts that Android does not
manage itself, when there are more than 32 of them on the whole device or when the app is cached.
The build never runs many: the Python driver and at most `jobs` compilers (1 on a low-end device,
4 mid-range, 8 high-end), so 2 to 9, plus one linker or one Java tool at a time; the Vulkan shader
step runs 8 glslang at once.

Test: the app's service in the foreground (`specialUse`, with a wake lock), Python as its child
starting 9 children (2 that keep a core busy, 7 that hold 40 MB each), for 15 minutes with the
screen off (`input keyevent 223`; "Asleep" at the start, checked).

**Result: nothing was stopped.** All 9 children ran their 900 s and ended with exit code 0; the
most processes at once were 10 (Python and the 9), 338 MiB together. Android did list them as
phantom processes (`ActivityManager: Process PhantomProcessRecord {... libk2cstandin.so/u0a217}
died` appears once for each, when it ended by itself) and left them alone. In the same 15 minutes
the app also ran UnityLinker and the converter (2.7 GiB) twice beside them, without a loss.
`device_config get activity_manager max_phantom_processes` is unset on this image (the default
is 32). Not tested: a device where other apps already hold many child processes, and a vendor's
own battery manager.

## What the build's Python needs to run in the app

`k2c/phonebuild.py` and `k2c/nativebuild.py` were written against the adb-shell layouts. The app
writes their configuration (`PhoneBuildConfig.java`; the real module accepted it on the device:
`Config.load` of `files/run/phonebuild.json`), and the bundle's folders have the shapes they
read (`tools.clang` = `files/tools/tc`, `tools.dotnet` with `runtime/` and `host/`, `parts`).

- **The patch stage runs unchanged.** `python -m k2c.phonebuild stage patch` was run inside the
  app on the real game assemblies: 13 s, 394 MiB, the 68 files identical to the adb-shell run; a
  second call answered "already done". It works because the bundle has a link
  `dotnet/phonepatch/k2c-phonepatch` to our .NET starter, which under a program's name starts
  `<name>.dll` beside the link, as `apphost` would.
- **UnityLinker and il2cpp are started through links.** With `tools.dotnet_host` in the
  configuration (the app names `libk2cdotnet.so`), `prepare_dotnet` writes no starter program
  into the work folder: `<layout>/UnityLinker` and `<layout>/il2cpp` are links to the app's .NET
  starter, which under a program's name starts `<name>.dll` beside the link. The links are
  looked at again on every run, because the native library directory moves when the app is
  updated.
- **The link has `-no-canonical-prefixes`** like the compile calls: without it a driver started
  through a link answers "invalid linker name in argument '-fuse-ld=lld'".
- **`tools.java` holds `android.jar`**: the API signature jar above.
- **Java under Android's runtime** gets `ANDROID_DATA=<work>/art` with a `dalvik-cache` folder
  in it, made by the build.
- **The signing key** is the app's own (`SigningKey`, made before the `sign` stage); its password
  reaches apksigner in `K2C_KS_PASS`. The bundle's key maker has the same rule
  (`KeyGenEnv new <store>`, password in the environment or on standard input).

## The debug tool (test build only)

```
adb shell am start-foreground-service -n org.k2c.patcher/.PatchService \
    -a org.k2c.patcher.action.DEBUG_TOOL --es spec NAME
```

reads `<external files>/debug/NAME.json` (`{"steps": [{"id", "tool" or "argv", "args", "env", "cwd",
"timeout_s"} | {"id", "load": path} | {"id", "unpack": true}]}`) and writes `NAME.result.json` and one
`NAME.<id>.out` per step: exit code, time, the peak resident memory of the largest process and of
the whole tree, the most processes at once. The test build's manifest lets adb start the service
(`patcherapp.manifest_for`); the release build's service is closed and ignores the action. Needs
no screen.

## Tests

```
python -m unittest tests.unit.test_patcherbundle     # archive, library lookup, recipes, the API signature jar, the stand-in build module, the engine's side (34 tests)
K2C_PATCHER_APP=1 K2C_PATCHER_TOOLS=1 K2C_DEVICE=emulator-5554 \
    python -m unittest tests.integration.test_patcher_app.ToolsInsideTheApp -v
```

The device class builds the APK with the tools inside, installs it, clears the app's data and
then, without the screen: every tool starts; a small C++ library is compiled, linked (also as a
cross link), stripped and loaded into the app; an APK is signed and verified; the stage list
`pipeline-phonebuild-test.json` runs the stand-in build module with a kill in the middle of the
compile stage, and the real module reads the configuration the app wrote. 4 tests, 76 s. It needs
no game file and nothing of Unity's; the proofs on the real game files in the table above were
run by hand. The whole build on the real game inside the app
is `RealBuildInTheApp` in the same file (`K2C_PATCHER_REAL=1`; it needs the game copy in the app's
storage and does not clear the app's data); its figures are in
[phone-patcher-app.md](phone-patcher-app.md).

## Licences

`NOTICES.txt` in the archive and `assets/NOTICES-tools-<abi>.txt` in the APK list every component
with its licence identifier and source. They do **not** carry the full licence texts yet; a
release needs them (LLVM's, Python's, OpenSSL's, .NET's, the EPL of the Eclipse compiler, the
LGPL of libiconv with the source offer that comes with it).

| Component | Licence |
|---|---|
| .NET runtime and host 8.0.34 (`linux-bionic`) | MIT |
| clang, lld, LLVM, libc++ 21.1.8 (Termux builds) | Apache-2.0 WITH LLVM-exception |
| zlib, zstd, libxml2, libffi, liblzma, libiconv, OpenSSL 3 (Termux builds) | Zlib, BSD-3-Clause, MIT, MIT, 0BSD, LGPL-2.1, Apache-2.0 |
| NDK 27.2 sysroot, builtins, libunwind | BSD-3-Clause and others (AOSP), Apache-2.0 WITH LLVM-exception |
| CPython 3.14.5 for Android with OpenSSL and SQLite | PSF-2.0, Apache-2.0, public domain |
| UnityPy, lz4, texture2ddecoder, tpk_ar, attrs, fsspec | MIT, BSD-3-Clause, MIT, MIT, MIT, BSD-3-Clause |
| glslang 16.7.0 (Termux build) | BSD-3-Clause, BSD-2-Clause, MIT, Apache-2.0 |
| d8 (R8), apksigner with apksig | BSD-3-Clause, Apache-2.0 |
| Eclipse compiler 4.6.1 | EPL-1.0 |
| Mono.Cecil 0.11.6 | MIT |
| API signature jar (`android.jar`: 411 classes of the platform's public API, declarations only) | Apache-2.0 (Android Open Source Project) |
| ours: launcher, .NET starter, patch tool, key maker, build scripts, prebuilt mod and dex, `libk2c_rtc.so` | AGPL-3.0-or-later (the direct-connection library with the licences of what it links in; its notices go into the game's APK) |

The Termux packages' licences are the upstream projects'; they were not read from the packages.
Whether the NDK's sysroot may be passed on as part of an app was not checked against the NDK's
own terms (Termux ships it as a package).

## Not done or unverified

- **arm64 was never run.** The arm64 bundle is built by the same recipe; whether Termux's aarch64
  clang, Microsoft's arm64 runtime and the arm64 Python start on a phone is untested.
- **The API signature jar's licence line** says Apache-2.0 because the declarations are AOSP's
  public API; the class files themselves were taken from the SDK's `android.jar` (android-36).
  Building the same subset from AOSP's published stubs instead would remove that last question.
- **Full licence texts** are not in the notices.
- The 2.6 GiB of the converter were measured with nothing else running in the app; on a 4 GB
  device it swaps (1.4 GiB of zram free after the run).
- Only API 36 was tried. Whether exec through a link and `dlopen` from storage hold on Android 13
  to 15 is expected (the rules are older) but not tested. For target API 37 the unpacked files are
  read-only already.
