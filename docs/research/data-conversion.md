# Converting the desktop player data for the Android player

Status: research spec, December 2026. No converter exists yet, and none of the changes below have been tried on a device.
Markers:

- **[V]** verified by reading the files with read-only scripts.
- **[D]** taken from Unity's own build-program code. It shows what the editor does but has not been run by us.
- **[R]** taken from the reference project portmaster-unity (MIT), docs and code. It has not been reproduced here.
- **[U]** unverified.

`<UnityRoot>` is a Unity 6000.3.8f1 install with Android Build Support. `<Android>` is
`<UnityRoot>\Editor\Data\PlaybackEngines\AndroidPlayer`. The game data always comes from the user's own copy and is
never put in the repo.

## 1. Inventory of the two data sets [V]

Both data sets are SerializedFile **format 22**, written by Unity **6000.3.8f1**, **without type trees**. The
converter must bring its own type layouts (UnityPy's bundled type tree database covers 6000.3, with one bug noted in section 4.6).

| | Windows (Steam, installed) | macOS (depot 701162) |
|---|---|---|
| Data folder | `KingdomTwoCrowns_Data` | `KingdomTwoCrowns.app/Contents/Resources/Data` |
| Target platform in headers | 19 (StandaloneWindows64) | 2 (StandaloneOSX) |
| Scripting backend | IL2CPP (`GameAssembly.dll` 73.8 MB, metadata v39 20.7 MB) | **Mono** (`Managed/`, 176 dlls, ~45 MB) |
| Size, data only | 2,800,543,308 B in 55 files | 2,795,593,290 B in 210 files (incl. Managed) |
| `BuildSettings.m_GraphicsAPIs` | `[2]` D3D11 | `[16]` Metal |
| `GraphicsSettings.m_ShaderDefinesPerShaderCompiler` | one entry, shader platform 4 | one entry, shader platform 14 |
| Compiled shaders | 98 shaders, D3D11 (DXBC) only | 99 shaders, Metal (MSL source) only |
| `unity default resources` | 6000.3.6f1 | 6000.3.6f1 |
| `boot.config` | `gfx-threading-mode=6`, ... | `gfx-threading-mode=4`, `wait-for-native-debugger=0`, `hdr-display-enabled=0`, `build-guid=...` |
| MonoScripts in `globalgamemanagers.assets` | 3357 | 2927 |

The Windows data has extra Xbox/GDK MonoScripts (`XGamingRuntime` and related), and `level6` and `resources.assets` have about 8 extra
GameObjects and MonoBehaviours. Their scripts have no macOS assembly. `ScriptingAssemblies.json` differs too.
**The data must match the assemblies, and the only managed assemblies we have are the macOS ones. So the macOS data is the base.**

macOS data files (no Managed):

| File | Bytes | Notes |
|---|---|---|
| `globalgamemanagers` | 9,991,444 | PlayerSettings, BuildSettings, GraphicsSettings, InputManager (766 axes), ... |
| `globalgamemanagers.assets` | 419,376 | MonoScripts, render pipeline asset, 1 shader |
| `level0`-`level6` | 0.2-4.8 MB each | scenes |
| `resources.assets` | 70,472,144 | 27 shaders |
| `resources.assets.resS` | 681,870,272 | texture data |
| `resources.resource` | 1,438,389,280 | FSB5 audio |
| `sharedassets0.assets` / `.resS` / `.resource` | 60,080,592 / 417,070,560 / 28,483,401 | 21 shaders |
| `sharedassets1`-`6.assets` | 0.5-0.7 MB each | `sharedassets2` has 3 shaders plus small `.resS`/`.resource` |
| `Resources/unity default resources` | 1,711,252 | engine built-ins |
| `Resources/unity_builtin_extra` | 456,068 | 47 shaders |
| `StreamingAssets/` | 5 files, ~2.2 MB | console images and audio, plus `UnityServicesProjectConfiguration.json` |
| `app.info`, `boot.config`, `RuntimeInitializeOnLoads.json` (30 entries), `ScriptingAssemblies.json` (146 entries) | small | |

Assets (the same in both sets):

| Kind | Breakdown |
|---|---|
| Textures by format | RGBA32: 587 textures, 1,048,633,184 B. Alpha8: 37, 35.9 MB. RGB24: 18, 2.9 MB. **DXT5: 8, 32.7 MB. DXT1: 4, 43 KB. BC7: 1, 1 MB.** All 13 compressed ones are streamed from `.resS`. Inline texture data is RGBA32 (26) and Alpha8 (30) only. |
| Audio | All Vorbis in FSB5 `.resource` files. Streaming: 2243 clips, 1.28 GB. DecompressOnLoad: 1214, 173 MB. CompressedInMemory: 195, 23 MB. |
| Shaders | 99 (mac). Total compiled blob ~5.4-6.0 MB after LZ4. The largest are `TextMeshPro/Mobile/Distance Field`, `Custom/PowerSprite2`, `Hidden/Internal-UIRDefault` and several `Custom/*` game shaders. The render pipeline is the game's own SRP (`KingdomRenderPipelineAsset` in Assembly-CSharp). |

### Would the Linux depot 701163 help?

Possibly, a lot. **Whether it exists and what is in it is [U].** A Linux Mono build would give a matching
assemblies-plus-data pair with GLCore (GLSL text, the simplest conversion to GLES3) or Vulkan (SPIR-V) shaders.
Cheapest check: the user opens the depot list for app 701160 on SteamDB (no login), or runs
`app_info_print 701160` in their own logged-in steamcmd. If a Linux depot exists, download it with the user's
own account and redo the section 1 inventory on it before writing any shader code.

## 2. Recommended data source

1. **If a Linux Mono depot with GLCore or Vulkan shaders exists: use it**, with its own assemblies. The shader work becomes text-level.
2. **Otherwise: the macOS data with the macOS assemblies** (decision D4). Shaders are converted from Metal (MSL) to GLSL ES 3.00.
3. A hybrid is possible but riskier: macOS data with D3D11 programs from the Windows build, translated with Unity's
   HLSLcc (MIT), the path the reference project uses. It needs every Shader object to match between the two builds by name, pass and
   keyword variant, and 98 vs. 99 shaders already shows they do not match one to one. [U]

## 3. Ordered change list

The converter applies these in order. "In place" means fixed-size field edits with no object size change.
Objects are found by class ID and name, never by hard-coded offsets.

| # | File(s) | Change | Kind | Status |
|---|---|---|---|---|
| 1 | All serialized files: `globalgamemanagers`, `globalgamemanagers.assets`, `level*`, `sharedassets*.assets`, `resources.assets`, `Resources/unity_builtin_extra` | Target platform **2 → 13** (Android). Format 22 header: 48-byte header, then the null-terminated Unity version string, then the platform as u32 LE. libunity rejects files for another platform. | in place | layout [V], strictness [R] |
| 2 | `Resources/unity default resources` | Replace with `<Android>\Data\Resources\unity default resources` (platform 13, 6000.3.6f1, 99 objects, GLES3 and Vulkan programs). | file swap | [V] file, [U] that the game's references into it resolve (same version, so path IDs should match; see section 8) |
| 3 | `globalgamemanagers` → BuildSettings | `m_GraphicsAPIs` **[16] → [11]** (OpenGLES3). Same array length. | in place | [V] field, [R] value |
| 4 | `globalgamemanagers` → GraphicsSettings | `m_ShaderDefinesPerShaderCompiler`: shader platform **14 → 9** (GLES3x), and the define bitmask set to the GLES3 values. The mac value is `[80070168, 32]` and the Windows value is `[80070152, 64]`. The reference copies the GLCore or D3D11 bits. | in place | [V] field, **[U] the right bits** |
| 5 | Every Shader object (99, spread over 5 files) | Replace the compiled programs: the platform list `[14]` → `[9]`, new blob offsets and lengths, new LZ4 blob holding GLSL ES 3.00 programs. Keep the keyword masks, `stageCounts`, `m_ShaderIsBaked` and the 4 `m_PlayerSubPrograms` tiers. | object resize, so the file is rewritten | structure [V], translation [U] |
| 6 | Texture2D with format DXT1 (10), DXT5 (12), BC7 (25): 13 textures | Decode to RGBA32 (4): `m_TextureFormat`, `m_CompleteImageSize` and `m_StreamData.offset/size` change. The new pixels are appended to a new `.resS`. Adds ~100 MB. | in place plus append | [V] fields, decoder choice [U] |
| 7 | AudioClip | None. FSB5 Vorbis plays on Android. | none | [U] |
| 8 | PlayerSettings | **None.** Already: `androidBlitType=1`, `androidUseSwappy=False`, `androidStartInFullscreen=True`, `m_ActiveColorSpace=0` (Gamma), `defaultScreenOrientation=4`. The reference also sets `playerMinOpenGLESVersion`, but that field name does not appear in 6000.3's libunity. | none | [V] values, [U] that libunity is happy with desktop-built PlayerSettings |
| 9 | `boot.config` | Keep `wait-for-native-debugger=0` and `hdr-display-enabled=0`. Drop `build-guid`. For `gfx-threading-mode`, first try without the line (player default), then 4. | rewrite | [U] |
| 10 | `ScriptingAssemblies.json` | Remove the entries for assemblies left out of the IL2CPP build (ClusterInput, ClusterRenderer, VirtualTexturing, Mono.Posix, Mono.WebBrowser, System.Windows.Forms, System.ServiceProcess). | rewrite | [U] whether IL2CPP libunity reads it at all |
| 11 | `RuntimeInitializeOnLoads.json`, `app.info` | Unchanged. | copy | |
| 12 | `unity_app_guid` | New file holding a new random GUID, written to `assets/bin/Data/unity_app_guid`. libunity uses it to decide when to re-extract files. | new | [V] string in libunity, [D] generator |
| 13 | `StreamingAssets/` | Copy to `assets/` (the APK root of streaming assets). The console-only images and audio can be dropped. | copy | [D] |
| 14 | IL2CPP outputs | `Managed/Metadata/global-metadata.dat` and `Managed/Resources/*` from il2cpp-build.md. No `Managed/*.dll`. | copy | [D] |
| 15 | Large files | Split `.assets` and `level*` files of 1 MiB or more into 1 MiB `.split0..N` pieces, like the editor does. `.resS` and `.resource` are not split. | split | [D]; whether unsplit files also load is [U] |

## 4. Details per area

### 4.1 Shaders

- Blob format [V]: LZ4-compressed segments with 12-byte entries (offset, length, segment) per subprogram. Metal entries
  hold MSL text (`metal_stdlib`), D3D11 entries hold DXBC with Unity's binding info. Shader platform IDs: D3D 4,
  GLES3x 9, Metal 14, GLCore 15, Vulkan 18.
- Target: GLES3x (9), GLSL ES 3.00, with Unity's binding info rewritten for GL (uniform names, texture units, constant
  buffers as uniform blocks).
- Metal → GLSL: the reference project has an MSL parser that has been tested up to 6000.2 and skips `has_vrr_api` blocks [R].
  Unity's serializer version for 2023.1-6000.5 is the same one, so its blob writer should work for 6000.3 [R].
  Platform-decided macros stay as Metal had them (`UNITY_REVERSED_Z`, `UNITY_UV_STARTS_AT_TOP`), so the translator
  must handle the flipped clip-space Z and UV origin. The game's own full-screen SRP passes need the UV-origin fix
  the reference describes [R].
- **Test oracle [V]:** the editor's `Editor/Data/Resources/unity default resources` has 6 shaders with
  programs for platforms 4, 9, 14, 15 and 18, and `unity editor resources` has 95 shaders with all five. Both were compiled by the same
  Unity version. A translator run over their Metal programs can be compared to Unity's own GLES3 programs for the
  same variant: same uniforms, same bindings, and glslang must accept the output.
- `unity_builtin_extra` (47 shaders) is converted like the rest. The editor's copy has no compiled programs, so it
  cannot replace it [V].

### 4.2 Textures

- 98% of texture bytes are already RGBA32/Alpha8/RGB24 and need no change.
- The 13 BC-family textures: libunity has a software fallback ("format is not supported, decompressing texture") [V
  string]. Whether it covers BC7 on GLES3 is [U]. Decoding them to RGBA32 ahead of time removes the question for
  ~100 MB of extra data. Recommended.
- Optional later: ASTC for the 35 RGBA32 textures of 2048² or larger would save several hundred MB. This is pixel art, so
  any change in look needs a check. It is not part of the first build.

### 4.3 Audio

No change. The FSB5 Vorbis banks are read by FMOD inside libunity on every platform [U for Android, but
this is the standard Unity audio path].

### 4.4 .resS, .resource and data.unity3d

- `.resS` (textures) and `.resource` (audio) are read by offset. They must be **stored uncompressed** in the APK/OBB. [D] The
  Gradle `noCompress` list contains at least `.ress` and `.unity3d` (strings found in `Unity.Android.Gradle.dll`).
  The full list (`.resource`, `.obb`, `.bundle` ...) is not confirmed [U]. We write the zip ourselves and store
  every data file uncompressed, so the exact list doesn't matter.
- `data.unity3d` (everything packed into one bundle) is an optional editor mode. We do not use it: loose files are
  simpler and the base regex below expects them.

### 4.5 APK layout and size limits

```
AndroidManifest.xml                 (binary XML; UnityPlayerActivity, unityplayer.UnityActivity=true, GLES3 uses-feature)
classes.dex                         (classes.jar + compiled UnityPlayerActivity)
lib/arm64-v8a/libmain.so            (stock)
lib/arm64-v8a/libunity.so           (stock, 28 MB)
lib/arm64-v8a/libil2cpp.so          (ours)
assets/bin/Data/unity_app_guid
assets/bin/Data/boot.config, app.info, *.json
assets/bin/Data/globalgamemanagers(.assets), level*, sharedassets*.assets[.splitN], *.resS, *.resource
assets/bin/Data/Resources/unity default resources, unity_builtin_extra
assets/bin/Data/Managed/Metadata/global-metadata.dat, Managed/Resources/*
assets/UnityServicesProjectConfiguration.json  (StreamingAssets)
res/..., resources.arsc
```

- Total is ~2.6 GB, mostly `resources.resource` (1.44 GB), `resources.assets.resS` (0.68 GB) and `sharedassets0.assets.resS`
  (0.42 GB).
- A single APK over 2 GiB is risky (signed 32-bit offsets in some zip readers, including possibly libunity's own) [U].
  Zip32 cannot go past 4 GiB in any case. The reference shipped a single APK only under 2 GiB [R].
- **Recommended: APK + main OBB**, split with the editor's base regex [D]. The base keeps `mainData`,
  `app.info`, `sharedassets0.*`, `level0`, `globalgamemanagers*`, `Resources/unity default resources`,
  `unity_builtin_extra`, `boot.config`, `Managed/...`, every `.resS`, `data.unity3d` and the two JSON files. The OBB holds the
  rest (above all `resources.resource`). The OBB carries `unity_obb_guid` matching the APK's `assets/unity_obb_guid`
  (libunity: "Application OBB has mismatching GUID" [V string]). Estimated sizes: APK ~1.3 GB, OBB ~1.4 GB, both
  under 2 GiB. Install: `adb install` plus `adb push` to `/sdcard/Android/obb/<package>/main.<versionCode>.<package>.obb`.
- Alternative: an AAB with install-time asset packs, built with Unity's bundled `bundletool-all-1.17.2.jar` and installed with
  `adb install-multiple`. It needs Play Core asset-pack classes, which libunity references only optionally [U].
- Native libraries: store them uncompressed and 16 KB-aligned (`zipalign -P 16`). Sign with `apksigner` (v2/v3).
  Both come from Android SDK build-tools.
- Packaging route: Unity's Gradle templates (AGP 8.10.0, Java 17) are the tested path [D]. A direct
  `aapt2` + `d8` + `zipalign` + `apksigner` route avoids Gradle, but it must reproduce Unity's `res/` and manifest
  entries itself. Either way needs SDK build-tools and a JDK 17.

### 4.6 PlayerSettings and the type tree bug

UnityPy 1.25.4's 6000.3 layout for PlayerSettings reads 872 of the 876 bytes [V]. The reference found and fixed the
same 4-byte gap on 6000.3.11f1 [R]. Since step 8 needs no PlayerSettings change, the converter copies the object
unchanged and only uses a lenient read for logging.

## 5. What the reference project does, and what applies to 6000.3

| Reference step | Applies? |
|---|---|
| Platform byte to 13 | Yes, unchanged. |
| `m_GraphicsAPIs` → GLES3, GLES3 entry in shader defines | Yes. The define bits need checking (step 4). |
| Shader conversion GLCore/D3D11/Vulkan/Metal → GLES3 | Yes, in principle. Its Metal path is tested only up to 6000.2. |
| PlayerSettings `playerMinOpenGLESVersion=2` | Not needed; the field is absent in 6000.3. |
| Textures transcoded to ASTC and inlined | Optional for us. |
| `.resS` splitting above 2 GiB | Not needed; our largest `.resS` is 0.68 GB. |
| OBB with matching GUID | Yes (section 4.5). |
| Mixed IL2CPP build with 2022.3's converter | **Not needed.** Unity 6000.3's own il2cpp runs on Windows (il2cpp-build.md). This was the reason it refuses 6000.3. |
| Runtime target | The reference targets Linux handhelds through its own Android-player host, not real Android. Its data steps target libunity's Android build, so they still apply. Its device-side findings do not carry over directly. |

The reference's current code is Rust (crates `unityfs`, `shaderx`, `androiddata`, `pkgzip`, `il2cpp`). The earlier Python
version (`convert/pmunity`) is still in its git history. We can use its design and its MIT code with attribution,
and port what we need into our AGPL Python.

## 6. Converter design (Python)

Modules (package `k2c_convert`):

| Module | Job |
|---|---|
| `sfile` | SerializedFile v22 reader/writer: header, metadata, type list, object table, externals, raw object bytes. No type trees needed. Writer keeps the original object order and alignment and recomputes offsets. |
| `layouts` | Type layouts for the few classes we touch (BuildSettings, GraphicsSettings, Shader, Texture2D), from UnityPy's type tree database. Field offsets are checked against the object size. |
| `platform` | Step 1. |
| `settings` | Steps 3, 4, 8, 9, 10. |
| `shaders` | Blob parse and write, MSL → GLSL ES translator, binding rewrite (step 5). |
| `textures` | BC decode (`texture2ddecoder`) and `.resS` append (step 6). |
| `package` | Copy and split, `unity_app_guid`, OBB GUID, zip writer for APK/OBB (stored entries, alignment), and calls to the external signer. |
| `verify` | Device-free checks (section 7). |

Order: inventory and version check (refuse anything but 6000.3.8f1, format 22) → copy to a work folder → steps 1-6 →
JSON and boot files → IL2CPP outputs → split → zip → align and sign → verify.

Streaming: never read a `.resS` or `.resource` into memory. Copy them in chunks and only append to `.resS`.
Serialized files of 70 MB or less are rewritten in memory. Peak memory stays under 500 MB. Expected run time is a few minutes
of I/O for ~2.6 GB written twice (work folder, then zip), plus shader translation time [U].

Tests without a device:

- Round trip: parse and write every serialized file with no edits. The output must be byte-identical.
- After conversion: re-parse every file, check that the platform is 13 and that object counts are unchanged.
- Shaders: compile each translated program with `glslangValidator` (GLSL ES 3.00). Compare with Unity's own GLES3
  programs from the editor resources (section 4.1).
- Textures: decode and compare against a second decoder.
- Package: `zipfile` integrity, all data entries stored, 16 KB alignment of `.so`, `apksigner verify`,
  matching OBB/APK GUIDs.
- Golden files: synthetic test data built from the Unity install's own files (editor resources). Never game data
  in the repo.

## 7. Unknowns and cheapest experiments

| Unknown | Cheapest experiment |
|---|---|
| Does the Linux depot 701163 exist, and with which graphics API? | Check the depot list on SteamDB (the user, no login). |
| Do the game's references into `unity default resources` resolve against the Android copy? | Compare the path IDs and types of the mac copy and the Android copy (script, minutes). |
| The right GLES3 define bits for step 4 | Read `BuiltinShaderDefine` in `UnityEditor.CoreModule.dll` and compare the Windows and mac values to see which bits are per-API. |
| Does libunity accept unsplit `.assets`? | Emulator run with one unsplit file. Mirror the editor (split) until then. |
| BC7 software decode | Not needed if we decode ahead of time. |
| APK above 2 GiB | Avoided by the OBB layout. |
| `gfx-threading-mode` on Android | Emulator run without the line, then with 4. |
| Does the MSL translator handle all 99 shaders? | Run the reference's Metal parser approach over the editor resources oracle first, then over the game shaders. |
| How does IL2CPP libunity use `ScriptingAssemblies.json`? | The release `libunity.so` does contain the file names [V], so ship both JSON files. Whether removing entries is needed is an emulator check. |
