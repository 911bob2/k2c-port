# SPDX-License-Identifier: AGPL-3.0-or-later
"""Give Shader objects OpenGL ES 3 programs translated from their Metal programs.

A Metal Shader lists, per pass, vertex subprograms (GPU program type 23) under ``progVertex``
and fragment subprograms (24) under ``progFragment``, each with its own keyword set: Unity
strips from each stage the keywords it does not use (``m_SerializedKeywordStateMask`` lists the
ones it does). A GLES3 Shader, as Unity 6000.3 builds one, has one GL program per variant,
holding both stages, listed under ``progVertex`` only (type 4), with the keywords of both
stages, its own parameter entry, and ``stageCounts`` 1 for platform 9.

So for each pass and tier list, every vertex subprogram is paired with each fragment
subprogram that agrees with it on the keywords both stages use; each pair is translated and
becomes one GL program. Pass state, keyword names, tiers, requirements and everything else in
the Shader stay as they are; the Metal platform is replaced by platform 9.

With a SPIR-V compiler (``vulkan=``), each pair also becomes a Vulkan program (platform 18,
GPU program type 25, see :mod:`k2c.shaders.vulkan`), listed after the GL programs in the same
lists, as Unity lists the programs of a build with both APIs. A SubShader any of whose Vulkan
programs fails gets no Vulkan programs (a Vulkan device then uses the next SubShader or the
Fallback); its GL programs are unaffected.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath

from . import conventions, glsl, msl, vulkan
from .blob import (GPU_GLES3, GPU_METAL_FS, GPU_METAL_VS, PLATFORM_GLES3, PLATFORM_METAL, PLATFORM_VULKAN,
                   SERIALIZER, ParamEntry, ProgramEntry, ShaderBlob, PlatformBlob)
from .glparams import ParamsError, gl_parameters

CLASS_SHADER = 48
# Variants a phone never asks for (VR) or that need storage buffers in the vertex stage (GPU
# instancing data in arrays of structs, procedural instancing): left out of the GLES3 programs,
# and the pass's instancing flags cleared so the player draws such objects one by one.
DROPPABLE_KEYWORDS = {"INSTANCING_ON", "PROCEDURAL_INSTANCING_ON", "DOTS_INSTANCING_ON"}
# Stereo rendering variants. Metal compiles them without multiview, so their Metal programs are
# not what a GLES device would need for them; they are always left out (no phone asks for them).
VR_KEYWORDS = {"STEREO_INSTANCING_ON", "STEREO_MULTIVIEW_ON", "UNITY_SINGLE_PASS_STEREO", "STEREO_CUBEMAP_RENDER_ON"}
SEGMENT_LIMIT = 8 << 20          # bytes of entries per segment before a new one is started
# Colour outputs every GL fragment stage gets in the browser build (convert_data's fill_outputs):
# WebGL 2 refuses a draw whose fragment shader has no output for one of the framebuffer's draw
# buffers, and the game draws most of its scene into two (colour and emission) with shaders
# that write only the first. Four is the most WebGL 2 guarantees (MAX_DRAW_BUFFERS >= 4).
WEBGL_OUTPUTS = 4


class ShaderConversionError(ValueError):
    pass


@dataclass
class ShaderResult:
    file: str
    path_id: int
    name: str
    status: str = "converted"                    # converted / partial / failed / skipped
    variants: int = 0                            # GL programs listed (subprograms)
    programs: int = 0                            # distinct program entries written
    vulkan_variants: int = 0                     # Vulkan programs listed
    vulkan_failures: list[str] = field(default_factory=list)
    metal_subprograms: int = 0
    dropped: list[str] = field(default_factory=list)
    failures: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    conventions: list[str] = field(default_factory=list)


@dataclass
class Report:
    shaders: list[ShaderResult] = field(default_factory=list)

    @property
    def failed(self) -> list[ShaderResult]:
        return [s for s in self.shaders if s.status in ("failed", "partial")]

    def summary(self) -> str:
        converted = [s for s in self.shaders if s.status in ("converted", "partial")]
        lines = [f"shaders: {len(self.shaders)}, converted: {sum(s.status == 'converted' for s in self.shaders)}, "
                 f"partly converted: {sum(s.status == 'partial' for s in self.shaders)}, "
                 f"failed: {sum(s.status == 'failed' for s in self.shaders)}, "
                 f"skipped: {sum(s.status == 'skipped' for s in self.shaders)}",
                 f"GL programs: {sum(s.variants for s in converted)} "
                 f"({sum(s.programs for s in converted)} distinct entries) from "
                 f"{sum(s.metal_subprograms for s in converted)} Metal subprograms"]
        if any(s.vulkan_variants or s.vulkan_failures for s in self.shaders):
            lines.append(f"Vulkan programs: {sum(s.vulkan_variants for s in converted)}; shaders with SubShaders "
                         f"without Vulkan programs: {sum(bool(s.vulkan_failures) for s in self.shaders)}")
        for s in self.shaders:
            for item in s.failures:
                lines.append(f"  FAILED  {s.file} {s.path_id} {s.name}: {item}")
            if s.status == "failed" and not s.failures:
                lines.append(f"  FAILED  {s.file} {s.path_id} {s.name}")
            for item in s.dropped:
                lines.append(f"  dropped {s.file} {s.path_id} {s.name}: {item}")
            for item in s.vulkan_failures:
                lines.append(f"  no Vulkan {s.file} {s.path_id} {s.name}: {item}")
        flagged = [s for s in self.shaders if s.conventions]
        if flagged:
            lines.append("platform conventions (rewritten: done; check: to look at on a device):")
            for s in flagged:
                for item in s.conventions:
                    lines.append(f"  {s.name}: {item}")
        return "\n".join(lines)


class _Cache:
    """Translations shared by all shaders of a run (the same MSL appears in many variants)."""

    def __init__(self, outputs: int = 0):
        self.outputs = outputs           # colour outputs every GL fragment stage gets (glsl.write_stage)
        self.stages: dict[tuple, glsl.Stage | Exception] = {}
        self.programs: dict[tuple[str, str], tuple[str, list[str], list[str]]] = {}
        self.vulkan: dict[tuple[str, str], tuple[bytes, bytes] | Exception] = {}

    def stage(self, source: str, sizes: dict[str, glsl.Ty], gl: bool = True) -> glsl.Stage:
        """A translated stage; ``gl``: with Metal conventions rewritten for GL (not for Vulkan)."""
        key = (source, tuple(sorted(sizes.items())), gl)
        if key not in self.stages:
            try:
                stage = glsl.translate_stage(source, sizes)
                stage.conventions = conventions.rewrite(stage) if gl else []
                self.stages[key] = stage
            except (glsl.TranslationError, msl.MslError) as error:
                self.stages[key] = error
        value = self.stages[key]
        if isinstance(value, Exception):
            raise value
        return value

    def program(self, vs: str, fs: str) -> tuple[str, list[str], list[str]]:
        """GL program text, notes and convention findings for a vertex/fragment MSL pair."""
        key = (vs, fs)
        if key not in self.programs:
            vertex, fragment = self.stage(vs, {}), self.stage(fs, {})
            text, resize = glsl.link(vertex, fragment, self.outputs)
            if resize:
                vertex, fragment = self.stage(vs, resize), self.stage(fs, resize)
                text, again = glsl.link(vertex, fragment, self.outputs)
            notes = sorted(set(vertex.notes + fragment.notes))
            found = [c for c in vertex.conventions + fragment.conventions if c.startswith("rewritten:")]
            found += conventions.inspect(vertex, fragment)
            self.programs[key] = (text, notes, found)
        return self.programs[key]

    def vulkan_programs(self, pairs: list[tuple[str, str]], compiler) -> None:
        """Translate and compile (in parallel) the Vulkan programs of the pairs not done yet."""
        todo, written = [], []
        for key in dict.fromkeys(pairs):
            if key in self.vulkan:
                continue
            vs, fs = key
            try:
                vertex, fragment = self.stage(vs, {}, gl=False), self.stage(fs, {}, gl=False)
                program, resize = vulkan.write_program(vertex, fragment)
                if resize:
                    vertex, fragment = self.stage(vs, resize, gl=False), self.stage(fs, resize, gl=False)
                    program, resize = vulkan.write_program(vertex, fragment)
                if program is None:
                    raise vulkan.VulkanError("the stages disagree on a varying's size")
            except (glsl.TranslationError, msl.MslError) as error:
                self.vulkan[key] = error
                continue
            todo.append(key)
            written.append(program)
        for key, program, compiled in zip(todo, written, vulkan.compile_programs(written, compiler)):
            if isinstance(compiled, Exception):
                self.vulkan[key] = compiled
            else:
                self.vulkan[key] = (vulkan.program_code(*compiled), ParamEntry(SERIALIZER, program.params).serialize())


def _keywords(sub: dict) -> set[int]:
    return set(sub["m_KeywordIndices"])


def _pair(vertex: list[dict], fragment: list[dict], mask_v: set[int], mask_f: set[int]):
    """(vertex, fragment) subprogram pairs some keyword state selects together."""
    pairs = []
    for v in vertex:
        kv = _keywords(v)
        for f in fragment:
            kf = _keywords(f)
            if kv & mask_f == kf & mask_v:
                pairs.append((v, f))
    return pairs


def _empty_common(parameters: dict) -> dict:
    return {key: [] for key in parameters}


def convert_shader(shader: dict, unity_version: str, *, strict: bool = True, result: ShaderResult | None = None,
                   cache: _Cache | None = None, all_tiers: bool = False, vulkan_compiler=None) -> dict:
    """A copy of the decoded Shader ``shader`` with GLES3 programs in place of its Metal ones.

    ``strict``: a variant that cannot be translated raises :class:`ShaderConversionError`
    (naming the shader, pass, keywords and construct). Without it, the SubShader holding that
    variant gets no GLES3 programs (Unity then uses the next SubShader or the Fallback, as for
    a SubShader an Android build has no programs for) and the failure is recorded in ``result``.

    ``all_tiers``: a desktop player lists its programs once, in the last of the four tier lists
    (as the editor's resource files do for every platform, GLES included); an Android build lists
    them in each of the first three. With ``all_tiers`` the GL programs of a pass listed in one
    tier list only are also listed in the other three. Which lists the Android player reads has
    not been checked on a device.

    ``vulkan_compiler``: glslangValidator or glslc (:func:`k2c.shaders.vulkan.find_compiler`);
    given, the Shader gets Vulkan programs beside the GLES3 ones.
    """
    major = int(unity_version.split(".")[0])
    if major < 2022:
        raise ShaderConversionError(f"Unity {unity_version}: only the 6000.x Shader layout is supported")
    cache = cache or _Cache()
    parsed = shader["m_ParsedForm"]
    name = parsed["m_Name"]
    result = result or ShaderResult("", 0, name)
    blob = ShaderBlob.read(shader)
    if PLATFORM_METAL not in blob.platforms:
        raise ShaderConversionError(f"{name}: no Metal programs (platforms {sorted(blob.platforms)})")
    if PLATFORM_GLES3 in blob.platforms:
        raise ShaderConversionError(f"{name}: already has OpenGL ES 3 programs")
    metal = blob.platforms[PLATFORM_METAL]
    out = copy.deepcopy(shader)
    class _Platform:
        def __init__(self):
            self.entries: list[bytes] = []
            self.segments: list[int] = []
            self.index: dict[bytes, int] = {}
            self.segment, self.size = 0, 0

        def add(self, data: bytes) -> int:
            if data in self.index:
                return self.index[data]
            if self.size and self.size + len(data) > SEGMENT_LIMIT:
                self.segment, self.size = self.segment + 1, 0
            self.entries.append(data)
            self.segments.append(self.segment)
            self.size += len(data) + 3
            self.index[data] = len(self.entries) - 1
            return len(self.entries) - 1

    gl_platform, vk_platform = _Platform(), _Platform()
    entries = gl_platform.entries
    add = gl_platform.add

    keyword_names = parsed["m_KeywordNames"]
    sources: dict[int, tuple[str, ProgramEntry]] = {}

    def program(index: int) -> tuple[str, ProgramEntry]:
        if index not in sources:
            entry = metal.program(index)
            sources[index] = (entry.metal_source(), entry)
        return sources[index]

    for ss_index, subshader in enumerate(out["m_ParsedForm"]["m_SubShaders"]):
        subshader_ok = True
        pending = []                 # (pass, tier, new vertex list, new param list, new fragment lists)
        vk_jobs = []                 # (new Vulkan list, Metal sources, subprogram fields, vertex entry)
        for pass_index, pass_ in enumerate(subshader["m_Passes"]):
            pv, pf = pass_["progVertex"], pass_["progFragment"]
            for stage_name in ("progGeometry", "progHull", "progDomain", "progRayTracing"):
                if stage_name in pass_ and any(pass_[stage_name]["m_PlayerSubPrograms"]):
                    message = f"SubShader {ss_index} pass {pass_index}: has a {stage_name[4:].lower()} stage"
                    if strict:
                        raise ShaderConversionError(f"{name}: {message}")
                    result.failures.append(message)
                    subshader_ok = False
            mask_v = set(pv["m_SerializedKeywordStateMask"])
            mask_f = set(pf["m_SerializedKeywordStateMask"])
            dropped_instancing = False
            for tier, (vlist, flist) in enumerate(zip(pv["m_PlayerSubPrograms"], pf["m_PlayerSubPrograms"])):
                vparams = pv["m_ParameterBlobIndices"][tier]
                fparams = pf["m_ParameterBlobIndices"][tier]
                vertex = [s for s in vlist if s["m_GpuProgramType"] == GPU_METAL_VS]
                fragment = [s for s in flist if s["m_GpuProgramType"] == GPU_METAL_FS]
                result.metal_subprograms += len(vertex) + len(fragment)
                keep_v = [(s, p) for s, p in zip(vlist, vparams) if s["m_GpuProgramType"] not in (GPU_METAL_VS,)]
                keep_f = [(s, p) for s, p in zip(flist, fparams) if s["m_GpuProgramType"] not in (GPU_METAL_FS,)]
                new_v, new_p = [], []
                new_vk: list = []
                pass_params: dict[bytes, int] = {}
                pairs = _pair(vertex, fragment, mask_v, mask_f)
                unpaired = ([s for s in vertex if not any(s is v for v, _ in pairs)]
                            + [s for s in fragment if not any(s is f for _, f in pairs)])
                for s in unpaired:
                    kws = " ".join(sorted(keyword_names[k] for k in s["m_KeywordIndices"])) or "<none>"
                    stage = "vertex" if s["m_GpuProgramType"] == GPU_METAL_VS else "fragment"
                    result.notes.append(f"SubShader {ss_index} pass {pass_index} tier {tier}: {stage} subprogram "
                                        f"with keywords {kws} pairs with no subprogram of the other stage")
                for v, f in pairs:
                    kw_indices = list(v["m_KeywordIndices"]) + [k for k in f["m_KeywordIndices"]
                                                                if k not in v["m_KeywordIndices"]]
                    kw_names = sorted({keyword_names[k] for k in kw_indices})
                    where = (f"SubShader {ss_index} pass {pass_index} tier {tier} keywords "
                             f"{' '.join(kw_names) or '<none>'}")
                    if set(kw_names) & VR_KEYWORDS:
                        result.dropped.append(f"{where}: stereo (VR) variant")
                        continue
                    try:
                        vs_source, vs_entry = program(v["m_BlobIndex"])
                        fs_source, fs_entry = program(f["m_BlobIndex"])
                        text, notes, found = cache.program(vs_source, fs_source)
                        params = gl_parameters(text)
                    except (glsl.TranslationError, msl.MslError, ParamsError) as error:
                        if set(kw_names) & DROPPABLE_KEYWORDS:
                            result.dropped.append(f"{where}: {error}")
                            dropped_instancing = True
                            continue
                        if strict:
                            raise ShaderConversionError(f"{name}: {where}: {error}") from error
                        result.failures.append(f"{where}: {error}")
                        subshader_ok = False
                        continue
                    for note in notes:
                        if note not in result.notes:
                            result.notes.append(note)
                    for item in found:
                        if item not in result.conventions:
                            result.conventions.append(item)
                    code = text.encode("utf-8")
                    gl_entry = ProgramEntry(SERIALIZER, GPU_GLES3, list(vs_entry.stats), kw_names, code,
                                            vs_entry.channel_mask, [])
                    param_bytes = ParamEntry(SERIALIZER, params).serialize()
                    if param_bytes not in pass_params:
                        pass_params[param_bytes] = add(param_bytes)
                    index = add(gl_entry.serialize())
                    new_v.append({"m_BlobIndex": index, "m_KeywordIndices": kw_indices,
                                  "m_ShaderRequirements": v["m_ShaderRequirements"] | f["m_ShaderRequirements"],
                                  "m_GpuProgramType": GPU_GLES3})
                    new_p.append(pass_params[param_bytes])
                    if vulkan_compiler is not None:
                        vk_jobs.append((new_vk, (vs_source, fs_source), where, kw_names, kw_indices,
                                        new_v[-1]["m_ShaderRequirements"], vs_entry))
                pending.append((pv, pf, tier, keep_v, keep_f, new_v, new_p, new_vk))
            if dropped_instancing:
                pass_["m_HasInstancingVariant"] = False
                pass_["m_HasProceduralInstancingVariant"] = False
            pv["m_SerializedKeywordStateMask"] = sorted(mask_v | mask_f)
            pv["m_CommonParameters"] = _empty_common(pv["m_CommonParameters"])
            pf["m_CommonParameters"] = _empty_common(pf["m_CommonParameters"])
        vulkan_ok = subshader_ok and vulkan_compiler is not None
        if vulkan_ok and vk_jobs:
            cache.vulkan_programs([pair for _, pair, *_ in vk_jobs], vulkan_compiler)
            for new_vk, pair, where, kw_names, kw_indices, requirements, vs_entry in vk_jobs:
                compiled = cache.vulkan[pair]
                if isinstance(compiled, Exception):
                    result.vulkan_failures.append(f"SubShader {ss_index}: {where}: {compiled}")
                    vulkan_ok = False
                    break
                code, param_bytes = compiled
                entry = ProgramEntry(SERIALIZER, vulkan.GPU_VULKAN, list(vs_entry.stats), kw_names, code,
                                     vs_entry.channel_mask, list(vs_entry.channels))
                new_vk.append(({"m_BlobIndex": vk_platform.add(entry.serialize()), "m_KeywordIndices": kw_indices,
                                "m_ShaderRequirements": requirements, "m_GpuProgramType": vulkan.GPU_VULKAN},
                               vk_platform.add(param_bytes)))
        for pv, pf, tier, keep_v, keep_f, new_v, new_p, new_vk in pending:
            if not subshader_ok:
                new_v, new_p = [], []
            if not vulkan_ok:
                new_vk = []
            pv["m_PlayerSubPrograms"][tier] = [s for s, _ in keep_v] + new_v + [s for s, _ in new_vk]
            pv["m_ParameterBlobIndices"][tier] = [p for _, p in keep_v] + new_p + [p for _, p in new_vk]
            result.vulkan_variants += len(new_vk)
            pf["m_PlayerSubPrograms"][tier] = [s for s, _ in keep_f]
            pf["m_ParameterBlobIndices"][tier] = [p for _, p in keep_f]
            result.variants += len(new_v)
        if all_tiers:
            for pass_ in subshader["m_Passes"]:
                _fill_tiers(pass_["progVertex"])

    result.notes.extend(add_single_blend_subshaders(out["m_ParsedForm"]))
    result.programs = sum(1 for e in entries if is_gl_program(e))
    if result.failures:
        result.status = "partial" if result.variants else "failed"
    del blob.platforms[PLATFORM_METAL]
    blob.stage_counts.pop(PLATFORM_METAL, None)
    blob.platforms[PLATFORM_GLES3] = PlatformBlob(gl_platform.entries, gl_platform.segments)
    blob.stage_counts[PLATFORM_GLES3] = 1
    if vulkan_compiler is not None:          # listed even when empty, as the GL platform is
        blob.platforms[PLATFORM_VULKAN] = PlatformBlob(vk_platform.entries, vk_platform.segments)
        blob.stage_counts[PLATFORM_VULKAN] = 1
    blob.store(out)
    if isinstance(shader.get("compressedBlob"), (bytearray, list)):
        out["compressedBlob"] = type(shader["compressedBlob"])(out["compressedBlob"])
    return out


RT_BLENDS = [f"rtBlend{i}" for i in range(8)]


def add_single_blend_subshaders(parsed: dict) -> list[str]:
    """After each SubShader with a pass that blends each render target its own way, insert a
    copy whose passes blend every render target like the first.

    Per-target blend state (``Blend 1 ...`` in ShaderLab, ``rtSeparateBlend``) needs
    ``glBlendFunciEXT``: OpenGL ES 3.2 or ``GL_EXT/OES_draw_buffers_indexed``. A GL ES player
    without it rejects such a SubShader and moves on to the next one or to the Fallback (Metal
    and Direct3D always have it). Unity uses the first SubShader the device supports, so a
    device with indexed blending keeps the original and others get the copy, which shares its
    programs. Returns notes naming the copies.
    """
    notes = []
    subshaders = parsed["m_SubShaders"]
    index = 0
    while index < len(subshaders):
        subshader = subshaders[index]
        separate = [p for p in subshader["m_Passes"] if p["m_State"]["rtSeparateBlend"]]
        if separate:
            single = copy.deepcopy(subshader)
            for pass_ in single["m_Passes"]:
                state = pass_["m_State"]
                state["rtSeparateBlend"] = False
                for key in RT_BLENDS[1:]:
                    state[key] = copy.deepcopy(state["rtBlend0"])
            subshaders.insert(index + 1, single)
            notes.append(f"SubShader {index}: blends render targets separately; SubShader {index + 1} is a copy "
                         f"that blends all like target 0, for GL ES devices without indexed blending")
            index += 1
        index += 1
    return notes


def _fill_tiers(prog: dict) -> None:
    lists, params = prog["m_PlayerSubPrograms"], prog["m_ParameterBlobIndices"]
    sources = [t for t, lst in enumerate(lists) if lst]
    if len(sources) != 1:
        return
    source = sources[0]
    for t in range(len(lists)):
        if t != source:
            lists[t] = copy.deepcopy(lists[source])
            params[t] = list(params[source])


def is_gl_program(data: bytes) -> bool:
    """Whether a platform-9 blob entry is a GL program (rather than a parameter entry)."""
    return len(data) >= 8 and int.from_bytes(data[4:8], "little") == GPU_GLES3 and b"#ifdef VERTEX" in data


# -- files and data folders -----------------------------------------------------------------

def convert_file(sfile, *, report: Report | None = None, relative: str = "", cache: _Cache | None = None,
                 all_tiers: bool = False, vulkan_compiler=None) -> dict[int, bytes]:
    """New bytes for every Shader object of a SerializedFile that has Metal programs."""
    from .. import unitytypes
    report = report if report is not None else Report()
    cache = cache or _Cache()
    replacements: dict[int, bytes] = {}
    for entry in sfile.by_class(CLASS_SHADER):
        raw = sfile.object_bytes(entry)
        decoded = unitytypes.decode(CLASS_SHADER, sfile.unity_version, raw, sfile.little_endian)
        if unitytypes.encode(CLASS_SHADER, sfile.unity_version, decoded, sfile.little_endian) != raw:
            raise ShaderConversionError(f"{relative or sfile.name}: Shader {entry.path_id} does not re-encode "
                                        f"to its own bytes; the layout does not fit")
        name = decoded["m_ParsedForm"]["m_Name"]
        result = ShaderResult(relative or sfile.name, entry.path_id, name)
        report.shaders.append(result)
        if PLATFORM_METAL not in decoded["platforms"]:
            result.status = "skipped"
            result.notes.append(f"no Metal programs (platforms {decoded['platforms']})")
            continue
        try:
            converted = convert_shader(decoded, sfile.unity_version, strict=False, result=result, cache=cache,
                                       all_tiers=all_tiers, vulkan_compiler=vulkan_compiler)
        except ShaderConversionError as error:
            result.status = "failed"
            result.failures.append(str(error))
            continue
        replacements[entry.path_id] = unitytypes.encode(CLASS_SHADER, sfile.unity_version, converted,
                                                        sfile.little_endian)
    return replacements


def shader_files(data_dir: Path) -> list[Path]:
    """The serialized files of a player's data folder that hold Shader objects."""
    from ..sfile import SerializedFile, is_serialized_file
    out = []
    for path in sorted(Path(data_dir).rglob("*")):
        relative = path.relative_to(data_dir)
        if not path.is_file() or relative.parts[0] in ("Managed", "StreamingAssets", "il2cpp_data"):
            continue
        if relative.as_posix() == "Resources/unity default resources":
            continue                 # replaced by the Android player's own copy
        if is_serialized_file(path) and SerializedFile.load(path).by_class(CLASS_SHADER):
            out.append(path)
    return out


def convert_data(data_dir: Path, *, all_tiers: bool = False, vulkan_compiler=None,
                 fill_outputs: int = 0) -> tuple[dict[str, dict[int, bytes]], Report]:
    """Object replacements for every Shader in a desktop player's data folder.

    The result maps a file's path relative to ``data_dir`` (posix) to {path id: new bytes},
    the shape ``k2c.androiddata.convert(object_replacements=...)`` takes. ``vulkan_compiler``:
    see :func:`convert_shader`. ``fill_outputs``: every GL fragment stage that writes colour
    outputs gets that many (:func:`k2c.shaders.glsl.write_stage`; the browser build, for WebGL 2).
    """
    from ..sfile import SerializedFile
    data_dir = Path(data_dir)
    report, cache = Report(), _Cache(fill_outputs)
    replacements: dict[str, dict[int, bytes]] = {}
    for path in shader_files(data_dir):
        relative = PurePosixPath(path.relative_to(data_dir).as_posix()).as_posix()
        sfile = SerializedFile.load(path)
        new = convert_file(sfile, report=report, relative=relative, cache=cache, all_tiers=all_tiers,
                           vulkan_compiler=vulkan_compiler)
        if new:
            replacements[relative] = new
    return replacements, report
