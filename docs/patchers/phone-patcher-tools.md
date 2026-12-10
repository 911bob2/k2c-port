# Build tools on Android: what runs, and what it costs

A spike for the phone patcher (2026-12-07). Question: do the tools of the per-user build run on
Android itself? Answer: yes for every tool tried. Unity's linker and its C#-to-C++ converter, a C++
compiler and a linker all ran on an Android 16 emulator and produced the same output as the PC.

Everything here ran as the adb shell user in `/data/local/tmp/k2c/`, not inside an app. Running the
same tools from an app's own storage is the next step and is not covered (see "What blocks shipping").

## The test device

Emulator AVD `test_patcher` as the low-end profile: x86_64, Android 16 (API 36), 4 cores,
4 GB RAM (`MemTotal` 3.83 GiB, zram swap 2.87 GiB), 4 KB pages. The emulator's cores are the PC's
(a 12-core desktop CPU) at full speed, so the times say nothing about a phone's processor. The memory
figures are the ones that carry over.

Peak memory is `VmHWM` (peak resident memory) of the largest process, sampled every 0.3 s by
`k2c/phonetools.py measure`; wall time is taken on the PC around the adb call.

## Results

| Step | Where it ran | Time | Peak memory |
|---|---|---:|---:|
| .NET 8 hello-world | emulator | | |
| UnityLinker, 358 staged assemblies in, 156 out | emulator | 33.8 s (PC: 19 s) | 904 MiB |
| il2cpp `--convert-to-cpp`, 4 jobs | emulator | 158.3 s | 2,578 MiB |
| il2cpp `--convert-to-cpp`, 1 job, fixed assembly order | emulator | 177.1 s | 2,608 MiB |
| clang, 14 ordinary generated files, arm64 target, bee's flags | emulator | 0.7 to 10.7 s each, 70 s in all | 137 to 564 MiB |
| clang, the same 14 files, x86_64 target | emulator | 1.1 to 8.1 s each, 56 s in all | 136 to 470 MiB |
| clang, `Il2CppInvokerTable.cpp` (36.7 MiB), bee's flags (`-g -Os`) | emulator | stopped after 165 s | out of memory: 2.5 GiB resident, 1.7 GiB swapped, all swap used |
| clang, the same file with `-g0` | emulator | 94 s | 2,145 MiB |
| clang, the same file with `-g0 -O1` | emulator | 69 s | 2,312 MiB |
| ld.lld, full `libil2cpp.so` from the PC's 1,083 objects (2.2 GiB) | emulator | 37.8 s | 2,350 MiB |
| ld.lld, one thread | emulator | 54.7 s | 2,317 MiB |
| ld.lld, one thread, `--strip-all` | emulator | 13.5 s | 1,607 MiB |
| llvm-objcopy `--strip-all-gnu` of the 1.2 GB library | emulator | 1.3 s | 708 MiB |

What the numbers say:

- **The converter needs about 2.6 GiB whatever the job count.** It fits a 4 GB device with nothing
  else in the way. It is one program, so it cannot be split.
- **Ordinary files need 0.15 to 0.6 GiB per compiler** with Unity's flags, and half of that
  without debug information (`-g0`: 277 MiB instead of 484, 266 instead of 564; also a quarter to a
  half faster). The build strips debug information at the end anyway.
- **One file does not fit a 4 GB device with Unity's flags:** `Il2CppInvokerTable.cpp`. With `-g0`
  it compiles in 2.1 GiB. It must be compiled alone, and without `-g`.
- **The link fits.** Most of lld's resident memory is the mapped input files, which the kernel can
  drop. Stripping at link time (`--strip-all`) avoids writing 1.2 GB and is the cheapest variant.
- The 14 sampled files are 28.5 MiB of the 1,055 MiB of generated C++: 2.5 s per MiB with one
  compiler on these cores. Extrapolated (not measured), all 785 files are about 43 minutes of
  one-compiler time on desktop-speed cores, in line with the 2,528 compiler-seconds bee reports on
  the PC. The libil2cpp runtime sources (113 more objects) were not compiled on the emulator.

## Same output as the PC

- UnityLinker: 156 of 157 files identical to the PC's `linked` folder (the other is its JSON report).
- Converter with `--directory`: 943 of 955 files identical. The other 12 are metadata tables and
  `global-metadata.dat` with the same sizes and a different order, because the tool takes the
  assemblies in the order the file system lists them.
- Converter with each assembly named by `--assembly`, sorted without regard to case (the order
  Windows lists them): **954 of 955 files identical, `global-metadata.dat` identical.** The one
  other file is a JSON list of warnings. So a phone can produce byte-for-byte the C++ the PC produces.
- Objects: an arm64 object made on the emulator has the same defined symbols as the PC's for the
  same source (1,300 of 1,300, 1,892 of 1,892, 1,401 of 1,401) and is 1 to 2 % smaller. They are
  not byte-identical: the emulator used clang 21.1.8, the PC's NDK has clang 18.
- Link: the stripped library linked on the emulator from the PC's objects is 137,609,864 bytes;
  the PC's is 137,609,960. It was not loaded into the game (not tested).

## What was used

| Piece | Version | Source | Size | Licence |
|---|---|---|---:|---|
| .NET runtime for Android's libc | `Microsoft.NETCore.App.Runtime.linux-bionic-x64` 8.0.34 | nuget.org | 24.1 MB | MIT |
| .NET host (`apphost`) | `Microsoft.NETCore.App.Host.linux-bionic-x64` 8.0.34 | nuget.org | 0.9 MB | MIT |
| clang, lld, llvm, libllvm, libcompiler-rt | 21.1.8-3 | Termux main repository, x86_64 | 85.6 MiB | Apache-2.0 with LLVM exception (upstream) |
| openssl | 3.6.5 | Termux | 2.1 MiB | Apache-2.0 (upstream) |
| their dependencies: zlib, libc++, ndk-sysroot, libffi, libxml2, ncurses, zstd, libandroid-glob, libiconv, liblzma, ca-certificates | as of 2026-12-07 | Termux | 4.6 MiB | zlib, Apache-2.0/MIT, MIT, MIT, X11, BSD, BSD, LGPL-2.1 (libiconv), 0BSD, MPL-2.0 (upstream) |
| NDK sysroot, compiler-rt builtins, libunwind for arm64 and x86_64 | NDK 27.2.12479018 | the PC's Android SDK | 92 MB pushed | AOSP licences |
| Unity's tools, libil2cpp sources, link description | 6000.3.8f1 | the PC's Unity install | 70 MB pushed | Unity's; not redistributable, test only |

The Termux index carries no licence field; the licences above are the upstream projects' and were
not read from the packages. Termux packages total 92.3 MiB to download and 506 MiB unpacked. The
part a compile and link needs is about 210 MB (`libLLVM.so` 134 MB, `libclang-cpp.so` 62 MB,
`lld` 6 MB, small drivers and libc++).

The tools' `runtimeconfig.json` names .NET 8.0.4; 8.0.34 was used as a self-contained runtime, so
no roll-forward rule applied. **The 8.0 bionic pack is the Mono runtime** (`libcoreclr.so` is 3.7 MB
and there is no `libclrjit.so`), so `DOTNET_gcServer=0` changes nothing and was not measured. A
CoreCLR bionic pack exists from .NET 10 and was not tried.

## Reproduce

```
python -m k2c.phonetools dotnet-layout --deploy <editor>/Data/il2cpp/build/deploy \
    --runtime-pack <unpacked runtime nupkg> --host-pack <unpacked host nupkg> --out <layout>
python -m k2c.phonetools termux-bundle --arch x86_64 --out tools/phone/termux-x86_64 openssl clang lld
python -m k2c.phonetools rsp work/build/il2cpp-work/unitylinker.rsp <out> --map <host prefix>=<device prefix>
python -m k2c.phonetools measure --serial <serial> --label <name> "<shell line>"
python -m k2c.phonetools compile-sample --serial <serial> --target aarch64-linux-android25 <file.cpp>...
```

1. Push the layout to `<root>/unity/il2cpp/build/deploy`, the rest of the editor's `il2cpp` folder
   beside it, the staged assemblies, and unpack the Termux tar to `<root>/tc`.
2. UnityLinker: the PC's response file with its paths mapped. il2cpp: the PC's response file
   without `--compile-cpp`, `--outputpath`, `--tool-chain-path`, `--baselib-directory`, and with one
   `--assembly=` line per linked assembly in case-insensitive order instead of `--directory`.
3. Compile with `<root>/tc/bin/clang++ --sysroot=<root>/ndk/sysroot -target aarch64-linux-android25`
   and bee's flags (`GENERATED_CXX_FLAGS` in `k2c/phonetools.py`).
4. Link with `ld.lld` and the arguments the NDK driver prints for bee's link response file
   (`clang++ @<rsp> -###`), paths mapped.

On Windows' Git Bash set `MSYS_NO_PATHCONV=1`, or device paths in arguments are rewritten.

## Problems met and how they were solved

- **The host must not be started from its own folder** unless a `.deps.json` is there. With the
  Windows `.deps.json` files removed, `hostfxr` only treats the folder as a self-contained app when
  the current directory holds no `<tool>.runtimeconfig.json`.
- **Android's own libssl is not OpenSSL.** UnityLinker hashes with SHA-1 through .NET's OpenSSL
  shim, which aborts with "Cannot get required symbol a2d_ASN1_OBJECT from libssl". A real
  OpenSSL 3 on `LD_LIBRARY_PATH` fixes it.
- `HOME` and `TMPDIR` must point at writable folders.
- The tools see Linux (`IsLinux` is true, `IsAndroid` false) and needed no patch. Convert-only
  never starts Unity's build driver (`bee_backend`), which is a desktop program.
- Termux binaries look for their libraries under Termux's own prefix: `LD_LIBRARY_PATH` and an
  explicit `--sysroot` are needed outside it. An x86_64 Android host cross-compiles to arm64
  without anything extra.
- Android's `sh` has 32-bit arithmetic: time in the caller, not in the script.

## What blocks shipping each tool inside an app

- **Starting programs.** An app that targets API 29 or later cannot start a program from its
  writable storage. The known ways are to ship each executable as `lib<name>.so` in the APK's
  native library folder, or to load the tool into the app's own process. Neither was tested here:
  the shell user may start programs in `/data/local/tmp`.
- **.NET host.** `apphost` expects the managed assemblies beside itself, and an APK's native
  library folder only holds `lib*.so`. A small host of our own (through `libhostfxr.so`, with the
  assembly folder given explicitly) is needed. The runtime layout is 36 MB with Unity's tools in it.
- **Compiler.** Termux's builds work but carry Termux's paths. For a release we need the aarch64
  packages (same versions exist; not tested, the emulator is x86_64) or our own build, and the
  licence texts shipped with them. About 210 MB.
- **OpenSSL** has to come along for the .NET tools (5 MB), or the tools' hashing has to be routed
  elsewhere.
- **Unity's files** are the user's to fetch from Unity; they are not ours to ship.
- **Memory on 4 GB devices.** Compile without `-g`, one compiler at a time for the largest file,
  and strip at link time. The converter's 2.6 GiB has no knob found so far.

# Stage 2: patching, the Java side and signing on Android

Same day, same emulator and profile, same place (`/data/local/tmp/k2c/`, as the adb shell user,
not inside an app). Question: do the build steps that are neither C++ nor Python run on Android,
and do they give what the PC gives? Answer: yes for all three.

## Results

| Step | Where it ran | Time | Peak memory | Against the PC |
|---|---|---:|---:|---|
| Patch step (`k2c-phonepatch patch`): values written into the prebuilt mod, 4 plans, 183 changes, 67 game assemblies | emulator | 13.1 s (PC: 2.7 s) | 362 MiB | all 68 files byte-identical |
| d8, Unity's `classes.jar` and the PC's compiled classes, with `--lib android.jar` | emulator | 9.2 s | 262 MiB | `classes.dex` byte-identical |
| the same without `--lib` | emulator | 4.5 s | 188 MiB | same classes, methods and fields; other bytes |
| Eclipse compiler, Unity's activity and our 17 sources | emulator | 1.7 s | 136 MiB | |
| Eclipse compiler, Unity's activity alone | emulator | 1.0 s | 124 MiB | |
| d8 over everything the Eclipse compiler made | emulator | 4.2 s | 254 MiB | differs only in members a compiler invents (accessors, switch tables, captured variables) |
| d8 merging Unity's jar, Unity's activity (compiled on the device) and our classes as a dex file made on the PC | emulator | 4.2 s | 212 MiB | **279 classes, 1,358 methods, 754 fields: the same lists**; 261,924 bytes against 261,920 |
| KeyGen: RSA 2048 key, self-signed certificate, PKCS#12 file | emulator | 7.0 s | 134 MiB | |
| apksigner sign, 8 KB APK, schemes v2 and v3 | emulator | 3.1 s | 127 MiB | the PC's `apksigner verify`: v2 true, v3 true; installed with `pm install` (`apkSigningVersion=3`), removed again |
| apksigner sign, 512 MB APK | emulator | 73.0 s | 400 MiB | verified on the emulator (5.5 s, 172 MiB) |
| the same with `--v4-signing-enabled false` | emulator | 17.4 s | 381 MiB | |

The Java tools ran with `dalvikvm -Xmx768m -cp <tool>.jar <main class>`; nothing needed
`app_process` or a library path. The patch tool needed no OpenSSL.

## The mod on a phone

A phone has no C# compiler, so the mod cannot be compiled per user as on the PC.

1. **The mod is compiled once on a PC, per game version, and shipped in the patcher.** It is our
   code. What it holds of the game is names: assembly references by name and version
   (`Assembly-CSharp 0.0.0.0`, `Rewired_Core 1.0.0.0`, ...; no key tokens) and member references.
2. **It must be built with `DebugType=none` and `DebugSymbols=false`**
   (`PREBUILT_MOD_PROPERTIES`; `k2c.mod.build_mod` takes them as `extra_properties`). Built the
   normal way the assembly carries the full path of its debug file on the build machine, user name
   included, and two builds from different folders differ in 262 bytes (that path, the module id,
   the timestamp). Built with the two properties, two folders give the same bytes, with no path in
   them, and the listing of the program is the same as the normal build's.
3. **The per-user values are written on the device** by `port/phone-patch/K2C.PhonePatch`
   (`k2c-phonepatch`, Mono.Cecil 0.11.6): `K2C.OwnedDlc` (from the user's Steam licences),
   `K2C.RelayUrl`, `K2C.GameVersion`. They are the same three assembly attributes the compiler
   writes on a PC, checked the way `k2c/mod.py` checks them. A mod compiled with the values and a
   prebuilt mod with the values written in have the same listing (`k2c-phonepatch dump`, 74,070
   lines: every type, member, instruction and attribute).
4. **The plans are applied by the PC patcher's own source**: the tool compiles `port/patch-tool/Plan.cs`
   and `port/patch-tool/PlanApplier.cs` by link, with its own entry point. `port/patch-tool/` is not edited, and a
   change to the plan code reaches both tools.
5. **`k2c-phonepatch patch` is the whole step of `k2c/mod.py`**: it picks the game's own
   assemblies (not the engine's, not the class library), applies `port/mod/plan.json` and
   `port/mod/plan.d/*.json`, and fills the output with every game assembly and the mod.

Checked: the seven assemblies the plans change are byte-identical whether the PC patcher made them
against a compiled-in mod, the phone tool made them on the PC, or the phone tool made them on the
emulator. Not checked: UnityLinker and il2cpp fed with the mod as Cecil writes it (417,280 bytes;
the compiler's own file is 418,304), and a build without `K2C.Mod.pdb`, which the PC copies along.

## The Java side on a phone

`classes.dex` has three sources: Unity's `classes.jar`, Unity's `UnityPlayerActivity.java`
(source, compiled per build) and our `port/android-shell/java` (17 files; `PortActivity` extends Unity's
activity). Unity's two files cannot be shipped; ours can.

- **Ship: our classes as one dex file** (98,760 bytes), compiled on the PC against Unity's jar
  and activity and holding only names of them (`python -m k2c.phonetools own-dex`).
- **Ship: the manifest and resources** (`shell.apk`, 10 KB: `AndroidManifest.xml`,
  `resources.arsc`, two XML files). `k2c/androidshell.py` puts in the package name, the label,
  the game version, the port's version and the SDK levels, nothing from the user. So aapt2 is not
  needed on the phone. (Read from the code; one file per game version.)
- **On the phone:** the Eclipse compiler compiles Unity's one source file (1 s), then d8 merges
  Unity's jar, that class and our dex into a single `classes.dex` (4 s), as the packer expects.
- **`android.jar`** is needed on the phone by the Eclipse compiler, and by d8 only for a
  byte-identical result. The SDK's file (27.8 MB) is not shipped. The bundle carries a jar of
  API signatures instead: the 451 classes that Unity's `classes.jar`, Unity's activity and the
  port's own classes refer to, with their supertypes, 0.6 MB, checked to give the same
  `classes.dex` ([phone-patcher-bundle.md](phone-patcher-bundle.md)).

Eclipse compiler 3.26 fails on Android (`javax.lang.model.SourceVersion` is missing); release
4.6.1 runs. It writes class files into a folder, which d8 takes as single files.

## Signing on a phone

- **Key:** `port/phone-patch/keygen` (`org.k2c.phone.KeyGen`, plain `java.*`): the same kind of key
  `k2c/apk.py` makes with keytool (alias `k2c`, RSA 2048, `CN=k2c local build`, 30 years,
  PKCS#12). Android has no public class that builds a certificate, so its bytes are written out
  by hand; the PC's keytool reads the result. The patcher app has its own copy of this idea
  (`apps/android-patcher/app/src/main/java/org/k2c/patcher/SigningKey.java`).
- **Signature:** the SDK's `apksigner.jar` converted to dex, with the PC's options.
- **A 2.9 GB APK** (extrapolated from 512 MB, not run): about 100 s on these cores with the v4
  side file off, about 0.4 GiB of memory whatever the size, and a second full copy of the APK on
  storage while it signs. With the v4 file on (apksigner's default) it is four times slower and
  leaves a `.idsig` file of 0.8 % of the APK; `k2c/package.py` deletes that file on the PC.

## What was used (stage 2)

| Piece | Version | Source | Size | Licence |
|---|---|---|---:|---|
| Mono.Cecil | 0.11.6 | nuget.org, through `dotnet publish` | 0.5 MB | MIT |
| .NET runtime for the patch tool | `linux-bionic-x64` 8.0.34, fetched by `dotnet publish -r linux-bionic-x64 --self-contained` | nuget.org | 30 MB on the device | MIT |
| d8 (R8) | build-tools 36.0.0, `lib/d8.jar` | the PC's Android SDK | 18.0 MB jar, 6.8 MB as dex | BSD 3-clause (upstream) |
| apksigner with apksig | build-tools 36.0.0, `lib/apksigner.jar` | the PC's Android SDK | 1.1 MB jar, 0.4 MB as dex | Apache-2.0 (upstream) |
| Eclipse compiler | `org.eclipse.jdt.core.compiler:ecj` 4.6.1 | Maven Central | 2.4 MB jar, 1.1 MB as dex | EPL-1.0 (the jar's `about.html`) |
| `android.jar` | platform android-36 | the PC's Android SDK | 27.8 MB | Android SDK licence; pushed for the test only |

## Reproduce (stage 2)

```
python -m k2c.phonetools phonepatch --arch x64 --out <folder>          # push as <root>/phonepatch (no debug information: no PDB path)
python -m k2c.phonetools java-tools --build-tools <sdk>/build-tools/36.0.0 --out <folder> --work <scratch>
python -m k2c.phonetools own-dex --android-jar <sdk>/platforms/android-36/android.jar \
    --build-tools <sdk>/build-tools/36.0.0 --unity-classes <classes.jar> \
    --unity-activity <UnityPlayerActivity.java> --work <scratch> --out own.dex
```

The mod to ship: `k2c.mod.build_mod(ref_dir, engine_dir, [], out, PREBUILT_MOD_PROPERTIES)`.
On the device, the lines `patch_line`, `ecj_line`, `d8_line` and `sign_line` of
`k2c/phonetools.py` build; `KeyGenEnv new <store.p12>` makes the key, with the password in
`K2C_KS_PASS` or on its standard input (`KeyGen new <store.p12> <password>` is the older entry
point, kept for the PC; the build does not use it). Members of two dex
files are compared with `dex_members` (the SDK's `dexdump`).

## What the patcher must fetch from Unity

Paths inside the editor's `Data` folder (6000.3.8f1); `<abi>` is `arm64-v8a` on a phone.

| Path | Size | Step |
|---|---:|---|
| `il2cpp/build/deploy/` (managed tools; the Windows runtime files in it are not used) | 85.8 MiB | UnityLinker, convert |
| `il2cpp/libil2cpp/` | 6.2 MiB | compile (runtime sources and headers) |
| `il2cpp/external/` | 14.3 MiB | compile (baselib headers, zlib, the collector) |
| `MonoBleedingEdge/lib/mono/unityaot-linux/` | 20.8 MiB | UnityLinker, convert (class library) |
| `PlaybackEngines/AndroidPlayer/Variations/il2cpp/Managed/` | 11.6 MiB | patch step (to tell engine from game), UnityLinker, convert |
| `PlaybackEngines/AndroidPlayer/Tools/AndroidNativeLink.xml` | 2 KB | UnityLinker |
| `PlaybackEngines/AndroidPlayer/Variations/il2cpp/Release/StaticLibs/<abi>/baselib.a` | 0.9 MiB | link |
| `PlaybackEngines/AndroidPlayer/Variations/il2cpp/Release/Libs/<abi>/libunity.so`, `libmain.so` | 26.8 MiB | packing |
| `PlaybackEngines/AndroidPlayer/Variations/il2cpp/Release/Classes/classes.jar` | 0.2 MiB | dex |
| `PlaybackEngines/AndroidPlayer/Source/com/unity3d/player/UnityPlayerActivity.java` | 6 KB | Java compile |
| `PlaybackEngines/AndroidPlayer/Data/Resources/unity default resources` | 3.6 MiB | data conversion |

About 170 MiB in all. The first four come with the editor download, the rest with Android Build
Support. `libunityruntime.a` (104 MiB, beside `baselib.a`) is not used.
