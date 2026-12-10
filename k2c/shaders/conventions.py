# SPDX-License-Identifier: AGPL-3.0-or-later
"""Platform conventions that a Metal compile bakes into a program, and what to do about them.

Unity compiles a shader for Metal with ``UNITY_REVERSED_Z 1``, ``UNITY_UV_STARTS_AT_TOP 1`` and
``UNITY_NEAR_CLIP_VALUE 1.0``; for OpenGL ES it compiles without reversed Z, with UVs starting at
the bottom and a near clip value of -1. Most of what depends on that is handled at run time by
the engine (it uploads platform-correct matrices, ``_ProjectionParams``, ``_ZBufferParams``,
texel sizes and shadow bias values), so a translated program behaves as a GLES one would. A few
helpers in UnityCG.cginc, however, branch on those macros, and their Metal branch is compiled
into the program. Two of them leave a recognisable instruction pattern behind, and are rewritten
here into what the GL branch computes:

* ``UNITY_Z_0_FAR_FROM_CLIPSPACE`` (fog distance): Metal computes
  ``max((1 - z / near) * far, 0)`` from the clip-space z; GL takes the clip-space z as it is.
* ``UnityApplyLinearShadowBias`` (shadow casters): Metal adds ``clamp(bias / w, -1, 0)`` and
  clamps z with ``min(z, w)``; GL adds ``saturate(bias / w)`` and clamps with ``max(z, -w)``.

What cannot be decided from the instructions alone is reported by :func:`inspect` as a finding
to check on a device, per program; the caller lists them by shader name.
"""
from __future__ import annotations

import re

_ID = r"[A-Za-z_]\w*(?:\[\d+\])?(?:\.[xyzw]{1,4})?"


def _line(pattern: str) -> re.Pattern:
    return re.compile(r"^(\s*)" + pattern + r"$")


_FOG_DIV = _line(rf"({_ID}) = ({_ID}) / _ProjectionParams\.y;")


def _fog_rest(a: str) -> list[list[re.Pattern]]:
    e = re.escape(a)
    return [
        [_line(rf"{e} = (?:\(-{e}\)|-{e}) \+ 1\.0;"), _line(rf"{e} = 1\.0 - {e};"),
         _line(rf"{e} = 1\.0 \+ (?:\(-{e}\)|-{e});")],
        [_line(rf"{e} = {e} \* _ProjectionParams\.z;"), _line(rf"{e} = _ProjectionParams\.z \* {e};")],
    ]


_BIAS_DIV = _line(rf"({_ID}) = unity_LightShadowBias\.x / ({_ID});")


def _rewrite_fog(body: list[str]) -> int:
    count, i = 0, 0
    while i < len(body):
        m = _FOG_DIV.match(body[i])
        if m:
            indent, a, b = m.groups()
            j, ok = i + 1, True
            for alternatives in _fog_rest(a):
                if j < len(body) and any(p.match(body[j]) for p in alternatives):
                    j += 1
                else:
                    ok = False
                    break
            if ok:
                e = re.escape(a)
                if j < len(body) and re.match(rf"^\s*{e} = max\((?:{e}, 0\.0|0\.0, {e})\);$", body[j]):
                    j += 1
                body[i:j] = [f"{indent}{a} = {b};"]
                count += 1
        i += 1
    return count


def _rewrite_shadow_bias(body: list[str]) -> int:
    """Metal's ``z += clamp(bias / w, -1, 0)`` becomes GL's ``z += saturate(bias / w)``."""
    count = 0
    for i in range(len(body)):
        m = _BIAS_DIV.match(body[i])
        if not m:
            continue
        indent, t, _w = m.groups()
        e = re.escape(t)
        lo = re.compile(rf"^\s*{e} = min\((?:{e}, 0\.0|0\.0, {e})\);$")
        hi = re.compile(rf"^\s*{e} = max\((?:{e}, -1\.0|-1\.0, {e})\);$")
        nxt = body[i + 1:i + 3]
        if len(nxt) == 2 and ((lo.match(nxt[0]) and hi.match(nxt[1])) or (hi.match(nxt[0]) and lo.match(nxt[1]))):
            body[i + 1] = f"{indent}{t} = clamp({t}, 0.0, 1.0);"
            body[i + 2] = f"{indent}{t} = {t};"
            count += 1
    return count


_LERP = re.compile(rf"^\s*gl_Position\.z = unity_LightShadowBias\.y \* ({_ID}) \+ ({_ID});$")


def _assignment(body: list[str], before: int, target: str) -> int | None:
    """Index of the last line before ``before`` that assigns ``target``."""
    for k in range(before - 1, -1, -1):
        if body[k].lstrip().startswith(target + " = "):
            return k
    return None


def _rewrite_near_clamp(body: list[str]) -> tuple[int, int]:
    """Metal's ``lerp(z, min(z, w * UNITY_NEAR_CLIP_VALUE), bias.y)`` clamp becomes GL's
    ``max(z, -w)``. Returns (clamps found, clamps rewritten)."""
    found = done = 0
    for i, line in enumerate(body):
        m = _LERP.match(line)
        if not m:
            continue
        found += 1
        d, z = m.groups()
        k = _assignment(body, i, d)
        if k is None:
            continue
        ez = re.escape(z)
        m2 = re.match(rf"^\s*{re.escape(d)} = (?:-{ez} \+ ({_ID})|({_ID}) - {ez}|({_ID}) \+ -{ez});$", body[k])
        if not m2:
            continue
        c = next(g for g in m2.groups() if g)
        j = _assignment(body, k, c)
        if j is None:
            continue
        m3 = re.match(rf"^(\s*){re.escape(c)} = min\((?:({_ID}\.w), {ez}|{ez}, ({_ID}\.w))\);$", body[j])
        if not m3:
            continue
        w = m3.group(2) or m3.group(3)
        body[j] = f"{m3.group(1)}{c} = max({z}, -{w});"
        done += 1
    return found, done

def _prune_uniforms(stage) -> None:
    text = "\n".join(stage.body)
    for name in list(stage.uniforms):
        if not re.search(rf"\b{re.escape(stage.uniforms[name].name)}\b", text):
            del stage.uniforms[name]


def rewrite(stage) -> list[str]:
    """Rewrite the Metal branches of the recognised helpers in a translated stage, in place.

    Returns a description of each rewrite made.
    """
    done = []
    if stage.kind == "vertex":
        fog = _rewrite_fog(stage.body)
        if fog:
            done.append("rewritten: reversed-Z fog distance (UNITY_Z_0_FAR_FROM_CLIPSPACE) to the GL form")
        biases = _rewrite_shadow_bias(stage.body)
        if biases:
            done.append("rewritten: shadow caster depth bias (UnityApplyLinearShadowBias) to the GL form")
        clamps, clamped = _rewrite_near_clamp(stage.body)
        if clamped:
            done.append("rewritten: shadow caster near-plane clamp (UnityApplyLinearShadowBias) to the GL form")
        if clamped != clamps:
            done.append("check: a shadow caster near-plane clamp was not recognised; its Metal form is kept")
        if "unity_LightShadowBias.x /" in "\n".join(stage.body) and not biases:
            done.append("check: a shadow caster depth bias was not recognised; its Metal form is kept")
        if fog or biases:
            _prune_uniforms(stage)
    return done


_DEPTH_TEXTURES = ("_CameraDepthTexture", "_LastCameraDepthTexture")


def inspect(vertex, fragment) -> list[str]:
    """Findings for a linked pair of translated stages: conventions that may still be wrong."""
    found = []
    for stage in (vertex, fragment):
        found += [item for item in stage.conventions if item.startswith("check:")]
    vs = "\n".join(vertex.body)
    fs = "\n".join(fragment.body)
    if re.search(r"_ProjectionParams\.[xyzw]*[yz]", vs):
        found.append("check: the vertex stage uses the camera near/far planes (_ProjectionParams.y/z); "
                     "clip-depth math written for reversed Z would be wrong on GLES")

    for t in fragment.textures.values():
        if t.name in _DEPTH_TEXTURES or (t.kind.startswith("depth") and t.plain):
            found.append(f"check: reads depth texture {t.name}; code written for reversed Z "
                         "(UNITY_REVERSED_Z, e.g. 1 - depth) is compiled in")
            break
    if "gl_VertexID" in vs:
        found.append("check: procedural vertices (vertex ID); a UV flip for UNITY_UV_STARTS_AT_TOP may be baked in")
    if re.search(r"gl_Position\.z = -?\d|gl_Position = vec4\([^;]*,\s*-?\d[\d.e+-]*,\s*[^,;]+\);", vs):
        found.append("check: writes a fixed clip-space depth; Metal's near/far values differ from GL's")
    if any("Grab" in t.name for t in fragment.textures.values()):
        found.append("check: samples a grab-pass texture; ComputeGrabScreenPos flips y for UNITY_UV_STARTS_AT_TOP")
    return found
