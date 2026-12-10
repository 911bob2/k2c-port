// SPDX-License-Identifier: AGPL-3.0-or-later
// Copyright (C) the K2C Port contributors.
//
// This program is free software: you can redistribute it and/or modify it under the terms of
// the GNU Affero General Public License as published by the Free Software Foundation, either
// version 3 of the License, or (at your option) any later version. See LICENSE.

using System;
using System.Collections.Generic;
using System.Linq;
using Unity.Profiling;
using UnityEngine;

namespace K2C.Mod.Diagnostics
{
    /// <summary>
    /// Bisects the frame time in game: measures frames per second and the engine's render counters
    /// for a few seconds at a time, alternating a baseline with a change: extra draws of a quad
    /// with static or per-frame re-uploaded geometry through a translated or a built-in shader,
    /// the game's renderers hidden, or its emission, reflection and heat-haze passes off. Logs a
    /// line per phase. Runs once, 100 s after the game starts, when <c>debug.k2c.probe</c> is
    /// <c>perf</c>.
    /// </summary>
    public sealed class PerfProbe : MonoBehaviour
    {
        private const float PhaseSeconds = 5f, Settle = 1.5f, Settle0 = 100f;

        private static readonly string[] Counters =
        {
            "SetPass Calls Count", "Draw Calls Count", "Total Batches Count", "Batches Count", "Vertices Count",
            "Dynamic Batched Draw Calls Count", "Dynamic Batches Count", "Render Textures Changes Count",
            "Used Buffers Count", "Vertex Buffer Upload In Frame Count", "Vertex Buffer Upload In Frame Bytes",
            "Index Buffer Upload In Frame Count", "Index Buffer Upload In Frame Bytes",
            "Used Textures Count", "Used Textures Bytes", "Render Textures Count", "Render Textures Bytes",
        };

        private readonly List<(string name, Action on, Action off)> _phases = new List<(string, Action, Action)>();
        private readonly List<ProfilerRecorder> _recorders = new List<ProfilerRecorder>();
        private double[] _sums;
        private int _phase = -1, _frames;
        private ulong _uploads;
        private float _phaseStart, _start;
        private bool _counting;
        private Action _load;
        private RenderTexture _rt;
        private Mesh _static;
        private Mesh[] _dynamic;
        private UnityEngine.Rendering.CommandBuffer _cb;

        public static void Install()
        {
            var go = new GameObject("K2C.PerfProbe");
            DontDestroyOnLoad(go);
            go.AddComponent<PerfProbe>();
            Trace.Log("perf probe: waiting for the game");
        }

        private void OnEnable()
        {
            foreach (var name in Counters)
            {
                try
                {
                    _recorders.Add(ProfilerRecorder.StartNew(ProfilerCategory.Render, name));
                }
                catch (Exception)
                {
                    _recorders.Add(default);
                }
            }
            _sums = new double[_recorders.Count];
        }

        private void OnDisable()
        {
            foreach (var r in _recorders) r.Dispose();
        }

        private void Update()
        {
            try
            {
                Step();
            }
            catch (Exception e)
            {
                Trace.Log("perf probe failed: " + e);
                enabled = false;
            }
        }

        private void Step()
        {
            if (_phase < 0)
            {
                var managers = Automation.GameView.Managers;
                if (managers == null || Rendering.Inst == null || Camera.allCamerasCount < 2) { _start = 0; return; }
                if (_start == 0) _start = Time.realtimeSinceStartup;
                if (Time.realtimeSinceStartup - _start < Settle0) return;   // the game settles after loading
                Plan();
                Trace.Log("perf probe: screen " + Screen.width + "x" + Screen.height + " vSync " + QualitySettings.vSyncCount +
                          " targetFrameRate " + Application.targetFrameRate + " AA " + QualitySettings.antiAliasing +
                          " emissionIterations " + Rendering.Inst.emissionIterations + " renderEmissive " +
                          Rendering.Inst.renderEmissive + " streamingMips " + QualitySettings.streamingMipmapsActive +
                          " streamingTextures " + Texture.streamingTextureCount + " nonStreaming " +
                          Texture.nonStreamingTextureCount + " colorSpace " + QualitySettings.activeColorSpace +
                          " maxQueuedFrames " + QualitySettings.maxQueuedFrames + " quality " +
                          QualitySettings.names[QualitySettings.GetQualityLevel()] + " counters " +
                          string.Join(",", Counters.Where((n, i) => _recorders[i].Valid)));
                Begin(0);
                return;
            }
            _load?.Invoke();
            var now = Time.realtimeSinceStartup;
            if (!_counting && now - _phaseStart >= Settle)
            {
                _counting = true;
                _frames = 0;
                _phaseStart = now;
                _uploads = Texture.streamingMipmapUploadCount;
                Array.Clear(_sums, 0, _sums.Length);
                return;
            }
            if (!_counting) return;
            _frames++;
            for (var i = 0; i < _recorders.Count; i++)
                if (_recorders[i].Valid) _sums[i] += _recorders[i].LastValue;
            if (now - _phaseStart < PhaseSeconds) return;
            var seconds = now - _phaseStart;
            var parts = new List<string>();
            for (var i = 0; i < _recorders.Count; i++)
                if (_recorders[i].Valid) parts.Add(Short(Counters[i]) + "=" + (_sums[i] / Math.Max(1, _frames)).ToString("F0"));
            parts.Add("streamUploads=" + (Texture.streamingMipmapUploadCount - _uploads));
            Trace.Log("perf phase " + _phase + " [" + _phases[_phase].name + "]: " + (_frames / seconds).ToString("F1") +
                      " fps over " + seconds.ToString("F1") + " s | " + string.Join(" ", parts));
            _phases[_phase].off?.Invoke();
            if (_phase + 1 < _phases.Count) Begin(_phase + 1);
            else
            {
                Trace.Log("perf probe: done");
                enabled = false;
            }
        }

        private static string Short(string counter) =>
            new string(counter.Split(' ').Where(w => w != "Count" && w != "In" && w != "Frame").Select(w => w[0]).ToArray()) +
            (counter.EndsWith("Bytes") ? "b" : "");

        private void Begin(int phase)
        {
            _phase = phase;
            _counting = false;
            _phaseStart = Time.realtimeSinceStartup;
            _phases[phase].on?.Invoke();
        }

        private static Mesh Quad(bool dynamic)
        {
            var q = new Mesh { name = "K2C perf quad" };
            if (dynamic) q.MarkDynamic();
            q.vertices = new[] { new Vector3(-1, -1, 0.5f), new Vector3(1, -1, 0.5f), new Vector3(1, 1, 0.5f), new Vector3(-1, 1, 0.5f) };
            q.uv = new[] { new Vector2(0, 0), new Vector2(1, 0), new Vector2(1, 1), new Vector2(0, 1) };
            q.colors32 = Enumerable.Repeat(new Color32(255, 255, 255, 255), 4).ToArray();
            q.normals = Enumerable.Repeat(Vector3.back, 4).ToArray();
            q.triangles = new[] { 0, 2, 1, 0, 3, 2 };
            return q;
        }

        private readonly Vector3[] _verts = new Vector3[4];

        /// <summary>Draws <paramref name="n"/> quads into a small render texture, alternating two materials.</summary>
        private void Draws(Material a, Material b, int n, bool dynamic)
        {
            if (_rt == null)
            {
                _rt = new RenderTexture(64, 64, 0, RenderTextureFormat.ARGB32);
                _static = Quad(false);
                _dynamic = Enumerable.Range(0, n).Select(_ => Quad(true)).ToArray();
                _cb = new UnityEngine.Rendering.CommandBuffer { name = "K2C perf load" };
            }
            _cb.Clear();
            _cb.SetRenderTarget(_rt);
            _cb.ClearRenderTarget(false, true, Color.clear);
            _cb.SetViewProjectionMatrices(Matrix4x4.identity, Matrix4x4.identity);
            var jitter = (Time.frameCount % 7) * 0.001f;
            for (var i = 0; i < n; i++)
            {
                var mesh = _static;
                if (dynamic)
                {
                    mesh = _dynamic[i];
                    _verts[0] = new Vector3(-1 + jitter, -1, 0.5f); _verts[1] = new Vector3(1, -1, 0.5f);
                    _verts[2] = new Vector3(1, 1, 0.5f); _verts[3] = new Vector3(-1, 1 - jitter, 0.5f);
                    mesh.vertices = _verts;
                }
                _cb.DrawMesh(mesh, Matrix4x4.identity, i % 2 == 0 ? a : b, 0, 0);
            }
            Graphics.ExecuteCommandBuffer(_cb);
        }

        private void Plan()
        {
            var r = Rendering.Inst;
            var wasEmissive = r.renderEmissive;
            void Add(string name, Action on, Action off)
            {
                _phases.Add(("baseline", null, null));
                _phases.Add((name, on, off));
            }
            Material Of(string shader) => FindObjectsByType<Renderer>(FindObjectsInactive.Exclude, FindObjectsSortMode.None)
                .Select(x => x.sharedMaterial).FirstOrDefault(m => m != null && m.shader != null && m.shader.name == shader);
            Material Native(params string[] names)
            {
                foreach (var n in names)
                {
                    var s = Shader.Find(n);
                    if (s != null && s.isSupported) return new Material(s) { name = "K2C " + n };
                }
                return null;
            }
            var native = Native("Sprites/Default");
            var native2 = Native("UI/Default", "Hidden/Internal-Colored", "Sprites/Mask") ?? new Material(native);
            var ps2 = Of("Custom/PowerSprite2");
            var clouds = Of("Custom/CloudsCustom");
            Trace.Log("perf probe: bench materials " + native?.shader.name + ", " + native2?.shader.name + ", " + ps2?.name + ", " + clouds?.name);
            const int n = 100;
            void Load(string name, Material a, Material b, bool dynamic)
            {
                if (a == null || b == null) return;
                Add(name, () => _load = () => Draws(a, b, n, dynamic), () => _load = null);
            }
            Load("100 static draws Sprites/Default + " + native2.shader.name, native, native2, false);
            Load("100 static draws PowerSprite2 + Sprites/Default", ps2, native, false);
            Load("100 static draws PowerSprite2 + CloudsCustom", ps2, clouds, false);
            Load("100 static draws PowerSprite2 only", ps2, ps2, false);
            Load("100 dynamic draws Sprites/Default + " + native2.shader.name, native, native2, true);
            Load("100 dynamic draws PowerSprite2 + CloudsCustom", ps2, clouds, true);
            var all = FindObjectsByType<Renderer>(FindObjectsInactive.Exclude, FindObjectsSortMode.None).Where(x => x.enabled).ToList();
            Add("hide all " + all.Count + " renderers", () => { foreach (var x in all) if (x) x.enabled = false; },
                () => { foreach (var x in all) if (x) x.enabled = true; });
            Add("hide all renderers, no emissive/reflections/haze", () =>
            {
                foreach (var x in all) if (x) x.enabled = false;
                r.renderEmissive = false; r.renderReflections = false; r.renderHeatHaze = false;
            }, () =>
            {
                foreach (var x in all) if (x) x.enabled = true;
                r.renderEmissive = wasEmissive; r.renderReflections = true; r.renderHeatHaze = true;
            });
            _phases.Add(("baseline", null, null));
        }
    }
}
