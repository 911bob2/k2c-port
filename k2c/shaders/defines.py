# SPDX-License-Identifier: AGPL-3.0-or-later
"""GraphicsSettings ``m_ShaderDefinesPerShaderCompiler``: the built-in shader defines per compiler.

Each entry pairs a shader compiler platform with a bit set of Unity's public
``UnityEngine.Rendering.BuiltinShaderDefine`` enum (bit n = enum value n), stored as 32-bit words,
least significant first. The names below are that enum as Unity 6000.3 defines it (read from the
editor's ``UnityEngine.CoreModule.dll``; the same list is in Unity's scripting reference).

The set records how the player's shader programs were compiled and which encodings its assets
use (lightmaps, normal maps, quality tier choices), and the engine reads it to match that at run
time. The GLES3 programs made here are translations of the Metal programs, compiled with the Metal
set, and the textures keep their desktop encodings, so :func:`gles3_defines` keeps the Metal set
for platform 9 rather than the set a native Android build would have.
"""
from __future__ import annotations

BUILTIN_SHADER_DEFINES = (
    "UNITY_NO_DXT5nm", "UNITY_NO_RGBM", "UNITY_USE_NATIVE_HDR", "UNITY_ENABLE_REFLECTION_BUFFERS",
    "UNITY_FRAMEBUFFER_FETCH_AVAILABLE", "UNITY_ENABLE_NATIVE_SHADOW_LOOKUPS",
    "UNITY_METAL_SHADOWS_USE_POINT_FILTERING", "UNITY_NO_CUBEMAP_ARRAY", "UNITY_NO_SCREENSPACE_SHADOWS",
    "UNITY_USE_DITHER_MASK_FOR_ALPHABLENDED_SHADOWS", "UNITY_PBS_USE_BRDF1", "UNITY_PBS_USE_BRDF2",
    "UNITY_PBS_USE_BRDF3", "UNITY_NO_FULL_STANDARD_SHADER", "UNITY_SPECCUBE_BOX_PROJECTION",
    "UNITY_SPECCUBE_BLENDING", "UNITY_ENABLE_DETAIL_NORMALMAP", "SHADER_API_MOBILE", "SHADER_API_DESKTOP",
    "UNITY_HARDWARE_TIER1", "UNITY_HARDWARE_TIER2", "UNITY_HARDWARE_TIER3", "UNITY_COLORSPACE_GAMMA",
    "UNITY_LIGHT_PROBE_PROXY_VOLUME", "UNITY_HALF_PRECISION_FRAGMENT_SHADER_REGISTERS",
    "UNITY_LIGHTMAP_DLDR_ENCODING", "UNITY_LIGHTMAP_RGBM_ENCODING", "UNITY_LIGHTMAP_FULL_HDR",
    "UNITY_VIRTUAL_TEXTURING", "UNITY_PRETRANSFORM_TO_DISPLAY_ORIENTATION", "UNITY_ASTC_NORMALMAP_ENCODING",
    "SHADER_API_GLES30", "SHADER_API_GLES31", "SHADER_API_GLES32", "UNITY_UNIFIED_SHADER_PRECISION_MODEL",
    "UNITY_PLATFORM_SUPPORTS_WAVE_32", "UNITY_PLATFORM_SUPPORTS_WAVE_64",
    "UNITY_NEEDS_RENDERPASS_FBFETCH_FALLBACK", "UNITY_PLATFORM_SUPPORTS_DEPTH_FETCH",
)


def decode(words) -> list[str]:
    """Names of the defines a stored bit set holds (unknown bits as ``bit<n>``)."""
    value = 0
    for i, word in enumerate(words):
        value |= (int(word) & 0xFFFFFFFF) << (32 * i)
    names = []
    for bit in range(32 * len(words)):
        if value >> bit & 1:
            names.append(BUILTIN_SHADER_DEFINES[bit] if bit < len(BUILTIN_SHADER_DEFINES) else f"bit{bit}")
    return names


def encode(names, words: int = 2) -> list[int]:
    value = 0
    for name in names:
        value |= 1 << BUILTIN_SHADER_DEFINES.index(name)
    return [(value >> (32 * i)) & 0xFFFFFFFF for i in range(words)]


def gles3_defines(metal_words) -> list[int]:
    """The bit set to store for platform 9 when its programs are translated Metal programs."""
    return [int(w) for w in metal_words]
