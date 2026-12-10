# Shaders: Metal programs to OpenGL ES 3 and Vulkan

The macOS build of the game ships its shaders compiled for Metal only (shader compiler
platform 14). Unity's Android player renders with OpenGL ES 3 or Vulkan and looks for programs
of platform 9 (GLES3) or 18 (Vulkan). `k2c.shaders` gives every Shader object GLES3 programs
made from its Metal programs, so the converted data can run on the Android player with the
GLES3 renderer, and with `--graphics vulkan` Vulkan programs as well ([Vulkan
programs](#vulkan-programs)). It is pure Python (plus `lz4`); UnityPy is used only through
`k2c.unitytypes`. The Vulkan programs also need a SPIR-V compiler (glslang or the NDK's glslc).

```python
from k2c.shaders import convert_data
replacements, report = convert_data(macos_data_dir)            # about 3 s for the game
print(report.summary())
androiddata.convert(..., graphics="gles3", object_replacements=replacements)
```

`convert_shader(decoded_shader, unity_version)` converts one decoded Shader (a new dict is
returned), `convert_file(serialized_file)` all Shaders of one file (`{path id: new bytes}`), and
`convert_data(data_dir)` all files of a data folder (`{relative path: {path id: bytes}}`, the
shape `androiddata.convert(object_replacements=...)` takes, plus a `Report`).

## The Shader object

The parsed form (passes, state, keywords, properties) is platform independent. The programs
sit in `compressedBlob`, one blob per platform, each cut into LZ4 segments. A platform blob is a
table of entries; an entry is either a *program* (GPU program type, keywords, code, vertex
input channels) or a *parameter entry* (the constant buffers, uniforms and textures a program
uses, which the engine uses to set them). Each pass lists *subprograms* per stage and per tier:
a subprogram names a program entry, a parameter entry and the keyword set it was compiled for.
`k2c/shaders/blob.py` documents the layout; reading and writing an unmodified Shader gives the
same object.

Metal lists vertex (type 23) and fragment (type 24) subprograms separately, and strips from each
stage the keywords it does not use (`m_SerializedKeywordStateMask`). GLES3 has one *GL
program* per variant, holding both stages as `#ifdef VERTEX` / `#ifdef FRAGMENT` sections, listed
under the vertex stage only (type 4), with `stageCounts` 1. The conversion therefore pairs, per
pass and tier, every vertex subprogram with every fragment subprogram that agrees with it on the
keywords both stages use, translates each pair into one GL program carrying the union of their
keywords, and gives it a parameter entry. Pass state, keyword names, requirements, tiers and
everything else stay as they are; `m_CommonParameters` (a Metal-side summary) is emptied, as
in Unity's own GLES3 objects.

## Translation

Unity's HLSLcc writes MSL in a small, regular dialect: one entry point, constant buffers as
structs passed by reference, `stage_in` structs, textures and samplers as parameters, a few
helper templates and function constants. `msl.py` parses that dialect into a syntax tree and
rejects anything else with an error naming the line. `glsl.py` walks the tree and writes GLSL
ES 3.00 in the form of Unity's own GLES3 programs: the same header macros, loose uniforms named
as Unity names them (matrices as `hlslcc_mtx4x4<name>[4]`), attributes `in_<semantic>`,
varyings `vs_<semantic>`, outputs `SV_Target<n>` at their locations, samplers at the Metal
texture slot as `UNITY_LOCATION(slot)`, depth comparisons through `hlslcc_zcmp<name>` shadow
samplers.

The translator types every expression and applies C++'s conversion rules, which GLSL does not
have, explicitly. Among the mappings: `fma` as multiply-add, component-wise comparisons with
`lessThan` and friends, `select` as `mix` or a conditional, `as_type` as the `floatBitsTo*`
family, `rsqrt`, `rint`, `saturate`, `fmod`, texture `sample`/`sample_compare`/`read`/`get_*`
with level, bias, gradient and offset options, Metal's window position as `gl_FragCoord` (both
define it with the origin and w of their own API, matching the texture origin of that API),
`vertex_id`/`instance_id` as `gl_VertexID`/`gl_InstanceID`. Function constants (Metal's
render-pass output remapping, base vertex/instance flags) are folded to their defaults.

The varyings of the two stages are matched when the program is linked: a varying the fragment
stage never reads is kept as a plain global in the vertex stage (as Unity's compiler drops it),
one the vertex stage never writes is set to zero, and a size mismatch makes both stages declare
the wider size. Metal numbers each stage's textures from 0, while GL texture units belong to the
program: a texture the vertex stage samples keeps the fragment stage's unit when both stages
sample it, and otherwise moves to the lowest unit the fragment stage does not use.

Everything produced is GLSL ES 3.00. Constructs that need more are rejected with an error that
names the shader, SubShader, pass, tier, keywords, stage, line and construct:

| Construct | Needs |
|---|---|
| storage / structured buffers (`device` pointers) | ES 3.10, and a vertex-stage extension |
| multisampled textures | ES 3.10 (arrays: 3.20) |
| cube map arrays, texture buffers | ES 3.20 |
| texture gather, bit-count/bit-reverse/find-LSB functions | ES 3.10 |
| `render_target_array_index` (`gl_Layer`), clip distances, sample masks | not in ES 3.00 |
| 1D textures, texture writes | no ES equivalent |

A variant that fails is handled per keyword: GPU-instancing variants (`INSTANCING_ON`,
`PROCEDURAL_INSTANCING_ON`, `DOTS_INSTANCING_ON`) are dropped and the pass's instancing flags
cleared, so the engine draws those objects one by one; stereo (VR) variants are always dropped,
since the Metal programs for them are not what a GLES device would need. Any other failure
leaves its SubShader without GLES3 programs (the engine then uses the next SubShader or the
fallback, as for a SubShader an Android build had no programs for) and is listed in the report.
`convert_shader(..., strict=True)` (the default) raises instead.

## Fragment outputs in a browser

The game draws most of its scene into two colour targets at once, the picture and an
emissive-light buffer. 18 of its shaders write both (the sprites, water, clouds, fog); 78 write
only the first, among them `Custom/PowerFont`, the shader of the world-space texts (the ghost's
hints). Metal, Direct3D, desktop GL, GL ES and Vulkan draw such a shader into the two targets
and leave the second to the hardware. WebGL 2 does not: a draw whose fragment shader has no
output for one of the framebuffer's draw buffers fails with `GL_INVALID_OPERATION` ("Active draw
buffers with missing fragment shader outputs") and draws nothing. In the browser build the
ghost waved without its hints, and the console showed about 250 such errors on every load before
Chrome stopped reporting them ("too many errors"); with the fix below it shows none.

So the browser build (`convert_data(..., fill_outputs=WEBGL_OUTPUTS)`, from `k2c.webgame` and
`k2c.webdata`) gives every fragment stage that writes colour the locations below four it does not
write, as `k2c_Target<n>`, and writes transparent black to them at the start of `main`. Under
alpha, additive and premultiplied blending that leaves the second target as it was; an opaque or
multiplying pass writes 0 there. Four is what WebGL 2 guarantees (`MAX_DRAW_BUFFERS` ≥ 4); a
stage without colour outputs (depth only) stays as it is. The Android build's programs are
unchanged.

## Per-render-target blending

Pass state is platform independent, but not every GL ES device can apply all of it. A pass
that blends its render targets differently (`Blend 1 One Zero` and the like in ShaderLab,
`rtSeparateBlend` in the pass state) needs `glBlendFunci`: OpenGL ES 3.2 or the
`GL_EXT/OES_draw_buffers_indexed` extension. Metal always has it. A GL ES player without it
treats such a SubShader as unsupported and uses the next SubShader, or the Fallback when there
is none.

This made the game look wrong on the Android emulator (ES 3.1 without indexed blending). The
game draws its sprites into two targets at once, the picture and an emissive-light buffer. Twelve
of its shaders blend the two differently: `Custom/PowerSprite2`, which draws the ground,
characters, buildings and most of the scenery, its variants (`PowerSpriteHippo`,
`PowerSpriteGreatWave`, `PowerSpriteTwirlClouds`, `Depetrify`), the effect shaders `PowerFire`,
`PowerSmoke`, `CerberusFog`, `MedusaGaze` and `DirectionalFog`, and the clouds (`CloudsCustom`,
`CloudsCustomWobble`). Each has one SubShader and `Fallback "Diffuse"`. The player rejected
the SubShader and drew those objects with the built-in Diffuse shader. That shader is opaque and
lit by lights this scriptable pipeline never sets. On the device a material of
`Custom/PowerSprite2` reported the active SubShader's tags as `RenderType=Opaque` and three passes
(Diffuse's), not its own `Transparent` and one. The result was a dark scene, no ground or
characters, and sprites drawn as black rectangles of their mesh. Unaffected objects (trees, moon,
water reflections, text) rendered correctly. The fallback was also slow. In a new game on the
emulator the port ran at 1.3 to 1.9 frames per second with it, and at 4 to 26 with the copies
described below (the emulator's speed depends on the load of the host).

The conversion therefore adds, after each SubShader with a separately blended pass, a copy that
blends every target like target 0 (`add_single_blend_subshaders`). The player takes the first
SubShader it supports, so a device with indexed blending keeps the original and others get the
copy, which lists the same GL programs. In the copy, target 1 blends like target 0. For the
sprite shaders that is the same blend (`SrcAlpha OneMinusSrcAlpha`) unless a material sets its
`_DstBlend` to something else. The clouds write their emissive target with `One Zero`, and in the
copy they alpha-blend it instead. The emissive light behind a cloud then shows through it in
proportion to the cloud's transparency.

## Vulkan programs

`python -m k2c build --graphics vulkan` gives every Shader Vulkan programs (platform 18) beside
the GLES3 ones and lists the graphics APIs as Vulkan, then OpenGL ES 3
(`m_GraphicsAPIs = [21, 11]`, one shader define entry per platform, 18 and 9). The player tries
Vulkan first and falls back to GL ES where Vulkan is missing or unusable. The default
(`--graphics gles3`) is unchanged. `convert_data(data, vulkan_compiler=vulkan.find_compiler())`
does the shader part. The compiler is glslangValidator (found as for validation) or, failing
that, the NDK's `shader-tools/<host>/glslc`. Converting the game takes about 35 s instead of
3 s, mostly in the compiler. All 566 programs compile.

Each translated stage pair is written a second time as Vulkan GLSL 4.50
(`k2c/shaders/vulkan.py`, `write_program`). This uses the stages before the GL convention
rewrites, because Unity compiles Vulkan with Metal's conventions: reversed Z, UVs starting at
the top, depth 0 to 1. The pair is compiled to SPIR-V 1.0 for Vulkan 1.0 with glslang and
stored the way Unity's own Vulkan programs are stored. The layout below was read from the
Vulkan programs in the Unity 6000.3 resource files. Those are the Android player's
`unity default resources` and, through UnityPy, the editor's two resource files: 489 programs
in all. `tests/integration/test_shader_vulkan.py` checks every one of them against it.

**Subprograms.** One program entry of GPU program type 25 holds both stages, as for GLES3. It
is listed under `progVertex`, after the GL programs of the same keyword sets in the same tier
lists. `stageCounts` is 1. The channel list is the Metal vertex entry's own:
(channel, 13 + input location).

**The code** is a 176-byte header followed by the two stages:

| offset | content |
|---|---|
| 0 | `0x02000020`, plus `0x40` when neither stage has separate sampler objects (`OpTypeSampler`), `0x10` when the vertex stage writes `Layer`, `0x01` when the fragment stage discards, `0x02` when it writes `FragDepth` (the formula fits all 232 distinct programs) |
| 4 + 8·s | (offset, size) of stage s: s = 0 vertex, s = 1 fragment, s = 2 to 5 zero; the fragment stage comes first, at 176 |
| 52 to 75 | zero |
| 76 | the fragment stage's colour outputs, bit n for `Location = n` (see below) |
| 80 + 16·s | a 128-bit hash per stage (Unity's own hash function is not known; any value that tells stages apart serves, `vulkan.py` takes SHA-256 of the stage) |

**The output mask (word 76).** It is 1 in every program of Unity's resource files, all of which
write one colour target at location 0. It names the fragment stage's colour outputs, bit n for
`Location = n`, and the player enables writes to those render targets only. This was found on
the emulator. The game's sprites (`Custom/PowerSprite2` and the others listed in the previous
section) write the picture to target 0 and their emission to target 1. With 1 in this word,
the emission target stayed empty: a read-back of `EmissiveObjects` (`RenderProbe`'s emission
lines, `port/mod/K2C.Mod/Diagnostics/EmissionCheck.cs`) had no lit pixel, and the glow around
crowns, coins and torches was missing. With 2 there, the emission target filled and the
picture lost the sprites. With 3 both are right, as under GL ES. `vulkan.output_mask` reads
the mask from the SPIR-V. In the game's programs it is 1 (320 programs), 3 (481, the sprite
shaders), 15 (4, the deferred pass of `Legacy Shaders/Diffuse`) and 0 (1, depth only).

**SMOL-V.** Each stage is SMOL-V encoded, version 1, as Unity's own are. The Android
`libunity.so` checks for the `SMOL` magic before it decodes a program and rejects anything
else, so plain SPIR-V is not an option. The reject happens in the function that reads the
(offset, size) table, called from shader module creation. `k2c/shaders/smolv.py` is our own
implementation of the format from Aras Pranckevicius' SMOL-V (public domain / MIT), written
for this project. It decodes all 68 SMOL-V stages of the Android player's resources to SPIR-V
that `spirv-val` accepts, and encodes them back to the same bytes. It also round-trips modules
glslang writes.

**Resources.**
- Combined image samplers sit in descriptor set 0 and constant buffers in set 1.
- In the parameter entry, a binding's index is `stages << 24 | set << 16 | binding`. The stages
  value is 4 for the vertex stage, 8 for the fragment stage and 12 for both. All 959 bindings of
  Unity's programs fit this formula.
- A texture binding's extra values are `[-1, dimension << 1 | multisampled]`. The -1 means no
  separate sampler, and the dimension codes are the GL ones.
- Unity's Vulkan compile folds the engine's named constant buffers (`UnityPerDraw`,
  `UnityPerFrame` and the others) into one block per stage, named `VGlobals<n>` and
  `PGlobals<n>`. The number n is shared by the two blocks of a program. The Metal programs keep
  those buffers separate.
- The translation does the same: each stage's uniforms go into one std140 block, at explicit
  offsets. The parameter entry lists the members with those offsets. Matrices stay HLSLcc's
  vec4 arrays and are listed as matrices. Integers are type 1.

**Vertex stage.** It ends with `gl_Position.y = -gl_Position.y`, as Unity's Vulkan programs do,
because Vulkan's clip space points y down. Vertex inputs sit at the Metal attribute index, and
varyings at locations shared by the two stages.

Per-target blending needs Vulkan's `independentBlend` feature. The single-blend copies
(previous section) carry Vulkan programs too, so the player can pick the copy on a Vulkan
device without the feature, as on GL ES. Whether Unity's Vulkan player rejects a separately
blended SubShader on such a device has not been checked: the emulator's Vulkan (gfxstream on
the host GPU, Vulkan 1.3) has the feature.

**On the emulator** (AVD with gfxstream Vulkan on the host GPU, 2026-12-05), the
`--graphics vulkan` build runs on Vulkan. `dumpsys gpu` shows a Vulkan device and swapchain for
`org.k2c.port`, Unity reports `Vulkan 1.1.0`, and the picture matches the GL ES one, glow
included. The GL ES programs in the same APK still work: started with `-force-gles30` (intent
extra `unity`), the player uses them. Frame times are for a new game, 30 s after the opening
scene appears, from SurfaceFlinger's timestamps (`k2c.bench.capture_frames`). Runs that were
taken one after the other share the same host load:

| | median frame | 1% low |
|---|---|---|
| port, Vulkan (two runs) | 18.4 ms, 18.0 ms | 15.7 fps, 18.8 fps |
| port, GL ES (`-force-gles30`), same APK | 49.5 ms | 10.6 fps |
| official game, same scene (two runs) | 19.3 ms, 20.8 ms | 19.6 fps, 18.0 fps |

Per frame, Unity's render thread (`UnityGfxDeviceW`) spends 13 ms of system time on Vulkan in
these runs. In earlier paired runs under a heavier host load it spent 18 ms on Vulkan and 70 ms
on GL ES, where the time goes to the emulator's GL transport.

Not handled: a texture sampled both with and without a depth comparison. One combined image
sampler cannot do both. The game has none, and such a SubShader would get no Vulkan programs.
The Steam Linux depot (701163) would carry Unity's own Vulkan programs for the game's shaders
(the Linux player renders with Vulkan or GLCore). Those would be a reference to compare the
translation with. They are not needed for the layout, which Unity's resource files settle.

## Parameter entries

Unity's GLES3 parameter entry is derived from the GL program text (`glparams.py`, after
portmaster-unity, see `k2c/shaders/NOTICE.md`): a `$Globals` buffer laid out from the loose
uniforms of each stage, uniform blocks, and texture bindings by unit. The same derivation run on
Unity's own GLES3 programs reproduces Unity's own entry for 279 of 290 programs of the editor
resources; the others are 4 programs of a scriptable-pipeline shader with uniform blocks Unity
orders differently, and 7 with storage buffers or instancing arrays (which the translator never
produces).

## Platform conventions

A Metal compile has `UNITY_REVERSED_Z 1`, `UNITY_UV_STARTS_AT_TOP 1` and
`UNITY_NEAR_CLIP_VALUE 1.0`; a GLES compile has none of these and a near clip value of -1. Most
code that depends on them reads engine values that the GLES player sets correctly at run time
(projection matrices, `_ProjectionParams`, `_ZBufferParams`, texel sizes, shadow bias values,
render-texture flips), so the translated programs behave like GLES ones. What the Metal compile
fixed in the instructions is handled in `conventions.py`:

* **Rewritten to the GL form**, when the instruction pattern is recognised:
  * the fog distance helper (`UNITY_Z_0_FAR_FROM_CLIPSPACE`), which turns reversed-Z clip
    depth into a distance using the near and far planes; on GL it is the clip depth itself;
  * the shadow-caster depth bias and near-plane clamp (`UnityApplyLinearShadowBias`), whose
    clamp ranges and clamp direction are reversed between the two.
* **Equivalent without a change**: `_TexelSize.y < 0` flips (never true on GL), window-position
  arithmetic (consistent with GL's texture origin), compared shadow-map lookups (the engine sets
  the comparison direction).
* **Reported for checking on a device** (`check:` lines in the report, by shader name): other
  uses of the near/far planes in a vertex stage, shadow-caster code that was not recognised,
  reads of the camera depth texture (code under `UNITY_REVERSED_Z`, such as `1 - depth`, is
  compiled in), procedural full-screen geometry from the vertex ID, fixed clip depths, and
  grab-pass textures.

For the game, the shadow casters of the two legacy shaders and the particle shader are
rewritten, and the five built-in deferred / screen-space-shadow / motion-vector shaders that
read the depth texture are reported. The game uses no fog variants.

## Built-in shader defines

GraphicsSettings `m_ShaderDefinesPerShaderCompiler` holds, per shader compiler platform and
tier, a bit set of Unity's public `BuiltinShaderDefine` enum (bit n = enum value n, two 32-bit
words, least significant first). `defines.py` lists the enum as Unity 6000.3 defines it and
decodes the sets. The set records how the programs were compiled and how assets are encoded
(lightmap encoding, normal-map swizzle, quality-tier features), and the engine uses it to match
them. Since the GLES3 programs are translated Metal programs and the textures keep their
desktop encodings, the platform-9 entry keeps the Metal bit set unchanged (what
`androiddata._global_settings` already does). A native Android build would differ (mobile API,
dLDR lightmaps, no DXT5nm normal maps); that set would describe programs and assets this
conversion does not produce.

## Tiers

The desktop player, like the editor's resource files for every platform including GLES3, lists
its subprograms once, in the last of the four tier lists; an Android build lists them in each of
the first three. The converted Shaders keep the desktop layout. `convert_data(...,
all_tiers=True)` also copies them into the empty tier lists. The build does not use it: the
Android player on the emulator reads the last list.

## What is verified

* **Against Unity's own GLES3 programs** (`tests/integration/test_shader_oracle.py`, needs the
  Unity editor): the 101 editor-resource shaders with Metal and GLES3 programs are reduced to
  their Metal programs and converted. For the 230 variants compared, the keyword lists and
  vertex input channels are equal in all, the uniforms, attributes, varyings, outputs and
  samplers each stage declares are equal in all, and the parameter entries are byte-identical
  in 220 (the other 10 differ in uniform order only: Unity orders GL uniforms as the HLSL source
  declares them, across constant buffers, which a Metal program does not fully record). 17
  variants are missing, all of them failures or drops recorded in the report (multisampled and
  cube-array textures, virtual-texturing storage buffers, instancing).
* **Compilation** with Khronos' reference compiler (`glslangValidator`, found in the Android
  SDK's emulator package, on `PATH` or through `K2C_GLSLANG`): every translated program of the
  editor resources and of the game compiles as GLSL ES 3.00 and links, the two stages checked
  together. Unity's own ES 3.00 programs pass the same check.
* **The game** (`tests/integration/test_shader_game.py`, needs the game in the Steam library):
  99 Shaders; 93 converted completely, giving 566 GL programs (557 distinct entries, 350 distinct
  program texts) from 1075 Metal subprograms, every Metal subprogram paired; 22 instancing
  variants dropped; 13 single-blend SubShader copies added; 6 Shaders without programs (table
  below). The rewritten serialized files decode again with platform 9 only.
* **Unit tests** (`tests/unit/test_shader_*.py`) on programs written for the tests: the blob
  format, translation, linking, parameter entries, convention rewrites and the Shader-level
  conversion, including the single-blend copies.
* **On the Android emulator** (x86_64, OpenGL ES 3.1 through the emulator's host GPU
  translation): the menu and the game in day and night render as the official Android game
  does on the same emulator. The checks were screenshots of a new campaign at the start, at
  13:00 and at 00:00, and a probe that logs the active SubShader of the visible materials.
* **Vulkan** (`tests/integration/test_shader_vulkan.py`, `tests/unit/test_shader_vulkan.py`,
  `tests/unit/test_shader_smolv.py`): every Vulkan program of Unity's resource files (489) fits
  the header layout, round-trips through SMOL-V, and names in its parameter entry the bindings
  its SPIR-V declares. The game's 566 Vulkan programs fit the same checks and pass `spirv-val`.
  On the emulator the Vulkan build renders the opening scene as the GL ES build and the
  official game do, emission glow included (Vulkan programs, above).

The Shaders without GLES3 programs, all from the engine's built-in resources. None of them is
drawn by the game:

| Shader | Needs | Used in game |
|---|---|---|
| `Hidden/VR/BlitFromTex2DToTexArraySlice` | `gl_Layer` (layered rendering) | no: XR texture-array blit; the game has no XR code |
| `Hidden/Physics2D/SDF_CircleGeometry` | storage buffers in the vertex stage | no: Unity 6 low-level 2D physics debug drawing, which the game's code never calls |
| `Hidden/Physics2D/SDF_CapsuleGeometry` | as above | no, as above |
| `Hidden/Physics2D/SDF_PolygonGeometry` | as above | no, as above |
| `Hidden/Physics2D/SDF_Line` | as above | no, as above |
| `Hidden/Physics2D/SDF_Point` | as above | no, as above |

The game's scripts reference neither XR nor the low-level 2D physics API. None of these shaders
appeared among the visible renderers a device probe listed in game.

## What is not verified

* Rendering on a phone: so far only the emulator has run the converted data. Phones with
  OpenGL ES 3.2 keep the separately blended SubShaders; that path has not been seen on a device.
  Also unchecked: the run-time behaviour of the conventions marked equivalent outside the scenes
  looked at (the first land, day and night).
* Vulkan: Unity's stage hash function (any distinct value has worked); whether a device
  without `independentBlend` takes the single-blend copies on Vulkan as GL ES does; a program
  with no colour output (mask 0: Unity's resources have none; in the game only
  `Hidden/Internal-DebugPattern`, which writes depth alone and is not drawn in game); and Vulkan
  on a phone. The frame-rate notes below are for the GL ES build; for Vulkan see the table in
  Vulkan programs.
* Frame rate: on the emulator the port still runs well below the official game. In the opening
  scene of a new game, the official game ran at a median of 17 ms per frame (28 to 55 frames
  per second). The port ran at 34 to 200 ms (4 to 26 frames per second), depending on the load
  of the host. Its render thread spends that time in the kernel, in the emulator's GL
  transport: 50 to 240 ms per frame, against 9 to 24 for the official game.
  Measurements with `debug.k2c.probe=perf` (`port/mod/K2C.Mod/Diagnostics/PerfProbe.cs`) point
  away from the translated programs:
  * 100 extra draws per frame with static geometry made no measurable difference, through a
    translated shader or one of Unity's own.
  * 100 extra draws whose mesh is re-uploaded every frame cost 25 to 38 % of the frame rate,
    the same for Unity's built-in `Sprites/Default` as for `Custom/PowerSprite2`.
  * Hiding the game's 2261 renderers (draws 120 to 38, vertex-buffer uploads 107 to 32) about
    doubled the frame rate.

  The remaining cost follows the per-frame geometry uploads of the sprite batches, not the
  shaders. Unity's `-force-gles30` and `-force-gfx-st` options made no difference beyond the
  noise. A comparison on a phone is still needed.
* Precision: Unity marks half-precision values `mediump`; the Metal programs of a desktop build
  carry full precision, and the translation declares everything `highp` (correct, possibly
  slower on some GPUs).
* Scriptable render pipelines: the engine's per-draw and per-frame data are loose uniforms, as
  in the built-in pipeline the game uses; a pipeline that binds them as uniform blocks would
  need the blocks declared.
* GPU instancing on GLES would need the instancing arrays as uniform blocks with Unity's
  run-time array size; the variants are dropped instead.
