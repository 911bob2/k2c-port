// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Linq;
using System.Text;
using UnityEngine;
using UnityEngine.Rendering;

namespace K2C.Mod.Diagnostics
{
    /// <summary>
    /// A rendering snapshot for diagnosing the port's graphics: graphics device facts, cameras and
    /// their targets, global shader keywords, and the visible renderers grouped by shader, keywords
    /// and texture. Inert unless the system property <c>debug.k2c.probe</c> (desktop: <c>K2C_PROBE</c>)
    /// is set; its value is the number of seconds between snapshots (default 20), or <c>perf</c> to run
    /// <see cref="PerfProbe"/> instead.
    /// </summary>
    public sealed class RenderProbe : MonoBehaviour
    {
        public const string Variable = "K2C_PROBE";
        public const string Property = "debug.k2c.probe";

        private float _interval = 20f;
        private float _next;
        private int _taken;

        public static void Install()
        {
            var value = ModEnv.Get(Variable, Property);
            if (string.IsNullOrEmpty(value) || value == "0") return;
            if (value == "perf")
            {
                PerfProbe.Install();
                return;
            }
            var go = new GameObject("K2C.RenderProbe");
            DontDestroyOnLoad(go);
            var probe = go.AddComponent<RenderProbe>();
            if (float.TryParse(value, System.Globalization.NumberStyles.Float,
                    System.Globalization.CultureInfo.InvariantCulture, out var seconds) && seconds >= 2f)
                probe._interval = seconds;
            probe._next = Time.realtimeSinceStartup + probe._interval;
            Trace.Log("render probe: every " + probe._interval + " s");
        }

        private void Update()
        {
            if (Time.realtimeSinceStartup < _next || _taken >= 30) return;
            _next = Time.realtimeSinceStartup + _interval;
            _taken++;
            try
            {
                Emit(Snapshot());
            }
            catch (Exception e)
            {
                Trace.Log("render probe failed: " + e);
            }
        }

        private static void Emit(List<string> lines)
        {
            var chunk = new StringBuilder();
            foreach (var line in lines)
            {
                if (chunk.Length + line.Length > 3000)
                {
                    Trace.Log("probe\n" + chunk);
                    chunk.Clear();
                }
                chunk.Append(line).Append('\n');
            }
            if (chunk.Length > 0) Trace.Log("probe\n" + chunk);
        }

        private static string Tex(Texture t)
        {
            if (t == null) return "null";
            var s = t.name + " " + t.width + "x" + t.height + " " + t.graphicsFormat;
            if (t is RenderTexture rt) s += " rt(created=" + rt.IsCreated() + ",depth=" + rt.depth + ")";
            return s;
        }

        private List<string> Snapshot()
        {
            var lines = new List<string>
            {
                "== snapshot " + _taken + " frame " + Time.frameCount + " t=" + Time.realtimeSinceStartup.ToString("F1"),
                "device " + SystemInfo.graphicsDeviceType + " | " + SystemInfo.graphicsDeviceVersion + " | shader level " +
                SystemInfo.graphicsShaderLevel + " | MRT " + SystemInfo.supportedRenderTargetCount +
                " | screen " + Screen.width + "x" + Screen.height,
                "globalMaximumLOD " + Shader.globalMaximumLOD + " | global keywords: " +
                string.Join(" ", Shader.enabledGlobalKeywords.Select(k => k.name).OrderBy(n => n)),
            };
            foreach (var name in new[] { "_CustomAmbientColour", "_ScreenFade", "_LightColor0", "_Overlay" })
                lines.Add("global " + name + " = " + Shader.GetGlobalVector(name));
            lines.Add("global _Lights_numLights int=" + Shader.GetGlobalInt("_Lights_numLights") + " float=" +
                      Shader.GetGlobalFloat("_Lights_numLights"));
            foreach (var name in new[] { "_FinalEmissionTex", "_GameTexture", "_InterfaceTex" })
                lines.Add("global " + name + " = " + Tex(Shader.GetGlobalTexture(name)));
            foreach (var cam in Camera.allCameras)
                lines.Add("camera " + cam.name + " enabled=" + cam.enabled + " depth=" + cam.depth + " ortho=" +
                          cam.orthographic + " size=" + cam.orthographicSize.ToString("F2") + " pos=" +
                          cam.transform.position + " near/far=" + cam.nearClipPlane + "/" + cam.farClipPlane +
                          " mask=0x" + cam.cullingMask.ToString("x") + " bg=" + cam.backgroundColor + " target=" +
                          Tex(cam.targetTexture));

            try
            {
                var managers = Automation.GameView.Managers;
                var blender = managers != null ? managers.blender : null;
                lines.Add("blender " + (managers == null ? "no managers" : blender == null ? "none" :
                    blender.stateP1 == null ? "no state" : "P1 ambient " + blender.stateP1.ambientColor.value));
            }
            catch (Exception e)
            {
                lines.Add("blender: " + e.GetType().Name);
            }

            var groups = new Dictionary<string, List<Renderer>>();
            foreach (var r in FindObjectsByType<Renderer>(FindObjectsInactive.Exclude, FindObjectsSortMode.None))
            {
                if (!r.enabled || !r.isVisible) continue;
                var m = r.sharedMaterial;
                var shader = m != null ? m.shader : null;
                Texture tex = null;
                if (r is SpriteRenderer sr && sr.sprite != null) tex = sr.sprite.texture;
                else if (m != null && m.HasProperty("_MainTex")) tex = m.mainTexture;
                var key = (shader != null ? shader.name + (shader.isSupported ? "" : " [UNSUPPORTED]") : "<no shader>") +
                          " | q" + (m != null ? m.renderQueue : -1) + " | kw " +
                          (m != null ? string.Join(" ", m.enabledKeywords.Select(k => k.name).OrderBy(n => n)) : "") +
                          " | tex " + Tex(tex);
                if (!groups.TryGetValue(key, out var list)) groups[key] = list = new List<Renderer>();
                list.Add(r);
            }
            foreach (var pair in groups.OrderByDescending(p => p.Value.Count))
            {
                var sample = pair.Value.Take(3).Select(r =>
                {
                    var m = r.sharedMaterial;
                    var color = m != null && m.HasProperty("_Color") ? m.GetColor("_Color").ToString() : "-";
                    var tint = r is SpriteRenderer s ? s.color.ToString() : "-";
                    return r.name + " (layer " + r.gameObject.layer + ", z " + r.transform.position.z.ToString("F2") +
                           ", sort " + r.sortingLayerName + "/" + r.sortingOrder + ", _Color " + color + ", tint " + tint + ")";
                });
                lines.Add(pair.Value.Count + "x " + pair.Key + " :: " + string.Join("; ", sample));
            }
            foreach (var pair in groups)
            {
                var r = pair.Value[0];
                if (!(r is MeshRenderer) || !pair.Key.StartsWith("Custom/Sky")) continue;
                var filter = r.GetComponent<MeshFilter>();
                var mesh = filter != null ? filter.sharedMesh : null;
                if (mesh == null) continue;
                lines.Add("sky mesh " + mesh.name + " verts " + mesh.vertexCount + " readable " + mesh.isReadable +
                          " attrs " + string.Join(",", mesh.GetVertexAttributes().Select(a => a.attribute + ":" + a.format + "x" + a.dimension + "@" + a.stream)) +
                          (mesh.isReadable ? " colors " + string.Join(" ", mesh.colors32.Take(4).Select(c => c.ToString())) : ""));
            }
            lines.AddRange(EmissionCheck.Take());
            lines.AddRange(GlesCheck.Take());
            if (_taken % 3 == 1) GlesCheck.Queue();
            if (_taken % 3 == 0) SelfTest(groups, lines);
            return lines;
        }

        private static Dictionary<string, Mesh> _quads;
        private static Texture2D _green;

        private static Mesh Quad(string name, Vector3? normal, Color32? color32, Color? color)
        {
            var q = new Mesh { name = "K2C probe " + name };
            q.vertices = new[] { new Vector3(-1, -1, 0.5f), new Vector3(1, -1, 0.5f), new Vector3(1, 1, 0.5f), new Vector3(-1, 1, 0.5f) };
            if (normal.HasValue) q.normals = Enumerable.Repeat(normal.Value, 4).ToArray();
            q.uv = new[] { new Vector2(0, 0), new Vector2(1, 0), new Vector2(1, 1), new Vector2(0, 1) };
            if (color32.HasValue) q.colors32 = Enumerable.Repeat(color32.Value, 4).ToArray();
            if (color.HasValue) q.colors = Enumerable.Repeat(color.Value, 4).ToArray();
            q.triangles = new[] { 0, 2, 1, 0, 3, 2 };
            q.UploadMeshData(false);
            return q;
        }

        /// <summary>
        /// Draws full-target quads (red vertex colours, white texture, and variations of the
        /// vertex layout) through the materials of a few visible renderers into a small render
        /// texture, and logs the colour that comes out: shows on the GPU which inputs arrive.
        /// </summary>
        private static void SelfTest(Dictionary<string, List<Renderer>> groups, List<string> lines)
        {
            if (_quads == null)
            {
                var red = new Color32(255, 0, 0, 255);
                _quads = new Dictionary<string, Mesh>
                {
                    ["red"] = Quad("red", Vector3.back, red, null),
                    ["whiteVC-greenTex"] = Quad("white", Vector3.back, new Color32(255, 255, 255, 255), null),
                    ["red-noNormal"] = Quad("nonormal", null, red, null),
                    ["red-normal111"] = Quad("normal111", Vector3.one, red, null),
                    ["red-floatColor"] = Quad("float", Vector3.back, null, Color.red),
                };
                _green = new Texture2D(2, 2, TextureFormat.RGBA32, false);
                _green.SetPixels32(Enumerable.Repeat(new Color32(0, 255, 0, 255), 4).ToArray());
                _green.Apply();
            }
            var rt = RenderTexture.GetTemporary(16, 16, 24, RenderTextureFormat.ARGB32);
            var read = new Texture2D(16, 16, TextureFormat.RGBA32, false);
            string Run(Action<CommandBuffer> draw, Matrix4x4 projection)
            {
                var cmd = new CommandBuffer { name = "K2C probe" };
                cmd.SetRenderTarget(rt);
                cmd.ClearRenderTarget(true, true, new Color(0, 0, 1, 1));
                cmd.SetViewProjectionMatrices(Matrix4x4.identity, projection);
                draw(cmd);
                Graphics.ExecuteCommandBuffer(cmd);
                cmd.Release();
                var previous = RenderTexture.active;
                RenderTexture.active = rt;
                read.ReadPixels(new Rect(0, 0, 16, 16), 0, 0);
                read.Apply();
                RenderTexture.active = previous;
                // the centre pixel, and the brightest pixel that is not the clear colour
                var best = new Color32(0, 0, 255, 255);
                var covered = 0;
                foreach (var c in read.GetPixels32())
                {
                    if (c.r == 0 && c.g == 0 && c.b == 255) continue;
                    covered++;
                    if (c.r + c.g + c.b > best.r + best.g + best.b || best.b == 255 && best.r == 0 && best.g == 0) best = c;
                }
                return (Color32)read.GetPixel(8, 8) + " brightest " + best + " covered " + covered + "/256";
            }
            var seen = new HashSet<string>();
            foreach (var pair in groups)
            {
                var r = pair.Value[0];
                var m = r.sharedMaterial;
                if (m == null || m.shader == null) continue;
                var key = m.shader.name + " " + string.Join(" ", m.enabledKeywords.Select(k => k.name).OrderBy(n => n));
                if (!seen.Add(key) || seen.Count > 16) continue;
                var floats = new[] { "_AmbientResponse", "_Saturation", "_AmbientColor", "_Color", "_Overlay", "_LightColor0" }
                    .Where(m.HasProperty).Select(n => n + "=" + (m.HasFloat(n) ? m.GetFloat(n).ToString("F2") : m.GetVector(n).ToString()));
                lines.Add("material " + key + " :: " + string.Join(" ", floats) + " | active subshader RenderType=" +
                          m.GetTag("RenderType", true, "-") + " CanUseSpriteAtlas=" + m.GetTag("CanUseSpriteAtlas", true, "-") +
                          " passCount=" + m.passCount + " pass0=" + m.GetPassName(0) + " supported=" + m.shader.isSupported +
                          " subshaders=" + m.shader.subshaderCount + " LOD=" + m.shader.maximumLOD);
                foreach (var quad in _quads)
                {
                    var block = new MaterialPropertyBlock();
                    block.SetTexture("_MainTex", quad.Key.Contains("greenTex") ? _green : Texture2D.whiteTexture);
                    block.SetFloat("_AmbientResponse", 0f);
                    block.SetVector("_AmbientColor", Vector4.one);
                    lines.Add("selftest quad " + quad.Key + " " + key + " -> " +
                              Run(cmd => cmd.DrawMesh(quad.Value, Matrix4x4.identity, m, 0, 0, block), Matrix4x4.identity));
                }
                // the renderer itself, framed by its bounds
                var b = r.bounds;
                var frame = Matrix4x4.Ortho(b.min.x, b.max.x, b.min.y, b.max.y, -10000f, 10000f);
                lines.Add("selftest renderer " + r.name + " " + key + " -> " +
                          Run(cmd => cmd.DrawRenderer(r, m, 0, 0), frame));
            }
            var sky = Shader.Find("Custom/Sky");
            if (sky != null)
            {
                var material = new Material(sky);
                foreach (var quad in _quads)
                    lines.Add("selftest quad " + quad.Key + " Custom/Sky(new material) -> " +
                              Run(cmd => cmd.DrawMesh(quad.Value, Matrix4x4.identity, material, 0, 0), Matrix4x4.identity));
                Destroy(material);
            }
            RenderTexture.ReleaseTemporary(rt);
            Destroy(read);
        }
    }
}
