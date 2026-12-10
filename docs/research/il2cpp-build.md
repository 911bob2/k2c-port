# IL2CPP build of the macOS Mono assemblies for Android arm64

Status: research spec, December 2026. Nothing in this document has been run end to end.
Markers used below:

- **[V]** verified on this machine: the file exists, `--help` or a probe run accepted the option, or a binary was inspected.
- **[D]** read from Unity's own build-program code (read for reference only). It shows what the editor does but has not been run by us.
- **[U]** unverified: inference, memory, or something that needs a device or a full build.

`<UnityRoot>` means a normal Unity 6000.3.8f1 install with Android Build Support. The pipeline takes it as a parameter. `<Android>` is
`<UnityRoot>\Editor\Data\PlaybackEngines\AndroidPlayer`. `<MacManaged>` is the `Contents/Resources/Data/Managed`
folder of the user's own macOS depot copy (Steam depot 701162).

## 1. Tool locations (all [V])

| What | Path under `<UnityRoot>` | Notes |
|---|---|---|
| il2cpp | `Editor\Data\il2cpp\build\deploy\il2cpp.exe` (+ `il2cpp.dll`, `Unity.IL2CPP.dll`) | Self-contained .NET 8 apphost, coreclr in `deploy`. Not NativeAOT. Runs natively on Windows x64. |
| UnityLinker | `Editor\Data\il2cpp\build\deploy\UnityLinker.exe` (+ `UnityLinker.dll`) | .NET apphost; `--version` prints `Unity CIL Linker Version 1.0.0.0`. |
| Bee backend | `Editor\Data\il2cpp\build\deploy\bee_backend\win-x64\bee_backend.exe` | Native. il2cpp's `--compile-cpp` drives it. |
| Android toolchain logic | `Editor\Data\il2cpp\build\deploy\Bee.Toolchain.Android.dll`, `Unity.IL2CPP.Bee.BuildLogic.Android.dll` | Supply the NDK handling (section 3.3). |
| libil2cpp sources | `Editor\Data\il2cpp\libil2cpp`, `Editor\Data\il2cpp\external\` (baselib, bdwgc, zlib, xxHash, ...), `Editor\Data\il2cpp\libmono` | Compiled into `libil2cpp.so` by `--compile-cpp`. |
| Linker descriptors | `Editor\Data\il2cpp\LinkerDescriptors\`, `Editor\Data\il2cpp\il2cpp_default_extra_types.txt` | Loaded automatically. |
| AOT class libraries | `Editor\Data\MonoBleedingEdge\lib\mono\unityaot-linux\` (214 dlls) | The BCL profile Android IL2CPP uses. |
| Android engine assemblies | `<Android>\Variations\il2cpp\Managed\` (77 `UnityEngine*.dll`) | Must replace the macOS copies. |
| Android player libs | `<Android>\Variations\il2cpp\Release\Libs\arm64-v8a\libunity.so` (28,078,376 B), `libmain.so` (6,696 B) | Prebuilt. `Development` and `Release_ThinLTO` variants also exist. |
| baselib for IL2CPP | `<Android>\Variations\il2cpp\Release\StaticLibs\arm64-v8a\baselib.a` | Passed with `--baselib-directory`. |
| Java side | `<Android>\Variations\il2cpp\Release\Classes\classes.jar`, `<Android>\Source\com\unity3d\player\UnityPlayerActivity.java` | Packaging is covered in data-conversion.md. |
| Native link descriptor | `<Android>\Tools\AndroidNativeLink.xml` | The editor always adds it to the linker. |
| Engine module list | `<Android>\modules.asset` | Only needed for engine stripping, which we do not do. |

**Not part of the Unity install [V]:** there is no NDK, SDK or OpenJDK under `<Android>`. They come from the
Hub in a normal setup. We have to fetch them ourselves (section 3.3).

The editor itself is not needed. Everything below runs from the command line.

## 2. Assembly selection

`<MacManaged>` has 176 assemblies. ScriptingAssemblies.json in the mac data lists 146 of them
(80 engine with type 2, 66 user with type 16). Classification [V] (from assembly metadata):

| Group | Count | Action |
|---|---|---|
| UnityEngine modules that also exist in `<Android>\Variations\il2cpp\Managed` | 77 | **Use the Android copies.** The macOS copies are built for StandaloneOSX and have different icalls and `#if` code. |
| Standalone-only engine modules: `UnityEngine.ClusterInputModule`, `UnityEngine.ClusterRendererModule`, `UnityEngine.VirtualTexturingModule` | 3 | Drop. Only the macOS `UnityEngine.dll` facade refers to them, and the Android facade does not. |
| Package assemblies shipped with the game: `UnityEngine.UI`, `UnityEngine.SpatialTracking`, `UnityEngine.XR.LegacyInputHelpers` | 3 | Keep the game's copies. They are compiled from package source and are platform neutral. |
| BCL assemblies with a `unityaot-linux` counterpart | 28 | Use the `unityaot-linux` copies. |
| `Mono.Posix`, `Mono.WebBrowser` (jit profile only) | 2 | Drop. Only `System.Windows.Forms` refers to them, and only `System.ServiceProcess` refers to that. Drop all of those unless the linker shows the game reaching them. |
| Game and third-party | 63 | Keep, subject to the table below. |

Game and third-party assemblies with platform concerns [V for references and P/Invokes, U for runtime behaviour]:

| Assembly | Concern | Plan |
|---|---|---|
| `Assembly-CSharp`, `Assembly-CSharp-firstpass` | Main code. Contains `Application.platform` checks (49 sites, 18 for `RuntimePlatform.Android`). | Keep. |
| `Haglet-Assembly-CSharp-02` | Not referenced by any assembly; loaded by name at run time (section 5.1). | Keep, root it explicitly. |
| `com.rlabrecque.steamworks.net` | P/Invokes `steam_api`, `sdkencryptedappticket`. | Keep for type resolution. No native lib exists on Android, so calls throw `DllNotFoundException`. Game code must not reach them (Steam init is gated by `SteamManager`). [U] |
| `GalaxyCSharp` | P/Invokes `GalaxyCSharpGlue`. Referenced by `Assembly-CSharp`, `Unity.Collections`, `Unity.Networking.Transport`. | Keep (cannot drop a referenced assembly). Same throw-on-call behaviour. |
| `Rewired_Core`, `Rewired_OSX` | `Rewired_OSX` P/Invokes SDL2, IOKit and `Rewired_MacOS`. | Keep `Rewired_Core`. For `Rewired_OSX`, see section 5.5. |
| `XblPCSandbox` | P/Invokes `Advapi32`, `Kernel32`. | Keep if referenced. Never called on Android. [U] |
| `SonyPS4SavedGames` | P/Invokes `SavedGames`. | Same. |
| `Unity.Purchasing.AppleMacos` | P/Invokes `unitypurchasing`. | Same. |
| `Unity.Burst`, `Unity.Collections`, `Unity.Networking.Transport`, `Unity.2D.Animation*` | Burst function pointers and reverse P/Invoke markers. | Keep. Burst falls back to managed code (section 6). |
| `Newtonsoft.Json` 13.0.0.0, `PlayFab*`, `DOTween*`, `Unity.TextMeshPro`, `Unity.Services.*`, `Unity.RenderPipelines.*` | Reflection-heavy (section 5). | Keep, and add link.xml entries. |
| `System.IO.Hashing` 9.0, `System.Runtime.CompilerServices.Unsafe` 6.0 | NuGet assemblies built against netstandard. | Keep. They resolve against `netstandard.dll` from `unityaot-linux`. [U]: check that the linker resolves every type forward. |

An unresolved P/Invoke is not a build error in IL2CPP. It only throws at the first call. A missing
**managed** reference is a build error, so every referenced assembly must be present.

## 3. Command lines

### 3.1 UnityLinker

```
<UnityRoot>\Editor\Data\il2cpp\build\deploy\UnityLinker.exe
  --out=<work>\linked
  --include-directory=<work>\inputs            (prepared copy: game + package + Android engine + unityaot-linux BCL)
  --include-unity-root-assembly=<each game/package assembly path>
  --allowed-assembly=<each input assembly path>
  --include-link-xml=<Android>\Tools\AndroidNativeLink.xml
  --include-link-xml=<repo>\pipeline\link.xml
  --rule-set=Minimal
  --use-editor-options
  --dotnetprofile=unityaot-linux
  --dotnetruntime=il2cpp
  --platform=Android
  --architecture=ARM64
  --print-command-line
```

| Option | Why | Status |
|---|---|---|
| `--out` | Output folder for linked assemblies. | [V] accepted |
| `--include-directory` | Search path for references. The editor passes the staging folder. We pass one folder with the final selection so nothing from the macOS engine set can be picked up by accident. | [V] accepted |
| `--include-unity-root-assembly` | Marks an assembly as a root the way the editor does for user assemblies. Pass every game and package assembly, including `Haglet-Assembly-CSharp-02`, which nothing references. | [V] accepted, [D] editor usage |
| `--allowed-assembly` | Required with `--use-editor-options`. Without it the linker errors out. | [V] the error was observed |
| `--include-link-xml` | `AndroidNativeLink.xml` keeps the Java bridge types; our `link.xml` is in section 4. | [V] accepted, [D] editor always adds the Android one |
| `--rule-set=Minimal` | Same as "Strip Engine Code off, Managed Stripping Level Minimal". It maps to the linker's "ProcessForUltraConservative" mode and keeps user assemblies whole, which matters for a reflection-heavy game we cannot recompile. `Disabled` is rejected by this linker. | [V] accepted; `Disabled` rejected |
| `--use-editor-options` | Applies the editor's option set (the same as an editor build). | [V] |
| `--dotnetprofile=unityaot-linux` | The profile Android IL2CPP uses. The probe listed net45, net8.0, ref-net8.0, unityaot-linux, unityaot-macos, unityaot-win32, unitycoreclr-*, unityjit. | [V] |
| `--dotnetruntime=il2cpp` | Selects IL2CPP-specific rules. | [V] |
| `--platform=Android --architecture=ARM64` | Picks platform-specific descriptors. | [V] accepted |
| `--editor-data-file` | The editor passes a JSON file (types in scenes, serialized types, modules). Our first try omits it: with `Minimal` and no engine stripping, user assemblies are kept whole anyway. The linker did not complain about it being missing before it failed on the probe's missing input. | [V] it is optional in the probe, [U] whether the output is still complete |
| `--engine-modules-asset-file`, `--enable-engine-module-stripping`, `--engine-stripping-flag` | Not passed. We use the prebuilt `libunity.so` without engine stripping. | [D] |

Fallback if `Minimal` keeps too little: `--rule-set=Copy` (copies all inputs unchanged). This needs
a larger build, but it gives the fewest AOT surprises.

### 3.2 il2cpp

```
<UnityRoot>\Editor\Data\il2cpp\build\deploy\il2cpp.exe
  --convert-to-cpp --compile-cpp
  --directory=<work>\linked
  --generatedcppdir=<work>\il2cppOutput\cpp
  --data-folder=<work>\il2cppOutput\data
  --cachedirectory=<work>\il2cpp_cache
  --outputpath=<work>\out\arm64-v8a\libil2cpp.so
  --platform=Android --architecture=ARM64 --configuration=Release
  --dotnetprofile=unityaot-linux
  --emit-null-checks --enable-array-bounds-check
  --generics-option=EnableFullSharing
  --baselib-directory=<Android>\Variations\il2cpp\Release\StaticLibs\arm64-v8a
  --tool-chain-path=<NDK r27c root>
  --avoid-dynamic-library-copy
  --jobs=<cores>
  --print-command-line
```

| Option | Why | Status |
|---|---|---|
| `--convert-to-cpp --compile-cpp` | Convert and build in one run, as the editor's export path does. | [V] accepted |
| `--directory` (or one `--assembly=` per file) | The linked assemblies. | [V] accepted |
| `--generatedcppdir`, `--data-folder`, `--cachedirectory`, `--outputpath` | The same four paths the editor substitutes in its exported Gradle command line. | [V] accepted, [D] editor template |
| `--configuration=Release` | Matches the `Release` player libs. | [V] |
| `--emit-null-checks --enable-array-bounds-check` | The editor's defaults (null checks and bounds checks on, divide-by-zero checks off). Without them a managed `NullReferenceException` becomes a native crash, and game code relies on catching it. | [V] accepted, [D] defaults |
| `--generics-option=EnableFullSharing` | Lets `MakeGenericType` / `MakeGenericMethod` over value types work at run time without a pre-generated instantiation (Haglet and Serializer, section 5). Costs some speed. | [V] accepted (the value is enum-checked) |
| `--baselib-directory` | The editor's `BaseLibDir`. | [V] accepted, [D] |
| `--tool-chain-path` | The NDK root (section 3.3). | [V] accepted |
| `--avoid-dynamic-library-copy` | Keep the output where `--outputpath` says. | [V] accepted |
| `--incremental-g-c-time-slice` | **Not passed.** The editor sets it to 3 only when incremental GC is on. The game's boot.config has no GC entry, so it is off. | [D] |
| `--enable-debugger`, `--emit-source-mapping`, `--enable-arm-pac-bti`, `--write-barrier-validation` | Not passed in Release. | [V] accepted |
| `--libil2cpp-static` / `--static-lib-il2-cpp` | Not needed: we want `libil2cpp.so` as its own shared library, which libunity opens with `dlopen` and resolves through `dlsym`. | [V] accepted, [D] editor default |
| `--usymtool-path` | Optional: only for a usym symbol file. | [V] accepted |
| `--map-file-parser` | Not accepted in this version. | [V] rejected |

Many options are hidden from `--help`. Probe invocations with a bad option (`--bogus`) list only
the bad one as unknown. That is how the options above were checked.

### 3.3 NDK and host requirements

- `libunity.so` and `libmain.so` carry `.note.android.ident` with **API 25, NDK r27c (12479018)** and use
  16 KB-aligned PT_LOAD segments. [V]
- `AndroidNdkLocator` auto-detects only r16b, r19, r21d, r23b, r25b and r27c (27.2.x). With
  `--tool-chain-path`, `UseSpecific` takes any NDK and treats it with the r27c layout
  (`toolchains/llvm/prebuilt/windows-x86_64`, `lib/clang/<major>/include`). The default API level is 25. [D]
- **Recommendation: NDK r27c (27.2.12479018)**, installed with `sdkmanager "ndk;27.2.12479018"` or the
  official zip. It matches the player and is what the editor expects. NDK r28 would probably be accepted through
  `--tool-chain-path`, but that is untested and mismatches libunity. [U]
- The Unity template build files (Gradle) expect JDK 17. That is only needed for packaging, not for IL2CPP. [D]

### 3.4 Post-steps

1. Copy `<work>\il2cppOutput\data\Metadata\global-metadata.dat` to `assets/bin/Data/Managed/Metadata/`, and
   `data\Resources\*` to `assets/bin/Data/Managed/Resources/`. The editor's IL2CPP data folder for the player is
   `Managed`. [D]
2. Put `libil2cpp.so` with the stock `libunity.so` and `libmain.so` into `lib/arm64-v8a/`. [D]
3. Optional: split debug info the way the editor does. It runs `llvm-objcopy --only-keep-debug` (the .dbg file),
   `--strip-debug` (the .sym file) and then strip, and adds a `.note.unity` section from
   `<Android>\Variations\il2cpp\Common\StaticLibs\note_unity` and a gnu-debuglink. [D] Whether libunity reads
   `.note.unity` from libil2cpp is [U]; copy what the editor does so we don't have to find out.
4. No `Managed/*.dll` goes into the APK for an IL2CPP build.

## 4. Stripping and link.xml

With `Minimal`, user assemblies are not stripped, but the BCL and engine assemblies are. Reflection that reaches
into the BCL or engine needs to be preserved. Starting `link.xml` (types by name only):

| Assembly | Preserve | Reason |
|---|---|---|
| `Haglet-Assembly-CSharp-02` | `preserve="all"` | Loaded by name; section 5.1. |
| `Assembly-CSharp` | `preserve="all"` | Belt and braces with `Minimal`: Serializer, RPC header and router types, and save data resolve types from strings. |
| `Assembly-CSharp-firstpass` | `preserve="all"` | Same. |
| `Newtonsoft.Json` | `preserve="all"` | Contract resolution by reflection. |
| `PlayFab*` | `preserve="all"` | JSON-serialized request and result types. |
| `Rewired_Core` | `preserve="all"` | Obfuscated; uses reflection internally. |
| `DOTween*` | `preserve="all"` | Small and safe. |
| `System.Core` | `System.Linq.Expressions.*` | `Expression.Compile` runs through the interpreter on IL2CPP. |
| `mscorlib` | `System.Reflection.Emit.*` stubs kept | Calls must fail with a catchable exception, not a missing method. |
| `UnityEngine.CoreModule` etc. | Nothing extra at first | `AndroidNativeLink.xml` plus the editor's descriptors. |

Check after linking: compare type counts per assembly in `linked\` to the input. User assemblies should be unchanged.

## 5. AOT pitfalls

Types and methods below are named to describe behaviour. No code is reproduced.

### 5.1 Haglet dynamic support [V from decompiled behaviour]

- `Coatsink.Common.HagletDynamicSupport.Retain` loads `Haglet-Assembly-CSharp-02` by name. It looks up type
  `Coatsink.Common.HagletDynamicSupportAssembly` and binds its static methods `GetServerCount` and `GetServers`
  with `Delegate.CreateDelegate`.
- If that fails, the fallback per iterator type is first Reflection.Emit (`CreateCodeGenServer`, which always fails
  on IL2CPP) and then `CreateReflectionServer`. That uses `MakeGenericType` on an open generic `ReflectionServer`
  with five type arguments, some of them value types.
- Requirements: compile the Haglet assembly in, root it (`--include-unity-root-assembly`) and preserve it fully.
  Then the primary path works and the fallback is not needed. With `EnableFullSharing` the fallback also works.
- Test: a log line or breakpoint at `Retain` on the first run. [U]
- It also reads `Application.dataPath`, which on Android is the APK path. Check what it does with it. [U]

### 5.2 Coatsink Serializer [V behaviour, U impact]

`Coatsink.Common.Serializer` uses `MakeGenericType`, `Expression.Compile` (interpreted on IL2CPP, so slower but
works), `Activator.CreateInstance`, `Type.GetType` and `Assembly.GetTypes`. `Type.GetType(string)` is also used in
`CRPCHeader`, `CRPCRouter`, `IslandSaveData` and `PersistentMultiRouter`. These need:

- full preservation of the user assemblies (done with `Minimal` + link.xml);
- `EnableFullSharing`, or the instantiations generated ahead of time;
- assembly-qualified names that match. IL2CPP keeps assembly names, so saves that store type names keep working. [U]

`ReflectionX` uses Emit. It must be on a path that is not taken, or that catches `PlatformNotSupportedException`. [U]

### 5.3 Newtonsoft.Json 13

The stock 13.0 assembly is not the "AOT" fork. It works on IL2CPP when (a) it is fully preserved, (b) the
generic collections it creates through reflection have instantiations available. Full sharing solves (b) in most
cases. Known failure: dynamic code generation paths. Newtonsoft checks for dynamic code support and uses
reflection when it is absent. [U]

### 5.4 PlayFab, DOTween, TextMeshPro

- PlayFab: JSON plus HTTP through `UnityWebRequest`. Preserved; network calls may fail without a title login,
  which the game must already tolerate (offline play). [U]
- DOTween: generic tweeners over value types; the shipping DOTween is IL2CPP safe. [U]
- TextMeshPro: engine-side only; the issue is its shaders (data-conversion.md).

### 5.5 Rewired

- `Rewired_Core` is the obfuscated DLL edition. `Assembly-CSharp` has `Rewired.Utils.ExternalTools`, whose
  `GetPlatformInitializer()` calls `Rewired.Utils.Platforms.OSX.Main.GetPlatformInitializer()` in
  `Rewired_OSX`. [V]
- On Android that initializer would P/Invoke macOS libraries. Proposal: patch `ExternalTools.GetPlatformInitializer`
  (with Mono.Cecil, at build time) to return null. Rewired_Core then runs without a native platform layer and reads
  input through Unity's input manager. The game's InputManager has 766 axes, 464 of them `Joy*Axis*`, which is
  Rewired's Unity-input fallback layout. [V for the data, U for the runtime behaviour]
- Rewired_Core has `platformVars_android` and `fallback_Android` strings and `InternalsVisibleTo("Rewired_Android")`.
  We do not have `Rewired_Android`. It ships with Rewired's Unity package. [V]
- The reference project patches Rewired's platform detection to Android. In our obfuscated build no method named
  `DetectPlatform` was found, so that patch does not carry over as is. [V]
- After that patch, `Rewired_OSX` is unreachable. It can stay in the build (a dead assembly costs only size).

### 5.6 Other

- `MonoPInvokeCallback` is used in `GameCenterSignatureGenerator` and `SteamManager`. IL2CPP generates reverse
  wrappers. Fine.
- `streamingAssetsPath` is used in `Misc` and `PS4SaveManager`. On Android it is inside the APK (`jar:` URL), so
  `File` APIs fail there. Check what the game reads. [U]
- RuntimeInitializeOnLoads.json lists 30 entries, including `SteamManager.InitOnPlayMode`, `Managers.DisableAnalytics`
  and `ProgramDirector.Run`. All of them must survive linking (they do with `Minimal`) and must cope with no Steam. [U]

## 6. Burst

- The macOS `lib_burst_generated.bundle` is a Mach-O. It cannot be used. Building a new arm64 Burst library
  requires the Burst compiler package (not part of the Unity install) and is out of scope. [V]
- Without the generated library, Burst-compiled jobs and function pointers fall back to managed code compiled by
  IL2CPP. `Unity.Networking.Transport` and `Unity.Collections` rely on `MonoPInvokeCallback`-style reverse
  wrappers for their function pointers, and those are present. [V markers, U behaviour]
- Cost: slower transport and collection paths. Correctness should not change. [U]
- Do not ship a stale `lib_burst_generated.so`. Without one, the Burst runtime uses the managed fallback.

## 7. Expected outputs, sizes, time

| Output | Expected | Basis |
|---|---|---|
| `libil2cpp.so` (stripped) | 75-90 MB | The Windows build's `GameAssembly.dll` (x64) is 73.8 MB; arm64 Release is usually a bit larger. [U] |
| `global-metadata.dat` | 21-25 MB | The Windows build's metadata is 20.7 MB with the Xbox-only scripts; `Minimal` keeps more BCL. [U] |
| Generated C++ | several GB | [U] |
| UnityLinker time | 5-20 min | The reference project measured 15 min for a game of similar size on 6000.0. [U] |
| il2cpp conversion | 5-10 min | Same source: 6 min. [U] |
| C++ compile | 20-40 min on 8 cores | Same source: 763 Bee commands in 22 min. [U] |

## 8. Validation (cheap, no device)

Checks 1 and 2 were run against the Steam Windows build's metadata and the stock libunity [V]. Checks 3 and 4 were run
against the stock `libunity.so` and `libmain.so` [V]. On our own build output, all of them are still to run.

1. `global-metadata.dat`: the first 4 bytes are `0xFAB11BAF` (little endian), then version **39**. Unity 6000.3's
   `libil2cpp/vm/GlobalMetadata.cpp` asserts exactly this, and the Windows Steam build matches.
2. `libil2cpp.so` exports: libunity looks up **157** `il2cpp_*` functions through `dlsym` (list extracted from the
   libunity strings). All 157 are in `libil2cpp/il2cpp-api-functions.h` (241 entries). The built library's dynsym
   must contain all 157.
3. ELF: machine AArch64, `DT_NEEDED` only system libraries (liblog, libm, libdl, libc, plus libz if used),
   `.note.android.ident` API 25, PT_LOAD alignment `0x4000`.
4. No `DT_NEEDED` on `libunity.so` and no undefined symbols outside bionic.
5. Metadata string table contains `Haglet-Assembly-CSharp-02` and `HagletDynamicSupportAssembly`.
6. A device-free smoke test is not possible: libil2cpp needs libunity's icalls. The first real test is on the
   emulator (an arm64 image) or a device.

## 9. Unknowns and cheapest experiments

| Unknown | Experiment | Cost |
|---|---|---|
| Does UnityLinker give complete output without `--editor-data-file`? | Run the linker once and compare type counts; if engine types used only from scenes are gone, generate the JSON (schema known: serializedTypes, typesInScenes, allNativeTypes, forceInclude/ExcludeModules). | 15 min |
| Does the whole conversion succeed with NDK r27c? | Full build (needs the NDK). | 1 h |
| `--libil2cpp-static` vs. shared output | Check that `--outputpath=...\libil2cpp.so` gives a shared object with the 157 exports. | part of the full build |
| Rewired with a null platform initializer | Patch, build, run on the emulator with a gamepad mapped. | 1 day incl. build |
| Haglet primary path | Log on the first run. | with the first device run |
| Steam/Galaxy calls reached at start | Run on the emulator and watch for `DllNotFoundException`. | with the first device run |
